"""Opt-in Omega OTLP/HTTP trace destination preset for ``fi_instrumentation.auto``.

Security invariants:
- Accepts only ``https://`` URLs or literal loopback ``http://`` URLs
  (``127.0.0.1``, ``localhost``, ``::1``). Non-loopback plaintext ``http://``,
  embedded credentials, query parameters, fragments, and non-HTTP schemes are refused.
- Requires a non-empty single-line authentication token (``Authorization: Bearer <token>``
  by default, or a validated custom header such as ``x-bridge-trace-token``).
- NEVER forwards Future AGI credentials (``x-api-key`` / ``x-secret-key``) to Omega.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from fi_instrumentation._configuration import ConfigError

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
_FORBIDDEN_TOKEN_HEADERS = frozenset({
    "x-api-key",
    "x-secret-key",
    "host",
    "content-length",
    "content-type",
    "transfer-encoding",
    "connection",
    "proxy-authorization",
})


def validate_omega_endpoint(raw_endpoint: str) -> str:
    """Validate and normalize an Omega OTLP/HTTP traces endpoint URL."""
    text = raw_endpoint.strip() if isinstance(raw_endpoint, str) else ""
    if not text:
        raise ConfigError("omega_endpoint / OMEGA_OTLP_ENDPOINT is required when destination is 'omega'")
    parsed = urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise ConfigError("omega_endpoint must use https:// (or http:// on loopback only)")
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError("omega_endpoint must not embed credentials in the URL; use omega_token / OMEGA_OTLP_TOKEN")
    if parsed.query or parsed.fragment:
        raise ConfigError("omega_endpoint must not include query parameters or fragments")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise ConfigError("omega_endpoint must include a valid host")
    if scheme == "http" and hostname not in _LOOPBACK_HOSTS:
        raise ConfigError("omega_endpoint refuses plaintext http:// on non-loopback hosts; use https:// or loopback")
    try:
        _ = parsed.port
    except ValueError:
        raise ConfigError("omega_endpoint has an invalid port") from None
    path = parsed.path if parsed.path and parsed.path != "/" else "/v1/traces"
    return urlunsplit((scheme, parsed.netloc, path, "", ""))


def validate_omega_token(raw_token: str) -> str:
    """Validate that an Omega OTLP authentication token is a non-empty single-line string."""
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    if not token or any(ch in token for ch in ("\r", "\n", "\x00")):
        raise ConfigError("omega_token / OMEGA_OTLP_TOKEN must be a non-empty single-line string")
    return token


def build_omega_auth_headers(token: str, header_name: Optional[str] = None) -> Dict[str, str]:
    """Build the isolated Omega OTLP auth header dict (never including Future AGI keys)."""
    validated_token = validate_omega_token(token)
    normalized_header = (header_name or "authorization").strip().lower()
    if not normalized_header or not _HEADER_NAME_RE.match(normalized_header) or normalized_header in _FORBIDDEN_TOKEN_HEADERS:
        raise ConfigError("omega_token_header is invalid or forbidden")
    value = f"Bearer {validated_token}" if normalized_header == "authorization" else validated_token
    return {normalized_header: value}


def validate_omega_settings(settings: Any) -> Tuple[str, Dict[str, str]]:
    """Validate resolved AutoConfig Omega destination fields and return ``(endpoint, headers)``."""
    endpoint = validate_omega_endpoint(getattr(settings, "omega_endpoint", None) or "")
    headers = build_omega_auth_headers(
        getattr(settings, "omega_token", None) or "",
        getattr(settings, "omega_token_header", None),
    )
    return endpoint, headers


def create_omega_exporter(settings: Any, kwargs: Mapping[str, Any]) -> Any:
    """Construct an isolated OTLP/HTTP span exporter targeting Omega (never carrying FI keys or following redirects)."""
    import requests
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    from fi_instrumentation.otel import (
        _check_export_timeout,
        _pin_http_headers,
        _refuse_redirects,
        _requests_session_of,
    )

    endpoint, headers = validate_omega_settings(settings)
    session = requests.Session()
    session.max_redirects = 0
    _refuse_redirects(session)
    exporter = OTLPSpanExporter(
        endpoint=endpoint,
        headers=headers,
        timeout=_check_export_timeout(kwargs.get("timeout")),
        session=session,
    )
    _pin_http_headers(exporter, headers)
    bound_session = _requests_session_of(exporter)
    if bound_session is not None:
        bound_session.max_redirects = 0
        if bound_session is not session:
            _refuse_redirects(bound_session)
    return exporter
