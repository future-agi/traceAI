import logging
from collections.abc import Iterator as OneShotIterator
from enum import Enum
from typing import Any, Dict, Iterable, Iterator, Mapping, Tuple, TypeVar

from fi_instrumentation import TraceConfig, safe_json_dumps
from fi_instrumentation.fi_types import (
    FiSpanKindValues,
    MessageAttributes,
    SpanAttributes,
    ToolAttributes,
    ToolCallAttributes,
)
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry.util.types import AttributeValue
from traceai_groq._utils import (
    _as_input_attributes,
    _extract_eval_input,
    _io_value_and_type,
)

__all__ = ("_RequestAttributesExtractor",)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


# Request arguments also include credentials, headers and transport options.
# Match the completion allowlist policy: only known, typed inference controls
# belong in request-parameter telemetry, never arbitrary provider configuration.
_INFERENCE_PARAMETER_TYPES = {
    "model": (str,),
    "temperature": (int, float),
    "top_p": (int, float),
    "n": (int,),
    "max_tokens": (int,),
    "max_completion_tokens": (int,),
    "frequency_penalty": (int, float),
    "presence_penalty": (int, float),
    "seed": (int,),
    "logprobs": (bool,),
    "top_logprobs": (int,),
    "stream": (bool,),
    "parallel_tool_calls": (bool,),
    "reasoning_effort": (str,),
    "stop": (str,),
}


def _get_inference_parameters(request_parameters: Mapping[str, Any]) -> Dict[str, Any]:
    """Project telemetry without inspecting or mutating transport/auth objects.

    Exact builtin types exclude clients, nested configuration and subclasses
    with custom serialization. Stop sequences are the only allowed container;
    headers, extra_body, extra_query and future SDK options are omitted by default.
    """
    parameters: Dict[str, Any] = {}
    for name, allowed_types in _INFERENCE_PARAMETER_TYPES.items():
        if name in request_parameters:
            value = request_parameters[name]
            if value is None or type(value) in allowed_types:
                parameters[name] = value

    stop = request_parameters.get("stop")
    if type(stop) in (list, tuple) and all(type(item) is str for item in stop):
        parameters["stop"] = list(stop)
    return parameters


class _RequestAttributesExtractor:
    __slots__ = ("_config",)

    def __init__(self, config: TraceConfig | None = None) -> None:
        self._config = config or TraceConfig()

    def get_attributes_from_request(
        self,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        yield SpanAttributes.GEN_AI_SPAN_KIND, FiSpanKindValues.LLM.value
        inference_parameters = _get_inference_parameters(request_parameters)
        if model := inference_parameters.get("model"):
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model
        # Aggregate JSON contains copies of the structured message content.
        # Apply the same policy before serializing, while retaining model metadata.
        if (
            self._config.hide_inputs
            or self._config.hide_input_messages
            or self._config.hide_input_text
            or self._config.hide_input_images
        ):
            yield SpanAttributes.INPUT_VALUE, REDACTED_VALUE
            return
        try:
            # Never yield a raw request, even temporarily before message input.
            messages = request_parameters.get("messages")
            if isinstance(messages, OneShotIterator):
                messages = None
            input_data = messages if messages is not None else inference_parameters

            if messages and isinstance(messages, Iterable):
                yield from _extract_eval_input(messages)

            yield from _as_input_attributes(
                _io_value_and_type(input_data),
            )
        except Exception:
            logger.exception(
                f"Failed to get input attributes from request parameters of "
                f"type {type(request_parameters)}"
            )

    def get_extra_attributes_from_request(
        self,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if not isinstance(request_parameters, Mapping):
            return
        invocation_params = _get_inference_parameters(request_parameters)

        if isinstance(
            (tools := request_parameters.get("tools")), Iterable
        ) and not isinstance(tools, OneShotIterator):
            for i, tool in enumerate(tools):
                yield (
                    f"{SpanAttributes.GEN_AI_TOOL_DEFINITIONS}.{i}.{ToolAttributes.TOOL_JSON_SCHEMA}",
                    safe_json_dumps(tool),
                )

        yield (
            SpanAttributes.GEN_AI_REQUEST_PARAMETERS,
            safe_json_dumps(invocation_params),
        )

        if (
            (input_messages := request_parameters.get("messages"))
            and isinstance(input_messages, Iterable)
            and not isinstance(input_messages, OneShotIterator)
        ):
            for index, input_message in list(enumerate(input_messages)):
                for key, value in self._get_attributes_from_message_param(input_message):
                    yield f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{index}.{key}", value

    def _get_attributes_from_message_param(
        self,
        message: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if not hasattr(message, "get"):
            return
        if role := get_attribute_value(message, "role"):
            yield (
                MessageAttributes.MESSAGE_ROLE,
                role.value if isinstance(role, Enum) else role,
            )

        if content := get_attribute_value(message, "content"):
            if isinstance(content, str):
                yield (
                    MessageAttributes.MESSAGE_CONTENT,
                    content,
                )
            elif is_iterable_of(content, dict):
                for index, c in list(enumerate(content)):
                    for key, value in self._get_attributes_from_message_content(c):
                        yield f"{MessageAttributes.MESSAGE_CONTENTS}.{index}.{key}", value

        if name := get_attribute_value(message, "name"):
            yield MessageAttributes.MESSAGE_NAME, name

        if (tool_calls := get_attribute_value(message, "tool_calls")) and isinstance(
            tool_calls, Iterable
        ):
            for index, tool_call in enumerate(tool_calls):
                for key, value in self._get_attributes_from_tool_call(tool_call):
                    yield f"{MessageAttributes.MESSAGE_TOOL_CALLS}.{index}.{key}", value

    def _get_attributes_from_message_content(
        self,
        content: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        content = dict(content)
        type_ = content.pop("type", None)
        if type_ == "text":
            yield f"{MessageAttributes.MESSAGE_CONTENT_TYPE}", "text"
            if text := content.pop("text", None):
                yield f"{MessageAttributes.MESSAGE_CONTENT_TEXT}", text
        elif type_ == "image_url":
            yield f"{MessageAttributes.MESSAGE_CONTENT_TYPE}", "image"
            if image := content.pop("image_url", None):
                for key, value in self._get_attributes_from_image(image):
                    yield f"{MessageAttributes.MESSAGE_CONTENT_IMAGE}.{key}", value

    def _get_attributes_from_image(
        self,
        image: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if url := get_attribute_value(image, "url"):
            yield f"{MessageAttributes.MESSAGE_CONTENT_IMAGE_URL}", url

    def _get_attributes_from_tool_call(
        self,
        tool_call: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if function := get_attribute_value(tool_call, "function"):
            if name := get_attribute_value(function, "name"):
                yield ToolCallAttributes.TOOL_CALL_FUNCTION_NAME, name
            if arguments := get_attribute_value(function, "arguments"):
                yield (
                    ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON,
                    arguments,
                )


T = TypeVar("T", bound=type)


def is_iterable_of(lst: Iterable[object], tp: T) -> bool:
    return isinstance(lst, Iterable) and all(isinstance(x, tp) for x in lst)


def get_attribute_value(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)
