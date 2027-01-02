"""Keep callback context changes inside a DSPy operation's lexical scope."""

import logging
from collections.abc import Callable, Iterator
from inspect import iscoroutinefunction, isfunction
from typing import Any

import dspy
from dspy.teleprompt import teleprompt
from dspy.teleprompt.teleprompt import Teleprompter
from dspy.utils.callback import with_callbacks
from opentelemetry import context

logger = logging.getLogger(__name__)
_CALL_SCOPE = context.create_key("traceai-dspy-call-scope")


def callback_roots() -> list[type]:
    # DSPy has callbacks since 2.5.17, BaseLM since 2.5.23 and Tool since 2.5.42.
    lm_base = getattr(dspy, "BaseLM", dspy.LM)
    roots = [dspy.Module, lm_base, dspy.Adapter, Teleprompter]
    roots.extend(
        cls
        for name in (
            "Tool",
            "Retrieve",
            "Evaluate",
            "CodeInterpreter",
            "PythonInterpreter",
            "LocalInterpreter",
        )
        if isinstance(cls := getattr(dspy, name, None), type)
    )
    # TypeSafe and the concrete interpreters implement DSPy's callback protocol
    # structurally: they do not inherit BaseLM / CodeInterpreter. TypeSafe is
    # not re-exported at the top level, and is absent on older DSPy releases.
    try:
        from dspy.clients.typesafe import TypeSafe
    except ModuleNotFoundError as exc:
        if exc.name != "dspy.clients.typesafe":
            raise
    else:
        roots.append(TypeSafe)
    return roots


def callback_classes() -> Iterator[type]:
    pending = callback_roots()
    seen = set()
    while pending:
        cls = pending.pop()
        if cls not in seen:
            seen.add(cls)
            pending.extend(cls.__subclasses__())
            yield cls


def callback_methods(cls: type) -> Iterator[tuple[str, type]]:
    """Find native boundaries, not arbitrary application methods.

    DSPy decorates different methods across versions (e.g. LM.__call__ versus
    BaseLM.__call__, and optimizer compile methods). Match its decorator rather
    than adding tracing to methods that don't participate in that lifecycle.
    """
    decorator_files = {with_callbacks.__code__.co_filename}
    # DSPy 3.x's compile deduplication wrapper holds with_callbacks in a
    # closure, rather than exposing it through the __wrapped__ chain.
    compile_decorator = getattr(teleprompt, "_with_compile_callbacks", None)
    if compile_decorator is not None:
        decorator_files.add(compile_decorator.__code__.co_filename)
    for name, method in list(vars(cls).items()):
        if isinstance(getattr(method, "_self_wrapper", None), _ContextGuard):
            continue
        candidate = method
        while isfunction(candidate) and hasattr(candidate, "__wrapped__"):
            if candidate.__code__.co_filename in decorator_files:
                wrapper = (
                    _AsyncContextGuard if iscoroutinefunction(method) else _ContextGuard
                )
                yield name, wrapper
                break
            candidate = candidate.__wrapped__


class _SubclassGuard:
    def __init__(self, original: Any, patch_class: Any) -> None:
        self._original = original
        self._patch_class = patch_class
        self._enabled = True

    def __call__(self, cls: type, **kwargs: Any) -> None:
        # Preserve DSPy's own hooks, including automatic callback decoration of
        # custom adapters and optimizers created after instrument().
        self._original.__get__(None, cls)(**kwargs)
        if self._enabled:
            self._patch_class(cls)


class CallScope:
    """One DSPy call, which ends the call's span after every end callback has run.

    Before DSPy 3.5.1 the end callbacks run in the order of the start callbacks, not
    LIFO. The tracing callback starts its span first, so without this scope an
    application callback would find the span of the call on start, but not on end. It
    could also restore an already-ended span as the current one.
    """

    def __enter__(self) -> None:
        self.call_id: str | None = None
        self.finish: Callable[[], None] | None = None
        self._token = context.attach(context.set_value(_CALL_SCOPE, self))

    def __exit__(self, *exc_info: object) -> None:
        try:
            if self.finish is not None:
                self.finish()
        except Exception as error:
            # Outside of DSPy's own handling of callback errors: never fail the call.
            logger.warning("A DSPy span was not ended: %s", type(error).__name__)
        finally:
            context.detach(self._token)


def current_call_scope() -> CallScope | None:
    scope = context.get_value(_CALL_SCOPE)
    return scope if isinstance(scope, CallScope) else None


class _ContextGuard:
    def __init__(self, tracer: Any, **kwargs: Any) -> None:
        self._enabled = True

    def __call__(self, wrapped, instance, args, kwargs):
        if not self._enabled:
            return wrapped(*args, **kwargs)
        with CallScope():
            return wrapped(*args, **kwargs)


class _AsyncContextGuard(_ContextGuard):
    async def __call__(self, wrapped, instance, args, kwargs):
        if not self._enabled:
            return await wrapped(*args, **kwargs)
        # Attach in the executing task, never when the coroutine is created.
        with CallScope():
            return await wrapped(*args, **kwargs)
