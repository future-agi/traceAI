import logging
import sys
from urllib.parse import urlsplit
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional, Tuple

from fi_instrumentation import safe_json_dumps
from opentelemetry import trace as trace_api
from opentelemetry.util.types import AttributeValue

from traceai_deepseek._with_span import _WithSpan

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

def shared_openai_is_active() -> bool:
    """The shared instrumentor owns requests when both entry points are enabled.

    Do not import an optional package on the legacy OpenAI 1.0 route. Checking
    at call time supports either initialization and independent teardown order.
    """
    module = sys.modules.get("traceai_openai")
    instrumentor = getattr(module, "OpenAIInstrumentor", None)
    return bool(
        instrumentor
        and getattr(instrumentor, "_supports_deepseek_extensions", False)
        and instrumentor().is_instrumented_by_opentelemetry
    )


def is_deepseek_client(instance: Any) -> bool:
    """Check if the OpenAI client is configured for DeepSeek."""
    try:
        base_url = getattr(instance, "base_url", None)
        if base_url is None:
            # Check _client for wrapped clients
            client = getattr(instance, "_client", None)
            if client is not None:
                base_url = getattr(client, "base_url", None)

        if base_url is not None:
            host = urlsplit(str(base_url)).hostname
            return bool(host and host.lower().rstrip(".") == "api.deepseek.com")
    except Exception:
        pass
    return False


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


def _to_dict(obj: Any) -> Dict[str, Any]:
    """Serialize typed provider data, never arbitrary SDK/request internals."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    # Unknown objects may carry credentials in __dict__ or even their repr.
    return {}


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
