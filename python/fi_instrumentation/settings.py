import logging
import os
import secrets
import urllib
from re import compile
from typing import Any, Dict, List, Optional

import requests
from opentelemetry.sdk.trace.id_generator import IdGenerator
from opentelemetry.trace import INVALID_SPAN_ID, INVALID_TRACE_ID

logger = logging.getLogger(__name__)


def get_env_collector_endpoint() -> str:
    return os.getenv("FI_BASE_URL", "https://api.futureagi.com")


def get_env_traces_endpoint() -> Optional[str]:
    """Base URL that HTTP span exports go to.

    FI_TRACES_URL, when set, names the trace collector separately from the
    platform API in FI_BASE_URL (self-hosted Docker installs serve them on
    different ports). Otherwise exports go to FI_BASE_URL as before. Platform
    API calls (custom eval configs) always use FI_BASE_URL.
    """
    traces = (os.getenv("FI_TRACES_URL") or "").strip()
    return traces or get_env_collector_endpoint()


def get_env_grpc_collector_endpoint() -> Optional[str]:
    """The gRPC endpoint: FI_GRPC_URL, else the Future AGI cloud's when no other host is named.

    None when FI_GRPC_URL is not set and FI_BASE_URL or FI_TRACES_URL names a host other than
    api.futureagi.com: the gRPC address of that host is not known, and its spans and keys must
    not go to another host.
    """
    return grpc_endpoint_beside(os.getenv("FI_BASE_URL"), os.getenv("FI_TRACES_URL"))


def grpc_endpoint_beside(*addresses: Optional[str]) -> Optional[str]:
    """FI_GRPC_URL, else the default endpoint, or None when one of the HTTP *addresses* names another host."""
    explicit = os.getenv("FI_GRPC_URL")
    if explicit is not None:
        return explicit
    return "https://grpc.futureagi.com" if other_host(*addresses) is None else None


def other_host(*addresses: Optional[str]) -> Optional[str]:
    """The host of the first address that is not api.futureagi.com, as written."""
    for address in addresses:
        address = (address or "").strip()
        if not address:
            continue
        try:
            host = urllib.parse.urlsplit(address if "//" in address else f"//{address}").hostname
        except ValueError:
            host = None
        if (host or "").rstrip(".") != "api.futureagi.com":
            return host or "an address that cannot be read"
    return None


def grpc_off_message(host: str) -> str:
    """Why no spans go out over gRPC. TypeScript and C# print the same text."""
    return (
        f"gRPC export is off: FI_BASE_URL or FI_TRACES_URL names another host ({host}) and FI_GRPC_URL is not set. "
        "No spans are sent over gRPC. Set FI_GRPC_URL to the gRPC address of your Future AGI server, "
        "or use HTTP export, which works without it."
    )


def get_env_project_name() -> str:
    return os.getenv("FI_PROJECT_NAME", "DEFAULT_PROJECT_NAME")


def get_env_project_version_name() -> str:
    return os.getenv("FI_PROJECT_VERSION_NAME", "DEFAULT_PROJECT_VERSION_NAME")


def get_env_fi_auth_header() -> Optional[Dict[str, str]]:
    api_key = os.environ.get("FI_API_KEY")
    secret_key = os.environ.get("FI_SECRET_KEY")

    if api_key and secret_key:
        return {"X-Api-Key": api_key, "X-Secret-Key": secret_key}
    return None


# Optional whitespace
_OWS = r"[ \t]*"
# A key contains printable US-ASCII characters except: SP and "(),/:;<=>?@[\]{}
_KEY_FORMAT = r"[\x21\x23-\x27\x2a\x2b\x2d\x2e\x30-\x39\x41-\x5a\x5e-\x7a\x7c\x7e]+"
# A value contains a URL-encoded UTF-8 string. The encoded form can contain any
# printable US-ASCII characters (0x20-0x7f) other than SP, DEL, and ",;/
_VALUE_FORMAT = r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*"
# A key-value is key=value, with optional whitespace surrounding key and value
_KEY_VALUE_FORMAT = rf"{_OWS}{_KEY_FORMAT}{_OWS}={_OWS}{_VALUE_FORMAT}{_OWS}"

_HEADER_PATTERN = compile(_KEY_VALUE_FORMAT)
_DELIMITER_PATTERN = compile(r"[ \t]*,[ \t]*")


def parse_env_headers(s: str) -> Dict[str, str]:
    """
    Parse ``s``, which is a ``str`` instance containing HTTP headers encoded
    for use in ENV variables per the W3C Baggage HTTP header format at
    https://www.w3.org/TR/baggage/#baggage-http-header-format, except that
    additional semi-colon delimited metadata is not supported.

    If the headers are not urlencoded, we will log a warning and attempt to urldecode them.
    """
    headers: Dict[str, str] = {}
    headers_list: List[str] = _DELIMITER_PATTERN.split(s)

    for header in headers_list:
        if not header:  # empty string
            continue

        match = _HEADER_PATTERN.fullmatch(header.strip())
        if not match:
            parts = header.split("=", 1)
            if len(parts) != 2:
                logger.warning(
                    "Header format invalid (missing '='): skipping malformed header entry"
                )
                continue
            name, value = parts
            encoded_header = f"{urllib.parse.quote(name)}={urllib.parse.quote(value)}"
            match = _HEADER_PATTERN.fullmatch(encoded_header.strip())
            if not match:
                logger.warning(
                    "Header format invalid! Header values in environment variables must be "
                    "URL encoded: %s",
                    f"{name}: ****",
                )
                continue
            logger.warning(
                "Header values in environment variables should be URL encoded, attempting to "
                "URL encode header: %s: ****",
                name,
            )

        name, value = header.split("=", 1)
        name = urllib.parse.unquote(name).strip().lower()
        value = urllib.parse.unquote(value).strip()
        headers[name] = value

    return headers


class UuidIdGenerator(IdGenerator):
    """Generate non-zero uniformly random 128-bit trace IDs and 64-bit span IDs.

    RFC 4122 UUIDv4 strings pin bits 62..63 of the low 64 bits to ``0b10``
    (nibble ``0x8..0xb``), placing every trace ID's ratio in ``[0.500, 0.750)``
    and breaking OpenTelemetry ``TraceIdRatioBased`` sampling. Drawing full
    random bit widths via ``secrets.randbits`` keeps the low 64 bits uniformly
    distributed across ``[0, 2^64)`` while remaining compatible with 128-bit
    UUID formatting helpers.
    """

    def generate_trace_id(self) -> int:
        while (trace_id := secrets.randbits(128)) == INVALID_TRACE_ID:
            continue
        return trace_id

    def generate_span_id(self) -> int:
        while (span_id := secrets.randbits(64)) == INVALID_SPAN_ID:
            continue
        return span_id


def get_custom_eval_template(
    eval_name: str, base_url: Optional[str] = None, allow_insecure_http: bool = False
) -> Dict[str, Any]:
    """
    Check if a custom eval template exists for a given eval name.
    """
    if not eval_name:
        raise ValueError("Eval name is required")

    from_env = base_url is None
    if base_url is None:
        base_url = get_env_collector_endpoint()

    base_url = base_url.rstrip("/")
    url = f"{base_url}/tracer/custom-eval-config/get_custom_eval_by_name/"
    from fi_instrumentation.otel import (
        _guard_future_agi_request,
        _post_with_keys,
        _setup_error_text,
    )

    send_keys = _guard_future_agi_request(url, allow=allow_insecure_http, base=base_url, from_env=from_env)

    try:
        headers = {
            "Content-Type": "application/json",
            **((get_env_fi_auth_header() or {}) if send_keys else {}),
        }

        response = _post_with_keys(
            url,
            send_keys,
            headers=headers,
            json={"eval_template_name": eval_name},
        )

        response.raise_for_status()
        return response.json().get("result", {})
    except Exception as e:
        raise ValueError(f"Failed to check custom eval template: {_setup_error_text(e)}")
