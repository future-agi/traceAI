from typing import Any

from opentelemetry.trace import Span

from ._request_credentials import as_json


def get_span_id(span: Span) -> str:
    span_id = span.get_span_context().span_id.to_bytes(8, "big").hex()
    return span_id.zfill(16)  # Pad with leading zeros to ensure 16 characters


def get_trace_id(span: Span) -> str:
    trace_id = span.get_span_context().trace_id.to_bytes(16, "big").hex()
    return f"{trace_id[:8]}-{trace_id[8:12]}-{trace_id[12:16]}-{trace_id[16:20]}-{trace_id[20:]}"


def safe_json_dumps(obj: Any, **kwargs: Any) -> str:
    """
    A convenience wrapper around `json.dumps` that ensures that any object can
    be safely encoded without a `TypeError` and that non-ASCII Unicode
    characters are not escaped. An object that JSON cannot hold is written as text,
    an SDK's model with ``<redacted>`` for the fields that can hold a credential.
    A key that is a tuple or an object is written as its type, such as ``<tuple>``, a value inside itself as
    ``<circular>``.
    """
    return as_json(obj, **kwargs)
