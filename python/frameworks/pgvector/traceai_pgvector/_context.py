"""The privacy settings and context attributes (session, user, metadata, tags) of the spans."""

import sys
from typing import Any

from opentelemetry import trace as trace_api


class _Settings:
    """The settings to apply: the argument, else ``register(trace_config=...)``, else ``FI_*``.

    The provider is asked at each use, so ``register()`` may come after ``instrument()``.
    """

    def __init__(self, config: Any, tracer_provider: Any) -> None:
        from fi_instrumentation import TraceConfig

        self._kind = TraceConfig
        self._given = config if isinstance(config, TraceConfig) else None
        self._provider = tracer_provider
        self._environment = TraceConfig()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._current(), name)

    def _current(self) -> Any:
        if self._given is not None:
            return self._given
        provider = self._provider
        if isinstance(provider, trace_api.ProxyTracerProvider):
            provider = trace_api.get_tracer_provider()
        config = getattr(provider, "trace_config", None)
        return config if isinstance(config, self._kind) else self._environment


def settings_tracer(tracer: Any, config: Any, tracer_provider: Any) -> Any:
    """The tracer that applies the settings; the core package does not support Python 3.9."""
    if sys.version_info < (3, 10):
        return tracer
    from fi_instrumentation import FITracer

    return FITracer(tracer, config=_Settings(config, tracer_provider))
