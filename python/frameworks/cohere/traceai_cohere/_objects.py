"""How values of a request are recorded: dicts, lists and models as JSON, any other object with its text.

Only values that an object already holds are read. A property, a lazy field or ``__class__`` of a lazy object can run
code of the application, for example the query of a database row, and the SDK would then send another request.
"""

import dataclasses
import inspect
from contextlib import suppress
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from types import MemberDescriptorType
from typing import Any, Dict, Mapping, Tuple
from uuid import UUID

from pydantic import BaseModel

# Values whose text is the value.
_VALUE_TYPES = (date, time, timedelta, Decimal, Enum, PurePath, UUID)
_LIBRARIES = frozenset({"pydantic", "pydantic_core", "cohere"})

# The fields of the Cohere API that are read from an object of the application.
MESSAGE_FIELDS = ("role", "content", "message", "tool_calls", "tool_call_id", "tool_plan", "citations")
TOOL_CALL_FIELDS = ("id", "type", "function", "name", "parameters")
FUNCTION_FIELDS = ("name", "arguments")
BLOCK_FIELDS = ("type", "text", "thinking", "image_url", "document")
IMAGE_FIELDS = ("url", "detail")


def is_a(obj: Any, *kinds: type) -> bool:
    """``isinstance()`` that does not ask the object for its ``__class__``."""
    return issubclass(type(obj), kinds)


def _is_library(module: Any) -> bool:
    """Whether a class is pydantic's or the SDK's own. ``cohere_tools`` can be a module of the application."""
    return str(module).partition(".")[0] in _LIBRARIES


def _owner(kind: type, name: str) -> type:
    return next((cls for cls in kind.__mro__ if name in vars(cls)), object)


def _own_values(obj: Any) -> Dict[str, Any]:
    try:
        held = object.__getattribute__(obj, "__dict__")
    except Exception:  # noqa: BLE001 - no values of its own
        return {}
    return held if type(held) is dict else {}


def _held(obj: Any, name: str) -> Any:
    """The value of a field that ``obj`` holds itself, else ``None``."""
    held = _own_values(obj)
    if name in held:
        return held[name]
    member = vars(_owner(type(obj), name)).get(name)
    if isinstance(member, MemberDescriptorType):  # a class with slots
        try:
            return member.__get__(obj)
        except AttributeError:
            return None
    return None if hasattr(type(member), "__get__") else member


def _row_text(obj: Any, inside: bool) -> Any:
    """The text of a row of SQLAlchemy when its class would load fields to write it, else ``None``."""
    held = _own_values(obj)
    state = held.get("_sa_instance_state")
    if state is None:
        return None
    kind = type(obj)
    written_by = _owner(kind, "__str__")
    name = "__str__"
    if inside or written_by is object or _is_library(written_by.__module__):
        name, written_by = "__repr__", _owner(kind, "__repr__")
    code = getattr(inspect.unwrap(vars(written_by)[name]), "__code__", None)
    if dataclasses.is_dataclass(kind) and getattr(code, "co_filename", None) == "<string>":
        # Written by @dataclass: the same text, with the fields that are loaded.
        shown = [field.name for field in dataclasses.fields(kind) if field.repr and field.name in held]
        return f"{kind.__qualname__}({', '.join(f'{name}={_repr(held[name])}' for name in shown)})"
    if written_by is object or _is_library(written_by.__module__):
        return None
    return f"<{kind.__name__}>" if getattr(state, "unloaded", None) else None


def _repr(value: Any) -> str:
    if is_a(value, list, tuple):
        return f"[{', '.join(map(_repr, value))}]"
    return text_of(value, inside=True)


def text_of(obj: Any, inside: bool = False) -> str:
    """The text an object has for itself. ``inside`` a model Python writes an object with ``repr()``."""
    try:
        text = _row_text(obj, inside)
        if text is None:
            text = repr(obj) if inside else str(obj)
        return text
    except Exception:  # noqa: BLE001 - an object without a text must not cost the other values
        return f"<{type(obj).__name__}>"


def _is_old_model(obj: Any) -> bool:
    """A model of ``pydantic.v1``, as the types of Cohere's SDK before 5.8."""
    return any(cls.__name__ == "BaseModel" and cls.__module__ == "pydantic.v1.main" for cls in type(obj).__mro__)


def is_open_model(obj: Any) -> bool:
    """A pydantic model whose class does not say itself how it is written."""
    if not (is_a(obj, BaseModel) or _is_old_model(obj)):
        return False
    owners = (_owner(type(obj), name) for name in ("__str__", "__repr__", "__repr_str__", "__repr_args__"))
    return all(owner is object or _is_library(owner.__module__) for owner in owners)


def _is_written_by_its_class(container: Any) -> bool:
    """Whether a dict, list or tuple is of a class with its own text, such as the URL of a database driver."""
    kind = type(container)
    if kind in (dict, list, tuple):
        return False
    owner = _owner(kind, "__repr__")
    module = getattr(vars(owner).get("__repr__"), "__module__", None) or owner.__module__
    return module not in ("builtins", "collections") and not _is_library(module)


def model_fields(model: Any) -> Dict[str, Any]:
    """The fields that a model holds, without those that it leaves out of its text or its JSON."""
    kind, held = type(model), _own_values(model)
    if _is_old_model(model):
        return _old_model_fields(model, kind, held)
    fields = {
        name: held[name]
        for name, field in kind.model_fields.items()
        if name in held and field.exclude is not True and field.repr is not False
    }
    # A serializer of the model decides what the SDK sends, for example a masked value.
    with suppress(Exception):
        fields.update(model.model_dump(include={name for name, value in fields.items() if is_a(value, str, int, float)}))
    for name, field in kind.model_computed_fields.items():
        if field.repr is not False:
            with suppress(Exception):
                fields[name] = getattr(model, name)
    return {**fields, **(model.model_extra or {})}


def _old_model_fields(model: Any, kind: Any, held: Dict[str, Any]) -> Dict[str, Any]:
    fields = {}
    for name, field in kind.__fields__.items():
        info = field.field_info
        if name not in held or info.exclude is not None or info.repr is False:
            continue
        if _is_library(kind.__module__):  # the SDK leaves out what was not given
            if held[name] is not None or name in model.__fields_set__:
                fields[field.alias] = held[name]
        else:
            fields[name] = held[name]
    return {**fields, **{name: value for name, value in held.items() if name not in kind.__fields__}}


def plain(value: Any, in_model: bool = False) -> Any:
    """A copy of ``value`` for JSON: dicts and lists as they are, any other object with its text."""
    if value is None or is_a(value, str, int, float):
        return value
    try:
        if is_a(value, dict, list, tuple) and _is_written_by_its_class(value):
            return text_of(value, inside=True)
        if in_model and is_open_model(value):
            value = model_fields(value)
        if is_a(value, dict):
            return {key: plain(item, in_model) for key, item in list(value.items())}
        if is_a(value, list, tuple):
            return [plain(item, in_model) for item in list(value)]
    except RecursionError:
        raise
    except Exception:  # noqa: BLE001 - for example a dict that another thread changes
        return f"<{type(value).__name__}>"
    # Dates and other plain values, and the types of pydantic fields, write their value with str().
    has_value = is_a(value, *_VALUE_TYPES) or _is_library(type(value).__module__)
    return text_of(value, inside=in_model and not has_value)


def request_value(obj: Any) -> Any:
    """A value of the request: a dict or a pydantic model as a dict, any other object as its text."""
    if obj is None:
        return {}
    try:
        return plain(obj, in_model=is_open_model(obj))
    except RecursionError:
        return text_of(obj)


def request_fields(obj: Any, names: Tuple[str, ...]) -> Any:
    """The fields of a dict or a model, or those of ``names`` that another object holds. Else the text of the object.

    The values are the ones of the object: ``plain()`` makes them ready for JSON.
    """
    if obj is None:
        return {}
    if is_a(obj, dict) and not _is_written_by_its_class(obj):
        return obj
    if is_open_model(obj):
        return model_fields(obj)
    fields = {}
    for name in names:
        with suppress(Exception):
            field = obj.get(name) if is_a(obj, Mapping) else _held(obj, name)
            if field is not None:
                fields[name] = field
    return fields or request_value(obj)


def tool_calls(calls: Any) -> Any:
    """The tool calls of a message, ready for JSON: each with the fields of the API, also when it is an object."""
    if not is_a(calls, list, tuple):
        return plain(calls)
    recorded = []
    for item in list(calls):
        call = request_fields(item, TOOL_CALL_FIELDS)
        if is_a(call, dict) and call.get("function") is not None:
            call = {**call, "function": request_fields(call["function"], FUNCTION_FIELDS)}
        recorded.append(plain(call, is_open_model(item)))
    return recorded
