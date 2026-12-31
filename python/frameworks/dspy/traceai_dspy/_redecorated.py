"""Methods of adapters that DSPy decorates again for each subclass.

DSPy decorates ``format`` and ``parse`` of an adapter class with ``with_callbacks`` again for every subclass, also the
inherited ones. Before DSPy 2.6.17 the outer decorator looks for an argument ``self``, which the inner one does not
have, so a subclass cannot be called while any callback is set.
"""

from collections.abc import Iterator
from functools import partial
from inspect import isfunction
from types import CodeType
from typing import Any

from dspy.utils import callback as dspy_callback

from traceai_dspy._context import _ContextGuard


def _codes() -> Iterator[CodeType]:
    pending = [function.__code__ for function in vars(dspy_callback).values() if isfunction(function)]
    while pending:
        code = pending.pop()
        pending.extend(const for const in code.co_consts if isinstance(const, CodeType))
        yield code


# Later releases also know the argument name of the inner decorator, ``instance``.
_CAN_BE_REPEATED = any("instance" in code.co_consts for code in _codes())


def _is_decorated(method: Any) -> bool:
    file = dspy_callback.with_callbacks.__code__.co_filename
    return isfunction(method) and method.__code__.co_filename == file and hasattr(method, "__wrapped__")


def guard_of_redecorated(method: Any) -> Any:
    """The guard for a method that this DSPy cannot call because it is decorated again, else ``None``."""
    once = _decorated_once(method)
    return None if once is method else partial(_OneCallbackGuard, method=once)


def _decorated_once(method: Any) -> Any:
    """``method`` with one decorator, as DSPy made it for the class that defines it."""
    while not _CAN_BE_REPEATED and _is_decorated(method):
        inner = method.__wrapped__
        while isinstance(getattr(inner, "_self_wrapper", None), _ContextGuard):
            inner = inner.__wrapped__
        if not _is_decorated(inner):
            break
        method = inner
    return method


class _OneCallbackGuard(_ContextGuard):
    """Calls ``method`` in place of the method that is decorated twice."""

    def __init__(self, tracer: Any, *, method: Any, **kwargs: Any) -> None:
        super().__init__(tracer, **kwargs)
        self._method = method

    def __call__(self, wrapped, instance, args, kwargs):
        if self._enabled and instance is not None:
            wrapped = self._method.__get__(instance, type(instance))
        return super().__call__(wrapped, instance, args, kwargs)
