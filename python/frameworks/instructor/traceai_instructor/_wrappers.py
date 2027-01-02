"""Trace extraction calls, not factories or SDK client objects."""

import asyncio
import atexit
import inspect
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any, Callable, Optional
from weakref import finalize

from fi_instrumentation.fi_types import FiSpanKindValues, SpanAttributes
from opentelemetry import context as context_api
from opentelemetry import trace
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from pydantic import BaseModel
from wrapt import FunctionWrapper, ObjectProxy

# Only suppress our nested entry points, never provider instrumentation.
_ACTIVE = ContextVar("traceai_instructor_request", default=False)
logger = logging.getLogger(__name__)
# Requests whose stream is open. The program ends them at exit; _exit_tracer is the tracer it was set up for.
_OPEN_STREAMS = set()
_exit_tracer = None


def _end_open_streams():
    for request in list(_OPEN_STREAMS):
        request.finish(closed=True)


def _json_value(value: Any) -> Any:
    """No vars(), repr(), SDK clients, callbacks, or arbitrary object traversal."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items() if isinstance(key, str)}
    return None


def _content(span, key, mime_key, value):
    # Custom Pydantic serializers must not be able to break the application.
    try:
        encoded = json.dumps(_json_value(value), ensure_ascii=False)
    except Exception as error:
        # Fail open without logging payload-bearing exception text/tracebacks.
        logger.warning("Instructor telemetry serialization failed (%s)", type(error).__name__)
        return
    span.set_attribute(key, encoded)
    span.set_attribute(mime_key, "application/json")


class _Request:
    def __init__(self, tracer, name, kwargs, hooks_class, config):
        self.tracer = tracer
        self.span = tracer.start_span(name, attributes={
            SpanAttributes.GEN_AI_SPAN_KIND: FiSpanKindValues.CHAIN.value,
            "fi.usage.contribution": "none",
        })
        self.hooks_class = hooks_class
        self.hide_input_images = config.hide_input_images
        # Generic JSON values mix text and image content; omit the whole value
        # rather than leave a second unredacted copy behind narrower flags.
        self.capture_input = not any((config.hide_inputs, config.hide_input_messages,
                                      config.hide_input_text, config.hide_input_images))
        self.capture_output = not any((config.hide_outputs, config.hide_output_messages,
                                       config.hide_output_text))
        self.with_completion = name.endswith(".create_with_completion")
        self.attempts = 0
        self.validation_errors = 0
        self.usage = {}
        self.finished = False
        self.chunks = 0
        self.last = None
        if isinstance(kwargs.get("model"), str):
            self.span.set_attribute(SpanAttributes.GEN_AI_REQUEST_MODEL, kwargs["model"])
        # Allowlist request content. Never record kwargs, headers, context or clients.
        if self.capture_input and "messages" in kwargs:
            _content(self.span, SpanAttributes.INPUT_VALUE, SpanAttributes.INPUT_MIME_TYPE,
                     kwargs["messages"])

    @contextmanager
    def activate(self):
        token = _ACTIVE.set(True)
        try:
            with trace.use_span(self.span, end_on_exit=False,
                                record_exception=False, set_status_on_exception=False):
                yield
        finally:
            _ACTIVE.reset(token)

    def arguments(self, args, kwargs, bound=None):
        if self.hooks_class is None:
            return args, kwargs
        hooks = self.hooks_class()
        existing = bound.arguments.get("hooks", kwargs.get("hooks")) if bound else kwargs.get("hooks")
        if existing is not None and not any(
            hasattr(type(existing), name) for name in ("__add__", "emit")
        ):
            # Instructor 1.6.0 to 1.7.2 cannot combine hooks: keep the application's.
            return args, kwargs
        if existing is not None and not hasattr(type(existing), "__add__"):
            # Forward through the public emit API. Older Hooks has no __add__;
            # never mutate a shared handlers dictionary or close over a client.
            for name in ("completion:kwargs", "completion:response", "parse:error",
                         "completion:error", "completion:last_attempt", "completion:usage"):
                try:
                    event = hooks.get_hook_name(name)
                    def forward(*args, _event=event, **kwargs):
                        existing.emit(_event, *args, **kwargs)
                    hooks.on(name, forward)
                except ValueError:
                    pass
        hooks.on("completion:kwargs", self.on_attempt)
        hooks.on("completion:response", self.on_response)
        hooks.on("parse:error", self.on_parse_error)
        try:
            hooks.on("completion:usage", self.on_usage)
        except ValueError:
            pass  # Older hook APIs expose only per-completion usage.
        if existing is not None and hasattr(type(existing), "__add__"):
            hooks = existing + hooks
        if bound is not None and "hooks" in bound.signature.parameters:
            bound.arguments["hooks"] = hooks
            return bound.args, bound.kwargs
        return args, {**kwargs, "hooks": hooks}

    def on_attempt(self, *args, **kwargs):
        self.attempts += 1
        self.span.set_attribute("instructor.attempts", self.attempts)

    def on_parse_error(self, *args, **kwargs):
        self.validation_errors += 1
        # Counts only: validation exceptions may contain response content.
        self.span.set_attribute("instructor.validation_errors", self.validation_errors)

    def on_response(self, response, **kwargs):
        self._usage(getattr(response, "usage", None), cumulative=False)

    def on_usage(self, usage, **kwargs):
        self._usage(usage, cumulative=True)

    def _usage(self, usage, cumulative):
        for key, names in (
            ("gen_ai.usage.input_tokens", ("prompt_tokens", "input_tokens")),
            ("gen_ai.usage.output_tokens", ("completion_tokens", "output_tokens")),
            ("gen_ai.usage.total_tokens", ("total_tokens",)),
        ):
            for name in names:
                value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
                if isinstance(value, int):
                    self.usage[key] = value if cumulative else self.usage.get(key, 0) + value
                    self.span.set_attribute(key, self.usage[key])
                    break

    def result(self, value, awaited=False):
        # An SDK generator stays a generator: applications test for the type.
        # A stream object of the provider keeps its type, attributes and context manager.
        if inspect.isasyncgen(value):
            return _async_generator(_AsyncStream(value, self), self)
        if inspect.isgenerator(value):
            return _generator(_Stream(value, self))
        # LiteLLM has one class for both kinds of stream; the call says which one it is.
        if isinstance(value, AsyncIterator) and (awaited or not isinstance(value, Iterator)):
            kind = _AsyncProviderStreamBlock if hasattr(type(value), "__aenter__") else _AsyncProviderStream
            return kind(value, _AsyncStream(value, self), self)
        if isinstance(value, Iterator):
            kind = _ProviderStreamBlock if hasattr(type(value), "__enter__") else _ProviderStream
            return kind(value, _Stream(value, self), self)
        # create_with_completion returns (parsed_model, raw_sdk_response).
        output = value[0] if self.with_completion and isinstance(value, tuple) and len(value) == 2 else value
        if self.capture_output:
            _content(self.span, SpanAttributes.OUTPUT_VALUE, SpanAttributes.OUTPUT_MIME_TYPE, output)
        self.finish()
        return value

    def stream_opened(self):
        global _exit_tracer
        _OPEN_STREAMS.add(self)
        # Exit functions run in reverse order. finalize() has one for the whole program, and other libraries may
        # have used it before the tracer provider was made: then it runs after the provider has stopped.
        # A span that records shows that the provider exists by now.
        if self.tracer is not _exit_tracer and self.span.is_recording():
            _exit_tracer = self.tracer
            atexit.unregister(_end_open_streams)
            atexit.register(_end_open_streams)

    def chunk(self, value):
        self.chunks += 1
        # Bounded memory for arbitrarily long streams; don't accumulate chunks.
        self.last = value
        return value

    def finish(self, error=None, closed=False):
        if self.finished:
            return
        self.finished = True
        _OPEN_STREAMS.discard(self)
        if not self.span.is_recording():
            return  # Not sampled, or the provider ended it at the end of the program.
        if self.chunks:
            self.span.set_attribute("instructor.stream.chunks", self.chunks)
            if self.capture_output:
                _content(self.span, SpanAttributes.OUTPUT_VALUE, SpanAttributes.OUTPUT_MIME_TYPE, self.last)
        if error is not None:
            if self.hide_input_images:
                # Released core versions do not derive error redaction from this
                # flag. Never pass the original image-bearing error to telemetry.
                self.span.set_status(trace.StatusCode.ERROR)
                self.span.add_event("exception", {"exception.type": type(error).__name__})
            else:
                self.span.set_status(trace.Status(trace.StatusCode.ERROR, str(error)))
                self.span.record_exception(error)
        elif closed:
            self.span.set_attribute("instructor.stream.closed_early", True)
        else:
            self.span.set_status(trace.StatusCode.OK)
        self.span.end()


class _Stream:
    def __init__(self, stream, request):
        self._stream, self._request = stream, request
        request.stream_opened()

    def __iter__(self):
        return self

    def __next__(self):
        return self._advance(next, self._stream)

    def send(self, value):
        return self._advance(self._stream.send, value)

    def throw(self, *args):
        return self._advance(self._stream.throw, *args)

    def _advance(self, function, *args):
        with self._request.activate():
            try:
                return self._request.chunk(function(*args))
            except StopIteration:
                self._request.finish()
                raise
            except BaseException as error:
                self._request.finish(error)
                raise

    def close(self):
        with self._request.activate():
            try:
                close = getattr(self._stream, "close", None)
                if close is not None:
                    close()
            except BaseException as error:
                self._request.finish(error)
                raise
            finally:
                self._request.finish(closed=True)


class _AsyncStream:
    def __init__(self, stream, request):
        self._stream, self._request = stream, request
        request.stream_opened()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self._advance(self._stream.__anext__)

    async def asend(self, value):
        return await self._advance(self._stream.asend, value)

    async def athrow(self, *args):
        return await self._advance(self._stream.athrow, *args)

    async def _advance(self, function, *args):
        with self._request.activate():
            try:
                return self._request.chunk(await function(*args))
            except StopAsyncIteration:
                self._request.finish()
                raise
            except BaseException as error:
                self._request.finish(error)
                raise

    async def aclose(self):
        with self._request.activate():
            try:
                # An event loop that ends closes all its generators at once, the one of the SDK too. Each second
                # close is an error that asyncio prints. Other loops (uvloop) do not tell that they are ending.
                ending = getattr(asyncio._get_running_loop(), "_asyncgens_shutdown_called", False)
                close = getattr(self._stream, "aclose", None)
                if close is not None and not ending:
                    await close()
            except BaseException as error:
                if not (isinstance(error, RuntimeError) and "generator is already running" in str(error)):
                    self._request.finish(error)
                raise
            finally:
                self._request.finish(closed=True)


# Python runs no code of a generator that is closed or dropped before it starts.


def _generator(stream):
    generator = _items(stream)
    # Up to a first yield before the items, so that close() ends the span of an unread stream.
    next(generator)
    # At the end of the program, Python cleans up the generator too late to send the span.
    finalize(generator, stream._request.finish, closed=True)
    return generator


def _items(stream):
    """The items of a _Stream, with send(), throw() and close() passed on."""
    item = None
    try:
        while True:
            try:
                sent = yield item
            except GeneratorExit:
                raise
            except BaseException as error:
                item = stream.throw(error)
            else:
                item = stream.send(sent)
    except StopIteration as end:
        return end.value
    finally:
        stream.close()


def _async_generator(stream, request):
    # Never started here: an event loop that ends closes every started generator, and the
    # application can read this one in the next loop. aclose() before the first item drops
    # the stream, which ends the span.
    generator = _async_items(stream)
    finalize(stream, request.finish, closed=True)
    # A loop that ends cancels its clean-up of the generator, which is no error of the request.
    finalize(generator, request.finish, closed=True)
    return generator


async def _async_items(stream):
    """The items of an _AsyncStream, with asend(), athrow() and aclose() passed on."""
    try:
        item = await stream.__anext__()
        while True:
            try:
                sent = yield item
            except (GeneratorExit, asyncio.CancelledError):
                raise  # Python 3.10 sends the second one when a loop that ends cancels the clean-up.
            except BaseException as error:
                item = await stream.athrow(error)
            else:
                item = await stream.asend(sent)
    except StopAsyncIteration:
        return
    finally:
        await stream.aclose()


def _own(name):
    return property(lambda stream: getattr(stream.__wrapped__, name))


class _StreamProxy(ObjectProxy):
    """A stream object of the provider SDK. Its span ends with the last item, an error,
    close(), the end of a with block, or when Python cleans up a dropped stream."""

    # ObjectProxy has a with block for every object. A stream without one, as in LiteLLM, has none here either.
    __enter__, __exit__, __aenter__, __aexit__ = map(_own, ("__enter__", "__exit__", "__aenter__", "__aexit__"))

    def __init__(self, stream, items, request):
        super().__init__(stream)
        self._self_items, self._self_request = items, request
        finalize(self, request.finish, closed=True)

    def __getattr__(self, name):
        value = getattr(self.__wrapped__, name)
        return partial(self._self_leave, value) if name in ("close", "aclose") else value

    def _self_leave(self, method, *args):
        with self._self_request.activate():
            try:
                result = method(*args)
            except BaseException as error:
                self._self_request.finish(error)
                raise
        if inspect.isawaitable(result):
            return self._self_leave_async(result)
        self._self_request.finish(closed=True)
        return result

    async def _self_leave_async(self, leaving):
        with self._self_request.activate():
            try:
                return await leaving
            except BaseException as error:
                self._self_request.finish(error)
                raise
            finally:
                self._self_request.finish(closed=True)


class _ProviderStream(_StreamProxy):
    def __iter__(self):
        return self

    def __next__(self):
        return next(self._self_items)


class _ProviderStreamBlock(_ProviderStream):
    def __enter__(self):
        entered = self.__wrapped__.__enter__()
        return self if entered is self.__wrapped__ else entered

    def __exit__(self, *error):
        return self._self_leave(self.__wrapped__.__exit__, *error)


class _AsyncProviderStream(_StreamProxy):
    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self._self_items.__anext__()


class _AsyncProviderStreamBlock(_AsyncProviderStream):
    async def __aenter__(self):
        entered = await self.__wrapped__.__aenter__()
        return self if entered is self.__wrapped__ else entered

    async def __aexit__(self, *error):
        return await self._self_leave(self.__wrapped__.__aexit__, *error)


class _RequestWrapper:
    def __init__(self, tracer: trace.Tracer, hooks_class: Optional[type] = None,
                 name: str = "instructor.create", config: Any = None) -> None:
        self.tracer = tracer
        self.hooks_class = hooks_class
        self.config = config
        self.name = name
        self.enabled = True

    def __call__(self, wrapped: Callable[..., Any], instance: Any,
                 args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if not self.enabled or _ACTIVE.get() or context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        bound = None
        values = kwargs
        if args:
            try:
                bound = inspect.signature(wrapped, follow_wrapped=False).bind(*args, **kwargs)
                values = {**kwargs, **bound.arguments}
            except (TypeError, ValueError):
                pass  # Let the application callable report invalid arguments.
        if inspect.iscoroutinefunction(wrapped):
            async def invoke():
                if not self.enabled or _ACTIVE.get() or context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
                    return await wrapped(*args, **kwargs)
                request = _Request(self.tracer, self.name, values, self.hooks_class, self.config)
                with request.activate():
                    try:
                        call_args, call_kwargs = request.arguments(args, kwargs, bound)
                        return request.result(await wrapped(*call_args, **call_kwargs), awaited=True)
                    except BaseException as error:
                        request.finish(error)
                        raise
            return invoke()
        request = _Request(self.tracer, self.name, values, self.hooks_class, self.config)
        with request.activate():
            try:
                call_args, call_kwargs = request.arguments(args, kwargs, bound)
                result = wrapped(*call_args, **call_kwargs)
                if inspect.iscoroutine(result):
                    # from_litellm(acompletion) of Instructor 1.0 returns the client for sync calls.
                    return self._awaited(result, request)
                return request.result(result)
            except BaseException as error:
                request.finish(error)
                raise

    @staticmethod
    async def _awaited(coroutine, request):
        with request.activate():
            try:
                return request.result(await coroutine, awaited=True)
            except BaseException as error:
                request.finish(error)
                raise


class _FactoryWrapper:
    """Wrap generated callables without tracing/serializing the factory result."""

    def __init__(self, request_wrapper: _RequestWrapper, legacy: bool = False) -> None:
        self.request_wrapper = request_wrapper
        self.legacy = legacy

    def __call__(self, wrapped: Callable[..., Any], instance: Any,
                 args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        result = wrapped(*args, **kwargs)
        if not self.request_wrapper.enabled:
            return result
        if self.legacy and not callable(result):
            result.chat.completions.create = FunctionWrapper(
                result.chat.completions.create, self.request_wrapper)
            return result
        return FunctionWrapper(result, self.request_wrapper)


def _remove_wrapper(owner: Any, name: str, hook: FunctionWrapper) -> None:
    """Detach only our dispatch link; decorators closing over it remain inert."""
    current = inspect.getattr_static(owner, name)
    if current is hook:
        setattr(owner, name, hook.__wrapped__)
        return
    seen = set()
    while hasattr(current, "__wrapped__") and id(current) not in seen:
        seen.add(id(current))
        if current.__wrapped__ is hook:
            if isinstance(current, FunctionWrapper):
                current.__wrapped__ = hook.__wrapped__
            return
        current = current.__wrapped__
