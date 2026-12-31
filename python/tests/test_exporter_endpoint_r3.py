"""Endpoint binding regressions; no real credentials or external collector calls."""
import http.server
import inspect
import socket
import threading
import uuid
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests
from fi_instrumentation import otel
from opentelemetry.sdk.trace.export import SpanExportResult

import oracle_conformance as oc


@pytest.fixture(autouse=True)
def _allow_plain_self_hosted(monkeypatch):
    """These tests name self-hosted http endpoints to check header handling, not the channel."""
    monkeypatch.setenv("FI_ALLOW_INSECURE_HTTP", "1")


def _emulate_parent(exporter, captured):
    """Set what the real OpenTelemetry parent sets: the resolved endpoint and a header layout.

    The tests stub the parent's __init__ to capture its arguments; the subclass then checks
    the resolved endpoint and pins headers, so the stub mirrors the parent's attributes.
    """
    given = captured.get("headers") or {}
    headers = {str(k).lower(): v for k, v in (given.items() if hasattr(given, "items") else given)}
    exporter._endpoint = captured.get("endpoint")
    exporter._client = SimpleNamespace(_headers=dict(headers))
    exporter._session = requests.Session()
    exporter._headers = tuple(headers.items()) or None


def _sent_headers(exporter, transport):
    """The headers the exporter will send, apart from the OTLP defaults; None when there are none."""
    if transport == "grpc":
        return dict(exporter._headers) if exporter._headers else None
    try:
        from opentelemetry.exporter.otlp.proto.http import _OTLP_HTTP_HEADERS
    except ImportError:  # pragma: no cover
        _OTLP_HTTP_HEADERS = {}
    defaults = {k.lower() for k in _OTLP_HTTP_HEADERS}
    sent = {k: v for k, v in exporter._client._headers.items() if k.lower() not in defaults}
    return sent or None


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize("form", ["positional", "keyword", "empty", "none", "omitted"])
def test_endpoint_precedence_and_headers(transport, form, monkeypatch):
    monkeypatch.setenv("FI_GRPC_URL", "http://env.invalid:4317")
    monkeypatch.setenv("FI_BASE_URL", "https://env.invalid")
    monkeypatch.setattr(otel, "get_env_fi_auth_header", lambda: {"X-Api-Key": "synthetic-key", "X-Secret-Key": "synthetic-secret"})
    cls, base = (otel.GRPCSpanExporter, otel._GRPCSpanExporter) if transport == "grpc" else (otel.HTTPSpanExporter, otel._HTTPSpanExporter)
    explicit = "http://explicit.invalid:4317/traces"
    endpoint = explicit if form in ("positional", "keyword") else ("" if form == "empty" else None)
    kwargs = {"headers": {"Authorization": "Bearer synthetic", "X-Custom": "value"}}
    args = (endpoint,) if form == "positional" else ()
    if form in ("keyword", "empty", "none"):
        kwargs["endpoint"] = endpoint
    captured = {}
    signature = inspect.signature(base)
    init_signature = inspect.signature(base.__init__)
    def capture(self, *args, **kwargs):
        captured.update(signature.bind_partial(*args, **kwargs).arguments)
        _emulate_parent(self, captured)
    capture.__signature__ = init_signature
    with patch.object(base, "__init__", capture):
        cls(*args, **kwargs)
    expected = endpoint if endpoint is not None else ("http://env.invalid:4317" if transport == "grpc" else "https://env.invalid/tracer/v1/traces")
    assert captured["endpoint"] == expected
    headers = {k.lower(): v for k, v in captured["headers"].items()}
    assert headers == {"authorization": "Bearer synthetic", "x-custom": "value"}


@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_default_endpoint_and_fi_headers(transport, monkeypatch):
    monkeypatch.delenv("FI_GRPC_URL", raising=False)
    monkeypatch.delenv("FI_BASE_URL", raising=False)
    monkeypatch.setattr(otel, "get_env_fi_auth_header", lambda: {"X-Api-Key": "synthetic-key", "X-Secret-Key": "synthetic-secret"})
    cls, base = (otel.GRPCSpanExporter, otel._GRPCSpanExporter) if transport == "grpc" else (otel.HTTPSpanExporter, otel._HTTPSpanExporter)
    captured = {}
    signature = inspect.signature(base)
    init_signature = inspect.signature(base.__init__)
    def capture(self, *args, **kwargs):
        captured.update(signature.bind_partial(*args, **kwargs).arguments)
        _emulate_parent(self, captured)
    capture.__signature__ = init_signature
    with patch.object(base, "__init__", capture):
        exporter = cls(headers={"X-Custom": "value"})
    assert captured["endpoint"] == ("https://grpc.futureagi.com" if transport == "grpc" else "https://api.futureagi.com/tracer/v1/traces")
    assert _sent_headers(exporter, transport) == {"x-api-key": "synthetic-key", "x-secret-key": "synthetic-secret", "x-custom": "value"}


def test_positional_http_endpoint_and_headers_with_other_options(monkeypatch):
    monkeypatch.setattr(otel, "get_env_fi_auth_header", lambda: None)
    captured = {}
    signature = inspect.signature(otel._HTTPSpanExporter)
    init_signature = inspect.signature(otel._HTTPSpanExporter.__init__)
    def capture(self, *args, **kwargs):
        captured.update(signature.bind_partial(*args, **kwargs).arguments)
        _emulate_parent(self, captured)
    capture.__signature__ = init_signature
    with patch.object(otel._HTTPSpanExporter, "__init__", capture):
        otel.HTTPSpanExporter("http://local.invalid/path", "ca.pem", "key.pem", "cert.pem", {"Authorization": "synthetic"}, 4)
    assert captured["endpoint"] == "http://local.invalid/path"
    assert {k.lower(): v for k, v in captured["headers"].items()} == {"authorization": "synthetic"}
    assert (captured["certificate_file"], captured["client_key_file"], captured["client_certificate_file"], captured["timeout"]) == ("ca.pem", "key.pem", "cert.pem", 4)


def test_grpc_transport_options_and_positional_headers(monkeypatch):
    monkeypatch.setattr(otel, "get_env_fi_auth_header", lambda: None)
    captured = {}
    signature = inspect.signature(otel._GRPCSpanExporter)
    init_signature = inspect.signature(otel._GRPCSpanExporter.__init__)
    def capture(self, *args, **kwargs):
        captured.update(signature.bind_partial(*args, **kwargs).arguments)
        _emulate_parent(self, captured)
    capture.__signature__ = init_signature
    sentinel = object()
    opts = {"channel_options": (("grpc.test", "value"),)} if "channel_options" in inspect.signature(otel._GRPCSpanExporter).parameters else {}
    with patch.object(otel._GRPCSpanExporter, "__init__", capture):
        otel.GRPCSpanExporter("http://local.invalid:4317", True, sentinel, [("Authorization", "synthetic")], 7, **opts)
    assert captured["endpoint"] == "http://local.invalid:4317"
    assert captured["insecure"] is True and captured["credentials"] is sentinel
    assert {k.lower(): v for k, v in dict(captured["headers"]).items()} == {"authorization": "synthetic"} and captured["timeout"] == 7
    for key, value in opts.items():
        assert captured[key] == value


def test_binding_errors_are_preserved():
    with pytest.raises(TypeError):
        otel.GRPCSpanExporter("localhost:1", endpoint="localhost:2")
    with pytest.raises(TypeError):
        otel.HTTPSpanExporter("http://localhost:1", endpoint="http://localhost:2")


def _captured_headers(transport, monkeypatch, env, headers):
    monkeypatch.setattr(otel, "get_env_fi_auth_header", lambda: env)
    # These cases are about credentials sent to Future AGI, so the endpoint is the Future AGI one.
    monkeypatch.setenv("FI_BASE_URL", "http://local.invalid:4317")
    monkeypatch.setenv("FI_GRPC_URL", "http://local.invalid:4317")
    cls, base = (otel.GRPCSpanExporter, otel._GRPCSpanExporter) if transport == "grpc" else (otel.HTTPSpanExporter, otel._HTTPSpanExporter)
    captured = {}
    signature = inspect.signature(base)
    init_signature = inspect.signature(base.__init__)
    def capture(self, *args, **kwargs):
        captured.update(signature.bind_partial(*args, **kwargs).arguments)
        _emulate_parent(self, captured)
    capture.__signature__ = init_signature
    with patch.object(base, "__init__", capture):
        exporter = cls(endpoint="http://local.invalid:4317", headers=headers)
    return _sent_headers(exporter, transport)


ENV_PAIR = {"X-Api-Key": "synthetic-env-key", "X-Secret-Key": "synthetic-env-secret"}


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize("empty", ["", "   ", None])
def test_empty_authorization_does_not_hide_env_credentials(transport, empty, monkeypatch):
    """Issue #155: an empty Authorization header is not a credential."""
    headers = _captured_headers(transport, monkeypatch, ENV_PAIR, {"Authorization": empty, "X-Custom": "value"})
    assert headers == {"x-api-key": "synthetic-env-key", "x-secret-key": "synthetic-env-secret", "x-custom": "value"}


@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_explicit_fi_keys_win_without_case_variant_duplicates(transport, monkeypatch):
    """Issue #155: explicit X-Api-Key/X-Secret-Key are sent once and never mixed with the env pair."""
    headers = _captured_headers(transport, monkeypatch, ENV_PAIR, {"x-api-key": "synthetic-explicit-key", "X-Secret-Key": "synthetic-explicit-secret"})
    assert headers == {"x-api-key": "synthetic-explicit-key", "x-secret-key": "synthetic-explicit-secret"}
    assert len({k.lower() for k in headers}) == len(headers)


@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_env_pair_is_lower_cased_and_added_once(transport, monkeypatch):
    headers = _captured_headers(transport, monkeypatch, ENV_PAIR, None)
    assert headers == {"x-api-key": "synthetic-env-key", "x-secret-key": "synthetic-env-secret"}


@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_no_credentials_anywhere_sends_no_headers(transport, monkeypatch):
    assert _captured_headers(transport, monkeypatch, None, {"Authorization": ""}) is None


@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_empty_case_variant_does_not_erase_an_explicit_credential(transport, monkeypatch):
    """A later empty duplicate must not drop an earlier non-empty Authorization and pull in env keys."""
    headers = _captured_headers(transport, monkeypatch, ENV_PAIR, {"Authorization": "Bearer synthetic", "authorization": ""})
    assert headers == {"authorization": "Bearer synthetic"}


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize("empty", [b"", b"   "])
def test_empty_bytes_credential_does_not_hide_env_credentials(transport, empty, monkeypatch):
    headers = _captured_headers(transport, monkeypatch, ENV_PAIR, {"Authorization": empty})
    assert headers == {"x-api-key": "synthetic-env-key", "x-secret-key": "synthetic-env-secret"}


@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_non_empty_bytes_credential_is_kept(transport, monkeypatch):
    headers = _captured_headers(transport, monkeypatch, ENV_PAIR, {"Authorization": b"Bearer synthetic"})
    assert headers == {"authorization": b"Bearer synthetic"}


BAD_TIMEOUTS = {
    "nan": float("nan"),
    "inf": float("inf"),
    "-inf": float("-inf"),
    "bool": True,
    "text": "5s",
    "text-nan": "nan",
    "text-too-large": "1e400",
    "list": [5],
    "decimal-nan": Decimal("nan"),
    "complex": complex(5, 0),
    "negative": -5,
    "text-negative": "-5",
    "huge-negative-int": -(10**400),
}


def _synthetic_value():
    return "synthetic-" + uuid.uuid4().hex


@pytest.fixture
def timeout_warnings(monkeypatch, caplog):
    """The warnings about the timeout, as if none was logged in this process before."""
    monkeypatch.setattr(otel, "_bad_timeout_warned", False, raising=False)
    return lambda: [r.getMessage() for r in caplog.records if "exporter timeout" in r.getMessage()]


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize("timeout", BAD_TIMEOUTS.values(), ids=BAD_TIMEOUTS)
def test_a_timeout_that_is_not_a_usable_number_uses_the_default(transport, timeout, monkeypatch, timeout_warnings):
    assert _timeout_given_upstream(transport, timeout, monkeypatch) is None
    assert _timeout_given_upstream(transport, timeout, monkeypatch) is None
    (warning,) = timeout_warnings()
    assert "OTEL_EXPORTER_OTLP_TIMEOUT" in warning
    assert str(timeout) not in warning


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize("timeout, expected", [("5", 5.0), (" 2.5 ", 2.5), (Decimal("5"), 5.0), ("", None), ("  ", None)])
def test_a_timeout_given_as_text_is_read(transport, timeout, expected, monkeypatch, timeout_warnings):
    given = _timeout_given_upstream(transport, timeout, monkeypatch)
    if expected is None:
        assert given is None
    else:
        _assert_socket_timeout(given, expected, float)
    assert timeout_warnings() == []


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize(
    "timeout",
    [2147483647, "2147483647", 10**9 + 1, 2e9, 1e10, "1e30", Decimal("1e30"), 10**400, Fraction(10**400, 1)],
    ids=["max-int32", "text-max-int32", "one-more", "two-billion", "float", "text", "decimal", "huge-int", "huge-fraction"],
)
def test_a_longer_timeout_than_a_socket_takes_is_the_longest_one(transport, timeout, monkeypatch, timeout_warnings):
    _assert_socket_timeout(_timeout_given_upstream(transport, timeout, monkeypatch), 10**9, int)
    assert timeout_warnings() == []


def _timeout_given_upstream(transport, timeout, monkeypatch):
    """Build the exporter with a stubbed upstream __init__ and return the timeout that reached it."""
    monkeypatch.setattr(otel, "get_env_fi_auth_header", lambda: None)
    cls, base = (otel.GRPCSpanExporter, otel._GRPCSpanExporter) if transport == "grpc" else (otel.HTTPSpanExporter, otel._HTTPSpanExporter)
    endpoint = "127.0.0.1:4317" if transport == "grpc" else "http://127.0.0.1:4318/v1/traces"
    captured = {}
    signature = inspect.signature(base)
    init_signature = inspect.signature(base.__init__)
    def capture(self, *args, **kwargs):
        captured.update(signature.bind_partial(*args, **kwargs).arguments)
        _emulate_parent(self, captured)
    capture.__signature__ = init_signature
    with patch.object(base, "__init__", capture):
        cls(endpoint=endpoint, timeout=timeout)
    return captured["timeout"]


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize("timeout", [7, 2.5, 0, 10**9, None])
def test_finite_timeout_still_passes(transport, timeout, monkeypatch):
    assert _timeout_given_upstream(transport, timeout, monkeypatch) == timeout


def _assert_socket_timeout(given, expected, kind):
    """The exporter hands upstream a builtin number of the expected kind, one a socket accepts."""
    assert type(given) is kind and given == expected
    with socket.socket() as sock:
        sock.settimeout(given)


@pytest.mark.parametrize("transport", ["grpc", "http"])
def test_a_real_number_timeout_passes(transport, monkeypatch):
    given = _timeout_given_upstream(transport, Fraction(5, 2), monkeypatch)
    _assert_socket_timeout(given, 2.5, float)


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize(
    "kind, value, expected",
    [("int64", 5, 5), ("uint8", 5, 5), ("float16", 2.5, 2.5), ("float32", 2.5, 2.5), ("float64", 0.25, 0.25), ("longdouble", 0.5, 0.5)],
)
def test_a_numpy_number_timeout_passes(transport, kind, value, expected, monkeypatch):
    np = pytest.importorskip("numpy")
    given = _timeout_given_upstream(transport, getattr(np, kind)(value), monkeypatch)
    _assert_socket_timeout(given, expected, int if isinstance(expected, int) else float)


class _Accept(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.mark.parametrize("make", ["fraction", "float32", "text", "bool", "inf", "nan", "negative", "beyond-the-clock", "longest"])
def test_http_export_with_any_timeout_is_sent(make, monkeypatch):
    """A loopback collector receives the export, whether the timeout is a number, a text or falls back to the default."""
    if make == "float32":
        timeout = pytest.importorskip("numpy").float32(2.5)
    else:
        timeout = {
            "fraction": Fraction(5, 2), "text": "2.5", "bool": True, "inf": float("inf"), "nan": float("nan"),
            "negative": -5, "beyond-the-clock": 1e10, "longest": 10**9,
        }[make]
    monkeypatch.setattr(otel, "get_env_fi_auth_header", lambda: None)
    server = http.server.HTTPServer(("127.0.0.1", 0), _Accept)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        exporter = otel.HTTPSpanExporter(endpoint=f"http://127.0.0.1:{server.server_port}/v1/traces", timeout=timeout)
        try:
            assert exporter.export([oc.one_span()]) == SpanExportResult.SUCCESS
        finally:
            exporter.shutdown()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize("transport", ["grpc", "http"])
@pytest.mark.parametrize("kind, value", [("bool_", True), ("float64", "nan"), ("float32", "inf")])
def test_a_numpy_value_that_is_not_a_finite_number_uses_the_default(transport, kind, value, monkeypatch, timeout_warnings):
    np = pytest.importorskip("numpy")
    assert _timeout_given_upstream(transport, getattr(np, kind)(value), monkeypatch) is None
    assert len(timeout_warnings()) == 1


def _spy_register_work(monkeypatch):
    """Spy on what register() does before it builds a processor."""
    monkeypatch.setenv("FI_API_KEY", _synthetic_value())
    monkeypatch.setenv("FI_SECRET_KEY", _synthetic_value())
    spies = {
        "check_custom_eval_config_exists": Mock(return_value=False),
        "Resource": Mock(wraps=otel.Resource),
        "TracerProvider": Mock(wraps=otel.TracerProvider),
        "BatchSpanProcessor": Mock(wraps=otel.BatchSpanProcessor),
        "SimpleSpanProcessor": Mock(wraps=otel.SimpleSpanProcessor),
    }
    for name, spy in spies.items():
        monkeypatch.setattr(otel, name, spy)
    return spies


@pytest.mark.parametrize("transport", [otel.Transport.HTTP, otel.Transport.GRPC], ids=["http", "grpc"])
@pytest.mark.parametrize("batch", [True, False], ids=["batch", "simple"])
@pytest.mark.parametrize(
    "timeout, warned",
    [(float("nan"), 1), (float("inf"), 1), (True, 1), ("5s", 1), ("5", 0), (Decimal("5"), 0)],
    ids=["nan", "inf", "bool", "text", "number-text", "decimal"],
)
def test_register_starts_with_any_timeout(transport, batch, timeout, warned, timeout_warnings):
    otel.register(project_name="timeout-check", transport=transport, batch=batch, verbose=False, timeout=timeout).shutdown()
    assert len(timeout_warnings()) == warned


def test_register_reports_a_bad_timeout_next_to_its_own_exporter(timeout_warnings):
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    otel.register(project_name="timeout-check", span_exporter=InMemorySpanExporter(), verbose=False, timeout=float("nan")).shutdown()
    assert len(timeout_warnings()) == 1


@pytest.mark.parametrize("timeout", [2.5, Fraction(5, 2), None], ids=["float", "fraction", "none"])
def test_register_with_a_real_number_timeout_builds_the_provider(timeout, monkeypatch):
    spies = _spy_register_work(monkeypatch)
    provider = otel.register(project_name="timeout-check", batch=False, verbose=False, timeout=timeout)
    try:
        spies["check_custom_eval_config_exists"].assert_called_once()
        spies["TracerProvider"].assert_called_once()
        assert spies["SimpleSpanProcessor"].call_args.kwargs["timeout"] is timeout
    finally:
        provider.shutdown()


def test_refusal_message_names_code(monkeypatch):
    monkeypatch.setenv("FI_API_KEY", _synthetic_value())
    monkeypatch.setenv("FI_SECRET_KEY", _synthetic_value())
    with pytest.raises(otel.UnsupportedFutureAGIEndpointError) as raised:
        otel.HTTPSpanExporter(endpoint="http://api.futureagi.com/tracer/v1/traces")
    err = raised.value
    assert err.code == "insecure_futureagi_http"
    assert str(err).startswith(otel._REFUSAL_MESSAGES["insecure_futureagi_http"])
    assert str(err).endswith("(code insecure_futureagi_http)")


def test_refusal_message_names_its_code_once():
    err = otel.UnsupportedFutureAGIEndpointError("Refused (code proxied)", "proxied")
    assert str(err) == "Refused (code proxied)" and err.code == "proxied"
    assert str(otel.UnsupportedFutureAGIEndpointError("Refused")) == "Refused"


def test_unsupported_exporter_message_names_code():
    class Stub:
        pass

    err = otel._unsupported_exporter(Stub(), "opentelemetry-exporter-otlp-proto-http")
    assert isinstance(err, otel.UnsupportedOTLPExporterError)
    assert err.code == "unsupported_otlp_exporter"
    assert str(err).endswith(" (code unsupported_otlp_exporter)")
    assert "Stub" in str(err)
