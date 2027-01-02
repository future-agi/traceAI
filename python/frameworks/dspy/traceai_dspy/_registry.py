"""Have DSPy run a callback for every call without writing to ``dspy.settings``.

The settings belong to the application: it can replace their callbacks at any time, and
only the thread or task that configured DSPy first may write to them.
"""

import sys
from typing import Any

import dspy
from dspy.utils import callback as dspy_callback


def register(callback: Any) -> list[tuple[type, str, Any, Any, bool]]:
    """Start running ``callback``; return the patches made for it, to be undone by the caller."""
    if hasattr(dspy_callback, "register_callback"):
        dspy_callback.register_callback(callback)
        return []
    # Before DSPy 3.5.1 every call reads its callbacks with settings.get("callbacks").
    settings_class = type(dspy.settings)
    original = settings_class.__dict__.get("get")

    def get(self: Any, key: str, default: Any = None) -> Any:
        # DSPy 2.5.17 to 2.5.35 have no such method and find it with __getattr__.
        read = original.__get__(self) if original else self.__getattr__("get")
        value = read(key, default)
        if key != "callbacks" or not isinstance(value, list):
            return value
        # The application reads its own list, without the callback in it. Compared by name:
        # DSPy code that cloudpickle rebuilt with a class has a namespace of its own.
        if sys._getframe(1).f_globals.get("__name__") != dspy_callback.__name__:
            return value
        return [callback, *value]

    settings_class.get = get
    return [(settings_class, "get", original, get, original is not None)]


def unregister(callback: Any) -> None:
    if hasattr(dspy_callback, "unregister_callback"):
        dspy_callback.unregister_callback(callback)
