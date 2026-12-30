"""Context attributes (session, user, metadata, tags, prompt template) under the privacy settings."""

import logging
import sys
from typing import Any, Dict

logger = logging.getLogger(__name__)


def resolve_config(config: Any, tracer_provider: Any) -> Any:
    """The settings to apply: the argument, else ``register(trace_config=...)``, else ``FI_*``.

    None on Python 3.9, which the core package does not support.
    """
    if sys.version_info < (3, 10):
        return None
    from fi_instrumentation import TraceConfig

    for candidate in (config, getattr(tracer_provider, "trace_config", None)):
        if isinstance(candidate, TraceConfig):
            return candidate
    return TraceConfig()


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
