"""Capture policy shared by native callbacks and the pre-callback fallback."""

import inspect
import json
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import fields, is_dataclass
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from numbers import Number
from pathlib import PurePath
from types import MemberDescriptorType
from typing import Any
from uuid import UUID

from fi_instrumentation import TraceConfig, safe_json_dumps
from fi_instrumentation.fi_types import SpanAttributes
from pydantic import BaseModel

REDACTED = "__REDACTED__"
GENERATION_PARAMETERS = frozenset(
    {
        "temperature",
        "max_tokens",
        "max_completion_tokens",
        "top_p",
        "top_k",
        "n",
        "seed",
        "stop",
        "frequency_penalty",
        "presence_penalty",
    }
)
_CREDENTIAL_KEYS = frozenset(
    {
        "apikey",
        "apitoken",
        "authorization",
        "proxyauthorization",
        "password",
        "secret",
        "secretkey",
        "clientsecret",
        "token",
        "accesstoken",
        "authtoken",
        "refreshtoken",
        "credentials",
        "headers",
        "extraheaders",
        "defaultheaders",
        "cookie",
        "cookies",
        "awsaccesskeyid",
        "awssecretaccesskey",
        "awssessiontoken",
    }
)
# Provider-qualified variants retain the same credential meaning. Match the
# normalized compound name (azure_api_key / azureApiKey), but require a word
# boundary for bare key/token/secret so monkey and token_count stay visible.
_CREDENTIAL_SUFFIXES = (
    "apikey",
    "apitoken",
    "accesstoken",
    "authtoken",
    "refreshtoken",
    "clientsecret",
    "secretkey",
    "authorization",
    "password",
    "credentials",
    "extraheaders",
    "defaultheaders",
    "headers",
    "cookie",
    "cookies",
)


def _is_credential_key(key: str) -> bool:
    normalized = "".join(char for char in key.lower() if char.isalnum())
    if normalized in _CREDENTIAL_KEYS or normalized.endswith(_CREDENTIAL_SUFFIXES):
        return True
    parts = key.replace("-", "_").replace(".", "_").split("_")
    if len(parts) > 1 and parts[-1].lower() in {"key", "token", "secret"}:
        return True
    return key.endswith(("Key", "Token", "Secret"))


_OMITTED = "[object omitted]"
# Values whose text is the value.
_VALUE_TYPES = (date, time, timedelta, Decimal, Enum, Number, PurePath, UUID)


def _is_a(value: Any, *kinds: type) -> bool:
    """``isinstance()`` that does not ask the object for its ``__class__``: a lazy object loads itself for that."""
    return issubclass(type(value), kinds)


def _is_old_model(record: Any) -> bool:
    """A model of ``pydantic.v1``."""
    return any(kind.__name__ == "BaseModel" and kind.__module__ == "pydantic.v1.main" for kind in type(record).__mro__)


def _module(kind: type) -> str:
    return (getattr(kind, "__module__", None) or "").partition(".")[0]


def _is_open_mapping(value: Any) -> bool:
    """A dict, or a mapping of Python or DSPy; a mapping class of the application is an object."""
    return _is_a(value, dict) or (
        _is_a(value, Mapping) and _module(type(value)) in {"builtins", "collections", "types", "dspy"}
    )


def _text_owner(record: Any) -> Any:
    """The package whose class says how the record is written, or ``None`` when dataclasses or pydantic do."""
    for name in ("__repr__", "__repr_str__", "__repr_args__"):
        owner = next((kind for kind in type(record).__mro__ if name in vars(kind)), object)
        if owner is object or _module(owner) == "pydantic":
            continue
        code = getattr(inspect.unwrap(vars(owner)[name]), "__code__", None)
        if getattr(code, "co_filename", None) != "<string>":  # not written by @dataclass
            return _module(owner)
    return None


def _record_fields(record: Any) -> Any:
    """The fields of a dataclass or a pydantic model without those that it leaves out itself, else ``None``."""
    kind = type(record)
    if _is_a(record, BaseModel):
        described = kind.model_fields
    elif _is_old_model(record):
        described = {name: field.field_info for name, field in kind.__fields__.items()}
    elif is_dataclass(kind):
        described = {field.name: field for field in fields(kind)}
    else:
        return None
    shown = {}
    for name, field in described.items():
        if field.repr is not False and getattr(field, "exclude", None) is not True:
            value = _held(record, name)
            if value is not _NOT_HELD:
                shown[name] = value
    if _is_a(record, BaseModel):
        for name, field in type(record).model_computed_fields.items():
            if field.repr is not False:
                with suppress(Exception):
                    shown[name] = getattr(record, name)
        shown.update(record.model_extra or {})
    return shown


_NOT_HELD = object()


def _held(record: Any, name: str) -> Any:
    """The value of a field that the record holds itself, else ``_NOT_HELD``.

    ``getattr()`` can run code of the application, for example a property or the query of a database row.
    """
    held = getattr(record, "__dict__", None)
    if isinstance(held, dict) and name in held:
        return held[name]
    member = next((vars(kind)[name] for kind in type(record).__mro__ if name in vars(kind)), _NOT_HELD)
    if isinstance(member, MemberDescriptorType):  # a dataclass with slots
        try:
            return member.__get__(record)
        except AttributeError:
            return _NOT_HELD
    return _NOT_HELD if hasattr(type(member), "__get__") else member


def _is_written_by_its_class(container: Any) -> bool:
    """Whether a dict, list or tuple is of a class with its own text, such as the URL of a database driver."""
    if type(container) in (dict, list, tuple):
        return False
    owner = next((kind for kind in type(container).__mro__ if "__repr__" in vars(kind)), object)
    module = getattr(vars(owner).get("__repr__"), "__module__", None) or owner.__module__
    return module.partition(".")[0] not in {"builtins", "collections", "types", "pydantic", "dspy"}


def _plain_text(record: Any) -> Any:
    """The text of a value that is plain data, else ``None``."""
    if _is_a(record, bytes, bytearray, memoryview):
        return f"<bytes len={len(record)}>"
    if _is_a(record, *_VALUE_TYPES):
        return str(record)
    if _module(type(record)) == "numpy" and not getattr(getattr(record, "dtype", None), "hasobject", True):
        return str(record)
    if _module(type(record)) in {"pydantic", "pydantic_core"} and hasattr(record, "unicode_string"):
        # The type of a URL field. A URL with a login is left out.
        return _OMITTED if record.username or record.password else str(record)
    return None


def sanitize(value: Any) -> Any:
    """Copy payloads; credential configuration never depends on FI_HIDE_* flags."""
    if _is_a(value, dict, list, tuple) and _is_written_by_its_class(value):
        return _OMITTED
    if _is_open_mapping(value):
        try:
            entries = list(value.items())
        except Exception:  # noqa: BLE001 - for example a dict that another thread changes
            return _OMITTED
        return {
            key: REDACTED if isinstance(key, str) and _is_credential_key(key)
            else sanitize(item)
            for key, item in entries
        }
    if _is_a(value, list, tuple):
        return [sanitize(item) for item in value]
    return value


def payload(value: Any, encoder: type[json.JSONEncoder]) -> str:
    # The DSPy encoder exposes Example/Prediction and namedtuple fields, but
    # falls back to repr for other objects. Reprs can contain credentials with
    # no field boundaries left to sanitize. Preserve the structured cases, plain
    # values and the fields that models and dataclasses show themselves, and
    # omit everything else instead of exporting repr.
    active = set()

    class CaptureEncoder(encoder):
        def default(self, record: Any) -> Any:
            if id(record) in active:
                return _OMITTED
            active.add(id(record))
            try:
                return self._capture(record)
            except Exception:
                return _OMITTED
            finally:
                active.discard(id(record))

        def _capture(self, record: Any) -> Any:
            text = _plain_text(record)
            if text is not None:
                return text
            if _is_open_mapping(record):
                return json.loads(json.dumps(sanitize(record), cls=CaptureEncoder))
            if _is_a(record, set, frozenset):
                return json.loads(json.dumps(sanitize(list(record)), cls=CaptureEncoder))
            shown = _record_fields(record)
            if shown is not None:
                owner = _text_owner(record)
                if owner == "dspy" and _is_a(record, BaseModel):
                    return repr(record)  # an image or a file without its data
                if owner not in (None, "dspy"):
                    return _OMITTED
                return json.loads(json.dumps(sanitize(shown), cls=CaptureEncoder))
            from dspy.primitives.example import Example

            if _is_a(record, Example) or hasattr(type(record), "_asdict"):
                return sanitize(super().default(record))
            return _OMITTED

    return safe_json_dumps(
        sanitize(json.loads(json.dumps(sanitize(value), cls=CaptureEncoder)))
    )


def generation_parameters(parameters: Mapping[str, Any]) -> dict[str, Any]:
    return sanitize(
        {
            key: value
            for key, value in parameters.items()
            if key in GENERATION_PARAMETERS
        }
    )


def lm_inputs(
    inputs: Mapping[str, Any], *, hide_parameters: bool = False
) -> dict[str, Any]:
    result = sanitize(inputs)
    if hide_parameters:
        if isinstance(result, dict):
            result.pop("kwargs", None)
            for key in list(result):
                if key in GENERATION_PARAMETERS:
                    del result[key]
    elif isinstance(result.get("kwargs"), Mapping):
        result["kwargs"] = generation_parameters(result["kwargs"])
    return result


def capture_attributes(
    attributes: dict[str, Any], config: TraceConfig
) -> dict[str, Any]:
    """Do not let untyped payload copies bypass typed semantic privacy rules.

    FITracer masks the semantic attributes. An arbitrary JSON payload has no
    trustworthy schema for distinguishing messages/text/images/parameters, so
    suppress that copy when any of its selective policies is enabled.
    """
    hide_input = (
        config.hide_input_messages
        or config.hide_input_text
        or config.hide_input_images
    )
    hide_output = config.hide_output_messages or config.hide_output_text
    for key in list(attributes):
        if hide_input and key in (
            SpanAttributes.INPUT_VALUE,
            SpanAttributes.GEN_AI_PROMPTS,
        ):
            attributes[key] = REDACTED
        elif hide_input and key == SpanAttributes.INPUT_MIME_TYPE:
            del attributes[key]
        elif hide_output and key == SpanAttributes.OUTPUT_VALUE:
            attributes[key] = REDACTED
        elif hide_output and key == SpanAttributes.OUTPUT_MIME_TYPE:
            del attributes[key]
        elif (
            config.hide_llm_invocation_parameters
            and key == SpanAttributes.GEN_AI_REQUEST_PARAMETERS
        ):
            del attributes[key]
        elif key.startswith("embedding.embeddings.") and key.endswith(
            ".embedding.text"
        ):
            if config.hide_inputs or hide_input:
                attributes[key] = REDACTED
        elif key.startswith("embedding.embeddings.") and key.endswith(
            ".embedding.vector"
        ):
            if config.hide_outputs or config.hide_embedding_vectors:
                del attributes[key]
        elif key == SpanAttributes.EMBEDDING_EMBEDDINGS and (
            config.hide_outputs or config.hide_embedding_vectors
        ):
            del attributes[key]
    return attributes
