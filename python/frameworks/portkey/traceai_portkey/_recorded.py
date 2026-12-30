"""One span per model request, without turning off any other tracing."""

import sys
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import get_ident
from typing import Any, Callable, Iterator

from opentelemetry.context import attach, detach, get_value, set_value
from wrapt import FunctionWrapper

# A plain string and not create_key(): traceAI-litellm sets and reads the same mark.
_KEY = "traceai_recorded_model_request"
_HOLDER = ContextVar(_KEY)


@contextmanager
def recorded_request() -> Iterator[None]:
    """Run the provider work of a request that already has its span."""
    # Portkey before 1.6 sends through the OpenAI client; later versions have their own copy.
    openai = sys.modules.get("openai")
    for name in ("OpenAI", "AsyncOpenAI"):
        if client := getattr(openai, name, None):
            _skip_recorded_requests(vars(client).get("request"))
    # LiteLLM names the only thread of a request, because it starts callbacks in others.
    request = {"running": True, "thread": None, "holder": _HOLDER}
    token = attach(set_value(_KEY, request))
    _HOLDER.set(request)
    try:
        yield
    finally:
        # A copy of the context can live on. Later model requests are not this one.
        request["running"] = False
        _HOLDER.set(None)
        detach(token)


def is_recorded() -> bool:
    request = get_value(_KEY)
    return bool(
        request
        and request["running"]
        and request["thread"] in (None, get_ident())
        # The threading integration carries only the OpenTelemetry context to other work.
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
