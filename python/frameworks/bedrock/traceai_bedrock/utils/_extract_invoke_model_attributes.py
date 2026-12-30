"""
Attribute extraction utilities for AWS Bedrock invoke_model operations.

This module provides functions to extract and set FI tracing attributes
from AWS Bedrock invoke_model requests and responses. It handles model identification,
token counting, parameter extraction, and response processing for various model
providers supported by Bedrock.

The module supports multiple model providers including:
- AI21 Labs
- Anthropic (Claude V1, V2 models)
- Cohere
- Meta (Llama models)
- And other Bedrock-supported models
"""

from typing import Any, Dict, List

from opentelemetry import trace as trace_api
from opentelemetry.trace import Span
from opentelemetry.util.types import AttributeValue

from fi_instrumentation import safe_json_dumps
from fi_instrumentation.fi_types import FiLLMProviderValues, FiMimeTypeValues, FiSpanKindValues, SpanAttributes

# Request body fields that hold the user's content in the Bedrock model schemas.
_CONTENT_FIELDS = frozenset(
    {
        "prompt",
        "inputText",
        "inputImage",
        "messages",
        "system",
        "message",
        "preamble",
        "chat_history",
        "documents",
        "query",
        "texts",
        "images",
        "inputs",
        "text_prompts",
        "tools",
        "toolConfig",
        "inputPrompt",
        "mediaSource",
        # Image and embedding requests, one object per task type
        "textToImageParams",
        "inPaintingParams",
        "outPaintingParams",
        "imageVariationParams",
        "colorGuidedGenerationParams",
        "backgroundRemovalParams",
        "singleEmbeddingParams",
        "segmentedEmbeddingParams",
        "negative_prompt",
        "image",
        "init_image",
        "mask",
        "mask_image",
    }
)


def _set_span_attribute(span: trace_api.Span, name: str, value: AttributeValue) -> None:
    """
    Set a span attribute if the value is not None or empty string.

    This helper function provides safe attribute setting by checking for None
    and empty string values before setting the attribute on the span.

    Args:
        span: The OpenTelemetry span to set the attribute on
        name: The attribute name/key
        value: The attribute value to set
    """
    if value is not None and value != "":
        span.set_attribute(name, value)


def _set_model_name_attributes(
    span: Span, response_body: Dict[str, Any], kwargs: Dict[str, Any]
) -> None:
    """
    Set the model name and the output text of the response.

    Args:
        span: The OpenTelemetry span to set attributes on
        response_body: The response body from the Bedrock model
        kwargs: The original request kwargs containing modelId
    """
    _set_span_attribute(span, SpanAttributes.GEN_AI_REQUEST_MODEL, kwargs.get("modelId"))
    _set_span_attribute(span, SpanAttributes.OUTPUT_VALUE, _output_text(response_body))


def _object(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _objects(value: Any) -> List[Dict[str, Any]]:
    """The objects in a list of a response body; none when the body has another shape there."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _output_text(response_body: Any) -> str:
    """The generated text of an invoke_model response.

    Read from the shape of the body, not from the model ID: an inference profile ID or an ARN
    does not start with the vendor's name.
    """
    if not isinstance(response_body, dict):
        return "\n".join(filter(None, map(_output_text, _objects(response_body))))  # Text generation endpoints
    # Meta; Anthropic text completions; Cohere Command R; imported models
    for key in ("generation", "completion", "text", "generated_text", "output"):
        if isinstance(text := response_body.get(key), str):
            return text
    for key in ("generations", "completions"):  # Cohere Command; AI21
        if response_body.get(key):
            return str(response_body[key])
    message = _object(_object(response_body.get("output")).get("message"))
    parts = (
        *(block.get("text") for block in _objects(response_body.get("content"))),  # Claude behind an ARN
        *(result.get("outputText") for result in _objects(response_body.get("results"))),  # Titan
        *(output.get("text") for output in _objects(response_body.get("outputs"))),  # Mistral
        *(block.get("text") for block in _objects(message.get("content"))),  # Nova
        *(
            _object(choice.get("message")).get("content") or choice.get("text")  # OpenAI chat; DeepSeek completions
            for choice in _objects(response_body.get("choices"))
        ),
    )
    return "\n".join(part for part in parts if isinstance(part, str))


def _set_token_count_attributes(span: Span, metadata: Dict[str, Any]) -> None:
    """
    Set token count attributes from Bedrock response metadata.

    Extracts token count information from the HTTP headers in the response
    metadata and sets the appropriate LLM token count attributes on the span.

    Args:
        span: The OpenTelemetry span to set attributes on
        metadata: The response metadata containing HTTPHeaders

        Bedrock provides token counts in HTTP headers:
        - x-amzn-bedrock-input-token-count: Prompt tokens used
        - x-amzn-bedrock-output-token-count: Completion tokens generated
        Total tokens are calculated as the sum of input and output tokens.
    """
    if headers := metadata.get("HTTPHeaders"):
        if input_token_count := headers.get("x-amzn-bedrock-input-token-count"):
            input_token_count = int(input_token_count)
            _set_span_attribute(span, SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, input_token_count)
        if response_token_count := headers.get("x-amzn-bedrock-output-token-count"):
            response_token_count = int(response_token_count)
            _set_span_attribute(
                span,
                SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS,
                response_token_count,
            )
        if total_token_count := (
            input_token_count + response_token_count
            if input_token_count and response_token_count
            else None
        ):
            _set_span_attribute(span, SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, total_token_count)


def set_input_attributes(span: Span, request_body: Dict[str, Any]) -> None:
    """
    Set input-related attributes on the span from the request body.

    Sets the content of the request body as the INPUT_VALUE attribute, the
    remaining request parameters as invocation parameters and the span kind to LLM.

    Args:
        span: The OpenTelemetry span to set attributes on
        request_body: The request body containing prompt and other parameters
    """
    content = {key: value for key, value in request_body.items() if key in _CONTENT_FIELDS}
    parameters = {key: value for key, value in request_body.items() if key != "prompt"}
    if isinstance(prompt := content.get("prompt"), str):
        _set_span_attribute(span, SpanAttributes.INPUT_VALUE, prompt)
    elif len(content) == 1 and isinstance(text := next(iter(content.values())), str):
        _set_span_attribute(span, SpanAttributes.INPUT_VALUE, text)
    elif content:
        _set_span_attribute(span, SpanAttributes.INPUT_VALUE, safe_json_dumps(content))
        _set_span_attribute(span, SpanAttributes.INPUT_MIME_TYPE, FiMimeTypeValues.JSON.value)
    _set_span_attribute(span, SpanAttributes.GEN_AI_REQUEST_PARAMETERS, safe_json_dumps(parameters))
    _set_span_attribute(span, SpanAttributes.GEN_AI_PROVIDER_NAME, FiLLMProviderValues.AWS.value)
    span.set_attribute(
        SpanAttributes.GEN_AI_SPAN_KIND,
        FiSpanKindValues.LLM.value,
    )


def set_response_attributes(
    span: Span, kwargs: Dict[str, Any], response_body: Dict[str, Any], response: Dict[str, Any]
) -> None:
    """
    Set response-related attributes on the span from the model response.

    Orchestrates the setting of model name, output value, and token count
    attributes by calling the appropriate helper functions.

    Args:
        span: The OpenTelemetry span to set attributes on
        kwargs: The original request kwargs containing modelId
        response_body: The response body from the Bedrock model
        response: The complete response object including metadata
    """
    # The tokens come from the headers, whatever the shape of the body.
    if metadata := response.get("ResponseMetadata"):
        _set_token_count_attributes(span, metadata)
    _set_model_name_attributes(span, response_body, kwargs)


def is_claude_message_api(model_id: str) -> bool:
    """
    Determine if the model ID corresponds to Claude's Messages API.

    Checks if the given model ID represents an Anthropic Claude model that
    uses the Messages API format (as opposed to the legacy Text Completions API).

    Args:
        model_id: The Bedrock model identifier to check

    Returns:
        True if the model uses Claude's Messages API, False otherwise

    Note:
        Claude v2 and Claude Instant v1 models use the legacy Text Completions API,
        while newer Claude models (v3+) use the Messages API format.

    Examples:
        >>> is_claude_message_api("anthropic.claude-3-sonnet-20240229-v1:0")
        True
        >>> is_claude_message_api("anthropic.claude-v2")
        False
        >>> is_claude_message_api("ai21.j2-ultra-v1")
        False
    """
    return (
        model_id is not None
        and "anthropic" in model_id
        and "claude-v2" not in str(model_id)
        and "claude-instant-v1" not in str(model_id)
    )
