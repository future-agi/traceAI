import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, fields as dataclass_fields
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, Flag, IntFlag
from json import JSONEncoder
from pathlib import PurePath
from types import ModuleType
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Iterator,
    List,
    Literal,
    Optional,
    Tuple,
    Union,
)
from uuid import UUID

from opentelemetry.util.types import AttributeValue
from typing_extensions import TypeGuard

from fi_instrumentation.fi_types import (
    DocumentAttributes,
    EmbeddingAttributes,
    ImageAttributes,
    MessageAttributes,
    MessageContentAttributes,
    FiLLMProviderValues,
    FiLLMSystemValues,
    FiMimeTypeValues,
    FiSpanKindValues,
    RerankerAttributes,
    SpanAttributes,
    ToolAttributes,
    ToolCallAttributes,
)

from ._types import (
    Document,
    Embedding,
    Message,
    FiLLMProvider,
    FiLLMSystem,
    FiMimeType,
    FiSpanKind,
    TokenCount,
    Tool,
)
from ._writable import key_name, unused
from .helpers import safe_json_dumps

pydantic: Optional[ModuleType]
try:
    import pydantic  # try to import without adding a dependency
except ImportError:
    pydantic = None

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

# A class of the application has one of these when it does not write a repr of its own.
_PLAIN_REPRS = frozenset(
    cls.__repr__
    for cls in (
        str, int, float, bool, type(None), Enum, Flag, IntFlag,
        date, datetime, time, timedelta, UUID, Decimal, PurePath,
    )
)
_SET_REPRS = frozenset({set.__repr__, frozenset.__repr__})
_CONTAINER_REPRS = frozenset({tuple.__repr__, frozenset.__repr__})


def get_reranker_attributes(
    *,
    query: Optional[str] = None,
    model_name: Optional[str] = None,
    input_documents: Optional[List[Document]] = None,
    output_documents: Optional[List[Document]] = None,
    top_k: Optional[int] = None,
) -> Dict[str, AttributeValue]:
    attributes: Dict[str, AttributeValue] = {}
    if query is not None:
        attributes[RERANKER_QUERY] = query
    if model_name is not None:
        attributes[RERANKER_MODEL_NAME] = model_name
    if top_k is not None:
        attributes[RERANKER_TOP_K] = top_k
    if isinstance(input_documents, list):
        for index, document in enumerate(input_documents):
            attributes.update(
                _document_attributes(
                    document=document,
                    document_index=index,
                    key_prefix=RERANKER_INPUT_DOCUMENTS,
                )
            )
    if isinstance(output_documents, list):
        for index, document in enumerate(output_documents):
            attributes.update(
                _document_attributes(
                    document=document,
                    document_index=index,
                    key_prefix=RERANKER_OUTPUT_DOCUMENTS,
                )
            )
    return attributes


def get_retriever_attributes(*, documents: List[Document]) -> Dict[str, AttributeValue]:
    attributes: Dict[str, AttributeValue] = {}
    if not isinstance(documents, list):
        return attributes
    for index, document in enumerate(documents):
        attributes.update(
            _document_attributes(
                document=document,
                document_index=index,
                key_prefix=RETRIEVAL_DOCUMENTS,
            )
        )
    return attributes


def _document_attributes(
    *,
    document: Document,
    document_index: int,
    key_prefix: str,
) -> Iterator[Tuple[str, AttributeValue]]:
    if not isinstance(document, dict):
        return
    if (content := document.get("content")) is not None:
        yield f"{key_prefix}.{document_index}.{DOCUMENT_CONTENT}", content
    if (document_id := document.get("id")) is not None:
        yield f"{key_prefix}.{document_index}.{DOCUMENT_ID}", document_id
    if (metadata := document.get("metadata")) is not None:
        key = f"{key_prefix}.{document_index}.{DOCUMENT_METADATA}"
        serialized_metadata: str
        if isinstance(metadata, str):
            serialized_metadata = metadata
        else:
            serialized_metadata = safe_json_dumps(metadata)
        yield key, serialized_metadata
    if (score := document.get("score")) is not None:
        yield f"{key_prefix}.{document_index}.{DOCUMENT_SCORE}", score


def get_embedding_attributes(
    *,
    model_name: Optional[str] = None,
    embeddings: Optional[List[Embedding]] = None,
) -> Dict[str, AttributeValue]:
    attributes: Dict[str, AttributeValue] = {}
    if model_name is not None:
        attributes[EMBEDDING_MODEL_NAME] = model_name
    if isinstance(embeddings, list):
        for index, embedding in enumerate(embeddings):
            if (text := embedding.get("text")) is not None:
                key = f"{EMBEDDING_EMBEDDINGS}.{index}.{EMBEDDING_TEXT}"
                attributes[key] = text
            if (vector := embedding.get("vector")) is not None:
                key = f"{EMBEDDING_EMBEDDINGS}.{index}.{EMBEDDING_VECTOR}"
                attributes[key] = vector
    return attributes


def get_context_attributes(
    *,
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    metadata: Optional[Union[str, Dict[str, Any]]] = None,
    tags: Optional[List[str]] = None,
) -> Dict[str, AttributeValue]:
    attributes: Dict[str, AttributeValue] = {}
    if session_id is not None:
        attributes.update(get_session_attributes(session_id=session_id))
    if user_id is not None:
        attributes.update(get_user_id_attributes(user_id=user_id))
    if metadata is not None:
        attributes.update(get_metadata_attributes(metadata=metadata))
    if tags is not None:
        attributes.update(get_tag_attributes(tags=tags))
    return attributes


def get_session_attributes(*, session_id: str) -> Dict[str, AttributeValue]:
    return {
        SESSION_ID: session_id,
        GEN_AI_CONVERSATION_ID: session_id,
    }


def get_tag_attributes(*, tags: List[str]) -> Dict[str, AttributeValue]:
    return {TAG_TAGS: tags}


def get_metadata_attributes(*, metadata: Union[str, Dict[str, Any]]) -> Dict[str, AttributeValue]:
    serialized_metadata: str
    if isinstance(metadata, str):
        serialized_metadata = metadata
    else:
        serialized_metadata = safe_json_dumps(metadata)
    return {METADATA: serialized_metadata}


def get_user_id_attributes(*, user_id: str) -> Dict[str, AttributeValue]:
    return {USER_ID: user_id}


def get_span_kind_attributes(kind: "FiSpanKind", /) -> Dict[str, AttributeValue]:
    normalized_kind = _normalize_fi_span_kind(kind)
    return {
        GEN_AI_SPAN_KIND: normalized_kind.value,
    }


def get_input_attributes(
    value: Any,
    *,
    mime_type: Optional[FiMimeType] = None,
) -> Dict[str, AttributeValue]:
    normalized_mime_type: Optional[FiMimeTypeValues] = None
    if mime_type is not None:
        normalized_mime_type = _normalize_mime_type(mime_type)
    if normalized_mime_type is FiMimeTypeValues.TEXT:
        value = str(value)
    elif normalized_mime_type is FiMimeTypeValues.JSON:
        if not isinstance(value, str):
            value = _json_serialize(value)
    else:
        value, normalized_mime_type = _infer_serialized_io_value_and_mime_type(value)
    attributes = {
        INPUT_VALUE: value,
    }
    if normalized_mime_type is not None:
        attributes[INPUT_MIME_TYPE] = normalized_mime_type.value
    return attributes


def get_output_attributes(
    value: Any,
    *,
    mime_type: Optional[FiMimeType] = None,
) -> Dict[str, AttributeValue]:
    normalized_mime_type: Optional[FiMimeTypeValues] = None
    if mime_type is not None:
        normalized_mime_type = _normalize_mime_type(mime_type)
    if normalized_mime_type is FiMimeTypeValues.TEXT:
        value = str(value)
    elif normalized_mime_type is FiMimeTypeValues.JSON:
        if not isinstance(value, str):
            value = _json_serialize(value)
    else:
        value, normalized_mime_type = _infer_serialized_io_value_and_mime_type(value)
    attributes = {
        OUTPUT_VALUE: value,
    }
    if normalized_mime_type is not None:
        attributes[OUTPUT_MIME_TYPE] = normalized_mime_type.value
    return attributes


def _safe_str(obj: Any) -> str:
    try:
        return str(obj)
    except Exception:
        return f"<unprintable {type(obj).__name__}>"


def _infer_serialized_io_value_and_mime_type(
    value: Any,
) -> Tuple[Any, Optional[FiMimeTypeValues]]:
    if isinstance(value, (str, bool, int, float)):
        return str(value), FiMimeTypeValues.TEXT
    if isinstance(value, (Sequence, Mapping, set, frozenset)):
        return _json_serialize(value), FiMimeTypeValues.JSON
    if _is_dataclass_instance(value):
        return _json_serialize(value), FiMimeTypeValues.JSON
    if pydantic is not None and isinstance(value, pydantic.BaseModel):
        return _json_serialize(value), FiMimeTypeValues.JSON
    return _safe_str(value), FiMimeTypeValues.TEXT


class IOValueJSONEncoder(JSONEncoder):
    def default(self, obj: Any) -> Any:
        try:
            if _is_dataclass_instance(obj):
                return asdict(obj)
            if pydantic is not None and isinstance(obj, pydantic.BaseModel):
                return obj.model_dump()
            if isinstance(obj, datetime):
                return obj.isoformat()
            if isinstance(obj, (set, frozenset)):
                return _set_value(obj)
            return super().default(obj)
        except Exception:
            return _safe_str(obj)


def _set_value(obj: Any) -> Any:
    """A set as a list. A set class with a text of its own is written with that text."""
    cls = type(obj)
    if cls.__repr__ not in _SET_REPRS or cls.__str__ is not object.__str__:
        return _safe_str(obj)
    return [_set_item(item) for item in list(obj)]


def _set_item(item: Any) -> Any:
    """An item of a set: a plain value as it is, any other object as its repr.

    That is what the text of a set shows. A class decides with its repr what is shown of an
    object there, so neither its str() nor its fields take the place of the repr.
    """
    try:
        written_by = type(item).__repr__
        if written_by in _PLAIN_REPRS:
            return item
        if written_by in _CONTAINER_REPRS or (
            # The repr that namedtuple() makes, not one of the application.
            isinstance(item, tuple)
            and getattr(written_by, "__module__", None) == "collections"
        ):
            return [_set_item(part) for part in item]
        return repr(item)
    except Exception:
        return f"<unprintable {type(item).__name__}>"


def _coerce_json_keys(obj: Any, _seen: Optional[set] = None) -> Any:
    if _seen is None:
        _seen = set()
    if isinstance(obj, Mapping):
        obj_id = id(obj)
        if obj_id in _seen:
            return "<circular reference>"
        _seen.add(obj_id)
        try:
            entries: Dict[Any, Any] = {}
            numbers: Dict[Any, int] = {}
            for k, v in obj.items():
                name = k if isinstance(k, (str, int, float, bool)) or k is None else key_name(k, _safe_str)
                entries[unused(name, entries, numbers)] = _coerce_json_keys(v, _seen)
            return entries
        finally:
            _seen.discard(obj_id)
    if isinstance(obj, (set, frozenset)):
        return _set_value(obj)
    if isinstance(obj, (list, tuple)):
        obj_id = id(obj)
        if obj_id in _seen:
            return "<circular reference>"
        _seen.add(obj_id)
        try:
            return [_coerce_json_keys(item, _seen) for item in obj]
        finally:
            _seen.discard(obj_id)
    if _is_dataclass_instance(obj):
        obj_id = id(obj)
        if obj_id in _seen:
            return "<circular reference>"
        _seen.add(obj_id)
        try:
            return {
                f.name: _coerce_json_keys(getattr(obj, f.name), _seen)
                for f in dataclass_fields(obj)
            }
        except Exception:
            return _safe_str(obj)
        finally:
            _seen.discard(obj_id)
    if pydantic is not None and isinstance(obj, pydantic.BaseModel):
        obj_id = id(obj)
        if obj_id in _seen:
            return "<circular reference>"
        _seen.add(obj_id)
        try:
            return {
                name: _coerce_json_keys(getattr(obj, name), _seen)
                for name, field in type(obj).model_fields.items()
                if field.exclude is not True  # as model_dump()
            }
        except Exception:
            return _safe_str(obj)
        finally:
            _seen.discard(obj_id)
    return obj


def _json_serialize(obj: Any, **kwargs: Any) -> str:
    """
    Safely JSON dumps input and handles special types such as dataclasses,
    pydantic models, non-string dict keys, and circular references without
    raising into the host application.
    """
    try:
        return json.dumps(
            obj,
            cls=IOValueJSONEncoder,
            ensure_ascii=False,
        )
    except Exception:
        try:
            return json.dumps(
                _coerce_json_keys(obj),
                cls=IOValueJSONEncoder,
                ensure_ascii=False,
            )
        except Exception:  # such as a value that is nested too deep
            return safe_json_dumps(obj)


def get_tool_attributes(
    *,
    name: str,
    description: Optional[str] = None,
    parameters: Union[str, Dict[str, Any]],
    tool_call_id: Optional[str] = None,
) -> Dict[str, AttributeValue]:
    if isinstance(parameters, str):
        parameters_json = parameters
    elif isinstance(parameters, Mapping):
        parameters_json = _json_serialize(parameters)
    else:
        raise ValueError(f"Invalid parameters type: {type(parameters)}")
    attributes: Dict[str, AttributeValue] = {
        GEN_AI_TOOL_NAME: name,
        TOOL_PARAMETERS: parameters_json,
    }
    if description is not None:
        attributes[GEN_AI_TOOL_DESCRIPTION] = description
    if isinstance(tool_call_id, str) and tool_call_id:
        attributes[GEN_AI_TOOL_CALL_ID] = tool_call_id
    return attributes


def _normalize_mime_type(mime_type: FiMimeType) -> FiMimeTypeValues:
    if isinstance(mime_type, FiMimeTypeValues):
        return mime_type
    try:
        return FiMimeTypeValues(mime_type)
    except ValueError:
        raise ValueError(f"Invalid mime type: {mime_type}")


def _normalize_fi_span_kind(
    kind: "FiSpanKind",
) -> FiSpanKindValues:
    if isinstance(kind, FiSpanKindValues):
        return kind
    if not kind.islower():
        raise ValueError("kind must be lowercase if provided as a string")
    try:
        return FiSpanKindValues(kind.upper())
    except ValueError:
        raise ValueError(f"Invalid FI span kind: {kind}")


def _is_dataclass_instance(obj: Any) -> TypeGuard["DataclassInstance"]:
    """
    dataclasses.is_dataclass return true for both dataclass types and instances.
    This function returns true only for instances.

    See https://github.com/python/cpython/blob/05d12eecbde1ace39826320cadf8e673d709b229/Lib/dataclasses.py#L1391
    """
    cls = type(obj)
    return hasattr(cls, "__dataclass_fields__")


def get_llm_attributes(
    *,
    provider: Optional[FiLLMProvider] = None,
    system: Optional[FiLLMSystem] = None,
    model_name: Optional[str] = None,
    invocation_parameters: Optional[Union[str, Dict[str, Any]]] = None,
    input_messages: Optional["Sequence[Message]"] = None,
    output_messages: Optional["Sequence[Message]"] = None,
    token_count: Optional[TokenCount] = None,
    tools: Optional["Sequence[Tool]"] = None,
) -> Dict[str, AttributeValue]:
    return {
        **get_llm_provider_attributes(provider),
        **get_llm_system_attributes(system),
        **get_llm_model_name_attributes(model_name),
        **get_llm_invocation_parameter_attributes(invocation_parameters),
        **get_llm_input_message_attributes(input_messages),
        **get_llm_output_message_attributes(output_messages),
        **get_llm_token_count_attributes(token_count),
        **get_llm_tool_attributes(tools),
    }


def get_llm_provider_attributes(
    provider: Optional[FiLLMProvider],
) -> "Mapping[str, AttributeValue]":
    if isinstance(provider, FiLLMProviderValues):
        return {GEN_AI_PROVIDER_NAME: provider.value}
    if isinstance(provider, str):
        return {GEN_AI_PROVIDER_NAME: provider.lower()}
    return {}


def get_llm_system_attributes(
    system: Optional[FiLLMSystem],
) -> "Mapping[str, AttributeValue]":
    if isinstance(system, FiLLMSystemValues):
        return {GEN_AI_PROVIDER_NAME: system.value}
    if isinstance(system, str):
        return {GEN_AI_PROVIDER_NAME: system.lower()}
    return {}


def get_llm_model_name_attributes(
    model_name: Optional[str],
) -> "Mapping[str, AttributeValue]":
    if isinstance(model_name, str):
        return {GEN_AI_REQUEST_MODEL: model_name}
    return {}


def get_llm_invocation_parameter_attributes(
    invocation_parameters: Optional[Union[str, Dict[str, Any]]],
) -> "Mapping[str, AttributeValue]":
    if isinstance(invocation_parameters, str):
        return {GEN_AI_REQUEST_PARAMETERS: invocation_parameters}
    elif isinstance(invocation_parameters, Dict):
        return {GEN_AI_REQUEST_PARAMETERS: _json_serialize(invocation_parameters)}
    return {}


def get_llm_input_message_attributes(
    messages: Optional["Sequence[Message]"],
) -> "Mapping[str, AttributeValue]":
    return {
        **dict(_llm_messages_attributes(messages, "input")),
    }


def get_llm_output_message_attributes(
    messages: Optional["Sequence[Message]"],
) -> "Mapping[str, AttributeValue]":
    return {
        **dict(_llm_messages_attributes(messages, "output")),
    }


def _llm_messages_attributes(
    messages: Optional["Sequence[Message]"],
    message_type: Literal["input", "output"],
) -> Iterator[Tuple[str, AttributeValue]]:
    base_key = GEN_AI_INPUT_MESSAGES if message_type == "input" else GEN_AI_OUTPUT_MESSAGES
    if not isinstance(messages, Sequence):
        return
    for message_index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        if (role := message.get("role")) is not None:
            yield f"{base_key}.{message_index}.{MESSAGE_ROLE}", role
        if (content := message.get("content")) is not None:
            yield f"{base_key}.{message_index}.{MESSAGE_CONTENT}", content
        if isinstance(contents := message.get("contents"), Sequence):
            for content_block_index, content_block in enumerate(contents):
                if not isinstance(content_block, dict):
                    continue
                if (type := content_block.get("type")) is not None:
                    yield (
                        f"{base_key}.{message_index}.{MESSAGE_CONTENTS}.{content_block_index}.{MESSAGE_CONTENT_TYPE}",
                        type,
                    )
                    if isinstance(text := content_block.get("text"), str):
                        yield (
                            f"{base_key}.{message_index}.{MESSAGE_CONTENTS}.{content_block_index}.{MESSAGE_CONTENT_TEXT}",
                            text,
                        )
                if isinstance(image := content_block.get("image"), dict):
                    if isinstance(url := image.get("url"), str):
                        yield (
                            f"{base_key}.{message_index}.{MESSAGE_CONTENTS}.{content_block_index}.{MESSAGE_CONTENT_IMAGE}.{IMAGE_URL}",
                            url,
                        )
        if isinstance(tool_call_id := message.get("tool_call_id"), str):
            yield f"{base_key}.{message_index}.{MESSAGE_TOOL_CALL_ID}", tool_call_id
        if isinstance(tool_calls := message.get("tool_calls"), Sequence):
            for tool_call_index, tool_call in enumerate(tool_calls):
                if not isinstance(tool_call, dict):
                    continue
                if (tool_call_id := tool_call.get("id")) is not None:
                    yield (
                        f"{base_key}.{message_index}.{MESSAGE_TOOL_CALLS}.{tool_call_index}.{TOOL_CALL_ID}",
                        tool_call_id,
                    )
                if (function := tool_call.get("function")) is not None:
                    if isinstance(function, dict):
                        if isinstance(function_name := function.get("name"), str):
                            yield (
                                f"{base_key}.{message_index}.{MESSAGE_TOOL_CALLS}.{tool_call_index}.{TOOL_CALL_FUNCTION_NAME}",
                                function_name,
                            )
                        if isinstance(function_arguments := function.get("arguments"), str):
                            yield (
                                f"{base_key}.{message_index}.{MESSAGE_TOOL_CALLS}.{tool_call_index}.{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
                                function_arguments,
                            )
                        elif isinstance(function_arguments, dict):
                            yield (
                                f"{base_key}.{message_index}.{MESSAGE_TOOL_CALLS}.{tool_call_index}.{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
                                _json_serialize(function_arguments),
                            )


def get_llm_token_count_attributes(
    token_count: Optional[TokenCount],
) -> "Mapping[str, AttributeValue]":
    attributes: Dict[str, AttributeValue] = {}
    if isinstance(token_count, dict):
        if (prompt := token_count.get("prompt")) is not None:
            attributes[GEN_AI_USAGE_INPUT_TOKENS] = prompt
        if (completion := token_count.get("completion")) is not None:
            attributes[GEN_AI_USAGE_OUTPUT_TOKENS] = completion
        if (total := token_count.get("total")) is not None:
            attributes[GEN_AI_USAGE_TOTAL_TOKENS] = total
        if (prompt_details := token_count.get("prompt_details")) is not None:
            if isinstance(prompt_details, dict):
                if (cache_write := prompt_details.get("cache_write")) is not None:
                    attributes[GEN_AI_USAGE_INPUT_TOKENS_CACHE_WRITE] = cache_write
                if (cache_read := prompt_details.get("cache_read")) is not None:
                    attributes[GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ] = cache_read
                if (audio := prompt_details.get("audio")) is not None:
                    attributes[GEN_AI_USAGE_INPUT_TOKENS_AUDIO] = audio
    return attributes


def get_llm_tool_attributes(
    tools: Optional["Sequence[Tool]"],
) -> "Mapping[str, AttributeValue]":
    attributes: Dict[str, AttributeValue] = {}
    if not isinstance(tools, Sequence):
        return {}
    for tool_index, tool in enumerate(tools):
        if not isinstance(tool, dict):
            continue
        if isinstance(tool_json_schema := tool.get("json_schema"), str):
            attributes[f"{GEN_AI_TOOL_DEFINITIONS}.{tool_index}.{TOOL_JSON_SCHEMA}"] = tool_json_schema
        elif isinstance(tool_json_schema, dict):
            attributes[f"{GEN_AI_TOOL_DEFINITIONS}.{tool_index}.{TOOL_JSON_SCHEMA}"] = _json_serialize(
                tool_json_schema
            )
    return attributes


# document attributes
DOCUMENT_CONTENT = DocumentAttributes.DOCUMENT_CONTENT
DOCUMENT_ID = DocumentAttributes.DOCUMENT_ID
DOCUMENT_METADATA = DocumentAttributes.DOCUMENT_METADATA
DOCUMENT_SCORE = DocumentAttributes.DOCUMENT_SCORE

# embedding attributes
EMBEDDING_TEXT = EmbeddingAttributes.EMBEDDING_TEXT
EMBEDDING_VECTOR = EmbeddingAttributes.EMBEDDING_VECTOR

# image attributes
IMAGE_URL = ImageAttributes.IMAGE_URL

# message attributes
MESSAGE_CONTENT = MessageAttributes.MESSAGE_CONTENT
MESSAGE_CONTENTS = MessageAttributes.MESSAGE_CONTENTS
MESSAGE_ROLE = MessageAttributes.MESSAGE_ROLE
MESSAGE_TOOL_CALL_ID = MessageAttributes.MESSAGE_TOOL_CALL_ID
MESSAGE_TOOL_CALLS = MessageAttributes.MESSAGE_TOOL_CALLS

# message content attributes
MESSAGE_CONTENT_IMAGE = MessageContentAttributes.MESSAGE_CONTENT_IMAGE
MESSAGE_CONTENT_TEXT = MessageContentAttributes.MESSAGE_CONTENT_TEXT
MESSAGE_CONTENT_TYPE = MessageContentAttributes.MESSAGE_CONTENT_TYPE

# reranker attributes
RERANKER_INPUT_DOCUMENTS = RerankerAttributes.RERANKER_INPUT_DOCUMENTS
RERANKER_MODEL_NAME = RerankerAttributes.RERANKER_MODEL_NAME
RERANKER_OUTPUT_DOCUMENTS = RerankerAttributes.RERANKER_OUTPUT_DOCUMENTS
RERANKER_QUERY = RerankerAttributes.RERANKER_QUERY
RERANKER_TOP_K = RerankerAttributes.RERANKER_TOP_K

# span attributes
EMBEDDING_EMBEDDINGS = SpanAttributes.EMBEDDING_EMBEDDINGS
EMBEDDING_MODEL_NAME = SpanAttributes.EMBEDDING_MODEL_NAME
INPUT_MIME_TYPE = SpanAttributes.INPUT_MIME_TYPE
INPUT_VALUE = SpanAttributes.INPUT_VALUE
GEN_AI_INPUT_MESSAGES = SpanAttributes.GEN_AI_INPUT_MESSAGES
GEN_AI_OUTPUT_MESSAGES = SpanAttributes.GEN_AI_OUTPUT_MESSAGES
GEN_AI_REQUEST_PARAMETERS = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
GEN_AI_REQUEST_MODEL = SpanAttributes.GEN_AI_REQUEST_MODEL
GEN_AI_PROVIDER_NAME = SpanAttributes.GEN_AI_PROVIDER_NAME
GEN_AI_PROVIDER_NAME = SpanAttributes.GEN_AI_PROVIDER_NAME
GEN_AI_USAGE_OUTPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS
GEN_AI_USAGE_INPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS
GEN_AI_USAGE_INPUT_TOKENS_AUDIO = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_AUDIO
GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ
GEN_AI_USAGE_INPUT_TOKENS_CACHE_WRITE = (
    SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_CACHE_WRITE
)
GEN_AI_USAGE_TOTAL_TOKENS = SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS
GEN_AI_TOOL_DEFINITIONS = SpanAttributes.GEN_AI_TOOL_DEFINITIONS
METADATA = SpanAttributes.METADATA
GEN_AI_SPAN_KIND = SpanAttributes.GEN_AI_SPAN_KIND
OUTPUT_MIME_TYPE = SpanAttributes.OUTPUT_MIME_TYPE
OUTPUT_VALUE = SpanAttributes.OUTPUT_VALUE
RETRIEVAL_DOCUMENTS = SpanAttributes.RETRIEVAL_DOCUMENTS
SESSION_ID = SpanAttributes.SESSION_ID
GEN_AI_CONVERSATION_ID = SpanAttributes.GEN_AI_CONVERSATION_ID
TAG_TAGS = SpanAttributes.TAG_TAGS
GEN_AI_TOOL_DESCRIPTION = SpanAttributes.GEN_AI_TOOL_DESCRIPTION
GEN_AI_TOOL_NAME = SpanAttributes.GEN_AI_TOOL_NAME
GEN_AI_TOOL_CALL_ID = SpanAttributes.GEN_AI_TOOL_CALL_ID
TOOL_PARAMETERS = SpanAttributes.TOOL_PARAMETERS
USER_ID = SpanAttributes.USER_ID

# tool attributes
TOOL_JSON_SCHEMA = ToolAttributes.TOOL_JSON_SCHEMA

# tool call attributes
TOOL_CALL_FUNCTION_ARGUMENTS_JSON = ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON
TOOL_CALL_FUNCTION_NAME = ToolCallAttributes.TOOL_CALL_FUNCTION_NAME
TOOL_CALL_ID = ToolCallAttributes.TOOL_CALL_ID
