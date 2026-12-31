import logging
from contextlib import suppress
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from types import MemberDescriptorType
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple
from uuid import UUID

from fi_instrumentation import safe_json_dumps
from fi_instrumentation.fi_types import MessageAttributes, ToolCallAttributes
from opentelemetry import trace as trace_api
from opentelemetry.util.types import AttributeValue
from pydantic import BaseModel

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


# Values whose text is the value.
_VALUE_TYPES = (date, time, timedelta, Decimal, Enum, PurePath, UUID)
_LIBRARIES = frozenset({"pydantic", "pydantic_core", "cohere"})


def _is_library(module: Any) -> bool:
    """Whether a class is pydantic's or the SDK's own. ``cohere_tools`` can be a module of the application."""
    return str(module).partition(".")[0] in _LIBRARIES


def _text(obj: Any, inside: bool = False) -> str:
    """The text an object has for itself. ``inside`` a model Python writes an object with ``repr()``."""
    try:
        return repr(obj) if inside else str(obj)
    except Exception:  # noqa: BLE001 - an object without a text must not cost the other values
        return f"<{type(obj).__name__}>"


def _has_own_text(model: BaseModel) -> bool:
    """Whether the application's class says how the model is written."""
    for name in ("__str__", "__repr__", "__repr_str__", "__repr_args__"):
        owner = next((cls for cls in type(model).__mro__ if name in vars(cls)), None)
        if owner is not None and not _is_library(owner.__module__):
            return True
    return False


def _is_written_by_its_class(container: Any) -> bool:
    """Whether a dict, list or tuple is of a class with its own text, such as the URL of a database driver."""
    kind = type(container)
    if kind in (dict, list, tuple):
        return False
    owner = next((cls for cls in kind.__mro__ if "__repr__" in vars(cls)), object)
    module = getattr(vars(owner).get("__repr__"), "__module__", None) or owner.__module__
    return module not in ("builtins", "collections") and not _is_library(module)


def _held(obj: Any, name: str) -> Any:
    """The value of a field that ``obj`` holds itself, else ``None``.

    ``getattr()`` can run code of the application, for example a property or the query of a database row.
    """
    held = getattr(obj, "__dict__", None)
    if isinstance(held, dict) and name in held:
        return held[name]
    member = next((vars(cls)[name] for cls in type(obj).__mro__ if name in vars(cls)), None)
    if isinstance(member, MemberDescriptorType):  # a class with slots
        try:
            return member.__get__(obj)
        except AttributeError:
            return None
    return None if hasattr(type(member), "__get__") else member


def _model_fields(model: BaseModel) -> Dict[str, Any]:
    """The fields that a pydantic model holds, without those that it leaves out of its text or its JSON."""
    held = vars(model)
    fields = {
        name: held[name]
        for name, field in type(model).model_fields.items()
        if name in held and field.exclude is not True and field.repr is not False
    }
    # A serializer of the model decides what the SDK sends, for example a masked value.
    with suppress(Exception):
        fields.update(model.model_dump(include={name for name, value in fields.items() if isinstance(value, (str, int, float))}))
    for name, field in type(model).model_computed_fields.items():
        if field.repr is not False:
            with suppress(Exception):
                fields[name] = getattr(model, name)
    return {**fields, **(model.model_extra or {})}


def _plain(value: Any, in_model: bool = False) -> Any:
    """A copy of ``value`` for JSON: dicts and lists as they are, any other object with its text."""
    if value is None or isinstance(value, (str, int, float)):
        return value
    if isinstance(value, (dict, list, tuple)) and _is_written_by_its_class(value):
        return _text(value, inside=True)
    if in_model and isinstance(value, BaseModel) and not _has_own_text(value):
        value = _model_fields(value)
    if isinstance(value, dict):
        return {key: _plain(item, in_model) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item, in_model) for item in value]
    # Dates and other plain values, and the types of pydantic fields, write their value with str().
    plain = isinstance(value, _VALUE_TYPES) or _is_library(type(value).__module__)
    return _text(value, inside=in_model and not plain)


def _request_value(obj: Any) -> Any:
    """A value of the request: a dict or a pydantic model as a dict, any other object as its text."""
    if obj is None:
        return {}
    try:
        return _plain(obj, in_model=isinstance(obj, BaseModel) and not _has_own_text(obj))
    except RecursionError:
        return _text(obj)


def _request_fields(obj: Any, names: Tuple[str, ...]) -> Any:
    """Like ``_request_value``; of another object that has them, only the fields ``names`` of the Cohere API."""
    value = _request_value(obj)
    if isinstance(value, dict):
        return value
    fields = {}
    for name in names:
        with suppress(Exception):
            field = obj.get(name) if isinstance(obj, Mapping) else _held(obj, name)
            if field is not None:
                fields[name] = field
    return fields or value


_MESSAGE_FIELDS = ("role", "content", "message", "tool_calls", "tool_call_id", "tool_plan", "citations")
_TOOL_CALL_FIELDS = ("id", "type", "function", "name", "parameters")
_FUNCTION_FIELDS = ("name", "arguments")
_BLOCK_FIELDS = ("type", "text", "thinking", "image_url", "document")
_IMAGE_FIELDS = ("url", "detail")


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
    message = _request_fields(message, _MESSAGE_FIELDS)
    if not isinstance(message, dict):
        message = {}
    yield f"{prefix}.{MessageAttributes.MESSAGE_ROLE}", message.get("role") or ""
    content = message.get("content", message.get("message"))
    if content is not None:
        if not isinstance(content, str):
            content = safe_json_dumps(_plain(content))
        yield f"{prefix}.{MessageAttributes.MESSAGE_CONTENT}", content
    if message.get("tool_call_id"):
        yield (
            f"{prefix}.{MessageAttributes.MESSAGE_TOOL_CALL_ID}",
            message["tool_call_id"],
        )
    for index, item in enumerate(message.get("tool_calls") or []):
        tool = _request_fields(item, _TOOL_CALL_FIELDS)
        if not isinstance(tool, dict):
            tool = {}
        function = _request_fields(tool.get("function"), _FUNCTION_FIELDS)
        if not isinstance(function, dict):
            function = {}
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
            (arguments if isinstance(arguments, str) else safe_json_dumps(_plain(arguments))),
        )
