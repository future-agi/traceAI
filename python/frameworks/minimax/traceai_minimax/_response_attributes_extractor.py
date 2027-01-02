import logging
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple

from fi_instrumentation.fi_types import (
    MessageAttributes,
    SpanAttributes,
    ToolCallAttributes,
)
from opentelemetry.util.types import AttributeValue

from traceai_minimax._utils import _masked_alias

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


def _tool_call_attributes(
    config: Any, message_index: int, index: int, tool_call: Mapping[str, Any]
) -> Iterator[Tuple[str, AttributeValue]]:
    """One output tool call, under the standard message keys and the package's own `minimax.*` keys."""
    standard = f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{message_index}.{MessageAttributes.MESSAGE_TOOL_CALLS}.{index}"
    alias = f"minimax.tool_calls.{index}"
    function = tool_call.get("function") or {}
    for standard_name, alias_name, value in (
        (ToolCallAttributes.TOOL_CALL_ID, "id", tool_call.get("id") or ""),
        (ToolCallAttributes.TOOL_CALL_FUNCTION_NAME, "function.name", function.get("name") or ""),
        (ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON, "function.arguments", function.get("arguments") or ""),
    ):
        yield f"{standard}.{standard_name}", value
        yield from _masked_alias(config, f"{standard}.{standard_name}", f"{alias}.{alias_name}", value)
    yield f"{alias}.type", tool_call.get("type") or "function"


class _ChatCompletionResponseAttributesExtractor:
    """Extract span attributes from MiniMax chat completion response."""

    def __init__(self, config: Any = None) -> None:
        self._config = config

    def get_attributes(
        self,
        response: Optional[Dict[str, Any]],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from response."""
        if response is None:
            return

        # Token usage
        usage = response.get("usage", {})
        if usage:
            if "prompt_tokens" in usage:
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, usage["prompt_tokens"]
            if "completion_tokens" in usage:
                yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, usage["completion_tokens"]
            if "total_tokens" in usage:
                yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, usage["total_tokens"]

        # Model info
        if "model" in response:
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, response["model"]

        # Response ID
        if "id" in response:
            yield "minimax.response_id", response["id"]

    def get_extra_attributes(
        self,
        response: Optional[Dict[str, Any]],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes including output."""
        if response is None:
            return

        choices = response.get("choices", [])

        for i, choice in enumerate(choices):
            message = choice.get("message", {})

            # Role
            role = message.get("role", "assistant")
            yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{i}.{MessageAttributes.MESSAGE_ROLE}", role

            # Content
            content = message.get("content", "")
            if content:
                yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{i}.{MessageAttributes.MESSAGE_CONTENT}", content

            # Tool calls
            tool_calls = message.get("tool_calls", [])
            if tool_calls:
                yield "minimax.tool_calls_count", len(tool_calls)
                for j, tc in enumerate(tool_calls[:10]):  # Limit
                    yield from _tool_call_attributes(self._config, i, j, tc)

            # Finish reason
            finish_reason = choice.get("finish_reason", "")
            if finish_reason:
                yield "minimax.finish_reason", finish_reason

            # Logprobs
            if "logprobs" in choice and choice["logprobs"]:
                yield "minimax.has_logprobs", True

        # Primary output
        if choices:
            first_choice = choices[0]
            message = first_choice.get("message", {})
            content = message.get("content", "")
            if content:
                yield SpanAttributes.OUTPUT_VALUE, content


class _StreamingChatCompletionResponseExtractor:
    """Extract attributes from streaming MiniMax response chunks."""

    def __init__(self, config: Any = None):
        self._config = config
        self._content_parts = []
        self._tool_calls = {}
        self._finish_reason = None
        self._usage = {}
        self._model = None
        self._response_id = None

    def process_chunk(self, chunk: Dict[str, Any]) -> None:
        """Process a single streaming chunk."""
        if "id" in chunk and not self._response_id:
            self._response_id = chunk["id"]

        if "model" in chunk and not self._model:
            self._model = chunk["model"]

        # Handle usage in final chunk. SDK chunks dumped with model_dump() carry
        # usage=None on every other chunk, which must not erase the real usage.
        if chunk.get("usage"):
            self._usage = chunk["usage"]

        # model_dump() also sets absent fields to None (delta.tool_calls,
        # function.arguments, ...), so treat None like a missing field.
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}

            # Content
            if delta.get("content"):
                self._content_parts.append(delta["content"])

            # Tool calls
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index")
                idx = 0 if idx is None else idx
                if idx not in self._tool_calls:
                    self._tool_calls[idx] = {
                        "id": tc.get("id") or "",
                        "type": tc.get("type") or "function",
                        "function": {"name": "", "arguments": ""}
                    }
                if tc.get("id"):
                    self._tool_calls[idx]["id"] = tc["id"]
                function = tc.get("function") or {}
                if function.get("name"):
                    self._tool_calls[idx]["function"]["name"] = function["name"]
                if function.get("arguments"):
                    self._tool_calls[idx]["function"]["arguments"] += function["arguments"]

            # Finish reason
            if choice.get("finish_reason"):
                self._finish_reason = choice["finish_reason"]

    def get_attributes(self) -> Iterator[Tuple[str, AttributeValue]]:
        """Get attributes from accumulated stream data."""
        # Token usage
        if self._usage:
            if "prompt_tokens" in self._usage:
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, self._usage["prompt_tokens"]
            if "completion_tokens" in self._usage:
                yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, self._usage["completion_tokens"]
            if "total_tokens" in self._usage:
                yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, self._usage["total_tokens"]

        if self._model:
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, self._model

        if self._response_id:
            yield "minimax.response_id", self._response_id

    def get_extra_attributes(
        self, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Get extra attributes from accumulated stream."""
        content = "".join(self._content_parts)

        # Output message
        yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_ROLE}", "assistant"
        if content:
            yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_CONTENT}", content
            yield SpanAttributes.OUTPUT_VALUE, content

        # Tool calls
        if self._tool_calls:
            yield "minimax.tool_calls_count", len(self._tool_calls)
            for idx, tc in self._tool_calls.items():
                yield from _tool_call_attributes(self._config, 0, idx, tc)

        # Finish reason
        if self._finish_reason:
            yield "minimax.finish_reason", self._finish_reason
