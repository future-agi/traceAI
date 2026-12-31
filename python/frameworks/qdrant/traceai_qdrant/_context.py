"""Context attributes (session, user, metadata, tags, prompt template) under the privacy settings."""

import logging
import sys
from typing import Any, Dict

from opentelemetry import trace as trace_api

logger = logging.getLogger(__name__)


class _Settings:
    """The settings to apply: the argument, else ``register(trace_config=...)``, else ``FI_*``.

    The provider is asked when a value is masked, so ``register()`` may come after ``instrument()``.
    """

    def __init__(self, config: Any, tracer_provider: Any) -> None:
        from fi_instrumentation import TraceConfig

        self._kind = TraceConfig
        self._given = config if isinstance(config, TraceConfig) else None
        self._provider = tracer_provider
        self._environment = TraceConfig()

    def mask(self, key: str, value: Any) -> Any:
        return self._current().mask(key, value)

    def _current(self) -> Any:
        if self._given is not None:
            return self._given
        provider = self._provider
        if provider is None or isinstance(provider, trace_api.ProxyTracerProvider):
            provider = trace_api.get_tracer_provider()
        config = getattr(provider, "trace_config", None)
        return config if isinstance(config, self._kind) else self._environment


def resolve_config(config: Any, tracer_provider: Any) -> Any:
    """What masks the context attributes; None on Python 3.9, which the core package does not support."""
    if sys.version_info < (3, 10):
        return None
    return _Settings(config, tracer_provider)


def input_attribute(config: Any, key: str, value: Any) -> Dict[str, Any]:
    """A value that the caller chose, redacted; nothing with a hide setting for inputs, or without settings."""
    if config is None:
        return {}
    settings = config._current()
    if (
        settings.hide_inputs
        or settings.hide_input_text
        or settings.hide_input_messages
        or settings.hide_input_images
    ):
        return {}
    masked = settings.mask(key, value)
    return {} if masked is None else {key: masked}


def context_attributes(config: Any) -> Dict[str, Any]:
    """Attributes set with ``using_attributes`` and similar, each one masked by ``config``.

    Without settings nothing is returned, and a value that cannot be masked is left
    out: neither may fail the caller or go out unmasked.
    """
    if config is None or sys.version_info < (3, 10):
        return {}
    from fi_instrumentation import get_attributes_from_context

    attributes = {}
    try:
        for key, value in get_attributes_from_context():
            masked = config.mask(key, value)
            if masked is not None:
                attributes[key] = masked
    except Exception:  # noqa: BLE001 - telemetry must not fail the traced call
        logger.debug("Context attributes were left out")
    return attributes
