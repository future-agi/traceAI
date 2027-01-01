import logging
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple

from fi_instrumentation import TraceConfig, safe_json_dumps
from fi_instrumentation.fi_types import (
    EmbeddingAttributes,
    RerankerAttributes,
    SpanAttributes,
)
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry.util.types import AttributeValue

from traceai_cohere._content import (
    MAX_DOCUMENTS,
    _document_attributes,
    _hide_input_content,
    _hide_output_content,
)
from traceai_cohere._utils import (
    _message_attributes,
    _output_hidden,
    _response_side,
)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


def _without_citation_inputs(citations: Any) -> Any:
    """Remove source payloads, retaining generated citation text and references."""
    if not isinstance(citations, list):
        return citations
    result = []
    for citation in citations:
        if isinstance(citation, dict) and isinstance(citation.get("sources"), list):
            citation = dict(citation)
            citation["sources"] = [
                {
                    key: value
                    for key, value in source.items()
                    if key not in ("document", "tool_output")
                }
                if isinstance(source, dict)
                else source
                for source in citation["sources"]
            ]
        result.append(citation)
    return result


def _without_input_echoes(response: Dict[str, Any]) -> Dict[str, Any]:
    """Keep only response-side fields and strip citation source payloads."""
    result = _response_side(response)
    if "citations" in result:
        result["citations"] = _without_citation_inputs(result["citations"])
    message = result.get("message")
    if isinstance(message, dict) and "citations" in message:
        result["message"] = {
            **message,
            "citations": _without_citation_inputs(message["citations"]),
        }
    return result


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

        # v1 reports meta; v2 reports usage. Prefer actual tokens over billed
        # units, and compute the total from the same source (including zeroes).
        usage = response.get("usage") or response.get("meta") or {}
        # Cache reads are a subset of prompt usage, not additional tokens and
        # not billed units. Keep numeric usage independent of content privacy.
        if usage.get("cached_tokens") is not None:
            yield (
                SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ,
                usage["cached_tokens"],
            )
        tokens = usage.get("tokens") or usage.get("billed_units") or {}
        for field, attribute in (
            ("input_tokens", SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS),
            ("output_tokens", SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS),
        ):
            if tokens.get(field) is not None:
                yield attribute, tokens[field]
        if any(
            tokens.get(field) is not None for field in ("input_tokens", "output_tokens")
        ):
            yield (
                SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS,
                (tokens.get("input_tokens") or 0) + (tokens.get("output_tokens") or 0),
            )

    def get_extra_attributes(
        self,
        response: Optional[Dict[str, Any]],
        request_parameters: Mapping[str, Any],
        is_streaming: bool = False,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes."""
        if response is None:
            return

        message = response.get("message")
        if isinstance(message, dict):
            message = dict(message)
            content = message.get("content")
            if isinstance(content, list):
                message["content"] = "".join(
                    block.get("text") or ""
                    for block in content
                    if isinstance(block, dict)
                )
        else:
            message = {
                "role": "assistant",
                "content": response.get("text"),
                "tool_calls": response.get("tool_calls"),
            }
        emitted_message = (
            {k: v for k, v in message.items() if k != "tool_calls"}
            if _output_hidden(self._config)
            else message
        )
        yield from _message_attributes(
            emitted_message, f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0"
        )
        if message.get("tool_calls"):
            tool_calls = message["tool_calls"]
            yield "cohere.tool_calls_count", len(tool_calls)
            if not _output_hidden(self._config):
                for i, tc in enumerate(tool_calls[:5]):
                    if isinstance(tc, dict):
                        fn = tc.get("function") or {}
                        name = fn.get("name", tc.get("name", ""))
                        params = fn.get("arguments", tc.get("parameters", {}))
                        yield f"cohere.tool_calls.{i}.name", name
                        yield f"cohere.tool_calls.{i}.parameters", (
                            params if isinstance(params, str) else safe_json_dumps(params)
                        )
        citations = message.get("citations") or response.get("citations")
        if citations:
            yield "cohere.citations_count", len(citations)

        # Finish reason
        if "finish_reason" in response:
            yield "cohere.finish_reason", response.get("finish_reason", "")

        # Full responses duplicate message content (including history and tool
        # payloads). Do not export that copy when selective content is hidden.
        if self._config.hide_output_messages or self._config.hide_output_text:
            yield SpanAttributes.OUTPUT_VALUE, REDACTED_VALUE
            return
        # v1 echoes history/documents/search results; v2 citation sources echo
        # documents and tool results. Input privacy applies to those copies,
        # not to the generated answer. Never mutate the caller's response.
        if (
            self._config.hide_inputs
            or self._config.hide_input_messages
            or self._config.hide_input_text
            or self._config.hide_input_images
        ):
            response = _without_input_echoes(response)
        # Native message-end errors are data, not raised exceptions. Mask their
        # telemetry copy before JSON serialization, never the caller's event.
        if "error" in response:
            response = dict(response)
            error = self._config.mask("error.message", response.pop("error"))
            if error is not None:
                response["error"] = error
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
        meta = response.get("meta") or {}
        if "billed_units" in meta:
            billed = meta["billed_units"] or {}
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

        # Typed embeddings (v1 optional, v2 required) group vectors by encoding.
        embeddings = response.get("embeddings") or []
        if isinstance(embeddings, Mapping):
            embeddings = next(
                (
                    embeddings[key]
                    for key in ("float", "float_", "int8", "uint8", "binary", "ubinary")
                    if embeddings.get(key)
                ),
                next((vectors for vectors in embeddings.values() if vectors), []),
            )
        count = len(embeddings)
        yield "cohere.embeddings_count", count
        if count and isinstance(embeddings[0], list):
            yield "cohere.embedding_dimensions", len(embeddings[0])
            yield (
                f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.0.{EmbeddingAttributes.EMBEDDING_VECTOR}",
                safe_json_dumps(embeddings[0][:10]),
            )
        yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps({"embeddings_count": count})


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
        meta = response.get("meta") or {}
        if "billed_units" in meta:
            billed = meta["billed_units"] or {}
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

        # Output documents are also copies of input content. Apply both
        # directions explicitly for the declared core floor.
        capture_documents = not (
            _hide_input_content(self._config) or _hide_output_content(self._config)
        )
        documents = request_parameters.get("documents")
        replayable = isinstance(documents, (list, tuple))
        scores = []
        hide_output = _output_hidden(self._config)
        for i, result in enumerate(results[:MAX_DOCUMENTS]):
            index = result.get("index")
            score = result.get("relevance_score", 0.0)
            if not hide_output:
                scores.append(score)
                if index is not None:
                    yield f"cohere.rerank.{i}.index", index
                yield f"cohere.rerank.{i}.relevance_score", score
            if capture_documents:
                document = None
                if replayable:
                    # Reject negative, bool, non-integer and out-of-range indices;
                    # never fabricate an input association from result position.
                    if type(index) is int and 0 <= index < len(documents):
                        document = documents[index]
                else:
                    document = result.get("document")
                if document is not None:
                    yield from _document_attributes(
                        document, f"{RerankerAttributes.RERANKER_OUTPUT_DOCUMENTS}.{i}"
                    )

        if scores:
            yield "cohere.rerank.scores", safe_json_dumps(scores)
        if not hide_output and len(results) > MAX_DOCUMENTS:
            yield "cohere.rerank.output_documents_truncated", True

        # Canonical fields above hold the bounded document copy. Omit echoed
        # documents from raw JSON so neither privacy nor the cap can be bypassed.
        # Copy telemetry only; leave the actual SDK response untouched.
        response = dict(response)
        response["results"] = [
            {key: value for key, value in result.items() if key != "document"}
            for result in results[:MAX_DOCUMENTS]
        ]
        yield SpanAttributes.OUTPUT_VALUE, safe_json_dumps(response)
