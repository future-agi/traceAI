import os
import weakref
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, field, fields
from types import TracebackType
from typing import Any, Callable, ClassVar, Dict, Mapping, Optional, Tuple, Type, Union, get_args

from fi_instrumentation.fi_types import (
    EmbeddingAttributes,
    ImageAttributes,
    MessageAttributes,
    MessageContentAttributes,
    SpanAttributes,
)
from opentelemetry.context import (
    _SUPPRESS_INSTRUMENTATION_KEY,
    attach,
    detach,
    set_value,
)
from opentelemetry.util.types import AttributeValue

from ._chat_input import ChatInput, mask_chat_input
from ._errors import is_error_detail_key
from ._id_marker import redact_secrets_in_identifier
from ._image_cap import _normalize_image_cap, cap_base64_images
from ._message_images import without_images
from .logging import logger
from ._request_credentials import without_request_credentials
from .pii_redaction import (
    key_carries_free_text,
    redact_pii_in_value,
    redact_secrets_in_value,
)
from ._request_parameters import without_prompts


_SUPPRESSION_TOKENS: ContextVar[tuple] = ContextVar("fi_suppression_tokens", default=())


class suppress_tracing:
    """
    Context manager to pause OpenTelemetry instrumentation.

    Examples:
        with suppress_tracing():
            # No tracing will occur within this block
            ...
    """

    def __init__(self) -> None:
        pass

    def __enter__(self) -> "suppress_tracing":
        token = attach(set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
        _SUPPRESSION_TOKENS.set((*_SUPPRESSION_TOKENS.get(), token))
        return self

    async def __aenter__(self) -> "suppress_tracing":
        return self.__enter__()

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        tokens = _SUPPRESSION_TOKENS.get()
        if not tokens:
            return
        _SUPPRESSION_TOKENS.set(tokens[:-1])
        detach(tokens[-1])

    async def __aexit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_value: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> None:
        self.__exit__(exc_type, exc_value, traceback)


FI_HIDE_LLM_INVOCATION_PARAMETERS = "FI_HIDE_LLM_INVOCATION_PARAMETERS"
FI_HIDE_INPUTS = "FI_HIDE_INPUTS"
# Hides input value & messages
FI_HIDE_OUTPUTS = "FI_HIDE_OUTPUTS"
# Hides output value & messages
FI_HIDE_INPUT_MESSAGES = "FI_HIDE_INPUT_MESSAGES"
# Hides all input messages
FI_HIDE_OUTPUT_MESSAGES = "FI_HIDE_OUTPUT_MESSAGES"
# Hides all output messages
FI_HIDE_INPUT_IMAGES = "FI_HIDE_INPUT_IMAGES"
# Hides images from input messages
FI_HIDE_INPUT_TEXT = "FI_HIDE_INPUT_TEXT"
# Hides text from input messages
FI_HIDE_OUTPUT_TEXT = "FI_HIDE_OUTPUT_TEXT"
# Hides text from output messages
FI_HIDE_EMBEDDING_VECTORS = "FI_HIDE_EMBEDDING_VECTORS"
# Hides embedding vectors
FI_BASE64_IMAGE_MAX_LENGTH = "FI_BASE64_IMAGE_MAX_LENGTH"
# Limits characters of a base64 encoding of an image
FI_PII_REDACTION = "FI_PII_REDACTION"
# Enables regex-based PII redaction on attribute values
FI_SECRET_REDACTION = "FI_SECRET_REDACTION"
# Enables default-on redaction of API keys, tokens, private keys, and Bearer credentials
FI_HIDE_ERROR_DETAILS = "FI_HIDE_ERROR_DETAILS"
# Hides error messages, stacktraces and the ERROR status description.
# Unset: on when any input/output hide flag is on.
REDACTED_VALUE = "__REDACTED__"

# Besides input.value: the raw request body and the prompt template's values.
# ``gen_ai.prompt.template.variables`` is what the context helper writes.
_HIDDEN_WITH_INPUTS = frozenset(
    {
        SpanAttributes.RAW_INPUT,
        SpanAttributes.LLM_PROMPT_TEMPLATE_VARIABLES,
        SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VARIABLES,
    }
)
# Raw request and response objects: recorded only while no hide setting is on.
_RAW_PAYLOAD_KEYS = (SpanAttributes.RAW_INPUT, SpanAttributes.RAW_OUTPUT)
# Known serialized and flattened content fields, including their descendants.
# Keep identifiers such as model names and token counts available.
_INPUT_CONTENT_PREFIXES = (
    SpanAttributes.GEN_AI_SYSTEM_INSTRUCTIONS,
    SpanAttributes.GEN_AI_REQUEST_PARAMETERS,
    SpanAttributes.GEN_AI_REQUEST_STOP_SEQUENCES,
    SpanAttributes.GEN_AI_AGENT_DESCRIPTION,
    SpanAttributes.GEN_AI_IMAGE_PROMPT,
    SpanAttributes.GEN_AI_IMAGE_NEGATIVE_PROMPT,
    SpanAttributes.INPUT_IMAGES,
    SpanAttributes.GEN_AI_PROMPTS,
    SpanAttributes.GEN_AI_TOOL_DEFINITIONS,
    SpanAttributes.GEN_AI_TOOL_DESCRIPTION,
    SpanAttributes.GEN_AI_TOOL_CALL_ARGUMENTS,
    SpanAttributes.TOOL_PARAMETERS,
    "tool_call.function.arguments",
    "message.function_call_arguments_json",
    SpanAttributes.GEN_AI_COMPUTER_USE_TEXT,
    SpanAttributes.GEN_AI_COMPUTER_USE_ELEMENT_SELECTOR,
    "tool.json_schema",
    SpanAttributes.GEN_AI_RETRIEVAL_QUERY,
    SpanAttributes.GEN_AI_RERANKER_QUERY,
    SpanAttributes.GEN_AI_RERANKER_INPUT_DOCUMENTS,
    "reranker.query",
    "reranker.input_documents",
)
# The user's text in calls that have no chat messages: hidden with every input setting that
# hides text, as input.value is. TypeScript: INPUT_TEXT_PREFIXES in maskingRules.ts.
_INPUT_TEXT_PREFIXES = (
    SpanAttributes.GEN_AI_PROMPTS,
    SpanAttributes.GEN_AI_SYSTEM_INSTRUCTIONS,
    SpanAttributes.GEN_AI_RETRIEVAL_QUERY,
    SpanAttributes.GEN_AI_RERANKER_QUERY,
    SpanAttributes.GEN_AI_RERANKER_INPUT_DOCUMENTS,
    "reranker.query",
    "reranker.input_documents",
    SpanAttributes.GEN_AI_IMAGE_PROMPT,
    SpanAttributes.GEN_AI_IMAGE_NEGATIVE_PROMPT,
)
_OUTPUT_CONTENT_PREFIXES = (
    SpanAttributes.GEN_AI_TOOL_CALL_RESULT,
    SpanAttributes.GEN_AI_IMAGE_REVISED_PROMPT,
    SpanAttributes.GEN_AI_IMAGE_OUTPUT_URLS,
    SpanAttributes.GEN_AI_GUARDRAIL_MODIFIED_OUTPUT,
    SpanAttributes.GEN_AI_EVALUATION_EXPLANATION,
    SpanAttributes.GEN_AI_COMPUTER_USE_RESULT,
    SpanAttributes.RETRIEVAL_DOCUMENTS,
    SpanAttributes.GEN_AI_RETRIEVAL_DOCUMENTS,
    SpanAttributes.GEN_AI_RERANKER_OUTPUT_DOCUMENTS,
    "reranker.output_documents",
)

# These public fields do not encode a direction and may contain either side.
_MIXED_CONTENT_PREFIXES = (
    SpanAttributes.GEN_AI_VOICE_TRANSCRIPT,
    SpanAttributes.GEN_AI_VOICE_RECORDING_URL,
    SpanAttributes.GEN_AI_VOICE_RECORDING_STEREO_URL,
    SpanAttributes.GEN_AI_VOICE_RECORDING_CUSTOMER_URL,
    SpanAttributes.GEN_AI_VOICE_RECORDING_ASSISTANT_URL,
    SpanAttributes.GEN_AI_AUDIO_URL,
    SpanAttributes.GEN_AI_AUDIO_TRANSCRIPT,
    SpanAttributes.GEN_AI_COMPUTER_USE_SCREENSHOT,
    SpanAttributes.GEN_AI_COMPUTER_USE_CURRENT_URL,
)


def _has_content_prefix(key: str, prefixes: tuple) -> bool:
    return any(key == prefix or key.startswith(prefix + ".") for prefix in prefixes)


def _is_embedding_text_key(key: str) -> bool:
    # embedding.embeddings.<index>.embedding.text: the text that was embedded.
    return key.startswith(SpanAttributes.EMBEDDING_EMBEDDINGS + ".") and key.endswith(
        "." + EmbeddingAttributes.EMBEDDING_TEXT
    )


DEFAULT_HIDE_LLM_INVOCATION_PARAMETERS = False
DEFAULT_HIDE_INPUTS = False
DEFAULT_HIDE_OUTPUTS = False

DEFAULT_HIDE_INPUT_MESSAGES = False
DEFAULT_HIDE_OUTPUT_MESSAGES = False

DEFAULT_HIDE_INPUT_IMAGES = False
DEFAULT_HIDE_INPUT_TEXT = False
DEFAULT_HIDE_OUTPUT_TEXT = False

DEFAULT_HIDE_EMBEDDING_VECTORS = False
DEFAULT_BASE64_IMAGE_MAX_LENGTH = 0
DEFAULT_PII_REDACTION = False
DEFAULT_SECRET_REDACTION = True
DEFAULT_HIDE_ERROR_DETAILS = None
# None means "derive from the content hide flags", see _CONTENT_HIDE_FLAGS.

# Hiding any of these also hides error details by default, because error text
# (provider error bodies, exception messages) can quote the same content.
_CONTENT_HIDE_FLAGS = (
    "hide_inputs",
    "hide_outputs",
    "hide_input_messages",
    "hide_output_messages",
    "hide_input_text",
    "hide_output_text",
)

_SWITCH_ON = ("true", "1", "yes", "on")
_SWITCH_OFF = ("false", "0", "no", "off")
_warned_switches: set = set()


def _parse_switch(raw: str, env_var: str, default: Any) -> Any:
    """Reads a privacy switch. A switch someone set must never silently do nothing:
    true, 1, yes and on turn it on, false, 0, no and off turn it off (any case,
    surrounding spaces ignored), and an empty value counts as unset. Any other value
    turns it on, with one warning per variable that never repeats the value."""
    normalized = raw.strip().lower()
    if normalized == "":
        return default
    if normalized in _SWITCH_ON:
        return True
    if normalized in _SWITCH_OFF:
        return False
    if env_var not in _warned_switches:
        _warned_switches.add(env_var)
        logger.warning(
            f"{env_var} is not one of true, 1, yes, on, false, 0, no or off; "
            "treating it as on, so the content it controls is hidden."
        )
    return True


@dataclass(frozen=True)
class TraceConfig:
    """
    TraceConfig helps you modify the observability level of your tracing.
    For instance, you may want to keep sensitive information from being logged
    for security reasons, or you may want to limit the size of the base64
    encoded images to reduce payloads.

    For those attributes not passed, this object tries to read from designated
    environment variables and, if not found, uses the documented defaults.
    Images default to fail-closed redaction; an explicit positive image cap
    opts into the bounded r4 image policy.
    """

    hide_llm_invocation_parameters: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_LLM_INVOCATION_PARAMETERS,
            "default_value": DEFAULT_HIDE_LLM_INVOCATION_PARAMETERS,
        },
    )
    hide_inputs: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_INPUTS,
            "default_value": DEFAULT_HIDE_INPUTS,
        },
    )
    """Hides input value & messages"""
    hide_outputs: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_OUTPUTS,
            "default_value": DEFAULT_HIDE_OUTPUTS,
        },
    )
    """Hides output value & messages"""
    hide_input_messages: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_INPUT_MESSAGES,
            "default_value": DEFAULT_HIDE_INPUT_MESSAGES,
        },
    )
    """Hides all input messages"""
    hide_output_messages: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_OUTPUT_MESSAGES,
            "default_value": DEFAULT_HIDE_OUTPUT_MESSAGES,
        },
    )
    """Hides all output messages"""
    hide_input_images: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_INPUT_IMAGES,
            "default_value": DEFAULT_HIDE_INPUT_IMAGES,
        },
    )
    """Hides images from input messages"""
    hide_input_text: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_INPUT_TEXT,
            "default_value": DEFAULT_HIDE_INPUT_TEXT,
        },
    )
    """Hides text from input messages"""
    hide_output_text: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_OUTPUT_TEXT,
            "default_value": DEFAULT_HIDE_OUTPUT_TEXT,
        },
    )
    """Hides text from output messages"""
    hide_embedding_vectors: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_EMBEDDING_VECTORS,
            "default_value": DEFAULT_HIDE_EMBEDDING_VECTORS,
        },
    )
    """Hides embedding vectors"""
    base64_image_max_length: Optional[int] = field(
        default=None,
        metadata={
            "env_var": FI_BASE64_IMAGE_MAX_LENGTH,
            "default_value": DEFAULT_BASE64_IMAGE_MAX_LENGTH,
        },
    )
    """Nonnegative integer image cap; default 0 (fail-closed image redaction).

    At zero, data: followed by image/ and then a comma anywhere in the same
    supported decoded view replaces its strict-JSON string-token scope, or the
    whole unfenced value, with [image-redacted]. Spacing and Default_Ignorable/Cf
    characters are ignored. No MIME, flag or payload grammar is required: false
    flags, empty payloads and non-base64 SVG followed by a comma are deliberately
    over-redacted; a mention with no later comma carries no payload and is kept.
    Q1 tokens are inspected independently. Declared/signature-only images
    retain their positive recognition. A still-changing scope after three
    transport passes is also replaced. Existing scan, depth and work bounds
    may replace benign scopes. Non-image data URIs, remote image URLs and
    already-exported data are outside this image-prefix policy.

    An explicit positive integer retains the r4 bounded behavior and its
    exact/below-limit handling. Invalid init/env caps (including bool, float,
    negative and unparsable values) warn without logging their value and use
    0. Decimal integer strings, including "0", are accepted. None means read
    the environment, then the default. Stronger hide policies still win.
    """
    pii_redaction: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_PII_REDACTION,
            "default_value": DEFAULT_PII_REDACTION,
        },
    )
    """Enables PII redaction, except on correlation identifier fields (session/user/conversation ids)."""
    _hide_error_details: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_HIDE_ERROR_DETAILS,
            "default_value": DEFAULT_HIDE_ERROR_DETAILS,
        },
    )
    """The ``hide_error_details`` setting as given: the argument, else
    FI_HIDE_ERROR_DETAILS, else None ("derive from the content hide flags"). It
    stays unresolved so that ``dataclasses.replace()`` derives it again from
    the new flags. Read the ``hide_error_details`` property instead."""
    secret_redaction: Optional[bool] = field(
        default=None,
        metadata={
            "env_var": FI_SECRET_REDACTION,
            "default_value": DEFAULT_SECRET_REDACTION,
        },
    )
    """Enables credential/API-key/Bearer-token redaction by default on attribute values."""

    def __init__(
        self,
        hide_llm_invocation_parameters: Optional[bool] = None,
        hide_inputs: Optional[bool] = None,
        hide_outputs: Optional[bool] = None,
        hide_input_messages: Optional[bool] = None,
        hide_output_messages: Optional[bool] = None,
        hide_input_images: Optional[bool] = None,
        hide_input_text: Optional[bool] = None,
        hide_output_text: Optional[bool] = None,
        hide_embedding_vectors: Optional[bool] = None,
        base64_image_max_length: Optional[int] = None,
        pii_redaction: Optional[bool] = None,
        hide_error_details: Optional[bool] = None,
        *,
        secret_redaction: Optional[bool] = None,
        _hide_error_details: Optional[bool] = None,
    ) -> None:
        # Written by hand because the public argument ``hide_error_details``
        # fills the private field ``_hide_error_details``.
        # ``dataclasses.replace()`` passes that field by its own name; an
        # explicit ``hide_error_details`` wins over it.
        values = dict(locals())
        if hide_error_details is not None:
            values["_hide_error_details"] = hide_error_details
        for f in fields(self):
            object.__setattr__(self, f.name, values[f.name])
        _note_given(self, frozenset(f.name.lstrip("_") for f in fields(self) if values[f.name] is not None))
        self.__post_init__()

    @property
    def hide_error_details(self) -> bool:
        """Hides error details: the ERROR status description, exception.message,
        exception.stacktrace and error.message. The status stays ERROR and
        error.type / exception.type are kept. When neither the argument nor
        FI_HIDE_ERROR_DETAILS is set, it is on if any of hide_inputs,
        hide_outputs, hide_input_messages, hide_output_messages, hide_input_text
        or hide_output_text is on."""
        if self._hide_error_details is not None:
            return self._hide_error_details
        return any(getattr(self, name) for name in _CONTENT_HIDE_FLAGS)

    def __post_init__(self) -> None:
        for f in fields(self):
            expected_type = get_args(f.type)[0]
            # Optional is Union[T,NoneType]. get_args()returns (T, NoneType).
            # We collect the first type
            self._parse_value(
                f.name,
                expected_type,
                f.metadata["env_var"],
                f.metadata["default_value"],
            )

    def mask(
        self,
        key: str,
        value: Union[AttributeValue, Callable[[], AttributeValue], ChatInput],
    ) -> Optional[AttributeValue]:
        # Opaque payloads can duplicate structured messages. Treat their whole
        # value as private before evaluating a lazy serializer; no safe modality
        # boundary exists inside arbitrary JSON or strings.
        private_input = self.hide_inputs or self.hide_input_messages or self.hide_input_text
        private_output = self.hide_outputs or self.hide_output_messages or self.hide_output_text
        if self.hide_error_details and is_error_detail_key(key):
            return None
        elif _has_content_prefix(key, _RAW_PAYLOAD_KEYS) and (
            private_input
            or private_output
            or self.hide_input_images
            or self.hide_embedding_vectors
            or self.hide_llm_invocation_parameters
        ):
            # A raw request or response object can carry content of either side
            # (a response echoing the prompt, a request holding the history), so
            # it is not recorded while any hide setting is on.
            return None
        elif (
            self.hide_llm_invocation_parameters
            and key == SpanAttributes.GEN_AI_REQUEST_PARAMETERS
        ):
            return None
        elif type(value) is ChatInput:
            # Exact type and exact input keys only. Core validates and masks the
            # passive structure itself; a caller cannot mark an opaque string safe.
            value = (mask_chat_input(value, self)
                     if key in (SpanAttributes.INPUT_VALUE, SpanAttributes.RAW_INPUT)
                     else REDACTED_VALUE)
        elif (private_input or self.hide_input_images) and _has_content_prefix(
            key, (SpanAttributes.INPUT_VALUE, *tuple(_HIDDEN_WITH_INPUTS))
        ):
            value = REDACTED_VALUE
        elif private_input and _has_content_prefix(key, _INPUT_TEXT_PREFIXES):
            value = REDACTED_VALUE
        elif self.hide_inputs and key == SpanAttributes.INPUT_MIME_TYPE:
            return None
        elif private_output and _has_content_prefix(
            key, (SpanAttributes.OUTPUT_VALUE, SpanAttributes.RAW_OUTPUT)
        ):
            value = REDACTED_VALUE
        elif self.hide_outputs and key == SpanAttributes.OUTPUT_MIME_TYPE:
            return None
        # The aggregate tool call can contain both arguments and results; hide
        # it if either direction is private. Specific child fields remain
        # directional, and identifiers like gen_ai.tool.name stay visible.
        elif key == SpanAttributes.GEN_AI_TOOL_CALL and (self.hide_inputs or self.hide_outputs):
            value = REDACTED_VALUE
        elif (self.hide_inputs or self.hide_outputs) and _has_content_prefix(key, _MIXED_CONTENT_PREFIXES):
            value = REDACTED_VALUE
        elif self.hide_inputs and _has_content_prefix(key, _INPUT_CONTENT_PREFIXES):
            value = REDACTED_VALUE
        elif self.hide_outputs and _has_content_prefix(key, _OUTPUT_CONTENT_PREFIXES):
            value = REDACTED_VALUE
        elif (
            self.hide_inputs or self.hide_input_messages
        ) and SpanAttributes.GEN_AI_INPUT_MESSAGES in key:
            return None
        elif (
            self.hide_outputs or self.hide_output_messages
        ) and SpanAttributes.GEN_AI_OUTPUT_MESSAGES in key:
            return None
        elif (
            self.hide_input_text
            and SpanAttributes.GEN_AI_INPUT_MESSAGES in key
            and MessageAttributes.MESSAGE_CONTENT in key
            and MessageAttributes.MESSAGE_CONTENTS not in key
        ):
            value = REDACTED_VALUE
        elif (
            self.hide_output_text
            and SpanAttributes.GEN_AI_OUTPUT_MESSAGES in key
            and MessageAttributes.MESSAGE_CONTENT in key
            and MessageAttributes.MESSAGE_CONTENTS not in key
        ):
            value = REDACTED_VALUE
        elif (
            self.hide_input_text
            and SpanAttributes.GEN_AI_INPUT_MESSAGES in key
            and MessageContentAttributes.MESSAGE_CONTENT_TEXT in key
        ):
            value = REDACTED_VALUE
        elif (
            self.hide_output_text
            and SpanAttributes.GEN_AI_OUTPUT_MESSAGES in key
            and MessageContentAttributes.MESSAGE_CONTENT_TEXT in key
        ):
            value = REDACTED_VALUE
        elif (
            self.hide_inputs or self.hide_input_messages or self.hide_input_text
        ) and _is_embedding_text_key(key):
            # Embedding input text is input content for all three flags.
            value = REDACTED_VALUE
        elif self.hide_input_images and _has_content_prefix(key, (SpanAttributes.INPUT_IMAGES,)):
            return None
        elif (
            self.hide_input_images
            and SpanAttributes.GEN_AI_INPUT_MESSAGES in key
            and MessageContentAttributes.MESSAGE_CONTENT_IMAGE in key
        ):
            return None
        elif self.hide_embedding_vectors and (
            _has_content_prefix(key, (SpanAttributes.GEN_AI_EMBEDDINGS_VECTORS,))
            or (
                SpanAttributes.EMBEDDING_EMBEDDINGS in key
                and EmbeddingAttributes.EMBEDDING_VECTOR in key
            )
        ):
            return None
        if key == SpanAttributes.GEN_AI_REQUEST_PARAMETERS and (self.hide_input_text or self.hide_input_messages):
            # Some packages record the system prompt or the prompt among the parameters.
            value = without_prompts(value() if callable(value) else value, REDACTED_VALUE)
        resolved = value() if callable(value) else value
        if resolved is None:
            return None
        if self.hide_input_images and _is_input_message_content(key):
            # Some packages record a list of content parts as one value. Embedded images of any size go
            # first and by the rule of the image cap, then the parts that name an image by its address.
            resolved = without_images(cap_base64_images(resolved, 0, REDACTED_VALUE), REDACTED_VALUE)
        # Image policy still applies to every retained value. Only the PII pass
        # exempts correlation identifier fields (#195); metadata stays redacted.
        return self.redact_value(
            resolved, image_key=_is_image_key(key), attribute_key=key
        )

    def redact_value(
        self,
        value: AttributeValue,
        image_key: bool = False,
        *,
        attribute_key: Optional[str] = None,
    ) -> AttributeValue:
        """Apply the image cap, then the optional PII pass.

        The image cap is independent of the attribute's PII scope and runs first.
        ``mask`` supplies the key for span, event, link and sampler attributes;
        correlation identifier fields are exempt from PII only. Unkeyed
        callers retain the full PII policy, including ``FiSpan``'s exception
        message, stack trace, generated type and ERROR status description.
        Unknown/custom attribute keys remain scanned for compatibility.
        """
        value = without_request_credentials(attribute_key, value)
        capped = cap_base64_images(
            value, self.base64_image_max_length, REDACTED_VALUE, image_key=image_key
        )
        if self.pii_redaction and (attribute_key is None or key_carries_free_text(attribute_key)):
            return redact_pii_in_value(capped)
        if self.secret_redaction:
            if attribute_key is not None and not key_carries_free_text(attribute_key):
                return redact_secrets_in_identifier(capped)
            return redact_secrets_in_value(capped)
        return capped

    def _parse_value(
        self,
        field_name: str,
        expected_type: Any,
        env_var: str,
        default_value: Any,
    ) -> None:
        init_value = getattr(self, field_name, None)
        if field_name == "base64_image_max_length":
            supplied = os.getenv(env_var) if init_value is None else init_value
            cap = default_value if supplied is None else _normalize_image_cap(supplied)
            object.__setattr__(self, field_name, cap)
            return
        type_name = expected_type.__name__
        if init_value is None:
            env_value = os.getenv(env_var)
            if env_value is None:
                object.__setattr__(self, field_name, default_value)
            elif expected_type is bool:
                object.__setattr__(self, field_name, _parse_switch(env_value, env_var, default_value))
            else:
                try:
                    object.__setattr__(self, field_name, self._cast_value(env_value, expected_type))
                except Exception:
                    # Names the variable, never the value: it may hold anything.
                    logger.warning(
                        f"Could not read the environment variable '{env_var}' as {type_name}. "
                        f"Using default value instead: {default_value}."
                    )
                    object.__setattr__(self, field_name, default_value)
        else:
            if not isinstance(init_value, expected_type) or (expected_type is int and isinstance(init_value, bool)):
                raise TypeError(
                    f"The field {field_name.lstrip('_')} must be of type '{type_name}' "
                    f"but '{type(init_value).__name__}' was found."
                )

    def _cast_value(
        self,
        value: Any,
        cast_to: Any,
    ) -> Any:
        if cast_to is bool:
            if isinstance(value, str) and value.lower() == "true":
                return True
            if isinstance(value, str) and value.lower() == "false":
                return False
            raise
        else:
            return cast_to(value)


def _is_input_message_content(key: str) -> bool:
    messages = SpanAttributes.GEN_AI_INPUT_MESSAGES
    return key == messages or (key.startswith(messages) and key.endswith(f".{MessageAttributes.MESSAGE_CONTENT}"))


# Settings of an application's own class can lack a name that a TraceConfig has. A span asks for them here.
def keys_are_replaced(config: Any) -> bool:
    """Whether the settings ask for the replacement of keys; the environment decides (FI_SECRET_REDACTION, on by
    default) where they do not say."""
    replaced = getattr(config, "secret_redaction", None)
    return bool(TraceConfig().secret_redaction if replaced is None else replaced)


def error_details_are_hidden(config: Any) -> bool:
    """Whether the details of errors stay out of a span; with settings that do not say so they do."""
    return bool(getattr(config, "hide_error_details", True))


def error_texts_are_hidden(config: Any) -> bool:
    """The same for the texts that only ``redact_value`` reads: settings without it cannot let them through."""
    return error_details_are_hidden(config) or getattr(config, "redact_value", None) is None


def redacted_value(config: Any, value: Any) -> Any:
    """``value`` as the settings redact it, or as those of the environment do where they cannot."""
    redact = getattr(config, "redact_value", None)
    return (TraceConfig().redact_value if redact is None else redact)(value)


def without_key_step(config: TraceConfig) -> TraceConfig:
    """The settings without the replacement of keys: on a span that the zero-code agent sends on, the
    agent replaces them itself, as its last step (``fi_instrumentation.auto._manager``). Settings of
    any other class (a subclass, a wrapper) are returned as they are: they can have a ``mask`` of
    their own, and a copy of the settings inside a wrapper would not."""
    if type(config) is not TraceConfig or not config.secret_redaction:
        return config
    settings = copy(config)
    object.__setattr__(settings, "secret_redaction", False)
    return settings


def _is_image_key(key: str) -> bool:
    # A flattened payload, not every schema/identifier descendant of an image.
    image = MessageContentAttributes.MESSAGE_CONTENT_IMAGE
    return (
        key.endswith(image)
        or key.endswith(ImageAttributes.IMAGE_URL)
        or (
            image + "." in key
            and key.rsplit(".", 1)[-1] in ("data", "bytes", "content", "base64", "b64_json")
        )
    )


def is_base64_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    # Data URL schemes, media types and the base64 marker are case-insensitive.
    lowered = url.lower()
    return lowered.startswith("data:image/") and "base64" in lowered


def as_trace_config(value: Any, argument: str = "config") -> TraceConfig:
    """``value`` as a ``TraceConfig``: one is returned as it is, a mapping of its settings makes one.

    ``{"hide_inputs": True}`` is read as ``TraceConfig(hide_inputs=True)``. Settings of another class
    that have a ``mask`` method are returned as they are. A setting that does not exist, a value of
    the wrong type and any other object raise ``ValueError``; the message names the argument and the
    setting, and does not repeat the value.
    """
    if isinstance(value, TraceConfig):
        return value
    if not isinstance(value, Mapping):
        if not isinstance(value, type) and callable(getattr(value, "mask", None)):
            return value
        raise ValueError(f"{argument} must be a TraceConfig or a dict of its settings, not {type(value).__name__}")
    settings = [f.name.lstrip("_") for f in fields(TraceConfig)]
    unknown = sorted(str(key) for key in value if key not in settings)
    if unknown:
        raise ValueError(f"{argument} has no setting {', '.join(unknown)}; the settings are {', '.join(settings)}")
    try:
        return TraceConfig(**value)
    except TypeError as error:
        raise ValueError(f"{argument}: {error}") from None


# Which settings the code named when it made a TraceConfig; the others come from the environment or are defaults.
# Kept next to the object and not on it: ``vars(config)`` is the settings and nothing else. By id, because two
# equal objects can have been made in different ways.
_given: Dict[int, Tuple[Any, frozenset]] = {}


def _note_given(config: Any, names: frozenset) -> None:
    if names:
        number = id(config)
        _given[number] = (weakref.ref(config, lambda _: _given.pop(number, None)), names)


def given_settings(config: Any) -> frozenset:
    """The names of the settings that the code named when it made ``config``."""
    made, names = _given.get(id(config), (None, frozenset()))
    return names if made is not None and made() is config else frozenset()


# More settings of an application's own classes than these do not hold together: each of them reads every value.
_MOST_PARTS = 8


class _Both(TraceConfig):
    """Settings that hold together, at least one of a class of the application: each of them reads every value.

    ``_both()`` makes a class for each set of parts. ``dataclasses.replace()`` knows only the class and the switches,
    so the copy it makes has the parts too, and what it changes comes on top of them.
    """

    _parts: ClassVar[tuple] = ()

    def __init__(self, **changed: Any) -> None:
        parts = self._parts + ((TraceConfig(**changed),) if changed else ())
        environment = TraceConfig()
        values = {f.name.lstrip("_"): any(getattr(part, f.name.lstrip("_"), False) for part in parts) for f in fields(TraceConfig)}
        values["hide_error_details"] = any(error_details_are_hidden(part) for part in parts)
        values["secret_redaction"] = any(keys_are_replaced(part) for part in parts)
        values["base64_image_max_length"] = min(
            getattr(part, "base64_image_max_length", environment.base64_image_max_length) for part in parts
        )
        super().__init__(**values)
        object.__setattr__(self, "_parts", parts)

    # Two of them with the same switches can have different parts.
    __eq__ = object.__eq__
    __hash__ = object.__hash__

    def mask(self, key: str, value: Any) -> Optional[AttributeValue]:
        for part in self._parts:
            value = part.mask(key, value)
            if value is None:
                return None
        return value

    def redact_value(self, value: Any, image_key: bool = False, *, attribute_key: Optional[str] = None) -> Any:
        for part in self._parts:
            if isinstance(part, TraceConfig):
                value = part.redact_value(value, image_key, attribute_key=attribute_key)
            else:
                value = redacted_value(part, value)
        return value


def _both(parts: tuple) -> _Both:
    return type("_Both", (_Both,), {"_parts": parts})()


def _parts_of(config: Any) -> tuple:
    # The class decides: a wrapper of an application passes on every name of the settings in it.
    return config._parts if issubclass(type(config), _Both) else (config,)


def _stricter_switches(first: TraceConfig, second: TraceConfig) -> TraceConfig:
    names = [f.name.lstrip("_") for f in fields(TraceConfig)]
    values = {name: getattr(first, name) for name in names}
    for name in names:
        # These two hide by default, so only a value that somebody chose takes back what ``first`` allows.
        if name == "base64_image_max_length":
            if name in given_settings(second):
                values[name] = min(values[name], getattr(second, name))
        elif name != "secret_redaction" or name in given_settings(second):
            values[name] = values[name] or getattr(second, name)
    if all(values[name] == getattr(first, name) for name in names):
        return first
    return TraceConfig(**values)


def _same_settings(first: Any, second: Any) -> bool:
    if first is second:
        return True
    if type(first) is not type(second) or any("__slots__" in vars(cls) for cls in type(first).__mro__[:-1]):
        return False
    try:
        return bool(vars(first) == vars(second))
    except Exception:
        return False


def stricter(first: Any, second: Any) -> Any:
    """Settings that hide what ``first`` hides and what ``second`` hides.

    They are ``first`` itself where ``second`` adds nothing, so a program that gives the same settings again
    and again keeps the same object.
    """
    before = _parts_of(first)
    parts = list(before)
    for added in _parts_of(second):
        if type(added) is TraceConfig:
            at = next((i for i, part in enumerate(parts) if type(part) is TraceConfig), None)
            if at is not None:
                parts[at] = _stricter_switches(parts[at], added)
                continue
        elif any(_same_settings(part, added) for part in parts):
            continue
        parts.append(added)
    if len(parts) > _MOST_PARTS:
        raise ValueError(f"more than {_MOST_PARTS} settings objects of the application's own classes")
    if [id(part) for part in parts] == [id(part) for part in before]:
        return first
    return parts[0] if len(parts) == 1 else _both(tuple(parts))
