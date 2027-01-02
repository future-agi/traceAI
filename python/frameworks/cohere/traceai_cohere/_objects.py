"""How values of a request are recorded: dicts, lists and models as JSON, any other object with its text.

A pydantic model of the application is recorded as it is sent: with what its ``model_dump()`` gives.

Only values that an object already holds are read. A property, a lazy field or ``__class__`` of a lazy object can run
code of the application, for example the query of a database row, and the SDK would then send another request.
"""

import dataclasses
import inspect
from collections import deque
from contextlib import suppress
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from itertools import islice
from pathlib import PurePath
from types import FunctionType, MemberDescriptorType, ModuleType
from typing import Any, Callable, Dict, List, Mapping, Set, Tuple
from uuid import UUID

from pydantic import BaseModel, RootModel, TypeAdapter

# Values whose text is the value.
_IP_TYPES = (IPv4Address, IPv4Network, IPv6Address, IPv6Network)
_VALUE_TYPES = (date, time, timedelta, Decimal, Enum, PurePath, UUID, *_IP_TYPES)
_LIBRARIES = frozenset({"pydantic", "pydantic_core", "sqlmodel", "cohere"})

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
    """Whether a class is of pydantic, SQLModel or the SDK.``cohere_tools`` can be a module of the application."""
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


def _extra(model: BaseModel) -> Dict[str, Any]:
    """The values that a model holds besides its fields."""
    return getattr(model, "__pydantic_extra__", None) or {}


def _is_unloaded_row(obj: Any) -> bool:
    """A row of SQLAlchemy that is not fully loaded. Its text can run a query."""
    return bool(getattr(_own_values(obj).get("_sa_instance_state"), "unloaded", None))


def _loads_fields(obj: Any) -> bool:
    """A dataclass with a field that is loaded when it is read, such as a row. Writing it as JSON reads every field."""
    kind = type(obj)
    if not dataclasses.is_dataclass(kind) or is_a(obj, BaseModel):
        return False
    held = _own_values(obj)
    missing = (vars(_owner(kind, field.name)).get(field.name) for field in dataclasses.fields(kind) if field.name not in held)
    return any(hasattr(type(member), "__get__") and not isinstance(member, MemberDescriptorType) for member in missing)


def _holds(obj: Any, is_wanted: Callable[[Any], bool], if_too_many: bool = False) -> bool:
    """Whether ``is_wanted`` is true for a value inside ``obj``. Only held values are read, and not too many."""
    level, seen, searched = [obj], {id(obj)}, 0
    while level:
        parts = []
        for holder in level:
            if searched > _MAX_SEARCHED:
                return if_too_many
            held = _own_values(holder)
            if holder is not obj and is_wanted(holder):
                return True
            values = list(islice(held.values(), _MAX_SEARCHED))
            if is_a(holder, BaseModel):
                values += islice(_extra(holder).values(), _MAX_SEARCHED)
            elif is_a(holder, dict):
                values += islice(dict.values(holder), _MAX_SEARCHED)
            elif is_a(holder, list, tuple, set, frozenset, deque):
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


def _has_generated_text(kind: type) -> bool:
    """Whether ``repr()`` of a class was written by ``@dataclass``."""
    code = getattr(inspect.unwrap(vars(_owner(kind, "__repr__")).get("__repr__")), "__code__", None)
    return dataclasses.is_dataclass(kind) and getattr(code, "co_filename", None) == "<string>"


def _text_around_row(obj: Any, inside: bool) -> Any:
    """The text of an object that holds a row that is not fully loaded, else ``None``."""
    kind = type(obj)
    if not _holds(obj, _is_unloaded_row):
        return None
    if _has_generated_text(kind) and (inside or _owner(kind, "__str__") is object):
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
    return (is_a(obj, BaseModel) or _is_old_model(obj)) and _is_open_kind(type(obj))


@lru_cache(maxsize=1024)
def _is_open_kind(kind: type) -> bool:
    owners = (_owner(kind, name) for name in ("__str__", "__repr__", "__repr_str__", "__repr_args__"))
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
    return str(_owner(kind, method).__module__).partition(".")[0] not in _LIBRARIES | {"builtins"}


_ANY = TypeAdapter(Any)
_NOT_HELD = object()


def _shows_all_fields(obj: Any) -> bool:
    """A model or a dataclass of pydantic without a text of its own: its text can have more than what is sent."""
    if not hasattr(type(obj), "__pydantic_serializer__"):
        return False
    if is_a(obj, BaseModel):
        return is_open_model(obj) and not _is_unloaded_row(obj)
    return _has_generated_text(type(obj))


@lru_cache(maxsize=1024)
def _left_out(kind: Any) -> Set[str]:
    """The fields that a model or a dataclass does not have in its text or its JSON."""
    if not issubclass(kind, BaseModel):
        return {field.name for field in dataclasses.fields(kind) if not field.repr}
    names = {name for name, field in kind.model_fields.items() if field.exclude is True or field.repr is False}
    return names | {name for name, field in kind.model_computed_fields.items() if field.repr is False}


def _sent(model: Any) -> Any:
    """What the SDK sends for a model: the model decides it with its fields, types and serializers."""
    kind = type(model)
    if _is_own(kind, "model_dump"):
        return model.model_dump()
    try:
        return model.model_dump(warnings=False)
    except Exception:  # noqa: BLE001 - a computed field that raises; the SDK cannot send the model either
        return model.model_dump(warnings=False, exclude=set(kind.model_computed_fields))


def _recorded(held: Any, sent: Any, shown: Tuple[str, ...] = ()) -> Any:
    """``sent``, with the text of an object where the object is sent as it is. Never a value that is only held.

    Fields with ``repr=False`` are left out, except those of ``shown``.
    """
    if held is _NOT_HELD or sent is held:
        return sent
    if is_a(held, BaseModel) and is_open_model(held):
        values = {**_own_values(held), **_extra(held)}
        if is_a(held, RootModel):
            return _recorded(values.get("root", _NOT_HELD), sent, shown)
        if not is_a(sent, dict):
            return sent
        hidden = _left_out(type(held)).difference(shown)
        return {name: _recorded(values.get(name, _NOT_HELD), item) for name, item in sent.items() if name not in hidden}
    if _hides_its_value(held):
        return held if sent == held else sent
    is_container = is_a(held, dict, list, tuple) and not _is_written_by_its_class(held)
    if is_container and is_a(held, dict) and is_a(sent, dict):
        return {key: _recorded(held.get(key, _NOT_HELD), item) for key, item in sent.items()}
    if is_container and is_a(sent, list, tuple) and len(held) == len(sent):
        return [_recorded(item, item_sent) for item, item_sent in zip(held, sent)]
    if is_container or held is None or is_a(held, str, int, float, *_VALUE_TYPES):
        return sent
    has_own_text = is_a(held, BaseModel) or (dataclasses.is_dataclass(type(held)) and not _has_generated_text(type(held)))
    if has_own_text or not (_shows_all_fields(held) or _holds(held, _shows_all_fields, if_too_many=True)):
        with suppress(Exception):
            if _ANY.dump_python(held, warnings=False) == sent:
                return held
    if is_a(sent, dict) and dataclasses.is_dataclass(type(held)):
        hidden = _left_out(type(held)).difference(shown)
        return {name: _recorded(_held(held, name), item) for name, item in sent.items() if name not in hidden}
    return sent


def model_fields(model: Any, shown: Tuple[str, ...] = ()) -> Any:
    """What the SDK sends for a model, without the fields that the model leaves out of its text."""
    kind, held = type(model), _own_values(model)
    if _is_old_model(model):
        return _old_model_fields(model, kind, held, shown)
    if _is_library(kind.__module__) and not is_a(model, RootModel):  # a type of the SDK
        hidden = _left_out(kind)
        fields = {name: held[name] for name in kind.model_fields if name in held and name not in hidden}
        return {**fields, **(model.model_extra or {})}
    if _holds(model, _loads_fields):
        return f"<{kind.__name__}>"
    return _recorded(model, _sent(model), shown)


def _old_model_fields(model: Any, kind: Any, held: Dict[str, Any], shown: Tuple[str, ...]) -> Any:
    hidden = {name for name, field in kind.__fields__.items() if field.field_info.repr is False}.difference(shown)
    if _is_own(kind, "dict"):
        sent = model.dict()
        return {name: value for name, value in sent.items() if name not in hidden} if is_a(sent, dict) else sent
    fields = {}
    for name, field in kind.__fields__.items():
        if name not in held or field.field_info.exclude is not None or name in hidden:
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


def request_fields(obj: Any, names: Tuple[str, ...], shown: Tuple[str, ...] = ()) -> Any:
    """The fields of a dict or a model, or those of ``names`` that another object holds. Else the text of the object.

    The values are the ones of the object: ``plain()`` makes them ready for JSON. A model leaves out its fields with
    ``repr=False``, except those of ``shown``.
    """
    if obj is None:
        return {}
    if is_a(obj, dict) and not _is_written_by_its_class(obj):
        return obj
    if is_a(obj, RootModel) or is_open_model(obj):
        try:
            if not is_a(obj, RootModel):
                return model_fields(obj, shown)
            # The SDK sends the value of a RootModel, such as one of several types of messages.
            root = _own_values(obj).get("root", _NOT_HELD)
            root = f"<{type(obj).__name__}>" if _holds(obj, _loads_fields) else _recorded(root, _sent(obj), shown)
        except Exception:  # noqa: BLE001 - a serializer that fails; the SDK cannot send it either
            return f"<{type(obj).__name__}>"
        is_value = root is None or is_a(root, str, int, float, list, tuple, *_VALUE_TYPES)
        return plain(root, in_model=True) if is_value else request_fields(root, names, shown)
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
