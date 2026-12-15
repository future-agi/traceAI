import logging
from typing import Any, Iterator, Mapping, Optional, Tuple

from fi_instrumentation import TraceConfig, safe_json_dumps
from fi_instrumentation.fi_types import (
    EmbeddingAttributes,
    MessageAttributes,
    SpanAttributes,
    ToolCallAttributes,
)
from opentelemetry.util.types import AttributeValue

from traceai_huggingface._utils import _hides_tool_calls, _to_dict

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


def _without_prefill(response: Any) -> Mapping[str, Any]:
    """Copy telemetry details without input-origin tokens; never edit SDK objects."""
    data = dict(_to_dict(response))
    if data.get("details") is None:
        return data
    def copy_sequence(sequence: Any) -> Mapping[str, Any]:
        item = dict(_to_dict(sequence))
        item.pop("prefill", None)
        # Older SDKs use dataclasses for generated tokens and enums for reasons.
        # Keep their JSON fields, rather than the objects' repr strings.
        if item.get("tokens") is not None:
            item["tokens"] = [dict(_to_dict(token)) for token in item["tokens"]]
        if item.get("finish_reason") is not None:
            reason = item["finish_reason"]
            item["finish_reason"] = getattr(reason, "value", reason)
        return item

    details = dict(copy_sequence(data["details"]))
    if details.get("best_of_sequences") is not None:
        details["best_of_sequences"] = [
            copy_sequence(sequence) for sequence in details["best_of_sequences"]
        ]
    data["details"] = details
    return data


class _TextGenerationResponseAttributesExtractor:
    """Extract span attributes from HuggingFace text_generation response."""

    def get_attributes(
        self,
        response: Optional[Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from response."""
        if response is None:
            return

        details = _to_dict(_to_dict(response).get("details"))
        if details.get("generated_tokens") is not None:
            yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, details["generated_tokens"]
        if details.get("prefill"):
            yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, len(details["prefill"])
        elif details.get("prefill_token_count"):
            # Under input hide settings the response view keeps the prefill as a count only.
            yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, details["prefill_token_count"]

    def get_extra_attributes(
        self,
        response: Optional[Any],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
        *,
        hide_input_text: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes including output."""
        if response is None:
            return
        if hide_input_text and not isinstance(response, str):
            response = _without_prefill(response)

        # Get generated text
        generated_text = ""
        if hasattr(response, "generated_text"):
            generated_text = response.generated_text or ""
        elif isinstance(response, dict):
            generated_text = response.get("generated_text", "")
        elif isinstance(response, str):
            generated_text = response

        if generated_text:
            yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_ROLE}", "assistant"
            yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_CONTENT}", generated_text
            yield SpanAttributes.OUTPUT_VALUE, generated_text

        # Finish reason
        finish_reason = None
        if hasattr(response, "details") and response.details:
            if hasattr(response.details, "finish_reason"):
                finish_reason = response.details.finish_reason
        elif isinstance(response, dict):
            details = response.get("details", {})
            if details:
                finish_reason = details.get("finish_reason")

        if finish_reason:
            finish_reason = str(getattr(finish_reason, "value", finish_reason))
            yield "huggingface.finish_reason", finish_reason
            yield SpanAttributes.GEN_AI_RESPONSE_FINISH_REASONS, [finish_reason]

        # Raw response
        if isinstance(response, dict):
            yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response)
        elif hasattr(response, "model_dump"):
            yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response.model_dump())
        elif hasattr(response, "__dict__"):
            yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response.__dict__)


class _ChatCompletionResponseAttributesExtractor:
    """Extract span attributes from HuggingFace chat_completion response."""

    def __init__(self, config: Optional[TraceConfig] = None) -> None:
        self._config = config if isinstance(config, TraceConfig) else TraceConfig()

    def get_attributes(
        self,
        response: Optional[Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from response."""
        if response is None:
            return

        # Token counts from usage
        usage = None
        if hasattr(response, "usage"):
            usage = response.usage
        elif isinstance(response, dict):
            usage = response.get("usage", {})

        if usage:
            if hasattr(usage, "prompt_tokens"):
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, usage.prompt_tokens
            elif isinstance(usage, dict) and "prompt_tokens" in usage:
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, usage["prompt_tokens"]

            if hasattr(usage, "completion_tokens"):
                yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, usage.completion_tokens
            elif isinstance(usage, dict) and "completion_tokens" in usage:
                yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, usage["completion_tokens"]

            if hasattr(usage, "total_tokens"):
                yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, usage.total_tokens
            elif isinstance(usage, dict) and "total_tokens" in usage:
                yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, usage["total_tokens"]

    def get_extra_attributes(
        self,
        response: Optional[Any],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes including output."""
        if response is None:
            return

        # Get choices
        choices = []
        if hasattr(response, "choices"):
            choices = response.choices or []
        elif isinstance(response, dict):
            choices = response.get("choices", [])

        finish_reasons = []
        for i, choice in enumerate(choices):
            message = None
            if hasattr(choice, "message"):
                message = choice.message
            elif isinstance(choice, dict):
                message = choice.get("message", {})

            if message:
                role = ""
                content = ""
                if hasattr(message, "role"):
                    role = message.role
                elif isinstance(message, dict):
                    role = message.get("role", "")

                if hasattr(message, "content"):
                    content = message.content or ""
                elif isinstance(message, dict):
                    content = message.get("content", "")

                yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{i}.{MessageAttributes.MESSAGE_ROLE}", role
                yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{i}.{MessageAttributes.MESSAGE_CONTENT}", content

                if i == 0:
                    yield SpanAttributes.OUTPUT_VALUE, content

                # Tool calls
                tool_calls = None
                if hasattr(message, "tool_calls"):
                    tool_calls = message.tool_calls
                elif isinstance(message, dict):
                    tool_calls = message.get("tool_calls")

                if tool_calls:
                    yield f"huggingface.choices.{i}.tool_calls_count", len(tool_calls)
                    # Names and arguments follow every output hide setting, on the
                    # stream and non-stream paths alike; the count is kept.
                    if _hides_tool_calls(self._config):
                        tool_calls = []
                    for j, tc in enumerate(tool_calls):
                        tool = _to_dict(tc)
                        func = _to_dict(tool.get("function"))
                        # Output content must stay under the FITracer privacy boundary.
                        prefix = f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{i}.{MessageAttributes.MESSAGE_TOOL_CALLS}.{j}"
                        if tool.get("id") is not None:
                            yield f"{prefix}.{ToolCallAttributes.TOOL_CALL_ID}", tool["id"]
                        if func.get("name") is not None:
                            yield f"{prefix}.{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}", func["name"]
                        if func.get("arguments") is not None:
                            yield f"{prefix}.{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}", func["arguments"]
                        if j < 5:
                            # Provider keys kept for existing consumers (first five calls).
                            yield f"huggingface.choices.{i}.tool_calls.{j}.name", func.get("name", "")
                            yield f"huggingface.choices.{i}.tool_calls.{j}.arguments", func.get("arguments", "")

            # Finish reason
            finish_reason = None
            if hasattr(choice, "finish_reason"):
                finish_reason = choice.finish_reason
            elif isinstance(choice, dict):
                finish_reason = choice.get("finish_reason")

            if finish_reason:
                finish_reason = str(getattr(finish_reason, "value", finish_reason))
                yield f"huggingface.choices.{i}.finish_reason", finish_reason
                finish_reasons.append(finish_reason)

        if finish_reasons:
            yield SpanAttributes.GEN_AI_RESPONSE_FINISH_REASONS, finish_reasons
        response_data = _to_dict(response)
        if response_data.get("model"):
            yield SpanAttributes.GEN_AI_RESPONSE_MODEL, response_data["model"]
        if response_data.get("id"):
            yield SpanAttributes.GEN_AI_RESPONSE_ID, response_data["id"]

        # Raw response
        if isinstance(response, dict):
            yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response)
        elif hasattr(response, "model_dump"):
            yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response.model_dump())
        elif hasattr(response, "__dict__"):
            yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response.__dict__)


class _FeatureExtractionResponseAttributesExtractor:
    """Extract span attributes from HuggingFace feature_extraction response."""

    def get_attributes(
        self,
        response: Optional[Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from response."""
        if response is None:
            return
        # Feature extraction doesn't typically return token counts

    def get_extra_attributes(
        self,
        response: Optional[Any],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes."""
        if response is None:
            return

        # Response is typically a list of embeddings (nested lists)
        embeddings = response
        if isinstance(embeddings, list):
            # Check if it's a single embedding or multiple
            if embeddings and isinstance(embeddings[0], (list, tuple)):
                # Multiple embeddings or single embedding with multiple dimensions
                if embeddings[0] and isinstance(embeddings[0][0], (int, float)):
                    # Single text input: [[dim1, dim2, ...]]
                    yield "huggingface.embeddings_count", 1
                    yield "huggingface.embedding_dimensions", len(embeddings[0])
                    yield f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.0.{EmbeddingAttributes.EMBEDDING_VECTOR}", safe_json_dumps(embeddings[0][:10])
                elif embeddings[0] and isinstance(embeddings[0][0], list):
                    # Multiple text inputs: [[[dim1, dim2, ...]], [[dim1, dim2, ...]]]
                    yield "huggingface.embeddings_count", len(embeddings)
                    if embeddings[0][0]:
                        yield "huggingface.embedding_dimensions", len(embeddings[0][0])
                        yield f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.0.{EmbeddingAttributes.EMBEDDING_VECTOR}", safe_json_dumps(embeddings[0][0][:10])
            elif embeddings and isinstance(embeddings[0], (int, float)):
                # Single dimension list
                yield "huggingface.embeddings_count", 1
                yield "huggingface.embedding_dimensions", len(embeddings)
                yield f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.0.{EmbeddingAttributes.EMBEDDING_VECTOR}", safe_json_dumps(embeddings[:10])

            yield SpanAttributes.OUTPUT_VALUE, "[embeddings generated]"
        else:
            yield SpanAttributes.OUTPUT_VALUE, str(response)[:500]

        yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps({"type": "embedding", "shape": str(type(response))})
