"""One span per model request, without turning off any other tracing."""

import sys
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import get_ident
from typing import Any, Callable, Dict, Iterator, Optional

from openai import AsyncOpenAI, OpenAI
from openai.resources.chat.completions import AsyncCompletions, Completions
from opentelemetry.context import attach, detach, get_value, set_value
from wrapt import FunctionWrapper

# A plain string and not create_key(): traceAI-portkey sets and reads the same mark.
_KEY = "traceai_recorded_model_request"
_HOLDER = ContextVar(_KEY)
# LiteLLM calls the callbacks of the application from this module, some of them inside a request.
_CALLBACKS = "litellm.litellm_core_utils.litellm_logging"
# LiteLLM calls its public functions again from these modules to answer the same request:
# the Responses API of a provider without one, fallbacks and retries.
_CONTINUING = ("litellm.responses.", "litellm.litellm_core_utils.fallback_utils", "litellm.utils")

# What the traceAI integrations of the OpenAI client wrap.
_CLIENT_METHODS = (
    (OpenAI, "request"),
    (AsyncOpenAI, "request"),
    (Completions, "create"),
    (AsyncCompletions, "create"),
)


class _Holder:
    """The request of this context, unless code of the application inside it asks: a callback or
    an own provider class. Both packages read it."""

    @staticmethod
    def get(default: Any = None) -> Any:
        request = _HOLDER.get(default)
        if not request or request["own_provider"]:
            return default
        frame = sys._getframe()
        # A callback can make a request with a callback of its own: look no further than the last one.
        while frame is not None and frame is not request["caller"]:
            if frame.f_globals.get("__name__") == _CALLBACKS:
                return default
            frame = frame.f_back
        return request


@contextmanager
def recorded_request(
    caller: Any, thread: Optional[int] = None, own_provider: bool = False
) -> Iterator[Dict[str, Any]]:
    """Run the provider work of a request that already has its span, started by the frame *caller*.

    LiteLLM starts callbacks in other threads before the request returns. A synchronous
    request names its thread, because LiteLLM gives its callbacks a copy of the context.
    The work of an async request can move between threads with a copy of the context, but
    its callbacks get at most the OpenTelemetry context, from the threading integration.

    The model requests that an own provider class of the application makes are its own.
    ``own_provider`` of the result says whether one answers. A fallback can change it.
    """
    for client, method in _CLIENT_METHODS:
        _skip_recorded_requests(vars(client).get(method))
    request = {
        "running": True, "thread": thread, "holder": _Holder, "caller": caller,
        "own_provider": bool(own_provider),
    }
    token = attach(set_value(_KEY, request))
    outer = _HOLDER.get(None)
    _HOLDER.set(request)
    try:
        yield request
    finally:
        # Callbacks keep a copy of the context. Their own model requests are not this one.
        request.update(running=False, caller=None)
        _HOLDER.set(outer)
        detach(token)


def is_recorded() -> bool:
    request = get_value(_KEY)
    return bool(
        request
        and request["running"]
        and request["thread"] in (None, get_ident())
        and request["holder"].get(None) is request
    )


def continues_request(caller: Any, own_provider: bool) -> bool:
    """Whether a call from the frame *caller* is part of a request that already has its span.

    Everything inside the work of an ordinary provider is. While an own provider class
    answers, only what LiteLLM itself calls is. *own_provider* says who answers this call.
    """
    request = get_value(_KEY)
    if not is_recorded() and not (
        request
        and request["running"]
        and request.get("own_provider")
        and _module(caller).startswith(_CONTINUING)
        and not _through_router(caller, request["caller"])
    ):
        return False
    request["own_provider"] = bool(own_provider)
    return True


def _module(frame: Any) -> str:
    return str(frame.f_globals.get("__name__")) if frame is not None else ""


def _through_router(frame: Any, caller: Any) -> bool:
    """Whether a Router asks inside the request that the frame *caller* started.

    Current LiteLLM versions run its attempts through fallback_utils too. Only an own provider
    class or a callback can use a Router there: a Router that started the request is further out.
    """
    while frame is not None and frame is not caller:
        if _module(frame).startswith("litellm.router"):
            return True
        frame = frame.f_back
    return False


def _skip_recorded_requests(function: Any) -> None:
    """Teach the traceAI wrappers around an OpenAI client method the mark.

    Released versions know only the general OpenTelemetry switch, which also turns off web
    request spans, the trace header and spans of the application.
    """
    while isinstance(function, FunctionWrapper):
        wrapper = type(function._self_wrapper)
        if (
            wrapper.__module__.startswith("traceai_")
            and "_skips_recorded_requests" not in vars(wrapper)
        ):
            wrapper._skips_recorded_requests = True
            wrapper.__call__ = _unless_recorded(wrapper.__call__)
        function = function.__wrapped__


def _unless_recorded(trace_request: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(trace_request)
    def call(self: Any, wrapped: Any, instance: Any, args: Any, kwargs: Any) -> Any:
        if is_recorded():
            return wrapped(*args, **kwargs)
        return trace_request(self, wrapped, instance, args, kwargs)

    return call
