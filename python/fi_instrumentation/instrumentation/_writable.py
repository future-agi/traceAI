"""A copy of a value that ``json.dumps()`` can write, for the values it refuses.

``json.dumps()`` raises for a key that is not text, a value that contains itself, a value that is nested too deep and a
very long integer. The copy keeps everything else as it is. It is made without recursion, and only when it is needed.
"""

import math
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from typing import Any, Callable, Dict, List
from uuid import UUID

_CIRCULAR = "<circular>"
_CUT = "..."
# Containers that are in the value several times are written each time, up to this many entries. Objects that all refer
# to each other have more ways through them than can be written.
_MAX_REPEATED_ENTRIES = 50_000
# json.dumps() writes a key of these types itself.
_KEY_TYPES = (str, int, float)
# Keys that are one plain value. Their text is the value.
_PLAIN_TYPES = (bytes, date, time, timedelta, Decimal, PurePath, UUID)
_LEAVE = object()


def writable(value: Any, text: Callable[[Any], str], max_depth: int, *, sort_keys: bool = False, allow_nan: bool = True) -> Any:
    """The copy. ``text`` writes a plain value that is a key. Deeper than ``max_depth`` it says ``...``."""

    def name_of(key: Any) -> Any:
        if key is not None and not issubclass(type(key), _KEY_TYPES):
            return key_name(key, text)
        is_infinite = issubclass(type(key), float) and not allow_nan and not math.isfinite(key)
        if type(key) is str or not (sort_keys or is_infinite or _is_long(key)):
            return key
        return _constant(key) or (str.__str__(key) if issubclass(type(key), str) else _number(key))

    def entry(item: Any) -> Any:
        kind = type(item)
        if issubclass(kind, int) and _is_long(item):
            return _number(item)
        if issubclass(kind, float) and not allow_nan and not math.isfinite(item):
            return None
        return item

    root: List[Any] = [None]
    # What to copy, where the copy goes, and how deep it is. _LEAVE in place of the copy's place: this container is done.
    pending: List[Any] = [(value, root, 0, 0)]
    above, seen, repeated = set(), set(), 0
    while pending:
        item, place, slot, depth = pending.pop()
        if place is _LEAVE:
            above.discard(item)
            continue
        is_dict = issubclass(type(item), dict)
        if not is_dict and not issubclass(type(item), (list, tuple)):
            place[slot] = entry(item)
            continue
        if id(item) in above:
            place[slot] = _CIRCULAR
            continue
        if depth >= max_depth:
            place[slot] = _CUT
            continue
        try:
            entries = _items(item) if is_dict else _elements(item)
        except Exception:  # noqa: BLE001 - a dict class of the application that cannot be read
            place[slot] = f"<{type(item).__name__}>"
            continue
        if id(item) in seen:
            repeated += len(entries) + 1
            if repeated > _MAX_REPEATED_ENTRIES:
                place[slot] = _CUT
                continue
        seen.add(id(item))
        above.add(id(item))
        pending.append((id(item), _LEAVE, 0, 0))
        copy: Any = {} if is_dict else [None] * len(entries)
        place[slot] = copy
        numbers: Dict[Any, int] = {}
        for index, part in enumerate(entries):
            if is_dict:
                index, part = unused(name_of(part[0]), copy, numbers), part[1]
            if issubclass(type(part), (dict, list, tuple)):
                copy[index] = None  # keeps the order
                pending.append((part, copy, index, depth + 1))
            else:
                copy[index] = entry(part)
    return root[0]


def key_name(key: Any, text: Callable[[Any], str]) -> str:
    """The name of a key that JSON cannot hold: one plain value as its text, any other key as its type.

    The values in a tuple or an object have no names, so the rules for credentials cannot see what they are.
    """
    kind = type(key)
    if issubclass(kind, Enum) and type(key._name_) is str:
        return f"{kind.__name__}.{key._name_}"
    return text(key) if issubclass(kind, _PLAIN_TYPES) else f"<{kind.__name__}>"


def unused(name: Any, entries: Dict[Any, Any], numbers: Dict[Any, int]) -> Any:
    """``name``, with a number when it is in ``entries``: two keys can have the same name, and both entries stay."""
    free = name
    while free in entries:
        numbers[name] = numbers.get(name, 1) + 1
        free = f"{name} {numbers[name]}"
    return free


def _items(mapping: Dict[Any, Any]) -> List[Any]:
    for attempt in range(3):
        try:
            return list(mapping.items())
        except RuntimeError:  # another thread adds to it
            if attempt == 2:
                raise
    return []


def _elements(sequence: Any) -> List[Any]:
    # As json.dumps() reads them: a list class of the application cannot give others.
    kind = list if issubclass(type(sequence), list) else tuple
    return list(kind.__iter__(sequence))


def _constant(key: Any) -> str:
    return {None: "null", True: "true", False: "false"}[key] if key is None or type(key) is bool else ""


def _is_long(number: Any) -> bool:
    # Python refuses to write an integer with more digits than its limit, 4,300 by default and 640 at least.
    return issubclass(type(number), int) and int.bit_length(number) > 2_000


def _number(number: Any) -> str:
    kind = int if issubclass(type(number), int) else float
    try:
        return kind.__repr__(number)
    except ValueError:
        return hex(number)
