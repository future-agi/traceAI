"""Token counts of the requests that DSPy's own engine sends.

DSPy 3.4 and later can send a model request itself instead of through LiteLLM. No
provider instrumentor sees such a request, so its tokens are recorded on the LM span.
A request through LiteLLM or another engine is left to the instrumentor of that
library, and an answer from DSPy's cache sends no request: each token counts once.
"""

import logging
from typing import Any

from opentelemetry import context

logger = logging.getLogger(__name__)

ENGINES = ("LM15Engine", "AsyncLM15Engine")
_LM_CALL = context.create_key("traceai-dspy-lm-usage")
_COUNTERS = {
    "prompt_tokens": "gen_ai.usage.input_tokens",
    "completion_tokens": "gen_ai.usage.output_tokens",
    "total_tokens": "gen_ai.usage.total_tokens",
    "cached_tokens": "gen_ai.usage.cache_read_tokens",
    "cache_creation_tokens": "gen_ai.usage.cache_write_tokens",
}


class LMUsage:
    """What the requests of one LM call used. One call sends several with ``n=2``."""

    def __init__(self) -> None:
        # Requests can end in several threads. Appending needs no lock, which a child process
        # made by fork could find held for ever.
        self._requests: list[dict] = []

    def attach_to(self, ctx: context.Context) -> context.Context:
        return context.set_value(_LM_CALL, self, ctx)

    def add(self, usage: dict) -> None:
        self._requests.append({**usage, **(usage.get("prompt_tokens_details") or {})})

    def attributes(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for counts in list(self._requests):
            for name, attribute in _COUNTERS.items():
                count = counts.get(name)
                if isinstance(count, int):
                    totals[attribute] = totals.get(attribute, 0) + count
        return totals


def native_engine_classes() -> list[type]:
    """The classes of DSPy's own engine; none on releases that only use LiteLLM."""
    try:
        from dspy.clients.engines import lm15_engine
    except ImportError:
        return []
    return [cls for name in ENGINES if (cls := getattr(lm15_engine, name, None))]


def _record(source: Any, engine: Any, args: tuple, kwargs: dict) -> None:
    """Add ``source.usage`` to the LM call it belongs to. Never fails the request.

    DSPy reads the counters, as for ``lm.history``: in DSPy 3.4 they are the provider's
    own, without the thinking tokens of Gemini or the cached input of Anthropic.
    """
    try:
        lm_call = context.get_value(_LM_CALL)
        if isinstance(lm_call, LMUsage) and getattr(source, "usage", None) is not None:
            from dspy.clients.call_result import usage_dict

            request = args[0] if args else kwargs["request"]
            lm_call.add(usage_dict(source, engine.resolve(request.model).provider))
    except Exception as error:
        logger.debug("Token usage was not recorded: %s", type(error).__name__)


class _EngineWrapper:
    def __init__(self, tracer: Any, **kwargs: Any) -> None:
        self._enabled = True


class CompleteWrapper(_EngineWrapper):
    def __call__(self, wrapped, instance, args, kwargs):
        response = wrapped(*args, **kwargs)
        if self._enabled:
            _record(response, instance, args, kwargs)
        return response


class AsyncCompleteWrapper(_EngineWrapper):
    async def __call__(self, wrapped, instance, args, kwargs):
        response = await wrapped(*args, **kwargs)
        if self._enabled:
            _record(response, instance, args, kwargs)
        return response


class StreamWrapper(_EngineWrapper):
    def __call__(self, wrapped, instance, args, kwargs):
        events = wrapped(*args, **kwargs)
        try:
            for event in events:
                # Only the end event of a stream has a usage.
                if self._enabled:
                    _record(event, instance, args, kwargs)
                yield event
        finally:
            events.close()


class AsyncStreamWrapper(_EngineWrapper):
    async def __call__(self, wrapped, instance, args, kwargs):
        events = wrapped(*args, **kwargs)
        try:
            async for event in events:
                if self._enabled:
                    _record(event, instance, args, kwargs)
                yield event
        finally:
            await events.aclose()
