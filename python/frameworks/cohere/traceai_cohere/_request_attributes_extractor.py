import logging
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple

from fi_instrumentation import TraceConfig, safe_json_dumps
from fi_instrumentation.fi_types import (
    EmbeddingAttributes,
    FiMimeTypeValues,
    FiSpanKindValues,
    ImageAttributes,
    MessageAttributes,
    MessageContentAttributes,
    RerankerAttributes,
    SpanAttributes,
    ToolAttributes,
)
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry.util.types import AttributeValue

from traceai_cohere._content import MAX_DOCUMENTS, _document_attributes, _hide_input_content
from traceai_cohere._objects import (
    BLOCK_FIELDS,
    IMAGE_FIELDS,
    MESSAGE_FIELDS,
    is_a,
    is_open_model,
    loaded,
    plain,
    request_fields,
    request_value,
    tool_calls,
)
from traceai_cohere._utils import _message_attributes

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _ChatRequestAttributesExtractor:
    """Extract span attributes from Cohere chat request."""

    def __init__(self, config: Optional[TraceConfig] = None) -> None:
        self._config = config if config is not None else TraceConfig()

    def _object_text(self, text: str) -> str:
        # The text of an object does not say whether it holds an image.
        return REDACTED_VALUE if self._config.hide_input_images else text

    def _mask_message_images(self, message: Any, index: int) -> Any:
        # Both input.value and message.content serialize entire content blocks.
        # Apply the core's image mask before either copy loses its semantic keys.
        # Copy only telemetry data: never redact the request sent to Cohere.
        message = loaded(message)
        in_model = is_open_model(message)
        message = request_fields(message, MESSAGE_FIELDS)
        if not is_a(message, dict):
            return self._object_text(message)
        message = dict(message)
        content = message.get("content")
        if is_a(content, list, tuple):
            blocks = [self._mask_block(item, index, position) for position, item in enumerate(list(content))]
            message["content"] = [block for block in blocks if block is not None]
        elif is_a(content, dict):
            message["content"] = self._mask_block(content, index, 0)
        elif content is not None and not is_a(content, str):
            message["content"] = self._object_text(plain(content, in_model))
        if message.get("tool_calls") is not None:
            message["tool_calls"] = tool_calls(message["tool_calls"])
        return plain(message, in_model)

    def _mask_block(self, item: Any, index: int, block_index: int) -> Any:
        """One part of a message, or ``None`` for an image that is left out."""
        block = request_fields(item, BLOCK_FIELDS)
        if not is_a(block, dict):
            return self._object_text(block)
        if plain(block.get("type")) == "image_url":
            image = request_fields(block.get("image_url"), IMAGE_FIELDS)
            if not is_a(image, dict):
                image = {"url": image}
            key = (
                f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{index}."
                f"{MessageAttributes.MESSAGE_CONTENTS}.{block_index}."
                f"{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}."
                f"{ImageAttributes.IMAGE_URL}"
            )
            url = self._config.mask(key, plain(image.get("url")))
            if url is None:
                return None
            block = {**block, "image_url": {**image, "url": url}}
        return plain(block, is_open_model(item))

    def get_attributes_from_request(
        self, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from request."""
        yield SpanAttributes.GEN_AI_SPAN_KIND, FiSpanKindValues.LLM.value
        yield SpanAttributes.GEN_AI_PROVIDER_NAME, "cohere"

        model = request_parameters.get("model", "command-r-plus")
        yield SpanAttributes.GEN_AI_REQUEST_MODEL, model

        yield SpanAttributes.INPUT_MIME_TYPE, FiMimeTypeValues.JSON.value
        yield SpanAttributes.OUTPUT_MIME_TYPE, FiMimeTypeValues.JSON.value

        # Invocation parameters
        invocation_params = self._extract_invocation_parameters(request_parameters)
        if invocation_params:
            yield (
                SpanAttributes.GEN_AI_REQUEST_PARAMETERS,
                safe_json_dumps(invocation_params),
            )

    def get_extra_attributes_from_request(
        self, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes including messages and parameters."""
        # Build the full prompt in order so preamble and chat_history keep distinct
        # indices. Canonical input-message keys also honor FI_HIDE_INPUTS.
        messages = []
        if request_parameters.get("preamble"):
            messages.append(
                {"role": "system", "message": request_parameters["preamble"]}
            )
        messages.extend(request_parameters.get("chat_history") or [])
        if "message" in request_parameters:
            message = request_parameters.get("message", "")
            messages.append({"role": "user", "message": message})
            if not (self._config.hide_input_messages or self._config.hide_input_text):
                yield SpanAttributes.INPUT_VALUE, message

        if "messages" in request_parameters:
            messages = [
                self._mask_message_images(message, i)
                for i, message in enumerate(request_parameters.get("messages") or [])
            ]
            # Raw JSON is a second copy of message content. Omit it under
            # selective content privacy; canonical fields retain safe metadata.
            if not (self._config.hide_input_messages or self._config.hide_input_text):
                yield SpanAttributes.INPUT_VALUE, safe_json_dumps(messages)
        for i, msg in enumerate(messages):
            yield from _message_attributes(
                msg, f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{i}"
            )

        # Documents for RAG
        if "documents" in request_parameters:
            docs = request_parameters.get("documents") or []
            yield "cohere.documents_count", len(docs)

        # Tools
        if "tools" in request_parameters:
            tools = request_parameters.get("tools") or []
            if isinstance(tools, (list, tuple)):
                yield "cohere.tools_count", len(tools)
                # Schemas are input/invocation content, even on core 1.2.2.
                if not (
                    _hide_input_content(self._config)
                    or self._config.hide_llm_invocation_parameters
                ):
                    for i, tool in enumerate(tools):
                        yield (
                            f"{SpanAttributes.GEN_AI_TOOL_DEFINITIONS}.{i}."
                            f"{ToolAttributes.TOOL_JSON_SCHEMA}",
                            safe_json_dumps(request_value(tool)),
                        )

    def _extract_invocation_parameters(
        self, request_parameters: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """Extract model invocation parameters."""
        params = {}
        param_keys = [
            "temperature",
            "max_tokens",
            "k",
            "p",
            "stop_sequences",
            "frequency_penalty",
            "presence_penalty",
            "seed",
        ]
        for key in param_keys:
            if key in request_parameters:
                params[key] = request_parameters[key]
        return params


class _EmbedRequestAttributesExtractor:
    """Extract span attributes from Cohere embed request."""

    def __init__(self, config: Optional[TraceConfig] = None) -> None:
        self._config = config if config is not None else TraceConfig()

    def get_attributes_from_request(
        self, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from request."""
        yield SpanAttributes.GEN_AI_SPAN_KIND, FiSpanKindValues.EMBEDDING.value
        yield SpanAttributes.GEN_AI_PROVIDER_NAME, "cohere"

        model = request_parameters.get("model", "embed-english-v3.0")
        yield SpanAttributes.EMBEDDING_MODEL_NAME, model

        yield SpanAttributes.INPUT_MIME_TYPE, FiMimeTypeValues.JSON.value
        yield SpanAttributes.OUTPUT_MIME_TYPE, FiMimeTypeValues.JSON.value

        # Input type
        if "input_type" in request_parameters:
            yield "cohere.input_type", request_parameters.get("input_type", "")

        # Embedding types
        if "embedding_types" in request_parameters:
            yield (
                "cohere.embedding_types",
                safe_json_dumps(request_parameters.get("embedding_types")),
            )

    def get_extra_attributes_from_request(
        self, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes."""
        texts = request_parameters.get("texts")
        images = request_parameters.get("images")
        inputs = request_parameters.get("inputs")

        # Cohere v2 accepts image-only requests and, in newer SDKs, inputs
        # containing both text and image components. Never serialize input
        # objects here: they may contain private image data URIs.
        plain_text_count = len(texts) if isinstance(texts, (list, tuple)) else 0
        plain_image_count = len(images) if isinstance(images, (list, tuple)) else 0
        mixed_count = len(inputs) if isinstance(inputs, (list, tuple)) else 0
        text_count = plain_text_count
        image_count = plain_image_count
        for item in inputs if isinstance(inputs, (list, tuple)) else ():
            fields = request_fields(item, ("content",))
            content = fields.get("content") if is_a(fields, dict) else None
            for block in list(content) if is_a(content, list, tuple) else ():
                part = request_fields(block, ("type",))
                modality = plain(part.get("type")) if is_a(part, dict) else None
                if modality == "text":
                    text_count += 1
                elif modality == "image_url":
                    image_count += 1

        if texts is not None or text_count:
            yield "cohere.texts_count", text_count
        if images is not None or image_count:
            yield "cohere.images_count", image_count
        if images is not None or inputs is not None:
            # Mixed items each produce one embedding even with two components.
            input_count = plain_text_count + plain_image_count + mixed_count
            yield "cohere.inputs_count", input_count
            yield SpanAttributes.INPUT_VALUE, safe_json_dumps(
                {
                    "texts_count": text_count,
                    "images_count": image_count,
                    "inputs_count": input_count,
                }
            )
        elif _hide_input_content(self._config):
            # Guard both raw and canonical copies before export: core 1.2.2
            # does not mask embedding.text under the selective input flags.
            yield SpanAttributes.INPUT_VALUE, REDACTED_VALUE
        elif isinstance(texts, (list, tuple)):
            yield SpanAttributes.INPUT_VALUE, safe_json_dumps(plain(list(texts[:5])))  # Limit
            for i, text in enumerate(texts[:5]):
                if isinstance(text, str):
                    yield (
                        f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.{i}."
                        f"{EmbeddingAttributes.EMBEDDING_TEXT}",
                        text,
                    )
        elif isinstance(texts, str):
            yield SpanAttributes.INPUT_VALUE, texts


class _RerankRequestAttributesExtractor:
    """Extract span attributes from Cohere rerank request."""

    def __init__(self, config: Optional[TraceConfig] = None) -> None:
        self._config = config if config is not None else TraceConfig()

    def get_attributes_from_request(
        self, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract primary attributes from request."""
        yield SpanAttributes.GEN_AI_SPAN_KIND, FiSpanKindValues.RERANKER.value
        yield SpanAttributes.GEN_AI_PROVIDER_NAME, "cohere"

        model = request_parameters.get("model", "rerank-english-v3.0")
        yield RerankerAttributes.RERANKER_MODEL_NAME, model

        yield SpanAttributes.INPUT_MIME_TYPE, FiMimeTypeValues.JSON.value
        yield SpanAttributes.OUTPUT_MIME_TYPE, FiMimeTypeValues.JSON.value

        # Top N
        if "top_n" in request_parameters:
            yield RerankerAttributes.RERANKER_TOP_K, request_parameters.get("top_n", 0)

    def get_extra_attributes_from_request(
        self, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        """Extract extra attributes."""
        query = request_parameters.get("query", "")
        # These aliases are not covered by older core mask tables.
        if _hide_input_content(self._config):
            query = REDACTED_VALUE
        masked_query = self._config.mask(SpanAttributes.INPUT_VALUE, query)
        if masked_query is not None:
            yield RerankerAttributes.RERANKER_QUERY, masked_query
        yield SpanAttributes.INPUT_VALUE, query

        documents = request_parameters.get("documents")
        # Never drain a one-shot iterable before the SDK receives it.
        if not isinstance(documents, (list, tuple)):
            return
        yield "cohere.documents_count", len(documents)
        if _hide_input_content(self._config):
            return
        if len(documents) > MAX_DOCUMENTS:
            yield "cohere.rerank.input_documents_truncated", True
        for i, document in enumerate(documents[:MAX_DOCUMENTS]):
            yield from _document_attributes(
                document, f"{RerankerAttributes.RERANKER_INPUT_DOCUMENTS}.{i}"
            )
