import logging
import sys
from enum import Enum
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional, Tuple
from urllib.parse import urlparse

from fi_instrumentation import safe_json_dumps
from opentelemetry import trace as trace_api
from opentelemetry.util.types import AttributeValue

from traceai_minimax._with_span import _WithSpan

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class MiniMaxBaseURL(str, Enum):
    """MiniMax API base URL hostnames."""
    API_IO = "api.minimax.io"
    API_CHAT = "api.minimax.chat"


def shared_openai_is_active() -> bool:
    """The shared OpenAI instrumentor owns requests when both entry points are enabled.

    Checked at call time (the optional package is never imported), so either
    enable/disable order works.
    """
    module = sys.modules.get("traceai_openai")
    instrumentor = getattr(module, "OpenAIInstrumentor", None)
    return bool(
        instrumentor
        and getattr(instrumentor, "_supports_deepseek_extensions", False)
        and getattr(instrumentor, "_supports_minimax_provider", False)
        and instrumentor().is_instrumented_by_opentelemetry
    )


def is_minimax_client(instance: Any) -> bool:
    """Check if the OpenAI client is configured for MiniMax."""
    try:
        base_url = getattr(instance, "base_url", None)
        if base_url is None:
            # Check _client for wrapped clients
            client = getattr(instance, "_client", None)
            if client is not None:
                base_url = getattr(client, "base_url", None)

        if base_url is not None:
            parsed = urlparse(str(base_url))
            hostname = (parsed.hostname or "").lower()
            return hostname in {url.value for url in MiniMaxBaseURL}
    except Exception:
        pass
    return False


def _is_raw_response(response: Any) -> bool:
    """Whether this is the container that `with_raw_response` and `with_streaming_response` return."""
    return callable(getattr(type(response), "parse", None))


def _reusable_messages(arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    """The same arguments, with a one-time iterable of messages as a list that tracing and the SDK can both read."""
    messages = arguments.get("messages")
    if isinstance(messages, Iterable) and not isinstance(messages, (list, tuple, str, Mapping)):
        return {**arguments, "messages": list(messages)}
    return arguments


def _readable_attributes(attributes: Iterable[Tuple[str, AttributeValue]]) -> Dict[str, AttributeValue]:
    """The attributes up to the first that cannot be read. Tracing never makes the application's call fail."""
    result: Dict[str, AttributeValue] = {}
    try:
        for key, value in attributes:
            result[key] = value
    except Exception as error:
        logger.warning("Could not record a part of the request (%s)", type(error).__name__)
    return result


def _masked_alias(
    config: Any, standard_key: str, alias_key: str, value: AttributeValue
) -> Iterator[Tuple[str, AttributeValue]]:
    """A `minimax.*` attribute that follows the hide settings of the standard attribute it repeats.

    The core masks by attribute key and does not know the `minimax.*` keys.
    """
    masked = value if config is None else config.mask(standard_key, value)
    if masked is not None:
        yield alias_key, masked


def _to_dict(obj: Any) -> Dict[str, Any]:
    """Convert an object to a dictionary."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if hasattr(obj, "__dict__"):
        return obj.__dict__
    return {"value": str(obj)}


def _flatten(
    mapping: Mapping[str, Any], prefix: str = ""
) -> Iterator[Tuple[str, AttributeValue]]:
    """Flatten a nested dictionary into dot-separated keys."""
    for key, value in mapping.items():
        if value is None:
            continue
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, Mapping):
            yield from _flatten(value, full_key)
        elif isinstance(value, (list, tuple)):
            if value and isinstance(value[0], Mapping):
                for i, item in enumerate(value):
                    yield from _flatten(item, f"{full_key}.{i}")
            else:
                yield full_key, safe_json_dumps(value)
        else:
            yield full_key, value


def _finish_tracing(
    status: trace_api.Status,
    with_span: _WithSpan,
    attributes: Optional[Iterator[Tuple[str, AttributeValue]]] = None,
    extra_attributes: Optional[Iterator[Tuple[str, AttributeValue]]] = None,
) -> None:
    """Finish tracing with status and attributes."""
    if attributes:
        for key, value in attributes:
            if value is not None:
                with_span._span.set_attribute(key, value)
    if extra_attributes:
        for key, value in extra_attributes:
            if value is not None:
                with_span._span.set_attribute(key, value)
    with_span.finish_tracing(status=status)
