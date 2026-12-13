import logging
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple

from fi_instrumentation import TraceConfig, safe_json_dumps
from fi_instrumentation.fi_types import (
    EmbeddingAttributes,
    MessageAttributes,
    SpanAttributes,
)
from opentelemetry.util.types import AttributeValue

from traceai_cohere._utils import _output_hidden, _to_dict

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _ChatResponseAttributesExtractor:
    """Extract span attributes from Cohere chat response."""

    def __init__(self, config: Optional[TraceConfig] = None) -> None:
        self._config = config if config is not None else TraceConfig()

    def get_attributes(
        self,
        response: Optional[Dict[str, Any]],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from response."""
        if response is None:
            return

        # Token counts from meta
        meta = response.get("meta") or {}
        if "billed_units" in meta:
            billed = meta["billed_units"] or {}
            if "input_tokens" in billed:
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, billed["input_tokens"]
            if "output_tokens" in billed:
                yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, billed["output_tokens"]

            total = (billed.get("input_tokens") or 0) + (billed.get("output_tokens") or 0)
            if total:
                yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, total

        if "tokens" in meta:
            tokens = meta["tokens"] or {}
            if "input_tokens" in tokens:
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, tokens["input_tokens"]
            if "output_tokens" in tokens:
                yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, tokens["output_tokens"]

    def get_extra_attributes(
        self,
        response: Optional[Dict[str, Any]],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes including output."""
        if response is None:
            return

        # Text response
        if "text" in response:
            text = response.get("text", "")
            yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_ROLE}", "assistant"
            yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_CONTENT}", text
            yield SpanAttributes.OUTPUT_VALUE, text

        # Tool calls. The model-generated tool names and parameters are output
        # content under provider-prefixed keys that the core mask does not
        # know, so they are left out here whenever any output hide setting is
        # on. Every chat path (sync, async, sync stream, async stream) uses
        # this extractor. The count carries no content and is kept.
        if "tool_calls" in response and response["tool_calls"]:
            tool_calls = response["tool_calls"]
            yield "cohere.tool_calls_count", len(tool_calls)
            if not _output_hidden(self._config):
                for i, tc in enumerate(tool_calls[:5]):  # Limit
                    tc = _to_dict(tc)
                    yield f"cohere.tool_calls.{i}.name", tc.get("name", "")
                    yield f"cohere.tool_calls.{i}.parameters", safe_json_dumps(tc.get("parameters", {}))

        # Citations
        if "citations" in response and response["citations"]:
            yield "cohere.citations_count", len(response["citations"])

        # Finish reason
        if "finish_reason" in response:
            yield "cohere.finish_reason", response.get("finish_reason", "")

        # Raw response
        yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response)


class _EmbedResponseAttributesExtractor:
    """Extract span attributes from Cohere embed response."""

    def get_attributes(
        self,
        response: Optional[Dict[str, Any]],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from response."""
        if response is None:
            return

        # Token count from meta
        meta = response.get("meta", {})
        if "billed_units" in meta:
            billed = meta["billed_units"]
            if "input_tokens" in billed:
                yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, billed["input_tokens"]

    def get_extra_attributes(
        self,
        response: Optional[Dict[str, Any]],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes."""
        if response is None:
            return

        # Embeddings
        embeddings = response.get("embeddings", [])
        if isinstance(embeddings, Mapping):
            # Typed responses use float/float_ depending on SDK version.
            # Prefer floats when multiple representations are present; count
            # vectors, not the number of representation keys in the mapping.
            embeddings = next(
                (embeddings[key] for key in ("float", "float_", "int8", "uint8", "binary", "ubinary")
                 if embeddings.get(key) is not None),
                [],
            )
        if embeddings:
            yield "cohere.embeddings_count", len(embeddings)
            # First embedding info
            if len(embeddings) > 0 and isinstance(embeddings[0], list):
                yield "cohere.embedding_dimensions", len(embeddings[0])
                yield f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.0.{EmbeddingAttributes.EMBEDDING_VECTOR}", safe_json_dumps(embeddings[0][:10])

        yield SpanAttributes.OUTPUT_VALUE, f"[{len(embeddings)} embeddings]"
        yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps({"embeddings_count": len(embeddings)})


class _RerankResponseAttributesExtractor:
    """Extract span attributes from Cohere rerank response."""

    def __init__(self, config: Optional[TraceConfig] = None) -> None:
        self._config = config if config is not None else TraceConfig()

    def get_attributes(
        self,
        response: Optional[Dict[str, Any]],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from response."""
        if response is None:
            return

        # Token count from meta
        meta = response.get("meta", {})
        if "billed_units" in meta:
            billed = meta["billed_units"]
            if "search_units" in billed:
                yield "cohere.search_units", billed["search_units"]

    def get_extra_attributes(
        self,
        response: Optional[Dict[str, Any]],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes."""
        if response is None:
            return

        # Results
        results = response.get("results", [])
        yield "cohere.results_count", len(results)

        # Result indexes and relevance scores. These are response content under
        # provider-prefixed keys that the core mask does not know, so they are
        # left out whenever any output hide setting is on, matching how
        # output.value is handled. Sync and async rerank both use this
        # extractor. The result count carries no content and is kept.
        if not _output_hidden(self._config):
            scores = []
            for i, result in enumerate(results[:10]):  # Limit to 10
                index = result.get("index", i)
                score = result.get("relevance_score", 0.0)
                scores.append(score)
                yield f"cohere.rerank.{i}.index", index
                yield f"cohere.rerank.{i}.relevance_score", score

            if scores:
                yield "cohere.rerank.scores", safe_json_dumps(scores)

        yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps([{"index": r.get("index"), "score": r.get("relevance_score")} for r in results[:5]])
        yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response)
