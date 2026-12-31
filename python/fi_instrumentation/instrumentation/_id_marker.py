"""The marker of a session, user or conversation id that holds a credential.

``spec/auto-instrumentation/id-marker.json`` has examples for every SDK, and the README beside it the recipe. The
digits depend on the Future AGI key that this process sends with, so all processes with the same key write the same
marker.
"""

import hashlib
import hmac
import os
from typing import Any

from .pii_redaction import redact_secrets_in_value

_PREFIX = b"traceai-id-marker-v1:"
# For a process without a key. Made at import, so the processes that are forked from this one share it.
_RANDOM_KEY = os.urandom(32)

_secret_key = ""
_api_key = ""


def _text(key: Any) -> str:
    if isinstance(key, (bytes, bytearray)):
        key = bytes(key).decode("utf-8", "replace")
    return key.strip() if isinstance(key, str) else ""


def remember_send_keys(secret_key: Any, api_key: Any) -> None:
    """The keys of an exporter. A key that is not given leaves the one of an earlier exporter."""
    global _secret_key, _api_key
    _secret_key = _text(secret_key) or _secret_key
    _api_key = _text(api_key) or _api_key


def id_marker_digits(identifier: str) -> str:
    """12 hexadecimal digits. The variables are read each time, because a program can set them after the import."""
    key = (_secret_key or _text(os.environ.get("FI_SECRET_KEY"))
           or _api_key or _text(os.environ.get("FI_API_KEY")))
    message = _PREFIX + identifier.encode("utf-8", "replace")
    return hmac.new(key.encode("utf-8", "replace") or _RANDOM_KEY, message, hashlib.sha256).hexdigest()[:12]


def redact_secrets_in_identifier(value: Any) -> Any:
    """Replace an id that holds a credential with ``<API_KEY:`` and its digits: the credential is hidden, and two ids
    stay two ids."""
    if isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("utf-8", errors="replace")
        marked = redact_secrets_in_identifier(text)
        return marked.encode("utf-8") if marked != text else value
    if type(value) in (list, tuple) and all(isinstance(item, str) for item in value):
        return type(value)(redact_secrets_in_identifier(item) for item in value)
    redacted = redact_secrets_in_value(value)
    if not isinstance(value, str) or redacted == value:
        return redacted
    return f"<API_KEY:{id_marker_digits(value)}>"
