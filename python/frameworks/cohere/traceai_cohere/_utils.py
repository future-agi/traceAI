import logging
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple

from fi_instrumentation import safe_json_dumps
from fi_instrumentation.fi_types import MessageAttributes, ToolCallAttributes
from opentelemetry import trace as trace_api
from opentelemetry.util.types import AttributeValue

from traceai_cohere._objects import MESSAGE_FIELDS, is_a, is_open_model, loaded, plain, request_fields, tool_calls
from traceai_cohere._with_span import _WithSpan

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


def _to_dict(obj: Any) -> Dict[str, Any]:
    """Convert an object to a dictionary."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if hasattr(obj, "__dict__"):
        return obj.__dict__
    return {"value": str(obj)}


# Response-side fields that may be recorded while input settings are on. The request echoes (chat_history,
# documents, search queries and results, embed texts, rerank documents) are left out rather than stripped by name.
_RESPONSE_FIELDS = (
    "id", "response_id", "generation_id", "text", "message", "finish_reason", "tool_calls", "citations", "meta",
    "usage", "embeddings", "response_type", "event_type", "is_finished",
)
_RESULT_FIELDS = ("index", "relevance_score")


def _input_hidden(tracer: Any) -> bool:
    config = getattr(tracer, "_self_config", None)
    return bool(config is not None and (config.hide_inputs or config.hide_input_messages or config.hide_input_text or config.hide_input_images))


def _output_hidden(config: Any) -> bool:
    """True when any output hide setting is on (outputs, output messages or output text).

    Provider-prefixed response fields such as ``cohere.tool_calls.*`` are not
    covered by the core mask, so the extractor checks this before emitting them.
    """
    return bool(
        config is not None
        and (config.hide_outputs or config.hide_output_messages or config.hide_output_text)
    )


def _response_side(response: Dict[str, Any]) -> Dict[str, Any]:
    """The response fields that carry generated content, usage and identity only."""
    out: Dict[str, Any] = {k: response[k] for k in _RESPONSE_FIELDS if k in response}
    results = response.get("results")
    if isinstance(results, list):
        out["results"] = [
            {k: r[k] for k in _RESULT_FIELDS if k in r} for r in results if isinstance(r, dict)
        ]
    return out


def _response_dict(response: Any, tracer: Any) -> Dict[str, Any]:
    """The response as a dict; under any input hide setting, only its response-side fields."""
    data = _to_dict(response)
    return _response_side(data) if _input_hidden(tracer) else data


def _flatten(
    mapping: Mapping[str, Any], prefix: str = ""
) -> Iterator[Tuple[str, AttributeValue]]:
    """Flatten a nested dictionary into dot-separated keys."""
    for key, value in mapping.items():
        if value is None:
            continue
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, Mapping):
            yield from _flatten(value, full_key)
        elif isinstance(value, (list, tuple)):
            if value and isinstance(value[0], Mapping):
                for i, item in enumerate(value):
                    yield from _flatten(item, f"{full_key}.{i}")
            else:
                yield full_key, safe_json_dumps(value)
        else:
            yield full_key, value


def _chat_response_status(
    response: Mapping[str, Any],
    with_span: _WithSpan,
    default: trace_api.StatusCode = trace_api.StatusCode.OK,
) -> trace_api.StatusCode:
    """Classify native generation failures shared by unary and stream calls."""
    reason = response.get("finish_reason")
    failed = reason in ("ERROR", "ERROR_TOXIC", "ERROR_LIMIT", "TIMEOUT")
    if not (failed or response.get("error")):
        return default
    with_span._span.set_attribute("error.type", reason if failed else "_OTHER")
    if response.get("error"):
        # FITracer applies the effective error-detail privacy policy.
        with_span._span.set_attribute("error.message", response["error"])
    return trace_api.StatusCode.ERROR


def _finish_tracing(
    status: trace_api.Status,
    with_span: _WithSpan,
    attributes: Optional[Iterator[Tuple[str, AttributeValue]]] = None,
    extra_attributes: Optional[Iterator[Tuple[str, AttributeValue]]] = None,
) -> None:
    """Finish tracing with status and attributes."""
    if attributes:
        for key, value in attributes:
            if value is not None:
                with_span._span.set_attribute(key, value)
    if extra_attributes:
        for key, value in extra_attributes:
            if value is not None:
                with_span._span.set_attribute(key, value)
    with_span.finish_tracing(status=status)


def _message_attributes(
    message: Any, prefix: str
) -> Iterator[Tuple[str, AttributeValue]]:
    """Use canonical keys so the core masks message content and tool arguments."""
    message = loaded(message)
    in_model = is_open_model(message)
    # A message of the v1 chat history always had its role and text here, also from fields with repr=False.
    message = request_fields(message, MESSAGE_FIELDS, shown=("role", "message", "content"))
    if not is_a(message, dict):
        message = {}
    yield f"{prefix}.{MessageAttributes.MESSAGE_ROLE}", plain(message.get("role")) or ""
    content = message.get("content", message.get("message"))
    if content is not None:
        content = plain(content, in_model)
        if not isinstance(content, str):
            content = safe_json_dumps(content)
        yield f"{prefix}.{MessageAttributes.MESSAGE_CONTENT}", content
    if tool_call_id := plain(message.get("tool_call_id")):
        yield f"{prefix}.{MessageAttributes.MESSAGE_TOOL_CALL_ID}", tool_call_id
    calls = tool_calls(message.get("tool_calls"))
    for index, tool in enumerate(calls if isinstance(calls, list) else []):
        tool = tool if isinstance(tool, dict) else {}
        function = tool.get("function")
        function = function if isinstance(function, dict) else {}
        key = f"{prefix}.{MessageAttributes.MESSAGE_TOOL_CALLS}.{index}"
        if tool.get("id"):
            yield f"{key}.{ToolCallAttributes.TOOL_CALL_ID}", tool["id"]
        yield (
            f"{key}.{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}",
            function.get("name", tool.get("name", "")),
        )
        arguments = function.get("arguments", tool.get("parameters", {}))
        yield (
            f"{key}.{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
            (arguments if isinstance(arguments, str) else safe_json_dumps(arguments)),
        )
