"""One span per model request, without turning off any other tracing."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import get_ident
from typing import Any, Callable, Iterator, Optional

from openai import AsyncOpenAI, OpenAI
from openai.resources.chat.completions import AsyncCompletions, Completions
from opentelemetry.context import attach, detach, get_value, set_value
from wrapt import FunctionWrapper

# A plain string and not create_key(): traceAI-portkey sets and reads the same mark.
_KEY = "traceai_recorded_model_request"
_HOLDER = ContextVar(_KEY)

# What the traceAI integrations of the OpenAI client wrap.
_CLIENT_METHODS = (
    (OpenAI, "request"),
    (AsyncOpenAI, "request"),
    (Completions, "create"),
    (AsyncCompletions, "create"),
)


@contextmanager
def recorded_request(thread: Optional[int] = None) -> Iterator[None]:
    """Run the provider work of a request that already has its span.

    LiteLLM starts callbacks in other threads before the request returns. A synchronous
    request names its thread, because LiteLLM gives its callbacks a copy of the context.
    The work of an async request can move between threads with a copy of the context, but
    its callbacks get at most the OpenTelemetry context, from the threading integration.
    """
    for client, method in _CLIENT_METHODS:
        _skip_recorded_requests(vars(client).get(method))
    request = {"running": True, "thread": thread, "holder": _HOLDER}
    token = attach(set_value(_KEY, request))
    _HOLDER.set(request)
    try:
        yield
    finally:
        # Callbacks keep a copy of the context. Their own model requests are not this one.
        request["running"] = False
        _HOLDER.set(None)
        detach(token)


def is_recorded() -> bool:
    request = get_value(_KEY)
    return bool(
        request
        and request["running"]
        and request["thread"] in (None, get_ident())
        and request["holder"].get(None) is request
    )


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
