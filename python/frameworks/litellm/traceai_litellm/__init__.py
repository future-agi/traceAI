import json
import inspect
import sys
import traceback
import weakref
from contextlib import contextmanager
from enum import Enum
from functools import wraps
from threading import get_ident
from typing import (
    Any,
    AsyncIterator,
    Callable,
    Collection,
    Dict,
    Iterable,
    Iterator,
    Mapping,
    Optional,
    Tuple,
    TypeVar,
)

import litellm
import logging

logger = logging.getLogger(__name__)
try:
    from fi.evals import Protect
except ImportError:
    logger.debug("Optional fi.evals.Protect is unavailable; Protect calls will not be traced.")
    Protect = None
    pass
from fi_instrumentation import (
    FITracer,
    TraceConfig,
    get_attributes_from_context,
    safe_json_dumps,
)
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
try:
    from fi_instrumentation.instrumentation.config import ChatInput
except ImportError:
    # The declared published 1.2.2 floor predates the structured-input API and
    # the opaque-input guard. Retain its existing path, not a validation fallback.
    ChatInput = None
from fi_instrumentation.fi_types import (
    EmbeddingAttributes,
    FiSpanKindValues,
    ImageAttributes,
    MessageAttributes,
    MessageContentAttributes,
    SpanAttributes,
    ToolCallAttributes,
)
from fi_instrumentation.instrumentation._protect_wrapper import GuardrailProtectWrapper
from litellm.types.utils import Choices, EmbeddingResponse, ImageResponse, ModelResponse
from openai.types.image import Image
from opentelemetry import context as context_api
from opentelemetry import trace as trace_api
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor  # type: ignore
from opentelemetry.util.types import AttributeValue
from pydantic import BaseModel
from traceai_litellm._recorded import continues_request, recorded_request
from traceai_litellm._responses import ResponseEvents, as_dict, response_messages
from traceai_litellm.package import _instruments
from traceai_litellm.version import __version__
from wrapt import ObjectProxy, wrap_function_wrapper

_REQUEST_FIELDS = frozenset(
    {
        "model",
        "custom_llm_provider",
        "instructions",
        "max_output_tokens",
        "reasoning",
        "text",
        "messages",
        "input",
        "prompt",
        "temperature",
        "top_p",
        "top_k",
        "n",
        "stream",
        "stream_options",
        "stop",
        "max_tokens",
        "max_completion_tokens",
        "presence_penalty",
        "frequency_penalty",
        "logit_bias",
        "seed",
        "logprobs",
        "top_logprobs",
        "reasoning_effort",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "encoding_format",
        "dimensions",
        "size",
        "quality",
        "style",
    }
)


def _fields(value):
    """as_dict, plus plain attribute-style objects (chunks, usage) from SDKs."""
    data = as_dict(value)
    if data or value is None or isinstance(value, Mapping):
        return data
    if hasattr(value, "model_dump") or hasattr(value, "to_dict"):
        return data
    try:
        return dict(vars(value))
    except TypeError:
        return {}


# Helper functions to set span attributes
def _set_span_attribute(span: trace_api.Span, name: str, value: AttributeValue) -> None:
    if value is not None and value != "":
        span.set_attribute(name, value)


T = TypeVar("T", bound=type)


def is_iterable_of(lst: Iterable[object], tp: T) -> bool:
    return isinstance(lst, Iterable) and all(isinstance(x, tp) for x in lst)


def _get_attributes_from_message_param(
    message: Mapping[str, Any],
) -> Iterator[Tuple[str, AttributeValue]]:
    if hasattr(message, "model_dump"):
        message = message.model_dump()
    if not hasattr(message, "get"):
        return
    if role := message.get("role"):
        yield (
            MessageAttributes.MESSAGE_ROLE,
            role.value if isinstance(role, Enum) else role,
        )

    if content := message.get("content"):
        if isinstance(content, str):
            yield MessageAttributes.MESSAGE_CONTENT, content
        elif is_iterable_of(content, dict):
            for index, c in list(enumerate(content)):
                for key, value in _get_attributes_from_message_content(c):
                    yield f"{MessageAttributes.MESSAGE_CONTENTS}.{index}.{key}", value

    for field, attribute in (
        ("name", MessageAttributes.MESSAGE_NAME),
        ("tool_call_id", MessageAttributes.MESSAGE_TOOL_CALL_ID),
    ):
        if value := message.get(field):
            yield attribute, value
    if function := message.get("function_call"):
        if name := function.get("name"):
            yield MessageAttributes.MESSAGE_FUNCTION_CALL_NAME, name
        if arguments := function.get("arguments"):
            yield MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON, arguments
    for index, tool in enumerate(message.get("tool_calls") or []):
        prefix = f"{MessageAttributes.MESSAGE_TOOL_CALLS}.{index}"
        if tool_id := tool.get("id"):
            yield f"{prefix}.{ToolCallAttributes.TOOL_CALL_ID}", tool_id
        function = tool.get("function") or {}
        if name := function.get("name"):
            yield f"{prefix}.{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}", name
        if arguments := function.get("arguments"):
            yield f"{prefix}.{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}", arguments


def _image_address(part):
    """The address of an image part. LiteLLM takes it as an object with a url, or as text."""
    image = part.get("image_url")
    return image if isinstance(image, str) else as_dict(image).get("url")


def _get_attributes_from_message_content(
    content: Mapping[str, Any],
) -> Iterator[Tuple[str, AttributeValue]]:
    content = dict(content)
    type_ = content.pop("type", None)
    if type_ == "text":
        if text := content.pop("text", None):
            yield f"{MessageContentAttributes.MESSAGE_CONTENT_TYPE}", "text"
            yield f"{MessageContentAttributes.MESSAGE_CONTENT_TEXT}", text
    elif type_ == "image_url":
        if content.get("image_url"):
            yield f"{MessageContentAttributes.MESSAGE_CONTENT_TYPE}", "image"
            yield f"{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}", _image_address(content)


def _get_attributes_from_image(
    image: Mapping[str, Any],
) -> Iterator[Tuple[str, AttributeValue]]:
    image = dict(image)
    if url := image.pop("url"):
        yield f"{ImageAttributes.IMAGE_URL}", url


def _telemetry_tool(tool):
    """Project tool definitions, never connection configuration, into telemetry.

    MCP authorization/headers and server URLs (which can embed credentials) must
    reach the provider unchanged but must not reach an exporter. Unknown built-in
    tools are type-only until their configuration has a safe projection. Function
    parameter schemas are application data, not connection headers.
    """
    tool = as_dict(tool)
    kind = tool.get("type")
    fields = {"type"}
    if kind == "function":
        fields.update(("name", "description", "parameters", "strict"))
    elif kind == "mcp":
        fields.update(
            ("server_label", "server_description", "allowed_tools", "require_approval")
        )
    result = {key: value for key, value in tool.items() if key in fields}
    if kind == "function" and "function" in tool:
        result["function"] = {
            key: value for key, value in as_dict(tool["function"]).items()
            if key in ("name", "description", "parameters", "strict")
        }
    return result


# Generation controls are exported only when their value has the exact builtin
# type. An allowlisted name can still hold a dict, a provider client, or a
# subclass with a custom __str__; those are dropped, never rendered.
_PARAMETER_TYPES = {
    "temperature": (int, float),
    "top_p": (int, float),
    "top_k": (int,),
    "n": (int,),
    "max_tokens": (int,),
    "max_completion_tokens": (int,),
    "max_output_tokens": (int,),
    "frequency_penalty": (int, float),
    "presence_penalty": (int, float),
    "seed": (int,),
    "logprobs": (bool, int),
    "top_logprobs": (int,),
    "stream": (bool,),
    "parallel_tool_calls": (bool,),
    "reasoning_effort": (str,),
    "encoding_format": (str,),
    "dimensions": (int,),
    "size": (str,),
    "quality": (str,),
    "style": (str,),
    "custom_llm_provider": (str,),
}


def _telemetry_parameters(parameters):
    # Capture generation inputs/settings, not arbitrary SDK control objects,
    # credentials, HTTP headers, callbacks, or provider-specific secrets.
    parameters = {
        key: value for key, value in parameters.items() if key in _REQUEST_FIELDS
    }
    for name, allowed_types in _PARAMETER_TYPES.items():
        if name in parameters:
            value = parameters[name]
            if value is not None and type(value) not in allowed_types:
                del parameters[name]
    if "stop" in parameters:
        stop = parameters["stop"]
        # Stop sequences are the only supported container and cannot nest objects.
        if type(stop) in (list, tuple) and all(type(item) is str for item in stop):
            parameters["stop"] = list(stop)
        elif stop is not None and type(stop) is not str:
            del parameters["stop"]
    if parameters.get("tools") is not None:
        tools = parameters["tools"]
        # Do not consume a caller-owned iterator while preparing telemetry.
        parameters["tools"] = (
            [_plain_json_fields(_telemetry_tool(tool)) for tool in tools]
            if isinstance(tools, (list, tuple)) else []
        )
    if isinstance(parameters.get("tool_choice"), Mapping):
        parameters["tool_choice"] = _plain_json_fields(
            _telemetry_tool(parameters["tool_choice"])
        )
    # Any other structured control is recorded only as plain JSON, so a client
    # or custom object is never rendered (safe_json_dumps would call str()).
    for name in list(parameters):
        if name not in _CONTENT_FIELDS and not _plain_json(parameters[name]):
            del parameters[name]
    return parameters


# Request content consumed by the input helpers, never a generation parameter.
_CONTENT_FIELDS = frozenset({"model", "messages", "input", "prompt", "instructions"})


def _plain_json(value, depth=0):
    """Exact builtin JSON types only, recursively (no subclasses or objects)."""
    if value is None or type(value) in (str, int, float, bool):
        return True
    if depth > 16:
        return False
    if type(value) is dict:
        return all(
            type(key) is str and _plain_json(item, depth + 1)
            for key, item in value.items()
        )
    if type(value) in (list, tuple):
        return all(_plain_json(item, depth + 1) for item in value)
    return False


def _plain_json_fields(value):
    """Keep the plain-JSON fields of a projected tool, dropping the rest."""
    result = {}
    for key, item in value.items():
        if type(item) is dict and key == "function":
            result[key] = _plain_json_fields(item)
        elif _plain_json(item):
            result[key] = item
    return result


def _instrument_func_type_completion(
    span: trace_api.Span,
    kwargs: Dict[str, Any],
    config: Optional[TraceConfig] = None,
) -> None:
    """
    Currently instruments the functions:
        litellm.completion()
        litellm.acompletion() (async version of completion)
        litellm.completion_with_retries()
        litellm.acompletion_with_retries() (async version of completion_with_retries)
    """
    _set_span_attribute(
        span, SpanAttributes.GEN_AI_SPAN_KIND, FiSpanKindValues.LLM.value
    )
    _set_span_attribute(
        span, SpanAttributes.GEN_AI_REQUEST_MODEL, kwargs.get("model", "unknown_model")
    )

    if messages := kwargs.get("messages"):
        process_messages = _process_messages(messages, config)
        # Core masks indexed message attributes, but input.value is an independent
        # aggregate. Omit it when either message-content privacy flag applies.
        hide_message_input = bool(config and (config.hide_input_text or config.hide_input_messages))
        if not hide_message_input and (filtered_messages := process_messages.get("filtered_messages")):
            _set_span_attribute(
                span, SpanAttributes.INPUT_VALUE, _input_messages(filtered_messages, config)
            )
        if input_images := process_messages.get("input_images"):
            _set_span_attribute(
                span, SpanAttributes.INPUT_IMAGES, json.dumps(input_images)
            )

        for index, input_message in list(enumerate(messages)):
            for key, value in _message_attributes(_chat_fields(input_message), config, output=False):
                _set_span_attribute(
                    span, f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{index}.{key}", value
                )

    invocation_params = _telemetry_parameters({
        k: v for k, v in kwargs.items() if k not in _CONTENT_FIELDS
    })
    _set_span_attribute(
        span,
        SpanAttributes.GEN_AI_REQUEST_PARAMETERS,
        safe_json_dumps(invocation_params),
    )


def _input_messages(messages, config=None):
    """The list of messages as ``input.value``. Images are already references to input.images.

    With hidden images the core decides about each item, and refuses roles and fields that
    it does not know. One that knows only whole requests checks the list as one.
    """
    config = config or TraceConfig()
    if config.hide_inputs or not isinstance(messages, list):
        return REDACTED_VALUE
    if ChatInput is None or not config.hide_input_images:
        return safe_json_dumps(_redacted([_recorded_message(message, config) for message in messages], config, {}))
    if ChatInput([]).masked(config) == []:
        return ChatInput(messages)
    request = ChatInput({"model": "", "messages": messages}).masked(config)
    return REDACTED_VALUE if request is None else safe_json_dumps(request["messages"])


def _redacted(value, config, seen):
    """The messages with the redaction of the core for each text, before JSON escapes it.

    The names of fields and the roles repeat in every message: *seen* keeps what was read.
    """
    if isinstance(value, str):
        if value not in seen:
            seen[value] = config.mask(SpanAttributes.INPUT_VALUE, value)
        return seen[value]
    if isinstance(value, list):
        return [_redacted(item, config, seen) for item in value]
    if isinstance(value, Mapping):
        return {_redacted(key, config, seen): _redacted(item, config, seen) for key, item in value.items()}
    return value


# Message keys that can carry content (tool arguments may embed image data).
_CONTENT_BEARING_KEYS = (
    "name", "tool_call_id", "refusal", "tool_calls", "function_call", "audio",
)


def _recorded_content(content, config):
    """Message content as the core records it item by item: only the kinds of parts it knows."""
    if content is None or isinstance(content, str):
        return content
    if not isinstance(content, list):
        return REDACTED_VALUE
    known = ("text", "refusal")
    if not (config.hide_input_images or config.pii_redaction):
        known += ("input_audio",)
    return [
        part if isinstance(part, Mapping) and part.get("type") in known else REDACTED_VALUE
        for part in content
    ]


def _recorded_message(message, config):
    """One message with any role and all its fields. Content parts of a kind that the core does
    not know (files, video, audio by URL) are a marker, as when it hides items.

    With hidden images only the fields that the core knows are left, and those that can carry
    an image are a marker. Cores without ChatInput cannot do that themselves.
    """
    if config.hide_input_images:
        message = {
            key: REDACTED_VALUE if key in _CONTENT_BEARING_KEYS else value
            for key, value in message.items() if key in _CHAT_FIELDS
        }
    if "content" in message:
        message = {**message, "content": _recorded_content(message["content"], config)}
    return message


def _message_attributes(message, config=None, *, output=True):
    hide_text = config and (config.hide_output_text if output else config.hide_input_text)
    for key, value in _get_attributes_from_message_param(message):
        # Released core masks message text, but not tool/function argument strings.
        if hide_text and key.endswith((
            ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON,
            MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON,
        )):
            continue
        if not output and key.endswith(MessageContentAttributes.MESSAGE_CONTENT_IMAGE):
            value = _masked_image(value, config or TraceConfig())
        yield key, value


# Released cores apply the image limit only to a key with this ending.
_IMAGE_KEY = (
    f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_CONTENTS}.0."
    f"{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}.{ImageAttributes.IMAGE_URL}"
)


def _masked_image(address, config):
    return config.mask(_IMAGE_KEY, address)


def _instrument_func_type_text_completion(span, kwargs, config=None):
    # Prompt is content, not a generation parameter: never leave an unmasked
    # duplicate in request.parameters. Normalize strings/batches to messages.
    request = {key: value for key, value in kwargs.items() if key != "prompt"}
    prompt = kwargs.get("prompt")
    prompts = (
        prompt
        if isinstance(prompt, list) and all(isinstance(p, str) for p in prompt)
        else [prompt]
    )
    request["messages"] = [
        {
            "role": "user",
            "content": value if isinstance(value, str) else safe_json_dumps(value),
        }
        for value in prompts if value is not None
    ]
    _instrument_func_type_completion(span, request, config)


def _instrument_func_type_responses(span, kwargs, config=None):
    messages = response_messages(kwargs.get("input"))
    if kwargs.get("instructions"):
        messages.insert(0, {"role": "system", "content": kwargs["instructions"]})
    request = {k: v for k, v in kwargs.items() if k not in ("input", "instructions")}
    request["messages"] = messages
    _instrument_func_type_completion(span, request, config)


def _set_provider(span, request=None, result=None):
    # Read only normalized routing fields. Never serialize hidden metadata, which
    # can contain API keys/headers. Do not pass credentials to the resolver.
    hidden = as_dict(getattr(result, "_hidden_params", None))
    provider = hidden.get("custom_llm_provider") or getattr(result, "custom_llm_provider", None)
    if not provider and request:
        provider = request.get("custom_llm_provider")
        if not provider and request.get("model"):
            _, provider, _, _ = litellm.get_llm_provider(model=request["model"])
    if isinstance(provider, str):
        _set_span_attribute(span, SpanAttributes.GEN_AI_PROVIDER_NAME, provider)


_MISSING = object()


def _set_result_metadata(span, result, data=None):
    if data is None:
        data = _fields(result)
    _set_span_attribute(span, SpanAttributes.GEN_AI_RESPONSE_MODEL, data.get("model"))
    _observe(_set_provider, span, None, result)
    # The object's own attribute is authoritative: some LiteLLM versions keep
    # usage outside model_dump() (for example ImageResponse before 1.5x).
    usage = _MISSING if isinstance(result, Mapping) else getattr(result, "usage", _MISSING)
    if usage is _MISSING:
        usage = data.get("usage")
    _set_usage(span, usage, image=isinstance(result, ImageResponse))
    # LiteLLM may supply a cost computed by its own accounting. Record what it
    # reports, but never invoke pricing/cost estimation from instrumentation.
    usage = _fields(usage)
    if usage.get("cost") is None:
        hidden = as_dict(getattr(result, "_hidden_params", None))
        _set_span_attribute(span, SpanAttributes.GEN_AI_COST_TOTAL, hidden.get("response_cost"))


_REDACTED_IMAGE_DATA = "__REDACTED__"


def _without_image_data(item):
    """Generated image bytes are raw base64 (no data: prefix), which core's
    image cap cannot recognize; never copy them into the raw output."""
    if isinstance(item, Mapping) and item.get("type") == "image_generation_call":
        if item.get("result") is not None:
            return {**item, "result": _REDACTED_IMAGE_DATA}
    return item


def _private_response(data, config):
    """Do not leak echoed Responses inputs/metadata through raw output."""
    hide_error = config and getattr(config, "hide_error_details", False)
    kind = data.get("type", "")
    if kind == "error" and hide_error:
        return {"type": "error"}
    if data.get("object") == "response":
        # Responses snapshots echo instructions, tools and arbitrary metadata.
        # Inputs already have their own privacy-filtered attributes.
        fields = {"id", "object", "model", "status", "output", "usage", "error", "created_at"}
        data = {key: value for key, value in data.items() if key in fields}
        if hide_error:
            data.pop("error", None)
        if isinstance(data.get("output"), (list, tuple)):
            data["output"] = [_without_image_data(item) for item in data["output"]]
    elif kind.startswith("response."):
        data = dict(data)
        if hide_error:
            data.pop("error", None)
        if data.get("partial_image_b64") is not None:
            data["partial_image_b64"] = _REDACTED_IMAGE_DATA
        if "item" in data:
            data["item"] = _without_image_data(data["item"])
        if isinstance(data.get("response"), Mapping):
            response = {"object": "response", **data["response"]}
            data["response"] = _private_response(response, config)
    return data


def _answer_text(items):
    """The text of the first message with text in the output of the Responses API.

    Nothing when the output has more that the output messages do not show, such as a summary
    of the reasoning or the call of a built-in tool.
    """
    for item in map(as_dict, items or []):
        kind = item.get("type", "message")
        if kind == "reasoning" and not item.get("summary") and not item.get("content"):
            continue
        if kind not in ("message", "function_call"):
            return ""
    for message in response_messages(items):
        content = message.get("content")
        if message.get("role") == "assistant" and isinstance(content, list):
            parts = (part.get("text") for part in content if part.get("type") == "text")
            if text := "".join(part for part in parts if isinstance(part, str)):
                return text
    return ""


def _set_response_messages(span, messages, config=None):
    for index, message in enumerate(messages):
        for key, value in _message_attributes(message, config):
            _set_span_attribute(span, f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{key}", value)


# A span has 128 attributes by default. With more, OpenTelemetry drops the first ones, such as the
# model, or from 1.46 on the later ones, such as the reply. A larger batch has all its inputs in
# input.value and its vectors in the reply.
_MAX_INDEXED_EMBEDDINGS = 48


def _instrument_func_type_embedding(
    span: trace_api.Span,
    kwargs: Dict[str, Any],
    config: Optional[TraceConfig] = None,
) -> None:
    """
    Currently instruments the functions:
        litellm.embedding()
        litellm.aembedding() (async version of embedding)
    """
    config = config or TraceConfig()
    hide_message_input = config.hide_input_text or config.hide_input_messages
    # Only the embedding input is telemetry; provider kwargs may contain secrets
    # or clients, so they are never serialized into input.value.
    _set_span_attribute(
        span,
        SpanAttributes.GEN_AI_SPAN_KIND,
        FiSpanKindValues.EMBEDDING.value,
    )
    _set_span_attribute(
        span, SpanAttributes.EMBEDDING_MODEL_NAME, kwargs.get("model", "unknown_model")
    )
    inputs = kwargs.get("input")
    # A string or a list of token IDs is one input; strings/token lists form a batch.
    batch = (
        inputs
        if isinstance(inputs, list) and (
            not inputs or not all(isinstance(item, int) for item in inputs)
        )
        else [inputs]
    )
    config = config or TraceConfig()
    for index, text in enumerate(batch[:_MAX_INDEXED_EMBEDDINGS]):
        # Released core 1.2.2 does not yet mask embedding.text. All three
        # input-content flags cover this indexed copy in the source core.
        safe_text = (
            "__REDACTED__"
            if config.hide_inputs or config.hide_input_messages or config.hide_input_text
            else str(text)
        )
        _set_span_attribute(
            span,
            f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.{index}.{EmbeddingAttributes.EMBEDDING_TEXT}",
            safe_text,
        )
    if not hide_message_input:
        _set_span_attribute(span, SpanAttributes.INPUT_VALUE, str(inputs))


def _instrument_func_type_image_generation(
    span: trace_api.Span,
    kwargs: Dict[str, Any],
    config: Optional[TraceConfig] = None,
) -> None:
    """
    Currently instruments the functions:
        litellm.image_generation()
        litellm.aimage_generation() (async version of image_generation)
    """
    # Project only the prompt; never serialize the remaining provider kwargs.
    _set_span_attribute(
        span, SpanAttributes.GEN_AI_SPAN_KIND, FiSpanKindValues.LLM.value
    )
    if model := kwargs.get("model"):
        _set_span_attribute(span, SpanAttributes.GEN_AI_REQUEST_MODEL, model)
    if (prompt := kwargs.get("prompt")) and not (
        config and (config.hide_input_text or config.hide_input_messages)
    ):
        _set_span_attribute(span, SpanAttributes.INPUT_VALUE, str(prompt))


def _finish_reasons(choices):
    reasons = {}
    for position, choice in enumerate(choices or []):
        choice = _fields(choice)
        index = choice.get("index")
        if index is None:
            index = position
        reason = choice.get("finish_reason")
        if isinstance(index, int) and isinstance(reason, str) and reason:
            reasons[index] = reason
    return reasons


def _set_finish_reasons(span, reasons):
    if not reasons:
        return
    _set_span_attribute(
        span, SpanAttributes.GEN_AI_RESPONSE_FINISH_REASONS,
        [reasons[index] for index in sorted(reasons)],
    )
    # The standard array is in choice-index order. Indexed attributes also retain
    # identity for sparse/interleaved choices, without inventing missing reasons.
    for index, reason in reasons.items():
        _set_span_attribute(
            span,
            f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.message.finish_reason",
            reason,
        )


def _set_embedding_reply(span, result, config):
    """The whole reply and all vectors, each in one field, next to the vector of each input."""
    if config and (config.hide_outputs or config.hide_embedding_vectors):
        return
    _set_span_attribute(span, SpanAttributes.OUTPUT_VALUE, safe_json_dumps(as_dict(result)))
    _set_span_attribute(
        span,
        SpanAttributes.EMBEDDING_EMBEDDINGS,
        safe_json_dumps([as_dict(embedding) for embedding in result.data or []]),
    )


def _finalize_span(span: trace_api.Span, result: Any, config: Optional[TraceConfig] = None) -> None:
    # Private message content must not reappear in the independent raw response
    # aggregate after core filters semantic attributes.
    hide_message_output = bool(config and (config.hide_output_text or config.hide_output_messages))
    if not isinstance(result, EmbeddingResponse) and not hide_message_output:
        _set_raw_output(span, _private_response(as_dict(result), config) or result)
    if isinstance(result, ModelResponse):
        choices = result.choices or []
        for position, choice in enumerate(choices):
            if isinstance(choice, Choices):
                # The other answers and the tool calls are in the output messages.
                if position == 0 and choice.message.content and not hide_message_output:
                    _set_span_attribute(
                        span, SpanAttributes.OUTPUT_VALUE, choice.message.content
                    )
                index = choice.index if choice.index is not None else position
                for key, value in _message_attributes(choice.message, config):
                    _set_span_attribute(
                        span, f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{key}", value
                    )
    elif isinstance(result, EmbeddingResponse):
        for position, embedding in enumerate(result.data or []):
            index = embedding.get("index", position)
            if index not in range(_MAX_INDEXED_EMBEDDINGS):
                continue
            _set_span_attribute(
                span,
                f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.{index}.{EmbeddingAttributes.EMBEDDING_VECTOR}",
                json.dumps(embedding.get("embedding", [])),
            )
        if not hide_message_output:
            _set_embedding_reply(span, result, config)
    elif isinstance(result, ImageResponse):
        _set_span_attribute(
            span,
            f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{0}.{MessageAttributes.MESSAGE_ROLE}",
            "assistant",
        )
        for idx, img_data in enumerate(result.data):
            _set_span_attribute(
                span,
                f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{0}.{MessageAttributes.MESSAGE_CONTENT}.{idx}.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}",
                "image",
            )
            if img_data:
                if isinstance(img_data, Image) and (
                    url := (img_data.url or img_data.b64_json)
                ):
                    _set_span_attribute(
                        span,
                        f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{0}.{MessageAttributes.MESSAGE_CONTENT}.{idx}.{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}",
                        url,
                    )
                    if not hide_message_output:
                        _set_span_attribute(span, SpanAttributes.OUTPUT_VALUE, url)
                elif isinstance(img_data, dict) and (
                    url := (img_data.get("url") or img_data.get("b64_json"))
                ):
                    _set_span_attribute(
                        span,
                        f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{0}.{MessageAttributes.MESSAGE_CONTENT}.{idx}.{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}",
                        url,
                    )
                    if not hide_message_output:
                        _set_span_attribute(span, SpanAttributes.OUTPUT_VALUE, url)
    elif as_dict(result).get("object") == "text_completion":
        choices = as_dict(result).get("choices") or []
        for position, choice in enumerate(choices):
            choice = as_dict(choice)
            index = choice.get("index")
            if index is None:
                index = position
            message = {"role": "assistant", "content": choice.get("text")}
            if position == 0 and not hide_message_output:
                _set_span_attribute(span, SpanAttributes.OUTPUT_VALUE, choice.get("text"))
            for key, value in _message_attributes(message, config):
                _set_span_attribute(span, f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{key}", value)
    elif as_dict(result).get("object") == "response":
        response = as_dict(result)
        if not hide_message_output and not response.get("error"):
            _set_span_attribute(span, SpanAttributes.OUTPUT_VALUE, _answer_text(response.get("output")))
        _set_response_messages(span, response_messages(response.get("output")), config)
    _set_finish_reasons(span, _finish_reasons(as_dict(result).get("choices")))
    _set_result_metadata(span, result)


def _response_status(result):
    return (
        trace_api.StatusCode.ERROR if as_dict(result).get("status") == "failed"
        else trace_api.StatusCode.OK
    )


# The public API whose signature names an endpoint's positional inputs.
_ENDPOINTS = {
    "acompletion": "completion",
    "atext_completion": "text_completion",
    "completion_with_retries": "completion",
    "acompletion_with_retries": "completion",
    "aembedding": "embedding",
    "aimage_generation": "image_generation",
    "aresponses": "responses",
}


class LiteLLMInstrumentor(BaseInstrumentor):  # type: ignore
    original_litellm_funcs: Dict[str, Callable[..., Any]] = (
        {}
    )  # Dictionary for original uninstrumented liteLLM functions
    # Set by _instrument(); wrappers also run on an instance that was never
    # instrumented (for example in tests) and then use the default config.
    _config: Optional[TraceConfig] = None

    def instrumentation_dependencies(self) -> Collection[str]:
        return _instruments

    def _instrument(self, **kwargs: Any) -> None:
        if not (tracer_provider := kwargs.get("tracer_provider")):
            tracer_provider = trace_api.get_tracer_provider()
        if not (config := kwargs.get("config")):
            config = TraceConfig()
        else:
            assert isinstance(config, TraceConfig)
        self._config = config
        self._tracer = FITracer(
            trace_api.get_tracer(__name__, __version__, tracer_provider),
            config=config,
        )

        functions_to_instrument = {
            "completion": self._completion_wrapper,
            "acompletion": self._acompletion_wrapper,
            "text_completion": self._text_completion_wrapper,
            "atext_completion": self._atext_completion_wrapper,
            "completion_with_retries": self._completion_with_retries_wrapper,
            # Bug report filed on GitHub for acompletion_with_retries: https://github.com/BerriAI/litellm/issues/4908
            # "acompletion_with_retries": self._acompletion_with_retries_wrapper,
            "embedding": self._embedding_wrapper,
            "aembedding": self._aembedding_wrapper,
            "image_generation": self._image_generation_wrapper,
            "aimage_generation": self._aimage_generation_wrapper,
            # Guarded below: Responses APIs do not exist at the 1.43.0 floor.
            "responses": self._responses_wrapper,
            "aresponses": self._aresponses_wrapper,
        }
        if Protect is not None:
            self._original_protect = inspect.getattr_static(Protect, "protect")
            wrap_function_wrapper(
                "fi.evals",
                "Protect.protect",
                GuardrailProtectWrapper(tracer=self._tracer),
            )
            self._wrapped_protect = inspect.getattr_static(Protect, "protect")
        else:
            self._original_protect = None
            self._wrapped_protect = None

        for func_name, func_wrapper in functions_to_instrument.items():
            if hasattr(litellm, func_name):
                original_func = getattr(litellm, func_name)
                self.original_litellm_funcs[func_name] = (
                    original_func  # Add original liteLLM function to dictionary
                )
                setattr(
                    litellm, func_name, func_wrapper
                )  # Monkey patch each function with their respective wrapper
                self._set_wrapper_attr(func_wrapper)

    def _uninstrument(self, **kwargs: Any) -> None:
        for (
            func_name,
            original_func,
        ) in LiteLLMInstrumentor.original_litellm_funcs.items():
            setattr(litellm, func_name, original_func)
        self.original_litellm_funcs.clear()
        if Protect is not None and inspect.getattr_static(
            Protect, "protect"
        ) is getattr(self, "_wrapped_protect", None):
            Protect.protect = self._original_protect
        self._original_protect = None
        self._wrapped_protect = None
        self._tracer = None

    def _request(self, name, args, kwargs):
        """Bind positional arguments without changing the provider call."""
        try:
            try:
                signature = inspect.signature(self.original_litellm_funcs[name])
            except (TypeError, ValueError):
                # Some callables (AsyncMock on Python 3.10, objects with a bad
                # __signature__) have no signature; bind with the public API's.
                signature = self._endpoint_signature(_ENDPOINTS.get(name, name))
                if signature is None:
                    raise
            bound = signature.bind_partial(*args, **kwargs)
            request = dict(bound.arguments)
            for key, param in signature.parameters.items():
                if param.kind is inspect.Parameter.VAR_KEYWORD:
                    request.update(request.pop(key, {}))
            # Async endpoints and retry helpers may expose only *args/**kwargs.
            endpoint = _ENDPOINTS.get(name, name)
            for key, param in signature.parameters.items():
                if param.kind is inspect.Parameter.VAR_POSITIONAL and key in request:
                    positional = request.pop(key)
                    endpoint_signature = self._endpoint_signature(endpoint)
                    if endpoint_signature is not None:
                        request.update(
                            endpoint_signature.bind_partial(*positional).arguments
                        )
        except (TypeError, ValueError):
            request = dict(kwargs)
        return _telemetry_parameters(request)

    def _endpoint_signature(self, endpoint):
        """The first signature for this endpoint that names its positional inputs."""
        positional_kinds = (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
        # The original may be a variadic proxy; LiteLLM's public function (or
        # this wrapper, whose __wrapped__ is that function) carries the API.
        for function in (
            self.original_litellm_funcs.get(endpoint),
            getattr(litellm, endpoint, None),
        ):
            if function is None:
                continue
            try:
                candidate = inspect.signature(function)
            except (TypeError, ValueError):
                continue
            if any(
                parameter.kind in positional_kinds
                for parameter in candidate.parameters.values()
            ):
                return candidate
        return None

    def _call(self, name, annotate, args, kwargs):
        original = self.original_litellm_funcs[name]
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return original(*args, **kwargs)
        request = self._request(name, args, kwargs)
        own_provider = _observe(_has_own_provider, request)
        # The caller is the code that calls LiteLLM: below it are this method and its wrapper.
        # A greenlet, a raw thread or an exit hook can start here, without a caller.
        if continues_request(sys._getframe(1).f_back, own_provider):
            return original(*args, **kwargs)
        span = self._tracer.start_span(
            name, attributes=dict(get_attributes_from_context())
        )
        _observe(annotate, span, request, self._config)
        _observe(_set_provider, span, request)
        try:
            with _provider_context(span, get_ident(), own_provider) as provider_request:
                result = original(*args, **kwargs)
            _observe(_set_provider, span, None, result)
            if request.get("stream") and hasattr(result, "__next__"):
                stream = StreamingIteratorWrapper(result, span, config=self._config)
                stream._self_state.credentials = _credentials(kwargs)
                stream._self_state.own_provider = provider_request["own_provider"]
                return stream
            span.set_status(_observe(_response_status, result) or trace_api.StatusCode.OK)
            _observe(_finalize_span, span, result, self._config)
        except BaseException as error:
            _record_error(span, error, _credentials(kwargs))
            span.end()
            raise
        span.end()
        return result

    async def _acall(self, name, annotate, args, kwargs):
        original = self.original_litellm_funcs[name]
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return await original(*args, **kwargs)
        request = self._request(name, args, kwargs)
        own_provider = _observe(_has_own_provider, request)
        if continues_request(sys._getframe(1).f_back, own_provider):
            return await original(*args, **kwargs)
        span = self._tracer.start_span(
            name, attributes=dict(get_attributes_from_context())
        )
        _observe(annotate, span, request, self._config)
        _observe(_set_provider, span, request)
        try:
            with _provider_context(span, own_provider=own_provider) as provider_request:
                result = await original(*args, **kwargs)
            _observe(_set_provider, span, None, result)
            if request.get("stream") and hasattr(result, "__anext__"):
                stream = AsyncStreamingIteratorWrapper(result, span, config=self._config)
                stream._self_state.credentials = _credentials(kwargs)
                stream._self_state.own_provider = provider_request["own_provider"]
                return stream
            span.set_status(_observe(_response_status, result) or trace_api.StatusCode.OK)
            _observe(_finalize_span, span, result, self._config)
        except BaseException as error:
            _record_error(span, error, _credentials(kwargs))
            span.end()
            raise
        span.end()
        return result

    @wraps(litellm.completion)
    def _completion_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("completion", _instrument_func_type_completion, args, kwargs)

    @wraps(litellm.acompletion)
    async def _acompletion_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return await self._acall(
            "acompletion", _instrument_func_type_completion, args, kwargs
        )

    @wraps(litellm.completion_with_retries)
    def _completion_with_retries_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return self._call(
            "completion_with_retries", _instrument_func_type_completion, args, kwargs
        )

    @wraps(litellm.acompletion_with_retries)
    async def _acompletion_with_retries_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return await self._acall(
            "acompletion_with_retries", _instrument_func_type_completion, args, kwargs
        )

    @wraps(litellm.embedding)
    def _embedding_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("embedding", _instrument_func_type_embedding, args, kwargs)

    @wraps(litellm.aembedding)
    async def _aembedding_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return await self._acall(
            "aembedding", _instrument_func_type_embedding, args, kwargs
        )

    @wraps(litellm.image_generation)
    def _image_generation_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return self._call(
            "image_generation", _instrument_func_type_image_generation, args, kwargs
        )

    @wraps(litellm.aimage_generation)
    async def _aimage_generation_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return await self._acall(
            "aimage_generation", _instrument_func_type_image_generation, args, kwargs
        )

    def _text_completion_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return self._call(
            "text_completion", _instrument_func_type_text_completion, args, kwargs
        )

    async def _atext_completion_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return await self._acall(
            "atext_completion", _instrument_func_type_text_completion, args, kwargs
        )

    def _responses_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("responses", _instrument_func_type_responses, args, kwargs)

    async def _aresponses_wrapper(self, *args: Any, **kwargs: Any) -> Any:
        return await self._acall("aresponses", _instrument_func_type_responses, args, kwargs)

    def _set_wrapper_attr(self, func_wrapper: Any) -> None:
        func_wrapper.__func__.is_wrapper = True


def _observe(function, *args):
    """Telemetry extraction must not change a successful SDK operation."""
    try:
        return function(*args)
    except Exception:
        # Do not log request, response, or exception content (which can include secrets).
        logger.debug("Could not extract LiteLLM telemetry")


@contextmanager
def _provider_context(span, thread=None, own_provider=False):
    # Keep a span current only during provider work, never across a yielded chunk.
    # Nested LiteLLM/OpenAI instrumentation passes over the same request.
    # The caller is the function with this context: below it are _provider_context and contextlib.
    with trace_api.use_span(
        span, end_on_exit=False, record_exception=False, set_status_on_exception=False
    ), recorded_request(sys._getframe(2), thread, own_provider) as request:
        yield request


def _has_own_provider(request):
    """Whether a CustomLLM class of the application answers. The model requests it makes are its own."""
    provider = request.get("custom_llm_provider") or str(request.get("model")).partition("/")[0]
    return any(
        entry.get("provider") == provider
        for entry in getattr(litellm, "custom_provider_map", None) or ()
    )


# Arguments whose value a provider or gateway can repeat in its error text.
_CREDENTIAL_ARGUMENTS = (
    "api_key", "azure_ad_token", "aws_secret_access_key", "aws_session_token"
)
_MIN_CREDENTIAL_LENGTH = 8  # shorter values are placeholders such as "none"


def _credentials(kwargs):
    values = (kwargs.get(name) for name in _CREDENTIAL_ARGUMENTS)
    return tuple(
        value for value in values
        if isinstance(value, str) and len(value) >= _MIN_CREDENTIAL_LENGTH
    )


def _record_error(span, error, credentials=()):
    """Record the exception once and put its message in the status.

    The span applies the hide settings and the redaction of TraceConfig to both.
    """
    def redact(text):
        for value in credentials:
            text = text.replace(value, REDACTED_VALUE)
        return text

    try:
        original = str(error)
    except Exception:
        original = f"<unprintable {type(error).__name__}>"
    message = redact(original)
    if message == original:
        span.record_exception(error)
    else:
        stacktrace = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        span.record_exception(error, attributes={
            "exception.message": message, "exception.stacktrace": redact(stacktrace)
        })
    # Some LiteLLM messages contain a traceback; the event has the stack already.
    description = message.partition("Traceback (most recent call last)")[0].rstrip()
    span.set_status(trace_api.StatusCode.ERROR, description or None)


def _first_present(*values):
    return next((value for value in values if value is not None), None)


def _set_usage(span, usage, image=False):
    usage = _fields(usage)
    inputs = as_dict(_first_present(
        usage.get("prompt_tokens_details"), usage.get("input_tokens_details")
    ))
    outputs = as_dict(_first_present(
        usage.get("completion_tokens_details"), usage.get("output_tokens_details")
    ))
    for attribute, value in (
        # Image usage reports input/output tokens; prefer them over the
        # chat-style names, which some image responses carry as legacy copies.
        (SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, _first_present(
            *((usage.get("input_tokens"), usage.get("prompt_tokens")) if image
              else (usage.get("prompt_tokens"), usage.get("input_tokens")))
        )),
        (SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, _first_present(
            *((usage.get("output_tokens"), usage.get("completion_tokens")) if image
              else (usage.get("completion_tokens"), usage.get("output_tokens")))
        )),
        (SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, usage.get("total_tokens")),
        (SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ, _first_present(
            inputs.get("cached_tokens"), inputs.get("cache_read_tokens"),
            usage.get("cache_read_input_tokens")
        )),
        (SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_CACHE_WRITE, _first_present(
            inputs.get("cache_creation_tokens"), inputs.get("cache_write_tokens"),
            usage.get("cache_creation_input_tokens")
        )),
        (SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS_REASONING, outputs.get("reasoning_tokens")),
        (SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_AUDIO, inputs.get("audio_tokens")),
        (SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS_AUDIO, outputs.get("audio_tokens")),
        (SpanAttributes.GEN_AI_COST_TOTAL, usage.get("cost")),
    ):
        _set_span_attribute(span, attribute, value)


_TERMINAL_RESPONSE_EVENTS = frozenset(
    {"response.completed", "response.incomplete", "response.failed", "error"}
)


class _StreamState:
    def __init__(self, span, span_cm=None, config=None):
        self.span = span
        self.span_cm = span_cm
        self.config = config
        self.credentials = ()
        self.processed_chunks = []
        self.content_by_choice = {}
        self.finish_reasons_by_choice = {}
        # Whether an own provider class of the application answers.
        self.own_provider = False
        self.tools_by_choice = {}
        self.functions_by_choice = {}
        self.responses = ResponseEvents()
        # A terminal Responses event completes the response even when a caller
        # (such as LiteLLM's interactions bridge) never reads the stream's end.
        self.terminal = False
        self._ended = False

    def _process(self, chunk):
        data = _fields(chunk)
        _set_result_metadata(self.span, chunk, data)
        chunk = data
        self.processed_chunks.append(_private_response(chunk, self.config))
        if chunk.get("type", "").startswith("response.") or chunk.get("type") == "error":
            response = self.responses.add(chunk)
            _set_result_metadata(self.span, response)
            self.terminal |= chunk.get("type") in _TERMINAL_RESPONSE_EVENTS
            return
        choices = chunk.get("choices") or []
        self.finish_reasons_by_choice.update(_finish_reasons(choices))
        for position, choice in enumerate(choices):
            choice = _fields(choice)
            index = choice.get("index")
            if index is None:
                index = position
            delta = _fields(choice.get("delta"))
            if isinstance(choice.get("text"), str):
                delta = {"role": "assistant", "content": choice["text"]}
            tools = self.tools_by_choice.setdefault(index, {})
            for tool_position, tool in enumerate(delta.get("tool_calls") or []):
                tool = _fields(tool)
                tool_index = tool.get("index")
                if tool_index is None:
                    tool_index = tool_position
                target = tools.setdefault(tool_index, {"function": {}})
                if tool.get("id"):
                    target["id"] = tool["id"]
                _join_function(target["function"], _fields(tool.get("function")))
            if delta.get("function_call"):
                _join_function(
                    self.functions_by_choice.setdefault(index, {}),
                    _fields(delta["function_call"]),
                )
            self.content_by_choice.setdefault(index, "")
            content = delta.get("content")
            if isinstance(content, str):
                self.content_by_choice[index] += content
            _set_span_attribute(
                self.span,
                f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{MessageAttributes.MESSAGE_ROLE}",
                delta.get("role"),
            )

    def _finish(self, error=None, abandoned=False):
        if self._ended:
            return
        self._ended = True
        try:
            # The first answer with text. All answers and tool calls are in the output messages.
            answers = sorted(self.content_by_choice.items())
            content = next((text for _, text in answers if text), "")
            if not content and not self.responses.failed:
                content = _answer_text([item for _, item in sorted(self.responses.items.items())])
            if not (self.config and (self.config.hide_output_text or self.config.hide_output_messages)):
                _set_span_attribute(
                    self.span,
                    SpanAttributes.OUTPUT_VALUE,
                    content or safe_json_dumps(self.processed_chunks),
                )
            for index, text in self.content_by_choice.items():
                _set_span_attribute(
                    self.span,
                    f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{MessageAttributes.MESSAGE_CONTENT}",
                    text,
                )
            for index, tools in self.tools_by_choice.items():
                # Preserve both choice and tool indices even when interleaved.
                for tool_index, tool in tools.items():
                    for key, value in _message_attributes({"tool_calls": [tool]}, self.config):
                        key = key.replace(f"{MessageAttributes.MESSAGE_TOOL_CALLS}.0.", f"{MessageAttributes.MESSAGE_TOOL_CALLS}.{tool_index}.", 1)
                        _set_span_attribute(self.span, f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{key}", value)
            for index, function in self.functions_by_choice.items():
                for key, value in _message_attributes({"function_call": function}, self.config):
                    _set_span_attribute(self.span, f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{key}", value)
            _set_response_messages(self.span, self.responses.messages(), self.config)
            _set_finish_reasons(self.span, self.finish_reasons_by_choice)
            if error is not None:
                _record_error(self.span, error, self.credentials)
            elif self.responses.failed:
                self.span.set_status(trace_api.StatusCode.ERROR)
            elif not abandoned:
                self.span.set_status(trace_api.StatusCode.OK)
        finally:
            if self.span_cm is not None and not abandoned:
                self.span_cm.__exit__(
                    type(error) if error else None,
                    error,
                    error.__traceback__ if error else None,
                )
            else:
                self.span.end()


def _join_function(target, delta):
    for field in ("name", "arguments"):
        if isinstance(delta.get(field), str):
            target[field] = target.get(field, "") + delta[field]


class _StreamWrapper(ObjectProxy):
    """Trace an SDK stream while remaining an instance of the SDK's stream type.

    Callers and LiteLLM's own bridges (for example interactions -> responses)
    recognize streams with isinstance, and may read SDK attributes; both reach
    the wrapped stream. Only iteration and closing are intercepted. Proxy state
    uses wrapt's _self_ prefix so it is never written to the SDK stream.
    """

    def __init__(self, stream, span, span_cm=None, config=None):
        super().__init__(stream)
        self._self_span = span
        self._self_state = _StreamState(span, span_cm, config)
        self._self_closed = False
        # The callback owns only the state, not this wrapper or the SDK iterator.
        # It cannot keep an unread/partly read stream alive. No async I/O or
        # application-context detach is attempted during garbage collection.
        self._self_finalizer = weakref.finalize(
            self, self._self_state._finish, None, True
        )

    @property
    def span(self):
        return self._self_span

    @property
    def _ended(self):
        return self._self_state._ended

    def _process(self, chunk):
        self._self_state._process(chunk)

    def _finish(self, error=None):
        try:
            self._self_state._finish(error)
        finally:
            self._self_finalizer.detach()


def _stream_close_method(stream, *, asynchronous=False):
    """Use the SDK close API, or its provider stream on older LiteLLM versions."""
    seen = set()
    while stream is not None and id(stream) not in seen:
        seen.add(id(stream))
        if asynchronous and callable(close := getattr(stream, "aclose", None)):
            return close
        if callable(close := getattr(stream, "close", None)):
            return close
        if not isinstance(stream, litellm.CustomStreamWrapper):
            break
        stream = stream.completion_stream
    return None


class StreamingIteratorWrapper(_StreamWrapper):
    def __init__(self, iterator: Iterator[Any], span: trace_api.Span, span_cm=None, config=None):
        super().__init__(iterator, span, span_cm, config)

    @property
    def iterator(self):
        return self.__wrapped__

    def __iter__(self):
        return self

    def __next__(self):
        if self._self_closed:
            raise StopIteration
        if self._ended:
            # The span is complete (for example after a terminal Responses
            # event); anything the provider still yields passes through.
            return next(self.__wrapped__)
        try:
            with _provider_context(self.span, get_ident(), self._self_state.own_provider):
                chunk = next(self.__wrapped__)
        except StopIteration:
            self._finish()
            raise
        except BaseException as error:
            self._finish(error)
            raise
        _observe(self._process, chunk)
        if self._self_state.terminal:
            self._finish()
        return chunk

    def close(self):
        if self._self_closed:
            return
        self._self_closed = True
        try:
            close = _stream_close_method(self.__wrapped__)
            if close is not None:
                with _provider_context(self.span, get_ident()):
                    close()
        except BaseException as error:
            self._finish(error)
            raise
        finally:
            self._finish()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_value is not None:
            self._finish(exc_value)
        self.close()


class AsyncStreamingIteratorWrapper(_StreamWrapper):
    def __init__(
        self, async_iterator: AsyncIterator[Any], span: trace_api.Span, span_cm=None, config=None
    ):
        super().__init__(async_iterator, span, span_cm, config)

    @property
    def async_iterator(self):
        return self.__wrapped__

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._self_closed:
            raise StopAsyncIteration
        if self._ended:
            # The span is complete (for example after a terminal Responses
            # event); anything the provider still yields passes through.
            return await self.__wrapped__.__anext__()
        try:
            with _provider_context(self.span, own_provider=self._self_state.own_provider):
                chunk = await self.__wrapped__.__anext__()
        except StopAsyncIteration:
            self._finish()
            raise
        except BaseException as error:
            self._finish(error)
            raise
        _observe(self._process, chunk)
        if self._self_state.terminal:
            self._finish()
        return chunk

    async def aclose(self):
        if self._self_closed:
            return
        self._self_closed = True
        try:
            close = _stream_close_method(self.__wrapped__, asynchronous=True)
            if close is not None:
                with _provider_context(self.span):
                    result = close()
                    if inspect.isawaitable(result):
                        await result
        except BaseException as error:
            self._finish(error)
            raise
        finally:
            self._finish()

    async def close(self):
        # Compatibility with the previous wrapper's async close() method.
        await self.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        if exc_value is not None:
            self._finish(exc_value)
        await self.aclose()


def _set_raw_output(span: trace_api.Span, result: Any) -> None:
    if not result:
        return
    if hasattr(result, "to_dict"):
        _set_span_attribute(
            span, SpanAttributes.OUTPUT_VALUE, safe_json_dumps(result.to_dict())
        )
    elif hasattr(result, "__dict__"):
        _set_span_attribute(
            span, SpanAttributes.OUTPUT_VALUE, safe_json_dumps(result.__dict__)
        )
    else:
        _set_span_attribute(span, SpanAttributes.OUTPUT_VALUE, safe_json_dumps(result))


_CHAT_FIELDS = (
    "role", "content", "name", "tool_call_id", "refusal", "tool_calls", "function_call", "audio"
)
_REASONING_FIELDS = ("reasoning_content", "thinking_blocks")


def _chat_fields(message):
    """A message as a mapping. LiteLLM also takes objects, such as its own answer in a tool loop."""
    if isinstance(message, Mapping):
        # The tool calls of an answer can be objects inside a dictionary too.
        fields = _held_value(message)
    elif isinstance(message, BaseModel):
        held = _held_fields(message)
        fields = {
            name: _held_value(held[name])
            for name in _CHAT_FIELDS + _REASONING_FIELDS
            if held.get(name) is not None or (name == "content" and name in held)
        }
    else:
        return {}
    if isinstance(fields.get("content"), list):
        fields["content"] = [_typed_part(part) for part in fields["content"]]
    return fields


def _typed_part(part):
    """A content part. LiteLLM also passes on a text alone, or one without its type."""
    if isinstance(part, Mapping) and "type" in part:
        return part
    text = part.get("text") if isinstance(part, Mapping) else part
    return {"type": "text", "text": text} if isinstance(text, str) else {"type": "unknown"}


def _held_fields(model):
    return {**vars(model), **(model.model_extra or {})}


def _held_value(value):
    """The fields of the SDK's own objects. An object of the application is written with its text."""
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        # The core records plain text only, not the text types of a library.
        return str.__str__(value)
    if isinstance(value, (list, tuple)):
        return [_held_value(item) for item in value]
    if isinstance(value, BaseModel) and type(value).__module__.partition(".")[0] in ("litellm", "openai"):
        value = _held_fields(value)
    if isinstance(value, Mapping):
        return {str(name): _held_value(item) for name, item in value.items()}
    return str(value)


def _process_messages(messages, config=None):
    """Keep conversation structure, with images referenced rather than copied."""
    if not isinstance(messages, (list, tuple)):
        return {"input_images": None, "filtered_messages": messages, "eval_input": None}

    config = config or TraceConfig()
    input_images = []
    filtered_messages = []
    eval_input = []
    for message in messages:
        message = _chat_fields(message)
        if not message:
            continue
        filtered_message = dict(message)
        # A spoken answer put back into the history: its recording is never copied, and
        # its transcript is left out too when text is redacted.
        if audio := filtered_message.get("audio"):
            if config.pii_redaction:
                filtered_message["audio"] = REDACTED_VALUE
            elif isinstance(audio, Mapping) and audio.get("data"):
                filtered_message["audio"] = {**audio, "data": REDACTED_VALUE}
        content = message.get("content")
        if isinstance(content, str):
            eval_input.append(content)
        elif isinstance(content, (list, tuple)):
            filtered_content = []
            for item in content:
                if not isinstance(item, Mapping):
                    continue
                if item.get("type") == "image_url":
                    if image_url := _image_address(item):
                        # The aggregate must use the same privacy/size policy as
                        # the image attribute of the message, not bypass it via JSON.
                        image_index = len(input_images)
                        input_images.append(_masked_image(image_url, config))
                        reference = (
                            "{{" + f"{SpanAttributes.INPUT_IMAGES}.{image_index}" + "}}"
                        )
                        filtered_content.append({"type": "text", "text": reference})
                        eval_input.append(reference)
                elif item.get("type") == "input_audio":
                    # The part stays, without its recording.
                    audio_format = str(as_dict(item.get("input_audio")).get("format") or "")
                    filtered_content.append({
                        "type": "input_audio",
                        "input_audio": {"data": REDACTED_VALUE, "format": audio_format},
                    })
                else:
                    filtered_content.append(dict(item))
                    if item.get("type") == "text" and (text := item.get("text")):
                        eval_input.append(str(text))
            filtered_message["content"] = filtered_content
        # Preserve content=None assistant tool calls and tool results as well.
        filtered_messages.append(filtered_message)

    return {
        "input_images": input_images or None,
        "filtered_messages": filtered_messages,
        "eval_input": "\n".join(eval_input),
    }
