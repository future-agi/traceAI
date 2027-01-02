"""Trace the dedicated Speakeasy-generated ``openrouter`` Python SDK.

Instrument only inference endpoints. Do not instrument HTTPX or OpenAI alongside
this instrumentor for the same request; those paths would create duplicate spans.
"""
from __future__ import annotations

import json
import logging
from importlib import import_module
from typing import Any, Collection

from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.fi_types import FiSpanKindValues, SpanAttributes as A
from opentelemetry import trace
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.trace import Status, StatusCode
from wrapt import wrap_function_wrapper

from .version import __version__

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

_ENDPOINTS = (
    ("openrouter.chat", "Chat", "chat", "send"),
    ("openrouter.embeddings", "Embeddings", "embeddings", "generate"),
    ("openrouter.responses", "Responses", "responses", "send"),
    ("openrouter.beta_responses", "BetaResponses", "responses", "send"),
)
_LIMIT = 32768


def _field(value: Any, name: str) -> Any:
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


def _text(value: Any) -> str:
    """Capture bounded textual output only, never embedding vectors or images."""
    choices = _field(value, "choices")
    if choices:
        first = choices[0]
        msg = _field(first, "delta") or _field(first, "message")
        content = _field(msg, "content")
        return content[:_LIMIT] if isinstance(content, str) else ""
    output_text = _field(value, "output_text")
    if isinstance(output_text, str) and output_text:
        return output_text[:_LIMIT]
    output = _field(value, "output")
    if output:
        parts = []
        for item in output:
            for block in _field(item, "content") or []:
                text = _field(block, "text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)[:_LIMIT]
    return ""


def _usage(span: Any, value: Any) -> None:
    usage = _field(value, "usage")
    if not usage:
        return
    for attr, names in (
        (A.GEN_AI_USAGE_INPUT_TOKENS, ("prompt_tokens", "input_tokens")),
        (A.GEN_AI_USAGE_OUTPUT_TOKENS, ("completion_tokens", "output_tokens")),
    ):
        for name in names:
            number = _field(usage, name)
            if isinstance(number, int) and not isinstance(number, bool) and number >= 0:
                span.set_attribute(attr, number)
                break


class _ToolCalls:
    """The tool calls of a chat message, of streamed deltas or of a Responses output."""

    def __init__(self) -> None:
        # The calls per index; streamed parts join the last one.
        self._calls: dict[int, list[dict[str, str]]] = {}

    def add(self, calls: Any) -> None:
        for position, call in enumerate(calls if isinstance(calls, (list, tuple)) else ()):
            index = _field(call, "index")
            slots = self._calls.setdefault(index if type(index) is int else position, [{"arguments": ""}])
            # Responses items carry the name and the arguments on the item itself.
            function = _field(call, "function") or call
            found = {"id": _field(call, "call_id") or _field(call, "id"), "name": _field(function, "name")}
            found = {key: text for key, text in found.items() if isinstance(text, str) and text}
            # A second call can reuse the index: it brings its own id and name. A part with
            # only another id belongs to the same call.
            if len(found) == 2 and slots[-1].get("id", found["id"]) != found["id"]:
                slots.append({"arguments": ""})
            slot = slots[-1]
            slot.update(found)
            arguments = _field(function, "arguments")
            if isinstance(arguments, str):
                slot["arguments"] = (slot["arguments"] + arguments)[:_LIMIT]

    def observe(self, value: Any) -> None:
        choices = _field(value, "choices")
        if choices:
            message = _field(choices[0], "delta") or _field(choices[0], "message")
            self.add(_field(message, "tool_calls"))
        output = _field(value, "output")
        if isinstance(output, (list, tuple)):
            self.add([item for item in output if _field(item, "type") == "function_call"])

    def clear(self) -> None:
        self._calls.clear()

    def apply(self, span: Any, content: bool, text: str = "") -> None:
        """Record the calls as output message 0, together with the text of the same answer."""
        slots = [slot for _, slots in sorted(self._calls.items()) for slot in slots]
        message = f"{A.GEN_AI_OUTPUT_MESSAGES}.0.message"
        if slots:
            span.set_attribute(f"{message}.role", "assistant")
            if content and text:
                span.set_attribute(f"{message}.content", text)
        for position, slot in enumerate(slots):
            prefix = f"{message}.tool_calls.{position}.tool_call"
            if "id" in slot:
                span.set_attribute(f"{prefix}.id", slot["id"])
            if "name" in slot:
                span.set_attribute(f"{prefix}.function.name", slot["name"])
            if content and slot["arguments"]:
                span.set_attribute(f"{prefix}.function.arguments", slot["arguments"])


def _response(span: Any, value: Any) -> bool:
    """Record the metadata of a response or chunk; False when the generation did not complete."""
    model = _field(value, "model")
    if isinstance(model, str):
        span.set_attribute(A.GEN_AI_RESPONSE_MODEL, model)
    _usage(span, value)
    if _field(value, "status") in ("failed", "incomplete", "cancelled"):
        # A 200 Responses body can still represent an aborted generation.
        # Never export its error message or partial output.
        span.set_status(Status(StatusCode.ERROR))
        return False
    return True


def _result(span: Any, value: Any, content: bool) -> None:
    if not _response(span, value):
        return
    tools = _ToolCalls()
    tools.observe(value)
    text = _text(value) if content else ""
    tools.apply(span, content, text)
    if text:
        span.set_attribute(A.OUTPUT_VALUE, text)


def _input(span: Any, operation: str, kwargs: dict[str, Any], content: bool) -> None:
    if not content:
        return
    value = kwargs.get("messages") if operation == "chat" else kwargs.get("input")
    if value is None or operation == "embeddings":
        return  # Embedding input can contain arbitrary binary/image payloads.
    # Never serialize multimodal objects wholesale into input.value: the generic
    # attribute cannot distinguish text from an inline image, URL or tool data.
    # Keep only plain chat messages and plain text Responses inputs.
    if operation == "chat":
        if not isinstance(value, (list, tuple)) or any(
            not isinstance(msg, dict)
            or not isinstance(msg.get("role"), str)
            or not isinstance(msg.get("content"), str)
            for msg in value
        ):
            return
        value = [{"role": msg.get("role"), "content": msg["content"]} for msg in value]
    elif not isinstance(value, str):
        return
    if "data:image/" in str(value).lower():
        return
    serialized = json.dumps(value)
    span.set_attribute(A.INPUT_VALUE, serialized[:_LIMIT])
    span.set_attribute(A.INPUT_MIME_TYPE, "application/json")


def _failure(span: Any, exc: BaseException) -> None:
    # Exception text and stack traces may contain the API key, request body or URL.
    span.set_attribute("error.type", type(exc).__name__)
    span.set_status(Status(StatusCode.ERROR))
    span.end()


class _Stream:
    def __init__(self, source: Any, span: Any, content: bool):
        self._source, self._span, self._content = source, span, content
        self._ended = False
        self._failed = False
        self._pieces: list[str] = []
        self._length = 0
        self._tools = _ToolCalls()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._source, name)

    def _observe(self, chunk: Any) -> None:
        try:
            self._record(chunk)
        except Exception as error:
            # The application gets every chunk, also one that tracing cannot read.
            logger.warning("Could not record an OpenRouter chunk (%s)", type(error).__name__)

    def _record(self, chunk: Any) -> None:
        # Responses SSE events carry final usage on response.completed, not on
        # the event itself. The final response supersedes individual deltas.
        event_type = _field(chunk, "type")
        completed = _field(chunk, "response")
        if _field(chunk, "error") is not None or event_type in ("error", "response.failed", "response.incomplete"):
            self._failed = True
            self._pieces.clear()
            self._span.set_status(Status(StatusCode.ERROR))
        if event_type in ("response.completed", "response.failed", "response.incomplete") and completed:
            if not _response(self._span, completed):
                self._failed = True
                self._pieces.clear()
            self._tools.clear()
            self._tools.observe(completed)
            if not self._failed and self._content:
                text = _text(completed)
                if text:
                    self._pieces = [text[:_LIMIT]]
                    self._length = len(self._pieces[0])
            return
        _response(self._span, chunk)
        self._tools.observe(chunk)
        if not self._failed and self._content and self._length < _LIMIT:
            text = _field(chunk, "delta") if event_type == "response.output_text.delta" else _text(chunk)
            if isinstance(text, str):
                text = text[: _LIMIT - self._length]
                self._pieces.append(text)
                self._length += len(text)

    def _finish(self, complete: bool = True) -> None:
        if not self._ended:
            self._ended = True
            if not complete:
                self._span.set_attribute("openrouter.stream.incomplete", True)
            if complete and not self._failed:
                text = "".join(self._pieces)
                self._tools.apply(self._span, self._content, text)
                if self._pieces:
                    self._span.set_attribute(A.OUTPUT_VALUE, text)
            self._span.end()

    def __iter__(self):
        return self

    def __next__(self):
        try:
            with trace.use_span(self._span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                chunk = next(self._source)
        except StopIteration:
            self._finish()
            raise
        except BaseException as exc:
            self._ended = True
            _failure(self._span, exc)
            raise
        self._observe(chunk)
        return chunk

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            with trace.use_span(self._span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                chunk = await self._source.__anext__()
        except StopAsyncIteration:
            self._finish()
            raise
        except BaseException as exc:
            self._ended = True
            _failure(self._span, exc)
            raise
        self._observe(chunk)
        return chunk

    def close(self):
        try:
            return self._source.close()
        finally:
            self._finish(complete=False)

    def __enter__(self):
        self._source.__enter__()
        return self

    def __exit__(self, *args):
        try:
            return self._source.__exit__(*args)
        finally:
            self._finish(complete=False)

    async def __aenter__(self):
        await self._source.__aenter__()
        return self

    async def __aexit__(self, *args):
        try:
            return await self._source.__aexit__(*args)
        finally:
            self._finish(complete=False)


class _AsyncStream(_Stream):
    async def close(self):
        try:
            return await self._source.close()
        finally:
            self._finish(complete=False)


def _start(tracer: Any, operation: str, kwargs: dict[str, Any], config: TraceConfig):
    kind = FiSpanKindValues.EMBEDDING if operation == "embeddings" else FiSpanKindValues.LLM
    model = kwargs.get("model")
    attrs = {A.GEN_AI_PROVIDER_NAME: "openrouter", A.GEN_AI_OPERATION_NAME: operation}
    if isinstance(model, str):
        attrs[A.GEN_AI_REQUEST_MODEL] = model
    span = tracer.start_span("openrouter." + operation, attributes=attrs, fi_span_kind=kind)
    # Generic input.value bypasses message/image redaction, so omit it for
    # every directional privacy setting (including images embedded in strings).
    capture_input = not (
        config.hide_inputs or config.hide_input_text or config.hide_input_messages or config.hide_input_images
    )
    _input(span, operation, kwargs, capture_input)
    return span


def _wrap(tracer: Any, operation: str, config: TraceConfig, is_async: bool):
    def complete(span, result):
        capture_output = not (config.hide_outputs or config.hide_output_text or config.hide_output_messages)
        if hasattr(result, "__anext__"):
            return _AsyncStream(result, span, capture_output)
        if hasattr(result, "__next__"):
            return _Stream(result, span, capture_output)
        try:
            _result(span, result, capture_output)
        except Exception as error:
            # The request succeeded: the application gets its answer.
            logger.warning("Could not record the OpenRouter answer (%s)", type(error).__name__)
        span.end()
        return result

    if is_async:
        async def wrapped(wrapped, instance, args, kwargs):
            span = _start(tracer, operation, kwargs, config)
            try:
                with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                    result = await wrapped(*args, **kwargs)
                return complete(span, result)
            except BaseException as exc:
                _failure(span, exc)
                raise
    else:
        def wrapped(wrapped, instance, args, kwargs):
            span = _start(tracer, operation, kwargs, config)
            try:
                with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                    result = wrapped(*args, **kwargs)
                return complete(span, result)
            except BaseException as exc:
                _failure(span, exc)
                raise
    return wrapped


class OpenRouterInstrumentor(BaseInstrumentor):  # type: ignore[misc]
    """Instrument dedicated OpenRouter chat, embeddings and Responses calls."""

    def instrumentation_dependencies(self) -> Collection[str]:
        return ("openrouter >= 1.3.0, < 2",)

    def _instrument(self, **kwargs: Any) -> None:
        config = kwargs.get("config") or TraceConfig()
        if not isinstance(config, TraceConfig):
            raise TypeError("config must be a TraceConfig")
        tracer = FITracer(trace.get_tracer(__name__, __version__, kwargs.get("tracer_provider")), config)
        self._originals = []
        for module, cls_name, operation, method in _ENDPOINTS:
            cls = getattr(import_module(module), cls_name)
            for name, is_async in ((method, False), (method + "_async", True)):
                original = cls.__dict__[name]
                wrap_function_wrapper(module, cls_name + "." + name, _wrap(tracer, operation, config, is_async))
                self._originals.append((cls, name, original))

    def _uninstrument(self, **kwargs: Any) -> None:
        for cls, name, original in getattr(self, "_originals", []):
            setattr(cls, name, original)
        self._originals = []


__all__ = ["OpenRouterInstrumentor", "__version__"]
