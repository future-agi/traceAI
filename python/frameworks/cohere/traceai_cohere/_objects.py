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
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from itertools import islice
from pathlib import PurePath
from types import FunctionType, MemberDescriptorType, ModuleType
from typing import Any, Dict, List, Mapping, Tuple
from uuid import UUID

from pydantic import BaseModel, RootModel

# Values whose text is the value.
_IP_TYPES = (IPv4Address, IPv4Network, IPv6Address, IPv6Network)
_VALUE_TYPES = (date, time, timedelta, Decimal, Enum, PurePath, UUID, *_IP_TYPES)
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
        return _dataclass_text(kind, {name: held[name] for name in _shown_names(kind) if name in held})
    if written_by is object or _is_library(written_by.__module__):
        return None
    return f"<{kind.__name__}>" if getattr(state, "unloaded", None) else None


def _shown_names(kind: Any) -> List[str]:
    return [field.name for field in dataclasses.fields(kind) if field.repr]


def _dataclass_text(kind: type, values: Dict[str, Any]) -> str:
    return f"{kind.__qualname__}({', '.join(f'{name}={_repr(value)}' for name, value in values.items())})"


def _repr(value: Any) -> str:
    if is_a(value, list, tuple):
        return f"[{', '.join(map(_repr, value))}]"
    return text_of(value, inside=True)


_MAX_SEARCHED = 1000


def _holds_unloaded_row(obj: Any) -> bool:
    """Whether a value inside ``obj`` is a row of SQLAlchemy that is not fully loaded. Its text can run a query."""
    level, seen, searched = [obj], {id(obj)}, 0
    while level:
        parts = []
        for holder in level:
            if searched > _MAX_SEARCHED:
                return False
            held = _own_values(holder)
            if holder is not obj and getattr(held.get("_sa_instance_state"), "unloaded", None):
                return True
            values = list(islice(held.values(), _MAX_SEARCHED))
            if is_a(holder, dict):
                values += islice(dict.values(holder), _MAX_SEARCHED)
            elif is_a(holder, list, tuple, set, frozenset):
                values += islice(holder, _MAX_SEARCHED)
            elif dataclasses.is_dataclass(type(holder)) and not held:  # with slots
                values += [_held(holder, field.name) for field in dataclasses.fields(type(holder))]
            searched += len(values)
            for value in values:
                is_leaf = value is None or is_a(value, str, int, float, type, ModuleType, FunctionType, *_VALUE_TYPES)
                if not is_leaf and id(value) not in seen:
                    seen.add(id(value))
                    parts.append(value)
        level = parts
    return False


def _text_around_row(obj: Any, inside: bool) -> Any:
    """The text of an object that holds a row that is not fully loaded, else ``None``."""
    kind = type(obj)
    if not _holds_unloaded_row(obj):
        return None
    code = getattr(inspect.unwrap(vars(_owner(kind, "__repr__")).get("__repr__")), "__code__", None)
    generated = dataclasses.is_dataclass(kind) and getattr(code, "co_filename", None) == "<string>"
    if generated and (inside or _owner(kind, "__str__") is object):
        return _dataclass_text(kind, {name: _held(obj, name) for name in _shown_names(kind)})
    return f"<{kind.__name__}>"


def text_of(obj: Any, inside: bool = False) -> str:
    """The text an object has for itself. ``inside`` a model Python writes an object with ``repr()``."""
    try:
        text = _row_text(obj, inside)
        if text is None:
            text = _text_around_row(obj, inside)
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


_STANDARD_LIBRARY = frozenset({"builtins", "collections", "datetime", "decimal", "enum", "ipaddress", "pathlib", "uuid"})


def _is_written_by_its_class(value: Any) -> bool:
    """Whether a text, a number or a container is of a class with its own text, such as the URL of a database."""
    if type(value) in (str, int, float, bool, dict, list, tuple):
        return False
    owner = _owner(type(value), "__repr__")
    module = getattr(vars(owner).get("__repr__"), "__module__", None) or owner.__module__
    return str(module).partition(".")[0] not in _STANDARD_LIBRARY | _LIBRARIES


def _hides_its_value(value: Any) -> bool:
    """Whether a text or number class writes itself without its value, such as ``CardNumber('***')``.

    Other classes with their own text, such as the numbers of numpy, stay the value.
    """
    if not is_a(value, str, int, float, *_VALUE_TYPES) or not _is_written_by_its_class(value):
        return False
    base = next((kind for kind in (str, int, float) if is_a(value, kind)), None)
    plain_text = base.__repr__(value).strip("'\"") if base else str(value)
    return plain_text not in text_of(value, inside=True)


def _is_own(kind: Any, method: str) -> bool:
    """Whether the application's class has its own ``method``."""
    return str(_owner(kind, method).__module__).partition(".")[0] not in _LIBRARIES | {"builtins", "sqlmodel"}


def _has_serializer(kind: Any, name: str) -> bool:
    serializers = (item.info.fields for item in kind.__pydantic_decorators__.field_serializers.values())
    metadata = kind.model_fields[name].metadata
    return any(name in fields or "*" in fields for fields in serializers) or any(
        type(item).__name__ in ("PlainSerializer", "WrapSerializer") for item in metadata
    )


def _is_plain(value: Any) -> bool:
    """Whether ``value`` holds only plain values, containers and open models: writing it as JSON opens no object."""
    if is_a(value, dict):
        return not _is_written_by_its_class(value) and all(map(_is_plain, value.values()))
    if is_a(value, list, tuple):
        return not _is_written_by_its_class(value) and all(map(_is_plain, value))
    if is_a(value, BaseModel):
        return is_open_model(value) and all(map(_is_plain, _own_values(value).values()))
    return value is None or is_a(value, str, int, float, *_VALUE_TYPES)


def _as_sent(value: Any, sent: Any) -> Any:
    """``value``, or what its model sends in its place."""
    if is_a(value, dict) and is_a(sent, dict):
        return {key: _as_sent(value[key], item) if key in value else item for key, item in sent.items()}
    if is_a(value, list, tuple) and is_a(sent, list, tuple) and len(value) == len(sent):
        return [_as_sent(item, item_sent) for item, item_sent in zip(value, sent)]
    if is_a(value, BaseModel) and not _is_own(type(value), "model_dump"):
        with suppress(Exception):
            return value if value.model_dump(warnings=False) == sent else sent
        return value
    return value if is_a(value, BaseModel) or _hides_its_value(value) else sent


def model_fields(model: Any) -> Any:
    """What a model holds and sends, without the fields that it leaves out of its text or its JSON."""
    kind, held = type(model), _own_values(model)
    if _is_old_model(model):
        return _old_model_fields(model, kind, held)
    left_out = {name for name, field in kind.model_fields.items() if field.exclude is True or field.repr is False}
    left_out |= {name for name, field in kind.model_computed_fields.items() if field.repr is False}
    if kind.__pydantic_decorators__.model_serializers or _is_own(kind, "model_dump"):
        # The class decides itself what the SDK sends.
        sent = model.model_dump()
        if not is_a(sent, dict):
            return sent
        return {
            name: held[name] if _hides_its_value(held.get(name)) else value
            for name, value in sent.items() if name not in left_out
        }
    if is_a(model, RootModel):
        return model.model_dump() if _has_serializer(kind, "root") else held.get("root")
    fields = {name: held[name] for name in kind.model_fields if name in held and name not in left_out}
    for name, value in list(fields.items()):
        if _is_library(kind.__module__):
            continue
        serialized = _has_serializer(kind, name)
        if serialized or _is_plain(value):
            try:
                sent = model.model_dump(include={name}, warnings=False)
            except Exception:  # noqa: BLE001 - the SDK cannot send it either
                sent = {} if serialized else {name: value}
            if name in sent:
                fields[name] = _as_sent(value, sent[name])
            else:
                del fields[name]
    fields.update(model.model_extra or {})
    for name in kind.model_computed_fields:
        if name not in left_out:
            with suppress(Exception):
                fields[name] = getattr(model, name)
    return fields


def _old_model_fields(model: Any, kind: Any, held: Dict[str, Any]) -> Any:
    if _is_own(kind, "dict"):
        sent = model.dict()
        hidden = {name for name, field in kind.__fields__.items() if field.field_info.repr is False}
        return {name: value for name, value in sent.items() if name not in hidden} if is_a(sent, dict) else sent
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
    if in_model and _hides_its_value(value):
        return text_of(value, inside=True)
    if value is None or is_a(value, str, int, float):
        return value
    try:
        if is_a(value, dict, list, tuple) and _is_written_by_its_class(value):
            return text_of(value, inside=True)
        if in_model and is_open_model(value):
            fields = model_fields(value)
            if not is_a(fields, dict):  # the value of a RootModel, or what a serializer makes of the model
                return plain(fields, in_model)
            value = fields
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


def loaded(message: Any) -> Any:
    """What a message stands for that is a lazy proxy of Django, wrapt or lazy-object-proxy. Else ``message`` itself.

    The SDK loads a message to send it. One that is not loaded yet is loaded here, once.
    """
    inner = _behind(message)
    if inner is _NOT_LOADED:
        text_of(message)
        inner = _behind(message)
    return message if inner is _NOT_LOADED else inner


_NOT_LOADED = object()


def _behind(obj: Any) -> Any:
    kind = type(obj)
    with suppress(Exception):
        if any(cls.__name__ == "LazyObject" and str(cls.__module__).startswith("django.") for cls in kind.__mro__):
            inner = _own_values(obj).get("_wrapped")
            return _NOT_LOADED if inner is None or type(inner) is object else inner
        if hasattr(kind, "__wrapped__") and "Lazy" not in kind.__name__:
            if hasattr(kind, "__resolved__") and not object.__getattribute__(obj, "__resolved__"):
                return _NOT_LOADED
            return object.__getattribute__(obj, "__wrapped__")
    return obj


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
    if is_a(obj, RootModel) and is_a(root := _own_values(obj).get("root"), dict, BaseModel):
        # The SDK sends the value of a RootModel, such as one of several types of messages.
        return request_fields(root, names)
    if is_open_model(obj):
        try:
            return model_fields(obj)
        except Exception:  # noqa: BLE001 - a serializer that fails; the SDK cannot send it either
            return text_of(obj)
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
