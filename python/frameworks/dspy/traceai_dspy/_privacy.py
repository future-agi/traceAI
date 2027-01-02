"""Capture policy shared by native callbacks and the pre-callback fallback."""

import inspect
import json
from collections import deque
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import fields, is_dataclass
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from numbers import Number
from pathlib import PurePath
from types import MemberDescriptorType, SimpleNamespace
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
# Packages whose own classes are data frames and tensors, with a short text.
_TABLES = {"pandas", "polars", "torch"}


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


# Packages whose models show their fields in their text. The openai package has the types of tool calls and logprobs.
_LIBRARIES = {"pydantic", "sqlmodel", "openai", "litellm"}


def _owner(kind: type, name: str) -> type:
    return next((cls for cls in kind.__mro__ if name in vars(cls)), object)


def _is_generated(owner: type, name: str) -> bool:
    """Whether ``@dataclass`` or attrs wrote the method."""
    method = vars(owner)[name]
    # Only the wrapper of dataclasses itself: a decorator of the application can write another text.
    if str(getattr(getattr(method, "__code__", None), "co_filename", "")).endswith(("dataclasses.py", "reprlib.py")):
        method = inspect.unwrap(method)
    code = getattr(method, "__code__", None)
    return str(getattr(code, "co_filename", "")).startswith(("<string>", "<attrs generated"))


def _text_owner(record: Any) -> Any:
    """The package whose class says how the record is written, or ``None`` when its text is its fields."""
    kind = type(record)
    for name in ("__str__", "__repr__", "__repr_str__", "__repr_args__"):
        owner = _owner(kind, name)
        if owner is object:
            if name == "__repr__" and _module(kind) != "dspy":  # @dataclass(repr=False): the text has no field
                return "object"
        elif _module(owner) not in _LIBRARIES and not _is_generated(owner, name):
            return _module(owner)
    return None


def _record_fields(record: Any) -> Any:
    """The fields of a model, a dataclass or a class of attrs that are in its text, else ``None``."""
    kind = type(record)
    # The class that wrote the text: a child with repr=False has the text of its parent.
    writer = _owner(kind, "__repr__")
    writer = writer if writer is not object and _is_generated(writer, "__repr__") else kind
    if _is_a(record, BaseModel):
        described = kind.model_fields
    elif _is_old_model(record):
        described = {name: field.field_info for name, field in kind.__fields__.items()}
    elif is_dataclass(kind):
        described = {field.name: field for field in fields(writer)}
    elif "__attrs_attrs__" in vars(writer):
        described = {field.name: field for field in writer.__attrs_attrs__ if field.repr is True}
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


_STANDARD_LIBRARY = {
    "builtins", "collections", "types", "typing", "decimal", "enum", "fractions", "pathlib", "uuid", "numpy", "pydantic", "dspy",
}


def _is_written_by_its_class(value: Any, name: str = "") -> bool:
    """Whether a text, a number or a container is of a class with its own text, such as the URL of a database."""
    if type(value) in (str, int, float, bool, dict, list, tuple):
        return False
    if not name:
        return any(_is_written_by_its_class(value, method) for method in ("__repr__", "__str__"))
    owner = _owner(type(value), name)
    module = getattr(vars(owner).get(name), "__module__", None) or owner.__module__
    return str(module).partition(".")[0] not in _STANDARD_LIBRARY


def _own_text(value: Any) -> Any:
    """The text of a text or number class that writes itself without its value, such as ``CardNumber('***')``.

    ``None`` for other values, also when the text of the class shows the value.
    """
    if type(value) in (str, int, float, bool) or not _is_a(value, str, int, float, Decimal, PurePath, UUID):
        return None
    if _is_a(value, Enum):
        return None
    base = next((kind for kind in (str, int, float) if _is_a(value, kind)), None)
    for name, write in (("__repr__", repr), ("__str__", str)):
        if _is_written_by_its_class(value, name):
            plain = base.__repr__(value).strip("'\"") if base else str(value)
            if plain not in (text := write(value)):
                return text
    return None


def _plain_text(record: Any) -> Any:
    """The text of a value that is plain data, else ``None``."""
    if _is_a(record, bytes, bytearray, memoryview):
        return f"<bytes len={len(record)}>"
    kind = type(record)
    if _is_a(record, *_VALUE_TYPES) or kind is range or _module(kind) in _TABLES:
        return str(record)
    if _is_a(record, BaseException):
        # The text of an exception of Python with plain arguments.
        own = all(_module(_owner(kind, name)) == "builtins" for name in ("__str__", "__repr__"))
        return repr(record) if own and all(_is_a(value, str, int, float) for value in record.args) else _OMITTED
    if _module(kind) == "numpy" and not getattr(getattr(record, "dtype", None), "hasobject", True):
        return str(record)
    if _module(kind) in {"pydantic", "pydantic_core"} and hasattr(record, "unicode_string"):
        # The type of a URL field, also of a database with several hosts. A URL with a login is left out.
        hosts = record.hosts() if hasattr(record, "hosts") else [{"username": record.username, "password": record.password}]
        return _OMITTED if any(host["username"] or host["password"] for host in hosts) else str(record)
    return None


def _json_key(key: Any) -> Any:
    """A key that JSON can have: dates, enums and tuples of plain values with their text."""
    if key is None or _is_a(key, str, int, float):
        text = _own_text(key)
        return key if text is None else text
    if type(key) is tuple and all(_is_a(part, str, int, float) for part in key):
        return str(key)
    return _plain_text(key) or f"<{type(key).__name__}>"


def sanitize(value: Any) -> Any:
    """Copy payloads; credential configuration never depends on FI_HIDE_* flags."""
    if _is_a(value, dict, list, tuple) and _is_written_by_its_class(value):
        return _OMITTED
    try:
        if (text := _own_text(value)) is not None:
            return text
    except Exception:  # noqa: BLE001 - a value without a text
        return _OMITTED
    if _is_open_mapping(value):
        try:
            entries = list(value.items())
        except Exception:  # noqa: BLE001 - for example a dict that another thread changes
            return _OMITTED
        # The token of a logprob is a part of the answer.
        is_logprob = any(key == "logprob" for key, _ in entries if isinstance(key, str))
        return {
            _json_key(key): REDACTED if isinstance(key, str) and _is_credential_key(key) and not (is_logprob and key == "token")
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
            if _is_a(record, set, frozenset, deque) and not _is_written_by_its_class(record):
                return json.loads(json.dumps(sanitize(list(record)), cls=CaptureEncoder))
            if type(record) is SimpleNamespace:
                return json.loads(json.dumps(sanitize(vars(record)), cls=CaptureEncoder))
            shown = _record_fields(record)
            if shown is not None:
                owner = _text_owner(record)
                if owner == "dspy" and _is_a(record, BaseModel):
                    if any(kind.__name__ == "Reasoning" and _module(kind) == "dspy" for kind in type(record).__mro__):
                        return str(record)  # a text of the model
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
