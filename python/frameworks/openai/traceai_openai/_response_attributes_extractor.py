from __future__ import annotations

import base64
import logging
from importlib import import_module

from types import ModuleType
from typing import (
    TYPE_CHECKING,
    Any,
    Iterable,
    Iterator,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Type,
)

from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import (
    EmbeddingAttributes,
    MessageAttributes,
    MessageContentAttributes,
    SpanAttributes,
    ToolCallAttributes,
)
from opentelemetry.util.types import AttributeValue
from traceai_openai._attributes._responses_api import _ResponsesApiAttributes
from traceai_openai._attributes._response_extensions import response_extension_attributes
from traceai_openai._deepseek import _output_alias, deepseek_attributes
from traceai_openai._utils import _get_openai_version, _get_texts

if TYPE_CHECKING:
    from openai.types import Completion, CreateEmbeddingResponse
    from openai.types.chat import ChatCompletion
    from openai.types.images_response import ImagesResponse
    from openai.types.responses.response import Response

__all__ = ("_ResponseAttributesExtractor",)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


try:
    _NUMPY: Optional[ModuleType] = import_module("numpy")
except ImportError:
    _NUMPY = None


class _ResponseAttributesExtractor:
    __slots__ = (
        "_openai",
        "_config",
        "_chat_completion_type",
        "_completion_type",
        "_create_embedding_response_type",
        "_images_response_type",
        "_responses_type",
        "_transcription_types",
        "_transcription_done_type",
        "_provider",
    )

    def __init__(self, openai: ModuleType, config: Optional[TraceConfig] = None,
                 provider: Optional[str] = None) -> None:
        self._provider = provider
        self._openai = openai
        self._config = config if config is not None else TraceConfig()
        self._chat_completion_type: Type["ChatCompletion"] = (
            openai.types.chat.ChatCompletion
        )
        self._completion_type: Type["Completion"] = openai.types.Completion
        self._responses_type: Type["Response"] = openai.types.responses.response.Response
        self._create_embedding_response_type: Type["CreateEmbeddingResponse"] = (
            openai.types.CreateEmbeddingResponse
        )
        self._images_response_type: Type["ImagesResponse"] = (
            openai.types.images_response.ImagesResponse
        )
        # Newer SDKs load audio lazily; diarized responses are absent at the floor.
        audio = import_module("openai.types.audio")
        self._transcription_types = tuple(
            response_type
            for name in ("Transcription", "TranscriptionVerbose", "TranscriptionDiarized")
            if isinstance(response_type := getattr(audio, name, None), type)
        )
        self._transcription_done_type = audio.TranscriptionTextDoneEvent

    def is_transcription_type(self, cast_to: type) -> bool:
        return cast_to in self._transcription_types

    def get_attributes_from_response(
        self,
        response: Any,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        if self._provider == "deepseek":
            yield from deepseek_attributes(response, self._config)
        if isinstance(response, self._chat_completion_type):
            yield from self._get_attributes_from_chat_completion(
                completion=response,
                request_parameters=request_parameters,
            )
        elif isinstance(response, self._responses_type):
            yield from self._get_attributes_from_responses_response(
                response=response,
                request_parameters=request_parameters,
            )
        elif isinstance(response, self._create_embedding_response_type):
            yield from self._get_attributes_from_create_embedding_response(
                response=response,
                request_parameters=request_parameters,
            )
        elif isinstance(response, self._completion_type):
            yield from self._get_attributes_from_completion(
                completion=response,
                request_parameters=request_parameters,
            )
        elif isinstance(response, self._images_response_type):
            yield from self._get_attributes_from_image_generation(
                data=response.data,
                request_parameters=request_parameters,
            )
        elif isinstance(response, (*self._transcription_types, self._transcription_done_type)):
            yield from self._get_attributes_from_transcription(response)
        else:
            yield from ()

    def _get_attributes_from_transcription(
        self, response: Any,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        usage = getattr(response, "usage", None)
        # The floor SDK preserves new usage fields as dict extras, whereas newer
        # SDKs deserialize them into typed models. Duration-based billing is not
        # token usage; do not estimate tokens from seconds or transcript text.
        def field(name: str) -> Any:
            return usage.get(name) if isinstance(usage, Mapping) else getattr(usage, name, None)

        if field("type") != "tokens":
            return
        for name, attribute in (
            ("input_tokens", SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS),
            ("output_tokens", SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS),
            ("total_tokens", SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS),
        ):
            value = field(name)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                yield attribute, value

    def _get_attributes_from_responses_response(
        self,
        response: Response,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        for key, value in _ResponsesApiAttributes._get_attributes_from_response(response):
            if (
                self._provider == "deepseek"
                and key.startswith(f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.")
                and not key.endswith(f".{MessageAttributes.MESSAGE_ROLE}")
            ):
                # Tool arguments and reasoning are output text too; older cores
                # only recognize the standard message.content privacy key.
                yield from _output_alias(self._config, key, value)
            else:
                yield key, value
        yield from response_extension_attributes(response, self._config)

    def _get_attributes_from_chat_completion(
        self,
        completion: "ChatCompletion",
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/chat/chat_completion.py#L40  # noqa: E501
        if model := getattr(completion, "model", None):
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model
        if usage := getattr(completion, "usage", None):
            yield from self._get_attributes_from_completion_usage(usage)

        if (choices := getattr(completion, "choices", None)) and isinstance(
            choices, Iterable
        ):
            for choice in choices:
                if (index := getattr(choice, "index", None)) is None:
                    continue
                if message := getattr(choice, "message", None):
                    for key, value in self._get_attributes_from_chat_completion_message(
                        message
                    ):
                        attribute = f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{key}"
                        if self._provider == "deepseek" and key != MessageAttributes.MESSAGE_ROLE:
                            yield from _output_alias(self._config, attribute, value)
                        else:
                            yield attribute, value

    def _get_attributes_from_completion(
        self,
        completion: "Completion",
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/completion.py#L13  # noqa: E501
        if model := getattr(completion, "model", None):
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model
        if usage := getattr(completion, "usage", None):
            yield from self._get_attributes_from_completion_usage(usage)
        if model_prompt := request_parameters.get("prompt"):
            # FIXME: this step should move to request attributes extractor if decoding is not necessary.# noqa: E501
            # prompt: Required[Union[str, List[str], List[int], List[List[int]], None]]
            # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/completion_create_params.py#L38
            # FIXME: tokens (List[int], List[List[int]]) can't be decoded reliably because model
            # names are not reliable (across OpenAI and Azure).
            if prompts := list(_get_texts(model_prompt, model)):
                yield SpanAttributes.GEN_AI_PROMPTS, prompts

    def _get_attributes_from_create_embedding_response(
        self,
        response: "CreateEmbeddingResponse",
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/create_embedding_response.py#L20  # noqa: E501
        if usage := getattr(response, "usage", None):
            yield from self._get_attributes_from_embedding_usage(usage)
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/embedding_create_params.py#L23  # noqa: E501
        if model := getattr(response, "model"):
            yield f"{SpanAttributes.EMBEDDING_MODEL_NAME}", model
            # Also the span's model, so trace views and cost lookup see it.
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model
        if (data := getattr(response, "data", None)) and isinstance(data, Iterable):
            for position, embedding in enumerate(data):
                # Some OpenAI-compatible servers (e.g. Gemini's) omit `index`;
                # fall back to the item's position instead of dropping it.
                index = getattr(embedding, "index", None)
                if index is None:
                    index = position
                if not (self._config.hide_outputs or self._config.hide_embedding_vectors):
                    for key, value in self._get_attributes_from_embedding(embedding):
                        yield f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.{index}.{key}", value

        # Embedding text is input too; older fi-core releases only mask input.value.
        if self._config.hide_inputs:
            return
        embedding_input = request_parameters.get("input")
        for index, text in enumerate(_get_texts(embedding_input, model)):
            # FIXME: this step should move to request attributes extractor if decoding is not necessary.# noqa: E501
            # input: Required[Union[str, List[str], List[int], List[List[int]]]]
            # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/embedding_create_params.py#L12
            # FIXME: tokens (List[int], List[List[int]]) can't be decoded reliably because model
            # names are not reliable (across OpenAI and Azure).
            yield (
                (
                    f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.{index}."
                    f"{EmbeddingAttributes.EMBEDDING_TEXT}"
                ),
                text,
            )

    def _get_attributes_from_embedding(
        self,
        embedding: object,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # openai.types.Embedding
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/embedding.py#L11  # noqa: E501
        if not (_vector := getattr(embedding, "embedding", None)):
            return
        if (
            isinstance(_vector, Sequence)
            and len(_vector)
            and isinstance(_vector[0], float)
        ):
            vector = list(_vector)
            yield f"{EmbeddingAttributes.EMBEDDING_VECTOR}", vector
        elif isinstance(_vector, str) and _vector and _NUMPY:
            # FIXME: this step should be removed if decoding is not necessary.
            try:
                # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/resources/embeddings.py#L100  # noqa: E501
                vector = _NUMPY.frombuffer(
                    base64.b64decode(_vector), dtype="float32"
                ).tolist()
            except Exception:
                logger.exception("Failed to decode embedding")
                pass
            else:
                yield f"{EmbeddingAttributes.EMBEDDING_VECTOR}", vector

    def _get_attributes_from_chat_completion_message(
        self,
        message: object,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # openai.types.chat.ChatCompletionMessage
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/chat/chat_completion_message.py#L25  # noqa: E501
        if role := getattr(message, "role", None):
            yield MessageAttributes.MESSAGE_ROLE, role
        if content := getattr(message, "content", None):
            yield MessageAttributes.MESSAGE_CONTENT, content
        if audio := getattr(message, "audio", None):
            # Handle audio attributes
            yield f"{MessageAttributes.MESSAGE_CONTENT}.0.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}", "audio"
            if audio_data := getattr(audio, "data", None):
                yield f"{MessageAttributes.MESSAGE_CONTENT}.0.{MessageContentAttributes.MESSAGE_CONTENT_AUDIO}", audio_data
            if transcript := getattr(audio, "transcript", None):
                yield f"{MessageAttributes.MESSAGE_CONTENT}.0.{MessageContentAttributes.MESSAGE_AUDIO_TRANSCRIPT}", transcript
        if function_call := getattr(message, "function_call", None):
            # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/chat/chat_completion_message.py#L12  # noqa: E501
            if name := getattr(function_call, "name", None):
                yield MessageAttributes.MESSAGE_FUNCTION_CALL_NAME, name
            if arguments := getattr(function_call, "arguments", None):
                yield MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON, arguments
        if (
            _get_openai_version() >= (1, 1, 0)
            and (tool_calls := getattr(message, "tool_calls", None))
            and isinstance(tool_calls, Iterable)
        ):
            # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/chat/chat_completion_message_tool_call.py#L23  # noqa: E501
            for index, tool_call in enumerate(tool_calls):
                if (tool_call_id := getattr(tool_call, "id", None)) is not None:
                    # https://github.com/openai/openai-python/blob/891e1c17b7fecbae34d1915ba90c15ddece807f9/src/openai/types/chat/chat_completion_message_tool_call.py#L24
                    yield (
                        f"{MessageAttributes.MESSAGE_TOOL_CALLS}.{index}."
                        f"{ToolCallAttributes.TOOL_CALL_ID}",
                        tool_call_id,
                    )
                if function := getattr(tool_call, "function", None):
                    # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/chat/chat_completion_message_tool_call.py#L10  # noqa: E501
                    if name := getattr(function, "name", None):
                        yield (
                            (
                                f"{MessageAttributes.MESSAGE_TOOL_CALLS}.{index}."
                                f"{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}"
                            ),
                            name,
                        )
                    if arguments := getattr(function, "arguments", None):
                        yield (
                            f"{MessageAttributes.MESSAGE_TOOL_CALLS}.{index}."
                            f"{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
                            arguments,
                        )

    def _get_attributes_from_completion_usage(
        self,
        usage: object,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # openai.types.CompletionUsage
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/completion_usage.py#L8  # noqa: E501
        if (total_tokens := getattr(usage, "total_tokens", None)) is not None:
            yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, total_tokens
        if (prompt_tokens := getattr(usage, "prompt_tokens", None)) is not None:
            yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, prompt_tokens
        if (completion_tokens := getattr(usage, "completion_tokens", None)) is not None:
            yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS, completion_tokens
        prompt_details = getattr(usage, "prompt_tokens_details", None)
        if (cached_tokens := getattr(prompt_details, "cached_tokens", None)) is not None:
            yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ, cached_tokens
        completion_details = getattr(usage, "completion_tokens_details", None)
        if (reasoning_tokens := getattr(completion_details, "reasoning_tokens", None)) is not None:
            yield SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS_REASONING, reasoning_tokens

    def _get_attributes_from_embedding_usage(
        self,
        usage: object,
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # openai.types.create_embedding_response.Usage
        # See https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/types/create_embedding_response.py#L12  # noqa: E501
        if (total_tokens := getattr(usage, "total_tokens", None)) is not None:
            yield SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS, total_tokens
        if (prompt_tokens := getattr(usage, "prompt_tokens", None)) is not None:
            yield SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS, prompt_tokens

    def _get_attributes_from_image_generation(
        self,
        data: Iterable[object],
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        
        if model := request_parameters.get("model"):
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model

        for index, obj in enumerate(data):
            yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{MessageAttributes.MESSAGE_ROLE}", "assistant"
            if image := getattr(obj, "url", None):
                yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{MessageAttributes.MESSAGE_CONTENT}.0.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}", "image"
                yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{MessageAttributes.MESSAGE_CONTENT}.0.{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}", image
            elif b64_json := getattr(obj, "b64_json", None):
                yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{MessageAttributes.MESSAGE_CONTENT}.0.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}", "image"
                yield f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.{index}.{MessageAttributes.MESSAGE_CONTENT}.0.{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}", b64_json
