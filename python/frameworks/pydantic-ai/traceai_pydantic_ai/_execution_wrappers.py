"""Wrappers for SDK execution boundaries, independent of tool registration."""

from collections.abc import Mapping
import functools
import inspect
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

from fi_instrumentation.fi_types import (
    FiMimeTypeValues,
    FiSpanKindValues,
    MessageAttributes,
    SpanAttributes,
    ToolCallAttributes,
)
from opentelemetry.trace import SpanKind, Status, StatusCode, use_span

from ._agent_wrapper import (
    MODEL_REQUEST_SPAN_NAME,
    TOOL_CALL_SPAN_NAME,
    _ACTIVE_USAGE,
    _parent_run_context,
    _record_usage,
    _usage_values,
    safe_serialize,
)
from ._attributes import PydanticAIAttributes as A, PydanticAISpanKind


_ACTIVE_MODEL_REQUEST = ContextVar("pydantic_ai_model_request", default=None)


def _serialize(value):
    # Observing arguments/results must not turn a successful call into a failure.
    try:
        return safe_serialize(value)
    except Exception:
        return "<unavailable>"


def _extract_model_messages(args, kwargs):
    if args:
        return args[0]
    return kwargs.get("messages")


def _is_model_message(item):
    return getattr(item, "kind", None) in ("request", "response") and isinstance(
        getattr(item, "parts", None), (list, tuple)
    )


def _format_content_item(item):
    if isinstance(item, str):
        return item
    data = getattr(item, "data", None)
    if isinstance(data, (bytes, bytearray)):
        media_type = getattr(item, "media_type", "binary")
        return f"<{media_type}>"
    url = getattr(item, "url", None)
    if isinstance(url, str):
        return url
    return _serialize(item)


def _format_user_content(content):
    if isinstance(content, (list, tuple)):
        return _serialize("\n".join(_format_content_item(item) for item in content))
    return _serialize(content)


def _extract_tool_call(part):
    tool_name = getattr(part, "tool_name", None)
    args_as_json_str = getattr(part, "args_as_json_str", None)
    arguments = None
    if callable(args_as_json_str):
        try:
            arguments = _serialize(args_as_json_str())
        except Exception:
            arguments = None
    if arguments is None:
        raw_args = getattr(part, "args", None)
        arguments = "{}" if raw_args is None else _serialize(raw_args)
    tool_call = {
        "function": {
            "name": tool_name if isinstance(tool_name, str) else _serialize(tool_name),
            "arguments": arguments,
        }
    }
    tool_call_id = getattr(part, "tool_call_id", None)
    if isinstance(tool_call_id, str) and tool_call_id:
        tool_call["id"] = tool_call_id
    return tool_call


def _extract_request_messages(message, seen_instructions):
    extracted = []
    instructions = getattr(message, "instructions", None)
    if isinstance(instructions, str) and instructions and instructions not in seen_instructions:
        seen_instructions.add(instructions)
        extracted.append({"role": "system", "content": _serialize(instructions)})
    parts = getattr(message, "parts", None)
    if not isinstance(parts, (list, tuple)):
        return extracted
    for part in parts:
        part_kind = getattr(part, "part_kind", None)
        if part_kind == "system-prompt":
            content = getattr(part, "content", None)
            if content is not None:
                extracted.append({"role": "system", "content": _serialize(content)})
        elif part_kind == "user-prompt":
            content = getattr(part, "content", None)
            if content is not None:
                extracted.append({"role": "user", "content": _format_user_content(content)})
        elif part_kind == "tool-return":
            content = getattr(part, "content", None)
            entry = {"role": "tool", "content": _serialize(content)}
            tool_call_id = getattr(part, "tool_call_id", None)
            if isinstance(tool_call_id, str) and tool_call_id:
                entry["tool_call_id"] = tool_call_id
            tool_name = getattr(part, "tool_name", None)
            if isinstance(tool_name, str) and tool_name:
                entry["name"] = tool_name
            extracted.append(entry)
        elif part_kind == "retry-prompt":
            content = getattr(part, "content", None)
            tool_name = getattr(part, "tool_name", None)
            entry = {
                "role": "tool" if isinstance(tool_name, str) and tool_name else "user",
                "content": _serialize(content),
            }
            tool_call_id = getattr(part, "tool_call_id", None)
            if isinstance(tool_call_id, str) and tool_call_id:
                entry["tool_call_id"] = tool_call_id
            if isinstance(tool_name, str) and tool_name:
                entry["name"] = tool_name
            extracted.append(entry)
    return extracted


def _extract_response_message(message):
    parts = getattr(message, "parts", None)
    if not isinstance(parts, (list, tuple)):
        return None
    text_parts = []
    tool_calls = []
    for part in parts:
        part_kind = getattr(part, "part_kind", None)
        if part_kind == "text":
            content = getattr(part, "content", None)
            if content is not None:
                text_parts.append(_serialize(content))
        elif part_kind in ("tool-call", "builtin-tool-call"):
            tool_calls.append(_extract_tool_call(part))
    if not text_parts and not tool_calls:
        return None
    extracted = {"role": "assistant"}
    if text_parts:
        extracted["content"] = _serialize("\n".join(text_parts))
    if tool_calls:
        extracted["tool_calls"] = tool_calls
    return extracted


def _message_attributes(prefix, messages):
    attributes = {}
    for index, message in enumerate(messages):
        base = f"{prefix}.{index}"
        role = message.get("role")
        if isinstance(role, str):
            attributes[f"{base}.{MessageAttributes.MESSAGE_ROLE}"] = role
        content = message.get("content")
        if isinstance(content, str):
            attributes[f"{base}.{MessageAttributes.MESSAGE_CONTENT}"] = content
        name = message.get("name")
        if isinstance(name, str):
            attributes[f"{base}.{MessageAttributes.MESSAGE_NAME}"] = name
        tool_call_id = message.get("tool_call_id")
        if isinstance(tool_call_id, str):
            attributes[f"{base}.{MessageAttributes.MESSAGE_TOOL_CALL_ID}"] = tool_call_id
        for call_index, tool_call in enumerate(message.get("tool_calls") or ()):
            call_base = f"{base}.{MessageAttributes.MESSAGE_TOOL_CALLS}.{call_index}"
            call_id = tool_call.get("id")
            if isinstance(call_id, str):
                attributes[f"{call_base}.{ToolCallAttributes.TOOL_CALL_ID}"] = call_id
            function = tool_call.get("function") or {}
            function_name = function.get("name")
            if isinstance(function_name, str):
                attributes[
                    f"{call_base}.{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}"
                ] = function_name
            function_args = function.get("arguments")
            if isinstance(function_args, str):
                attributes[
                    f"{call_base}.{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}"
                ] = function_args
    return attributes


def _model_input_attributes(messages):
    if messages is None:
        return {}
    try:
        if isinstance(messages, (list, tuple)) and any(
            _is_model_message(item) for item in messages
        ):
            normalized = []
            seen_instructions = set()
            for item in messages:
                kind = getattr(item, "kind", None)
                if kind == "request":
                    normalized.extend(_extract_request_messages(item, seen_instructions))
                elif kind == "response":
                    extracted = _extract_response_message(item)
                    if extracted is not None:
                        normalized.append(extracted)
            attributes = _message_attributes(SpanAttributes.GEN_AI_INPUT_MESSAGES, normalized)
            attributes[A.INPUT_VALUE] = _serialize(normalized)
            attributes[A.INPUT_MIME_TYPE] = FiMimeTypeValues.TEXT.value
            return attributes
        return {
            A.INPUT_VALUE: _serialize(messages),
            A.INPUT_MIME_TYPE: FiMimeTypeValues.TEXT.value,
        }
    except Exception:
        return {}


def _record_model_usage(span, response):
    if span is None:
        return
    # Historical Model.request returns (ModelResponse, Usage); modern responses
    # carry RequestUsage, and StreamedResponse exposes usage(). Never replace it.
    try:
        usage = response[1] if isinstance(response, tuple) else getattr(response, "usage", None)
        if callable(usage):
            usage = usage()
        _record_usage(span, _usage_values(usage))
    except Exception:
        # Usage is observation only; retain the SDK's original response.
        pass


def _record_model_output(span, response, streaming=False):
    if span is None or response is None:
        return
    try:
        message = response[0] if isinstance(response, tuple) and response else response
        if streaming and not isinstance(message, Mapping):
            getter = getattr(message, "get", None)
            if callable(getter):
                message = getter()
        if message is None:
            return
        if isinstance(getattr(message, "parts", None), (list, tuple)):
            extracted = _extract_response_message(message)
            if extracted is None:
                return
            for key, value in _message_attributes(
                SpanAttributes.GEN_AI_OUTPUT_MESSAGES, (extracted,)
            ).items():
                span.set_attribute(key, value)
            if "content" in extracted and "tool_calls" not in extracted:
                output_value = extracted["content"]
            else:
                output_value = _serialize(extracted)
            span.set_attribute(A.OUTPUT_VALUE, output_value)
            span.set_attribute(A.OUTPUT_MIME_TYPE, FiMimeTypeValues.TEXT.value)
            return
        output = getattr(message, "output", None)
        if output is None:
            output = getattr(message, "content", None)
        if output is None and isinstance(message, (str, dict, list, int, float, bool)):
            output = message
        if output is not None:
            span.set_attribute(A.OUTPUT_VALUE, _serialize(output))
            span.set_attribute(A.OUTPUT_MIME_TYPE, FiMimeTypeValues.TEXT.value)
    except Exception:
        # Output is observation only; retain the SDK's original response.
        pass


@contextmanager
def _model_request_span(model, tracer, current=True, messages=None):
    operation = _ACTIVE_USAGE.get()
    active = _ACTIVE_MODEL_REQUEST.get()
    # A subclass may delegate to super().request(). Do not double count that,
    # but retain genuinely nested agent runs that happen to share a model.
    if active is not None and active[0] is model and active[1] is operation:
        yield None
        return

    attributes = {
        A.SPAN_KIND: PydanticAISpanKind.MODEL_REQUEST.value,
        A.GEN_AI_SPAN_KIND: FiSpanKindValues.LLM.value,
    }
    for field, attribute in (("model_name", A.MODEL_NAME), ("system", A.MODEL_PROVIDER)):
        try:
            value = getattr(model, field, None)
        except Exception:
            continue
        if isinstance(value, str):
            attributes[attribute] = value
    attributes.update(_model_input_attributes(messages))
    options = dict(kind=SpanKind.CLIENT, attributes=attributes, context=_parent_run_context())
    scope = (
        tracer.start_as_current_span(
            MODEL_REQUEST_SPAN_NAME, **options,
            record_exception=False, set_status_on_exception=False,
        ) if current else tracer.start_span(MODEL_REQUEST_SPAN_NAME, **options)
    )
    with scope as span:
        token = _ACTIVE_MODEL_REQUEST.set((model, operation)) if current else None
        start = time.perf_counter()
        try:
            yield span
        except Exception as exc:
            span.set_attribute(A.IS_ERROR, True)
            span.set_attribute(A.ERROR_TYPE, type(exc).__name__)
            span.set_attribute(A.ERROR_MESSAGE, str(exc))
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            span.record_exception(exc)
            raise
        else:
            span.set_attribute(A.IS_ERROR, False)
            span.set_status(Status(StatusCode.OK))
        finally:
            if token is not None:
                _ACTIVE_MODEL_REQUEST.reset(token)
            span.set_attribute(A.DURATION_MS, (time.perf_counter() - start) * 1000)


class _ModelStreamContext:
    """Scope context tokens to each awaited operation, never across a yield.

    Some SDK stream consumers enter and exit their manager in different tasks.
    The span may outlive either task, but a ContextVar token may not cross them.
    """

    def __init__(self, manager, model, span):
        self.manager = manager
        self.model = model
        self.span = span

    @contextmanager
    def _current(self):
        if self.span is None:
            yield
            return
        token = _ACTIVE_MODEL_REQUEST.set((self.model, _ACTIVE_USAGE.get()))
        try:
            with use_span(self.span, end_on_exit=False, record_exception=False,
                          set_status_on_exception=False):
                yield
        finally:
            _ACTIVE_MODEL_REQUEST.reset(token)

    async def __aenter__(self):
        with self._current():
            return await self.manager.__aenter__()

    async def __aexit__(self, exc_type, exc_value, traceback):
        with self._current():
            return await self.manager.__aexit__(exc_type, exc_value, traceback)


def wrap_model_request(original, tracer, streaming=False):
    if streaming:
        @functools.wraps(original)
        @asynccontextmanager
        async def stream_wrapper(self, *args, **kwargs):
            messages = _extract_model_messages(args, kwargs)
            with _model_request_span(self, tracer, current=False, messages=messages) as span:
                manager = original(self, *args, **kwargs)
                async with _ModelStreamContext(manager, self, span) as response:
                    yield response
                _record_model_usage(span, response)
                _record_model_output(span, response, streaming=True)
        return stream_wrapper

    @functools.wraps(original)
    async def wrapper(self, *args, **kwargs):
        messages = _extract_model_messages(args, kwargs)
        with _model_request_span(self, tracer, messages=messages) as span:
            response = await original(self, *args, **kwargs)
            _record_model_usage(span, response)
            _record_model_output(span, response)
            return response
    return wrapper


def wrap_tool_call(original, tracer, legacy=False):
    signature = inspect.signature(original)

    @functools.wraps(original)
    async def wrapper(self, *args, **kwargs):
        try:
            bound = signature.bind(self, *args, **kwargs).arguments
        except TypeError:
            # Let the SDK, not the observer, reject invalid call arguments.
            return await original(self, *args, **kwargs)
        if legacy:
            name = self.name
            description = getattr(self, "description", None)
            message = bound.get("message")
            arguments = getattr(message, "args", None)
            tool_call_id = getattr(message, "tool_call_id", None)
            retry = getattr(self, "current_retry", None)
        else:
            name = bound.get("name", "unknown")
            tool = bound.get("tool")
            definition = getattr(tool, "tool_def", tool)
            description = getattr(definition, "description", None)
            arguments = bound.get("tool_args")
            ctx = bound.get("ctx")
            tool_call_id = getattr(ctx, "tool_call_id", None)
            retry = getattr(ctx, "retry", None)
        serialized_args = _serialize(arguments)
        attributes = {
            A.SPAN_KIND: PydanticAISpanKind.TOOL_CALL.value,
            A.GEN_AI_SPAN_KIND: FiSpanKindValues.TOOL.value,
            A.GEN_AI_TOOL_NAME: name,
            SpanAttributes.GEN_AI_TOOL_NAME: name,
            A.TOOL_ARGS: serialized_args,
            A.INPUT_VALUE: serialized_args,
            A.INPUT_MIME_TYPE: FiMimeTypeValues.TEXT.value,
        }
        if isinstance(description, str):
            truncated_description = description[:500]
            attributes[A.GEN_AI_TOOL_DESCRIPTION] = truncated_description
            attributes[SpanAttributes.GEN_AI_TOOL_DESCRIPTION] = truncated_description
        if isinstance(tool_call_id, str) and tool_call_id:
            attributes[SpanAttributes.GEN_AI_TOOL_CALL_ID] = tool_call_id
        if isinstance(retry, int):
            attributes[A.TOOL_RETRY_COUNT] = retry
        with tracer.start_as_current_span(
            f"{TOOL_CALL_SPAN_NAME}.{name}", kind=SpanKind.INTERNAL,
            attributes=attributes, context=_parent_run_context(),
            record_exception=False, set_status_on_exception=False,
        ) as span:
            start = time.perf_counter()
            try:
                result = await original(self, *args, **kwargs)
            except Exception as exc:
                # Modern toolsets let ModelRetry reach the SDK's caller. Observe
                # the attempt, but do not swallow, replace or re-run it.
                span.set_attribute(A.TOOL_IS_ERROR, True)
                span.set_attribute(A.TOOL_ERROR_MESSAGE, str(exc))
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                span.record_exception(exc)
                raise
            else:
                # Historical Tool.run catches ModelRetry itself and returns a
                # RetryPromptPart. It is a failed attempt, not a failed run.
                retry_result = legacy and getattr(result, "part_kind", None) == "retry-prompt"
                content = getattr(result, "content", result) if legacy else result
                serialized_result = _serialize(content)
                span.set_attribute(A.TOOL_RESULT, serialized_result)
                span.set_attribute(A.TOOL_IS_ERROR, retry_result)
                if retry_result:
                    span.set_attribute(A.TOOL_ERROR_MESSAGE, serialized_result)
                    span.set_status(Status(StatusCode.ERROR, serialized_result))
                else:
                    if content is not None:
                        span.set_attribute(A.OUTPUT_VALUE, serialized_result)
                        span.set_attribute(A.OUTPUT_MIME_TYPE, FiMimeTypeValues.TEXT.value)
                    span.set_status(Status(StatusCode.OK))
                return result
            finally:
                span.set_attribute(A.TOOL_DURATION_MS, (time.perf_counter() - start) * 1000)

    return wrapper
