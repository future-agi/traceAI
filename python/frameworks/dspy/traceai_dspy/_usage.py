"""Token counts of the requests that DSPy's own engine sends.

DSPy 3.4 and later can send a model request itself instead of through LiteLLM. No
provider instrumentor sees such a request, so its tokens are recorded on the LM span.
A request through LiteLLM or another engine is left to the instrumentor of that
library, and an answer from DSPy's cache sends no request: each token counts once.
"""

import logging
from threading import Lock
from typing import Any

from opentelemetry import context

logger = logging.getLogger(__name__)

ENGINES = ("LM15Engine", "AsyncLM15Engine")
_LM_CALL = context.create_key("traceai-dspy-lm-usage")
_COUNTERS = {
    "input_tokens": "gen_ai.usage.input_tokens",
    "output_tokens": "gen_ai.usage.output_tokens",
    "total_tokens": "gen_ai.usage.total_tokens",
    "cache_read_tokens": "gen_ai.usage.cache_read_tokens",
    "cache_write_tokens": "gen_ai.usage.cache_write_tokens",
}


class LMUsage:
    """What the requests of one LM call used. One call sends several with ``n=2``."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counts: dict[str, int] = {}

    def attach_to(self, ctx: context.Context) -> context.Context:
        return context.set_value(_LM_CALL, self, ctx)

    def add(self, usage: Any) -> None:
        with self._lock:
            for name, attribute in _COUNTERS.items():
                count = getattr(usage, name, None)
                if isinstance(count, int):
                    self._counts[attribute] = self._counts.get(attribute, 0) + count

    def attributes(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


def native_engine_classes() -> list[type]:
    """The classes of DSPy's own engine; none on releases that only use LiteLLM."""
    try:
        from dspy.clients.engines import lm15_engine
    except ImportError:
        return []
    return [cls for name in ENGINES if (cls := getattr(lm15_engine, name, None))]


def _record(source: Any) -> None:
    """Add ``source.usage`` to the LM call it belongs to. Never fails the request."""
    try:
        lm_call = context.get_value(_LM_CALL)
        if isinstance(lm_call, LMUsage):
            lm_call.add(getattr(source, "usage", None))
    except Exception as error:
        logger.debug("Token usage was not recorded: %s", type(error).__name__)


class _EngineWrapper:
    def __init__(self, tracer: Any, **kwargs: Any) -> None:
        self._enabled = True


class CompleteWrapper(_EngineWrapper):
    def __call__(self, wrapped, instance, args, kwargs):
        response = wrapped(*args, **kwargs)
        if self._enabled:
            _record(response)
        return response


class AsyncCompleteWrapper(_EngineWrapper):
    async def __call__(self, wrapped, instance, args, kwargs):
        response = await wrapped(*args, **kwargs)
        if self._enabled:
            _record(response)
        return response


class StreamWrapper(_EngineWrapper):
    def __call__(self, wrapped, instance, args, kwargs):
        events = wrapped(*args, **kwargs)
        try:
            for event in events:
                # Only the end event of a stream has a usage.
                if self._enabled:
                    _record(event)
                yield event
        finally:
            events.close()


class AsyncStreamWrapper(_EngineWrapper):
    async def __call__(self, wrapped, instance, args, kwargs):
        events = wrapped(*args, **kwargs)
        try:
            async for event in events:
                if self._enabled:
                    _record(event)
                yield event
        finally:
            await events.aclose()
