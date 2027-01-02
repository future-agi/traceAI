import logging
import math
import sys
from abc import ABC
from collections.abc import Iterable
from contextlib import contextmanager, suppress
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from itertools import chain
from pathlib import PurePath
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Set,
    Tuple,
)
from uuid import UUID

import opentelemetry.context as context_api
from anthropic import AsyncStream, Stream
from anthropic._response import BaseAPIResponse
from anthropic.types import Message, MessageTokensCount, TextBlock, ToolUseBlock
from fi_instrumentation import get_attributes_from_context, safe_json_dumps
from fi_instrumentation.instrumentation.config import REDACTED_VALUE, TraceConfig
from fi_instrumentation.fi_types import (
    DocumentAttributes,
    EmbeddingAttributes,
    FiLLMProviderValues,
    FiLLMSystemValues,
    FiMimeTypeValues,
    FiSpanKindValues,
    MessageAttributes,
    MessageContentAttributes,
    SpanAttributes,
    ToolAttributes,
    ToolCallAttributes,
)
from opentelemetry import trace as trace_api
from opentelemetry.trace import INVALID_SPAN
from pydantic import BaseModel
from traceai_anthropic._native import _NativeTracing
from traceai_anthropic._response import _RawResponse
from traceai_anthropic._stream import _MessagesStream, _Stream
from traceai_anthropic._utils import _finish_request_error
from traceai_anthropic._with_span import _WithSpan
from wrapt import ObjectProxy

if TYPE_CHECKING:
    from anthropic.types import Usage

logger = logging.getLogger(__name__)

_RAW_RESPONSE_TYPES = (BaseAPIResponse,)
try:
    from anthropic._legacy_response import LegacyAPIResponse
except ImportError:
    # SDK 2.x removed the legacy raw response in favor of APIResponse.
    pass
else:
    _RAW_RESPONSE_TYPES += (LegacyAPIResponse,)


def _resolve_parent_context() -> Optional[context_api.Context]:
    """Attach to an active LangChain span when OpenTelemetry context has none."""
    if trace_api.get_current_span().get_span_context().is_valid:
        return None
    lc_module = sys.modules.get("traceai_langchain")
    if lc_module is None:
        return None
    get_lc_span = getattr(lc_module, "get_current_span", None)
    if not callable(get_lc_span):
        return None
    try:
        lc_span = get_lc_span()
    except Exception:
        return None
    if lc_span is not None and lc_span.get_span_context().is_valid:
        return trace_api.set_span_in_context(lc_span)
    return None


class _WithTracer(ABC):
    """
    Base class for wrappers that need a tracer.
    """

    def __init__(
        self,
        tracer: trace_api.Tracer,
        *args: Any,
        native_tracing: Optional[_NativeTracing] = None,
        attachments: Any = None,
        config: Any = None,
        **kwargs: Any,
    ) -> None:

        super().__init__(*args, **kwargs)
        self._tracer = tracer
        self._native_tracing = native_tracing
        # Provider-owned shared attachment manager, or None (no capture, no imports).
        self._attachments = attachments
        self._config = config

    @contextmanager
    def _start_messages_media_span(self, span_name: str, arguments: Mapping[str, Any]) -> Iterator[_WithSpan]:
        """Messages span with attachment capture: content attributes are set after capture,
        from a telemetry-only copy whose admitted media blocks are fi-attachment URIs."""
        with self._start_as_current_span(span_name=span_name, attributes=_basic_attributes(arguments)) as span:
            telemetry = arguments
            try:
                from traceai_anthropic._attachments import (
                    capture_anthropic_attachments,
                    project_anthropic_media,
                )

                captured = capture_anthropic_attachments(
                    self._attachments, span._span, arguments, trace_config=self._config
                )
                telemetry = project_anthropic_media(arguments, captured)
            except Exception:
                logger.debug("Attachment capture unavailable", exc_info=True)
            try:
                span.set_attributes(_content_attributes(telemetry, config=self._config))
            except Exception:
                logger.warning("Failed to set input attributes")
            yield span

    @contextmanager
    def _start_message_span(self, span_name: str, arguments: Mapping[str, Any]) -> Iterator[_WithSpan]:
        """Messages span with the request's attributes, with or without attachment capture."""
        if self._attachments is not None:
            with self._start_messages_media_span(span_name, arguments) as span:
                yield span
            return
        attributes = _basic_attributes(arguments)
        try:
            attributes.update(_content_attributes(arguments, config=self._config))
        except Exception:
            logger.warning("Failed to set input attributes")
        with self._start_as_current_span(span_name=span_name, attributes=attributes) as span:
            yield span

    def _without_native_span(self, wrapped: Callable[..., Any], instance: Any) -> Callable[..., Any]:
        """The original method for this call, with the SDK's duplicate native span turned off."""
        if self._native_tracing is None:
            return wrapped
        return self._native_tracing.without_native_span(wrapped, instance)

    def _without_native_span_async(self, wrapped: Callable[..., Any], instance: Any) -> Callable[..., Any]:
        """`_without_native_span` for coroutine methods."""
        if self._native_tracing is None:
            return wrapped
        return self._native_tracing.without_native_span_async(wrapped, instance)

    @contextmanager
    def _start_as_current_span(
        self, span_name: str, attributes: Optional[Mapping[str, Any]] = None
    ) -> Iterator[_WithSpan]:
        try:
            span = self._tracer.start_span(
                name=span_name,
                context=_resolve_parent_context(),
                record_exception=False,
                set_status_on_exception=False,
                attributes=attributes,
            )
        except Exception as e:
            logger.warning("Failed to create span")
            span = INVALID_SPAN
        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            yield _WithSpan(span=span)


class _BaseWrapper(_WithTracer):
    """Base wrapper class with common functionality"""

    def _add_io_to_span_attributes(
        self,
        span: _WithSpan,
        input_data: Optional[Any] = None,
        output_data: Optional[Any] = None,
    ) -> None:
        """Add input/output data to span attributes"""
        # Input/output are already captured in gen_ai.input/output.messages
        # No need for redundant attributes
        pass


class _CompletionsWrapper(_BaseWrapper):
    """
    Wrapper for the pipeline processing
    Captures all calls to the pipeline
    """

    __slots__ = "_response_accumulator"

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)

        arguments = kwargs
        llm_prompt = dict(arguments).pop("system", None)
        llm_input_messages = dict(arguments).pop("messages", None)
        llm_invocation_parameters = _get_invocation_parameters(arguments)

        extracted_data = _extract_image_data(llm_input_messages)
        llm_filtered_input_messages = extracted_data["filtered_messages"]
        input_images = extracted_data["input_images"]
        eval_input = extracted_data["eval_input"]

        with self._start_as_current_span(
            span_name="Completions",
            attributes=dict(
                chain(
                    get_attributes_from_context(),
                    _get_llm_model_name_from_input(arguments),
                    _get_llm_provider(),
                    _get_llm_system(),
                    _get_llm_span_kind(),
                    _get_llm_prompts(llm_prompt),
                    _get_inputs(llm_filtered_input_messages),
                    _get_llm_invocation_parameters(llm_invocation_parameters),
                    _get_llm_tools(llm_invocation_parameters),
                    _get_image_inputs(input_images, config=getattr(self, "_config", None)),
                    _get_raw_input(arguments),
                    _get_eval_input(eval_input),
                )
            ),
        ) as span:
            try:
                response = wrapped(*args, **kwargs)
                span.set_attributes(dict(_get_raw_output(response)))

                # Add I/O to span attributes instead of sending separately
                self._add_io_to_span_attributes(
                    span=span,
                    output_data=(
                        response.completion if hasattr(response, "completion") else None
                    ),
                )

            except BaseException as exception:
                _finish_request_error(span, exception)
                raise

            streaming = kwargs.get("stream", False)
            if streaming:
                return _Stream(response, span)
            else:
                span.set_status(trace_api.StatusCode.OK)
                span.set_attributes(dict(_get_outputs(response)))
                span.finish_tracing()
                return response


class _AsyncCompletionsWrapper(_WithTracer):
    """
    Wrapper for the pipeline processing
    Captures all calls to the pipeline
    """

    async def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return await wrapped(*args, **kwargs)

        arguments = kwargs
        llm_prompt = dict(arguments).pop("system", None)
        llm_input_messages = dict(arguments).pop("messages", None)
        invocation_parameters = _get_invocation_parameters(arguments)

        extracted_data = _extract_image_data(llm_input_messages)
        filtered_llm_input_messages = extracted_data["filtered_messages"]
        input_images = extracted_data["input_images"]
        eval_input = extracted_data["eval_input"]

        with self._start_as_current_span(
            span_name="AsyncCompletions",
            attributes=dict(
                chain(
                    get_attributes_from_context(),
                    _get_llm_model_name_from_input(arguments),
                    _get_llm_provider(),
                    _get_llm_system(),
                    _get_llm_span_kind(),
                    _get_llm_prompts(llm_prompt),
                    _get_inputs(filtered_llm_input_messages),
                    _get_llm_invocation_parameters(invocation_parameters),
                    _get_llm_tools(invocation_parameters),
                    _get_image_inputs(input_images, config=getattr(self, "_config", None)),
                    _get_raw_input(arguments),
                    _get_eval_input(eval_input),
                )
            ),
        ) as span:
            try:
                response = await wrapped(*args, **kwargs)
                span.set_attributes(dict(_get_raw_output(response)))
            except BaseException as exception:
                _finish_request_error(span, exception)
                raise
            span.set_status(trace_api.StatusCode.OK)
            streaming = kwargs.get("stream", False)
            if streaming:
                return _Stream(response, span)
            else:
                span.set_status(trace_api.StatusCode.OK)
                span.set_attributes(dict(_get_async_outputs(response)))
                span.finish_tracing()
                return response


def _snapshot_messages(kwargs: Mapping[str, Any]) -> Mapping[str, Any]:
    """Share a reusable message sequence between telemetry and the SDK."""
    messages = kwargs.get("messages")
    if isinstance(messages, Iterable) and not isinstance(messages, (list, tuple, str, Mapping)):
        # An iterable may share a single iterator without implementing __next__.
        # Copy kwargs, not the message values, and retain ordinary sequences as-is.
        return {**kwargs, "messages": list(messages)}
    return kwargs


class _MessagesWrapper(_BaseWrapper):
    """
    Wrapper for the pipeline processing
    Captures all calls to the pipeline
    """

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        wrapped = self._without_native_span(wrapped, instance)

        kwargs = _snapshot_messages(kwargs)
        with self._start_message_span("Messages", kwargs) as span:
            try:
                response = wrapped(*args, **kwargs)
            except BaseException as exception:
                _finish_request_error(span, exception)
                raise
            return _observe_message_response(response, span)



class _AsyncMessagesWrapper(_WithTracer):
    """
    Wrapper for the pipeline processing
    Captures all calls to the pipeline
    """

    async def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return await wrapped(*args, **kwargs)
        wrapped = self._without_native_span_async(wrapped, instance)

        kwargs = _snapshot_messages(kwargs)
        with self._start_message_span("AsyncMessages", kwargs) as span:
            try:
                response = await wrapped(*args, **kwargs)
            except BaseException as exception:
                _finish_request_error(span, exception)
                raise
            return _observe_message_response(response, span, is_async=True)


def _observe_message_response(response: Any, span: _WithSpan, *, is_async: bool = False) -> Any:
    if isinstance(response, _RAW_RESPONSE_TYPES):
        return _RawResponse(response, span, lambda parsed: _observe_message_response(parsed, span, is_async=is_async))
    if isinstance(response, (Stream, AsyncStream)):
        return _MessagesStream(response, span)
    if span.is_finished:
        return response
    # A successful provider response must remain successful even if telemetry
    # extraction fails. Keep usage independent of output serialization/privacy.
    try:
        for extract in (
            lambda: _get_llm_token_counts(getattr(response, "usage", None)),
            lambda: _get_llm_model_name_from_response(response),
            lambda: _get_output_messages(response),
            lambda: _get_async_outputs(response) if is_async else _get_outputs(response),
        ):
            try:
                span.set_attributes(dict(extract()))
            except Exception:
                pass
    finally:
        span.finish_tracing(status=trace_api.Status(trace_api.StatusCode.OK))
    return response


class _MessageStreamManager(ObjectProxy):  # type: ignore[misc]
    """The manager `messages.stream()` returns, with one span for the request and its events.

    The span starts when the `with` block sends the request. The block gets the SDK's own
    `MessageStream`; only the raw event stream it reads from is replaced with the traced one.
    """

    def __init__(self, manager: Any, wrapper: _WithTracer, resource: Any, arguments: Mapping[str, Any]) -> None:
        super().__init__(manager)
        self._self_wrapper = wrapper
        self._self_resource = resource
        self._self_arguments = arguments
        self._self_events: Optional[_MessagesStream] = None

    def _trace_events(self, stream: Any, span: _WithSpan) -> Any:
        try:
            events = _MessagesStream(stream._raw_stream, span)
            stream._raw_stream = events
            self._self_events = events
        except Exception as error:
            # The request succeeded and the application gets its stream; only the output is not recorded.
            logger.warning("Could not trace the events of messages.stream() (%s)", type(error).__name__)
            span.finish_tracing(status=trace_api.Status(trace_api.StatusCode.OK))
        return stream

    def __enter__(self) -> Any:
        wrapper = self._self_wrapper
        enter = wrapper._without_native_span(self.__wrapped__.__enter__, self._self_resource)
        with wrapper._start_message_span("Messages", self._self_arguments) as span:
            try:
                stream = enter()
            except BaseException as exception:
                _finish_request_error(span, exception)
                raise
            return self._trace_events(stream, span)

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        events = self._self_events
        if events is None:
            return self.__wrapped__.__exit__(exc_type, exc, tb)
        events._begin_close()
        try:
            result = self.__wrapped__.__exit__(exc_type, exc, tb)
        except BaseException as error:
            events._end_operation(terminal=True, error=error)
            raise
        events._end_operation(terminal=True, error=exc)
        return result

    async def __aenter__(self) -> Any:
        wrapper = self._self_wrapper
        enter = wrapper._without_native_span_async(self.__wrapped__.__aenter__, self._self_resource)
        with wrapper._start_message_span("AsyncMessages", self._self_arguments) as span:
            try:
                stream = await enter()
            except BaseException as exception:
                _finish_request_error(span, exception)
                raise
            return self._trace_events(stream, span)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        events = self._self_events
        if events is None:
            return await self.__wrapped__.__aexit__(exc_type, exc, tb)
        events._begin_close()
        try:
            result = await self.__wrapped__.__aexit__(exc_type, exc, tb)
        except BaseException as error:
            events._end_operation(terminal=True, error=error)
            raise
        events._end_operation(terminal=True, error=exc)
        return result


class _MessageStreamHelperWrapper(_WithTracer):
    """Wrapper for `messages.stream()`, which returns its manager without sending a request, sync and async."""

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        kwargs = _snapshot_messages(kwargs)
        return _MessageStreamManager(wrapped(*args, **kwargs), self, instance, kwargs)


class _MessagesCountTokensWrapper(_BaseWrapper):
    """
    Wrapper for the Messages.count_tokens method to create spans.
    """

    def __call__(
        self,
        wrapped,
        instance,
        args,
        kwargs,
    ):
        if context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        wrapped = self._without_native_span(wrapped, instance)

        kwargs = _snapshot_messages(kwargs)
        attributes = _basic_attributes(kwargs)
        try:
            messages = _readable_messages(kwargs.get("messages"))
            extracted_data = _extract_image_data(messages)
            attributes.update(
                _readable_attributes(
                    _get_llm_prompts(kwargs.get("system")),
                    _get_llm_input_messages(messages),
                    _get_inputs(extracted_data["filtered_messages"]),
                    _get_image_inputs(extracted_data["input_images"], config=self._config),
                    _get_raw_input(kwargs),
                    _get_eval_input(extracted_data["eval_input"]),
                )
            )
        except Exception:
            logger.warning("Failed to set input attributes")

        with self._start_as_current_span(span_name="MessagesCountTokens", attributes=attributes) as span:
            try:
                response = wrapped(*args, **kwargs)
                span.set_attributes(dict(_get_raw_output(response)))
            except BaseException as exception:
                _finish_request_error(span, exception)
                raise

            span.set_status(trace_api.StatusCode.OK)

            output_data = getattr(response, "input_tokens", None)

            self._add_io_to_span_attributes(span=span, output_data=output_data)

            if output_data is not None:
                span.set_attribute(SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, output_data)
            span.finish_tracing()
            return response


def _content_attributes(arguments: Mapping[str, Any], config: Optional[TraceConfig] = None) -> Dict[str, Any]:
    """The Messages content attributes, with or without attachment capture."""
    messages = _readable_messages(arguments.get("messages"))
    invocation_parameters = _get_invocation_parameters(arguments)
    extracted_data = _extract_image_data(messages)
    return _readable_attributes(
        _get_llm_prompts(arguments.get("system")),
        _get_llm_input_messages(messages),
        _get_llm_invocation_parameters(invocation_parameters),
        _get_llm_tools(invocation_parameters),
        _get_inputs(extracted_data["filtered_messages"]),
        _get_image_inputs(extracted_data["input_images"], config=config),
        _get_raw_input(arguments),
        _get_eval_input(extracted_data["eval_input"]),
    )


def _basic_attributes(arguments: Mapping[str, Any]) -> Dict[str, Any]:
    """The attributes of every Messages span that do not depend on the content."""
    return _readable_attributes(
        get_attributes_from_context(),
        _get_llm_model_name_from_input(arguments),
        _get_llm_provider(),
        _get_llm_system(),
        _get_llm_span_kind(),
    )


def _readable_attributes(*groups: Iterable) -> Dict[str, Any]:
    """The attributes of all groups. A group that cannot be read ends there: tracing never makes the call fail."""
    attributes: Dict[str, Any] = {}
    for group in groups:
        try:
            for key, value in group:
                attributes[key] = value
        except Exception as error:
            logger.warning("Could not record a part of the request (%s)", type(error).__name__)
    return attributes


def _readable_messages(messages: Any) -> Any:
    """The messages as mappings. The SDK also accepts model objects, its own and the application's."""
    if not isinstance(messages, (list, tuple)):
        return None
    if all(_is_a(message, Mapping) for message in messages):
        return messages
    readable = [message if _is_a(message, Mapping) else _message_fields(message) for message in messages]
    return [message if isinstance(message, Mapping) else {} for message in readable]


def _is_a(obj: Any, *kinds: type) -> bool:
    """``isinstance()`` that does not ask the object for its ``__class__``: a lazy object loads itself for that."""
    return issubclass(type(obj), kinds)


def _message_fields(message: Any) -> Any:
    """A message that is an object. Of a pydantic model of the application, the two fields that every message has."""
    if not _is_a(message, BaseModel) or _package(type(message)) == "anthropic":
        return _to_jsonable(message)
    held = vars(message)
    fields = {name: _to_jsonable(held[name], _inside=True) for name in ("role", "content") if name in held}
    if _is_a(held.get("content"), list, tuple):
        # As in a message that is a dict, a block of the application is asked for its type and text only.
        fields["content"] = [
            block if _is_a(block, BaseModel) else _to_jsonable(block, _inside=True) for block in held["content"]
        ]
    return fields


_MAX_JSON_DEPTH = 32


_VALUE_TYPES = (date, time, timedelta, Decimal, Enum, PurePath, UUID)
_STANDARD_LIBRARY = frozenset({"builtins", "collections", "datetime", "decimal", "enum", "pathlib", "uuid"})
_LIBRARIES = frozenset({"pydantic", "pydantic_core", "anthropic"})


def _package(kind: type) -> str:
    """The package a class comes from. ``anthropic_tools`` is not the SDK, it can be a module of the application."""
    return str(kind.__module__).partition(".")[0]


def _text(obj: Any, inside: bool = False) -> str:
    """The text an object has for itself. ``inside`` a model Python writes an object with ``repr()``."""
    try:
        return repr(obj) if inside else str(obj)
    except Exception:  # noqa: BLE001 - an object without a text must not cost the other values
        return f"<{type(obj).__name__}>"


def _is_written_by_its_class(value: Any) -> bool:
    """Whether a text, a number or a container is of a class with its own text, such as the URL of a database."""
    owner = next((cls for cls in type(value).__mro__ if "__repr__" in vars(cls)), object)
    module = getattr(vars(owner).get("__repr__"), "__module__", None) or owner.__module__
    return str(module).partition(".")[0] not in _STANDARD_LIBRARY | _LIBRARIES


def _key_name(key: Any) -> str:
    """The name of a key that JSON cannot hold: one plain value as its text, any other key as its type.

    The values in a tuple or an object have no names, so nothing says whether they can be recorded.
    """
    kind = type(key)
    if _is_a(key, Enum) and type(key._name_) is str:
        return f"{kind.__name__}.{key._name_}"
    return _text(key) if _is_a(key, bytes, *_VALUE_TYPES) else f"<{kind.__name__}>"


def _unused(name: Any, entries: Dict[Any, Any], numbers: Dict[Any, int]) -> Any:
    """``name``, with a number when it is in ``entries``: two keys can have the same name, and both entries stay."""
    free = name
    while free in entries:
        numbers[name] = numbers.get(name, 1) + 1
        free = f"{name} {numbers[name]}"
    return free


def _model_fields(model: BaseModel) -> Dict[str, Any]:
    """The fields that a model of the SDK holds, without those that it leaves out of its JSON."""
    held = vars(model)
    fields = {
        name: held[name]
        for name, field in type(model).model_fields.items()
        if name in held and field.exclude is not True
    }
    return {**fields, **(model.model_extra or {})}


def _to_jsonable(
    obj: Any, _depth: int = 0, _seen: Optional[Set[int]] = None, _inside: bool = False
) -> Any:
    """Convert dicts, lists, and the SDK's own models and tools into plain JSON-serializable values.

    An object of the application, also a pydantic model, is recorded with its text and never opened.
    """
    if (
        _inside
        and _is_a(obj, int, float, str, dict, list, tuple, *_VALUE_TYPES)
        and _is_written_by_its_class(obj)
    ):
        return _text(obj, True)
    if obj is None or _is_a(obj, int, str):
        return obj
    if _is_a(obj, bytes, bytearray, memoryview):
        return f"<bytes len={len(obj)}>"
    if _is_a(obj, float):
        return obj if math.isfinite(obj) else None
    if _is_a(obj, *_VALUE_TYPES):
        return _text(obj)
    if _depth >= _MAX_JSON_DEPTH:
        return _text(obj, _inside)
    if _seen is None:
        _seen = set()
    obj_id = id(obj)
    if obj_id in _seen:
        return "<circular>"
    _seen.add(obj_id)
    try:
        if _is_a(obj, BaseModel):
            if _package(type(obj)) == "anthropic":
                obj, _inside = _model_fields(obj), True
        elif any(_package(cls) == "anthropic" for cls in type(obj).__mro__) and hasattr(obj, "to_dict"):
            # A tool of the SDK, also with a function of the application: the definition that is sent.
            with suppress(Exception):
                obj = obj.to_dict()
        if _is_a(obj, dict):
            entries: Dict[Any, Any] = {}
            numbers: Dict[Any, int] = {}
            for k, v in list(obj.items()):
                if _inside and _is_a(k, str, int, float, *_VALUE_TYPES) and _is_written_by_its_class(k):
                    key = _text(k, True)
                else:
                    is_json = k is None or _is_a(k, str, int, float)
                    key = _unused(k if is_json else _key_name(k), entries, numbers)
                entries[key] = _to_jsonable(v, _depth + 1, _seen, _inside)
            return entries
        if _is_a(obj, list, tuple):
            return [_to_jsonable(item, _depth + 1, _seen, _inside) for item in obj]
        # The types of pydantic fields, such as a URL or a secret, write their value with str().
        return _text(obj, _inside and _package(type(obj)) not in _LIBRARIES)
    except Exception:  # noqa: BLE001 - for example a dict that another thread changes
        return f"<{type(obj).__name__}>"
    finally:
        _seen.discard(obj_id)


def _safe_json_dumps(obj: Any) -> str:
    return safe_json_dumps(_to_jsonable(obj))


def _serialize_response(response: Any) -> str:
    dump_json = getattr(response, "model_dump_json", None)
    if callable(dump_json):
        try:
            dumped = dump_json()
            if isinstance(dumped, str):
                return dumped
        except Exception:
            pass
    to_dict = getattr(response, "to_dict", None)
    if callable(to_dict):
        try:
            return _safe_json_dumps(to_dict())
        except Exception:
            pass
    return _safe_json_dumps(response)


def _get_inputs(arguments: Mapping[str, Any]) -> Iterator[Tuple[str, Any]]:
    yield INPUT_VALUE, _safe_json_dumps(arguments)
    yield INPUT_MIME_TYPE, JSON


def _get_raw_input(arguments: Mapping[str, Any]) -> Iterator[Tuple[str, Any]]:
    """The arguments of the request, without its extra headers, extra query values and MCP server tokens."""
    fields = {key: value for key, value in arguments.items() if key not in ("extra_headers", "extra_query")}
    if isinstance(extra_body := fields.get("extra_body"), Mapping):
        # The SDK merges these into the request, so the same fields can be here.
        fields["extra_body"] = _without_server_tokens(extra_body)
    yield INPUT_VALUE, _safe_json_dumps(_without_server_tokens(fields))


def _without_server_tokens(fields: Mapping[str, Any]) -> Dict[str, Any]:
    fields = dict(fields)
    if servers := fields.pop("mcp_servers", None):
        servers = _to_jsonable(servers)
        fields["mcp_servers"] = [
            {key: value for key, value in server.items() if key != "authorization_token"}
            for server in (servers if isinstance(servers, list) else [])
            if isinstance(server, Mapping)
        ]
    return fields


def _get_raw_output(response) -> Iterator[Tuple[str, Any]]:
    yield OUTPUT_VALUE, _serialize_response(response)


def _get_response(response: Any) -> Iterator[Tuple[str, Any]]:
    yield OUTPUT_VALUE, response


def class_to_dict(obj: Any) -> Dict[str, Any]:
    """
    Recursively convert a class instance to a dictionary.
    """
    if isinstance(obj, dict):
        return {k: class_to_dict(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [class_to_dict(v) for v in obj]
    elif hasattr(obj, "__dict__"):
        return {k: class_to_dict(v) for k, v in obj.__dict__.items()}
    else:
        return obj


def _extract_image_data(messages):
    try:
        input_images = []
        filtered_messages = []
        eval_input = []

        def process_string_content(content):
            filtered_messages.append(message)
            eval_input.append(content)

        def process_image_item(item):
            source = item.get("source", {})
            url = source.get("url")
            if source.get("type") == "url" and isinstance(url, str) and url.startswith("fi-attachment:"):
                # A captured image (telemetry-only projection) keeps its eval placeholder.
                input_images.append(url)
                eval_input.append("{{" + f"{SpanAttributes.INPUT_IMAGES}.{len(input_images) - 1}" + "}}")
            elif source.get("type") == "base64":
                data = source.get("data")
                if data:
                    input_images.append(data)
                    image_index = len(input_images) - 1
                    eval_input.append(
                        "{{" + f"{SpanAttributes.INPUT_IMAGES}.{image_index}" + "}}"
                    )

        def process_non_image_item(item, filtered_content):
            filtered_content.append(item)
            if item.get("type") == "text" and item.get("text"):
                eval_input.append(str(item.get("text")))

        def process_message_content(content):
            filtered_content = []
            if isinstance(content, str):
                process_string_content(content)
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, dict):
                        if item.get("type") == "image":
                            process_image_item(item)
                        else:
                            process_non_image_item(item, filtered_content)
            return filtered_content

        if isinstance(messages, (list, tuple)):
            for message in messages:
                content = message.get("content", [])
                filtered_content = process_message_content(content)

                if filtered_content:
                    filtered_message = message.copy()
                    filtered_message["content"] = filtered_content
                    filtered_messages.append(filtered_message)

        return {
            "input_images": input_images if input_images else None,
            "filtered_messages": filtered_messages if filtered_messages else None,
            "eval_input": "\n".join(eval_input) if eval_input else None,
        }
    except Exception as e:
        logger.warning("Failed to extract image data")
        return {
            "input_images": None,
            "filtered_messages": messages,
            "eval_input": None,
        }


def _get_image_inputs(
    input_images: Optional[List[str]],
    config: Optional[TraceConfig] = None,
) -> Iterator[Tuple[str, Any]]:
    if not input_images:
        return
    if config is not None and (
        config.hide_inputs or config.hide_input_messages or config.hide_input_images
    ):
        return
    max_len = getattr(config, "base64_image_max_length", None) if config is not None else None
    if max_len is not None:
        filtered = []
        for img in input_images:
            if (
                isinstance(img, str)
                and not img.startswith(("fi-attachment:", "http://", "https://", "gs://"))
                and len(img) > max_len
            ):
                # The markers of the core: one when no image data is recorded, one for a limit.
                filtered.append(REDACTED_VALUE if max_len else "[image-redacted]")
            else:
                filtered.append(img)
        input_images = filtered
    yield SpanAttributes.INPUT_IMAGES, safe_json_dumps(input_images)


def _get_eval_input(input: Any) -> Iterator[Tuple[str, Any]]:
    if input is not None:
        yield SpanAttributes.INPUT_VALUE, input


def _get_outputs(response: "BaseModel") -> Iterator[Tuple[str, Any]]:
    yield OUTPUT_VALUE, _serialize_response(response)
    yield OUTPUT_MIME_TYPE, JSON


def _get_async_outputs(response: "BaseModel") -> Iterator[Tuple[str, Any]]:
    """The text of the answer, or the whole answer when it has no text."""
    content = getattr(response, "content", None)
    blocks = content if isinstance(content, list) else []
    texts = [block.get("text") if isinstance(block, Mapping) else getattr(block, "text", None) for block in blocks]
    text = "".join(text for text in texts if isinstance(text, str))
    yield OUTPUT_VALUE, text or _serialize_response(response)
    yield OUTPUT_MIME_TYPE, JSON


def _get_llm_tools(
    invocation_parameters: Mapping[str, Any]
) -> Iterator[Tuple[str, Any]]:
    if isinstance(tools := invocation_parameters.get("tools"), list):
        yield GEN_AI_TOOL_DEFINITIONS, _safe_json_dumps(tools)
        for tool_index, tool_schema in enumerate(tools):
            yield f"{GEN_AI_TOOL_DEFINITIONS}.{tool_index}.{TOOL_JSON_SCHEMA}", _safe_json_dumps(
                tool_schema
            )


def _get_llm_span_kind() -> Iterator[Tuple[str, Any]]:
    yield GEN_AI_SPAN_KIND, LLM


def _get_llm_provider() -> Iterator[Tuple[str, Any]]:
    yield GEN_AI_PROVIDER_NAME, LLM_PROVIDER_ANTHROPIC


def _get_llm_system() -> Iterator[Tuple[str, Any]]:
    yield GEN_AI_PROVIDER_NAME, LLM_SYSTEM_ANTHROPIC


def _get_llm_token_counts(usage: "Usage") -> Iterator[Tuple[str, Any]]:
    if usage is None:
        return
    cache_write = getattr(usage, "cache_creation_input_tokens", None)
    cache_read = getattr(usage, "cache_read_input_tokens", None)
    input_tokens = usage.input_tokens + (cache_write or 0) + (cache_read or 0)
    yield GEN_AI_USAGE_INPUT_TOKENS, input_tokens
    yield GEN_AI_USAGE_OUTPUT_TOKENS, usage.output_tokens
    yield GEN_AI_USAGE_TOTAL_TOKENS, input_tokens + usage.output_tokens
    if cache_write is not None:
        yield SpanAttributes.GEN_AI_USAGE_CACHE_WRITE_TOKENS, cache_write
    if cache_read is not None:
        yield SpanAttributes.GEN_AI_USAGE_CACHE_READ_TOKENS, cache_read


def _get_llm_model_name_from_input(
    arguments: Mapping[str, Any]
) -> Iterator[Tuple[str, Any]]:
    if model_name := arguments.get("model"):
        yield GEN_AI_REQUEST_MODEL, model_name


def _get_llm_model_name_from_response(message: "Message") -> Iterator[Tuple[str, Any]]:
    if model_name := getattr(message, "model"):
        yield GEN_AI_REQUEST_MODEL, model_name


def _get_llm_invocation_parameters(
    invocation_parameters: Mapping[str, Any],
) -> Iterator[Tuple[str, Any]]:
    yield GEN_AI_REQUEST_PARAMETERS, _safe_json_dumps(invocation_parameters)


def _get_llm_prompts(prompt: str) -> Iterator[Tuple[str, Any]]:
    yield GEN_AI_PROMPTS, _safe_json_dumps(prompt)


def _get_llm_input_messages(messages: Optional[List[Dict[str, str]]]) -> Any:
    if not messages:
        return
    for i, message in enumerate(messages):
        tool_index = 0
        msg_prefix = f"{GEN_AI_INPUT_MESSAGES}.{i}"

        if content := message.get("content"):
            if isinstance(content, str):
                yield f"{msg_prefix}.{MESSAGE_CONTENT}", content
            elif isinstance(content, list):
                for block_index, block in enumerate(content):
                    # Beta answers have block classes of their own, with the same wire types.
                    block_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
                    if not isinstance(block, dict):
                        if block_type == "tool_use":
                            yield from _get_tool_use_block(block, msg_prefix, tool_index)
                            tool_index += 1
                        elif block_type == "text":
                            yield from _get_text_block(block, msg_prefix, block_index)
                    else:
                        if block_type == "image":
                            yield from _get_image_block(block, msg_prefix, block_index)
                        elif block_type == "tool_use":
                            yield from _get_tool_use_block(
                                block, msg_prefix, tool_index
                            )
                            tool_index += 1
                        elif block_type == "tool_result":
                            yield from _get_tool_result_block(block, msg_prefix)
                        elif block_type == "text":
                            yield from _get_text_block_dct(
                                block, msg_prefix, block_index
                            )

        if role := message.get("role"):
            yield f"{msg_prefix}.{MESSAGE_ROLE}", role


def _get_tool_use_block(
    block: ToolUseBlock, msg_prefix: str, tool_index: int
) -> Iterator[Tuple[str, Any]]:
    if tool_call_id := (block.get("id") if isinstance(block, Mapping) else block.id):
        yield (
            f"{msg_prefix}.{MESSAGE_TOOL_CALLS}.{tool_index}.{TOOL_CALL_ID}",
            tool_call_id,
        )
    if block_name := (block.get("name") if isinstance(block, Mapping) else block.name):
        yield (
            f"{msg_prefix}.{MESSAGE_TOOL_CALLS}.{tool_index}.{TOOL_CALL_FUNCTION_NAME}",
            block_name,
        )
    if block_input := (block.get("input") if isinstance(block, Mapping) else block.input):
        yield (
            f"{msg_prefix}.{MESSAGE_TOOL_CALLS}.{tool_index}.{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
            _safe_json_dumps(block_input),
        )


def _get_text_block(
    block: TextBlock, msg_prefix: str, block_index: int
) -> Iterator[Tuple[str, Any]]:
    yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_TYPE}", "text"
    yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_TEXT}", block.text


def _get_text_block_dct(
    block: Dict[str, Any], msg_prefix: str, block_index: int
) -> Iterator[Tuple[str, Any]]:
    yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_TYPE}", "text"
    if (text := block.get("text")) is not None:
        yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_TEXT}", text


def _get_image_block(
    block: Dict[str, Any], msg_prefix: str, block_index: int
) -> Iterator[Tuple[str, Any]]:
    source = block.get("source", {})
    if data := source.get("data"):
        yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_TYPE}", "image"
        yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_IMAGE}", data
    elif data := source.get("url"):
        yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_TYPE}", "image"
        yield f"{msg_prefix}.{MESSAGE_CONTENT}.{block_index}.{MESSAGE_CONTENT_IMAGE}", data    


def _get_tool_result_block(
    block: Dict[str, Any], msg_prefix: str
) -> Iterator[Tuple[str, Any]]:
    if tool_call_id := block.get("tool_use_id"):
        yield (
            f"{msg_prefix}.{MESSAGE_TOOL_CALL_ID}",
            str(tool_call_id),
        )
    if content := block.get("content"):
        yield (
            f"{msg_prefix}.{MESSAGE_CONTENT}",
            (content if isinstance(content, str) else _safe_json_dumps(content)),
        )


def _get_invocation_parameters(kwargs: Mapping[str, Any]) -> Any:
    invocation_parameters = {}
    for key, value in kwargs.items():
        if _validate_invocation_parameter(key):
            invocation_parameters[key] = value
    return invocation_parameters


def _get_output_messages(response: Any) -> Any:
    """
    Extracts the tool call information from the response
    """

    tool_index = 0
    for block in response.content:
        yield f"{GEN_AI_OUTPUT_MESSAGES}.{0}.{MESSAGE_ROLE}", response.role
        # Beta answers have block classes of their own, with the same wire types.
        block_type = getattr(block, "type", None)
        if block_type == "tool_use":
            yield (
                f"{GEN_AI_OUTPUT_MESSAGES}.{0}.{MESSAGE_TOOL_CALLS}.{tool_index}.{TOOL_CALL_ID}",
                block.id,
            )
            yield (
                f"{GEN_AI_OUTPUT_MESSAGES}.{0}.{MESSAGE_TOOL_CALLS}.{tool_index}.{TOOL_CALL_FUNCTION_NAME}",
                block.name,
            )
            yield (
                f"{GEN_AI_OUTPUT_MESSAGES}.{0}.{MESSAGE_TOOL_CALLS}.{tool_index}.{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
                _safe_json_dumps(block.input),
            )
            tool_index += 1
        if block_type == "text":
            yield f"{GEN_AI_OUTPUT_MESSAGES}.{0}.{MESSAGE_CONTENT}", block.text


def _validate_invocation_parameter(parameter: Any) -> bool:
    """
    Validates the invocation parameters.
    """
    valid_params = (
        "max_tokens",
        "max_tokens_to_sample",
        "model",
        "metadata",
        "stop_sequences",
        "stream",
        "system",
        "temperature",
        "tool_choice",
        "tools",
        "top_k",
        "top_p",
    )

    return parameter in valid_params


CHAIN = FiSpanKindValues.CHAIN.value
EMBEDDING = FiSpanKindValues.EMBEDDING.value
LLM = FiSpanKindValues.LLM.value
RETRIEVER = FiSpanKindValues.RETRIEVER.value

JSON = FiMimeTypeValues.JSON.value
TEXT = FiMimeTypeValues.TEXT.value

DOCUMENT_CONTENT = DocumentAttributes.DOCUMENT_CONTENT
DOCUMENT_ID = DocumentAttributes.DOCUMENT_ID
DOCUMENT_SCORE = DocumentAttributes.DOCUMENT_SCORE
DOCUMENT_METADATA = DocumentAttributes.DOCUMENT_METADATA
EMBEDDING_EMBEDDINGS = SpanAttributes.EMBEDDING_EMBEDDINGS
EMBEDDING_MODEL_NAME = SpanAttributes.EMBEDDING_MODEL_NAME
EMBEDDING_TEXT = EmbeddingAttributes.EMBEDDING_TEXT
EMBEDDING_VECTOR = EmbeddingAttributes.EMBEDDING_VECTOR
INPUT_MIME_TYPE = SpanAttributes.INPUT_MIME_TYPE
INPUT_VALUE = SpanAttributes.INPUT_VALUE
OUTPUT_VALUE = SpanAttributes.OUTPUT_VALUE
GEN_AI_INPUT_MESSAGES = SpanAttributes.GEN_AI_INPUT_MESSAGES
GEN_AI_REQUEST_PARAMETERS = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
GEN_AI_REQUEST_MODEL = SpanAttributes.GEN_AI_REQUEST_MODEL
GEN_AI_OUTPUT_MESSAGES = SpanAttributes.GEN_AI_OUTPUT_MESSAGES
GEN_AI_PROMPTS = SpanAttributes.GEN_AI_PROMPTS
GEN_AI_PROMPT_TEMPLATE_NAME = SpanAttributes.GEN_AI_PROMPT_TEMPLATE_NAME
GEN_AI_PROMPT_TEMPLATE_VARIABLES = SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VARIABLES
GEN_AI_PROMPT_TEMPLATE_VERSION = SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VERSION
GEN_AI_USAGE_OUTPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS
GEN_AI_USAGE_INPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS
GEN_AI_USAGE_TOTAL_TOKENS = SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS
GEN_AI_TOOL_DEFINITIONS = SpanAttributes.GEN_AI_TOOL_DEFINITIONS
MESSAGE_CONTENT = MessageAttributes.MESSAGE_CONTENT
MESSAGE_CONTENTS = MessageAttributes.MESSAGE_CONTENTS
MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON = (
    MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON
)
MESSAGE_FUNCTION_CALL_NAME = MessageAttributes.MESSAGE_FUNCTION_CALL_NAME
MESSAGE_ROLE = MessageAttributes.MESSAGE_ROLE
MESSAGE_TOOL_CALLS = MessageAttributes.MESSAGE_TOOL_CALLS
MESSAGE_TOOL_CALL_ID = MessageAttributes.MESSAGE_TOOL_CALL_ID
METADATA = SpanAttributes.METADATA
GEN_AI_SPAN_KIND = SpanAttributes.GEN_AI_SPAN_KIND
OUTPUT_MIME_TYPE = SpanAttributes.OUTPUT_MIME_TYPE
RETRIEVAL_DOCUMENTS = SpanAttributes.RETRIEVAL_DOCUMENTS
GEN_AI_CONVERSATION_ID = SpanAttributes.GEN_AI_CONVERSATION_ID
TAG_TAGS = SpanAttributes.TAG_TAGS
TOOL_CALL_ID = ToolCallAttributes.TOOL_CALL_ID
TOOL_CALL_FUNCTION_ARGUMENTS_JSON = ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON
TOOL_CALL_FUNCTION_NAME = ToolCallAttributes.TOOL_CALL_FUNCTION_NAME
TOOL_JSON_SCHEMA = ToolAttributes.TOOL_JSON_SCHEMA
USER_ID = SpanAttributes.USER_ID
GEN_AI_PROVIDER_NAME = SpanAttributes.GEN_AI_PROVIDER_NAME
LLM_PROVIDER_ANTHROPIC = FiLLMProviderValues.ANTHROPIC.value
LLM_SYSTEM_ANTHROPIC = FiLLMSystemValues.ANTHROPIC.value
MESSAGE_CONTENT_TEXT = MessageContentAttributes.MESSAGE_CONTENT_TEXT
MESSAGE_CONTENT_IMAGE = MessageContentAttributes.MESSAGE_CONTENT_IMAGE
MESSAGE_CONTENT_TYPE = MessageContentAttributes.MESSAGE_CONTENT_TYPE
