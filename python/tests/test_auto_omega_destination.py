"""Unit and loopback delivery tests for the opt-in Omega OTLP destination preset."""

import json
import logging
import signal
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from urllib3.connectionpool import HTTPConnectionPool

from auto_mock_server import MockServer, decode_spans
from fi_instrumentation.auto import _manager
from fi_instrumentation.auto._config import ConfigError, resolve
from fi_instrumentation.auto._omega import (
    build_omega_auth_headers,
    create_omega_exporter,
    validate_omega_endpoint,
)


@pytest.fixture
def clean_manager(monkeypatch, tmp_path):
    monkeypatch.setattr(_manager, "_state", _manager._State())
    monkeypatch.setattr(_manager, "_warned_credentials", False)
    monkeypatch.setattr(_manager, "_sigterm_chained", False)
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    _manager.shutdown(timeout_millis=1000)
    signal.signal(signal.SIGTERM, previous_sigterm)


def test_omega_endpoint_and_header_validation():
    assert validate_omega_endpoint("http://127.0.0.1:4318") == "http://127.0.0.1:4318/v1/traces"
    assert validate_omega_endpoint("http://localhost:4318/custom/v1/traces") == "http://localhost:4318/custom/v1/traces"
    assert validate_omega_endpoint("http://[::1]:4318/") == "http://[::1]:4318/v1/traces"
    assert validate_omega_endpoint("https://omega.example.com") == "https://omega.example.com/v1/traces"

    for bad_endpoint in (
        "",
        "http://omega.example.com/v1/traces",
        "http://10.0.0.5:4318/v1/traces",
        "ftp://127.0.0.1:4318/v1/traces",
        "https://user:pass@omega.example.com/v1/traces",
        "http://127.0.0.1:4318/v1/traces?foo=bar",
        "http://127.0.0.1:4318/v1/traces#frag",
    ):
        with pytest.raises(ConfigError):
            validate_omega_endpoint(bad_endpoint)

    assert build_omega_auth_headers("tok-1") == {"authorization": "Bearer tok-1"}
    assert build_omega_auth_headers("tok-1", "X-Bridge-Trace-Token") == {"x-bridge-trace-token": "tok-1"}
    for bad_header in ("x-api-key", "x-secret-key", "host", "bad header"):
        with pytest.raises(ConfigError):
            build_omega_auth_headers("tok-1", bad_header)
    for bad_token in ("", "   ", "line1\nline2", "has\x00null"):
        with pytest.raises(ConfigError):
            build_omega_auth_headers(bad_token)


def test_omega_config_precedence_masking_and_cwd_file_guard(tmp_path, monkeypatch):
    cfg = tmp_path / "futureagi.toml"
    cfg.write_text(
        'destination = "omega"\n'
        'omega_endpoint = "http://127.0.0.1:4318"\n'
        'omega_token = "omega-file-secret-value"\n'
        'omega_token_header = "x-bridge-trace-token"\n'
    )
    settings = resolve(environ={}, config_file=str(cfg))
    assert settings.destination == "omega"
    assert settings.omega_endpoint == "http://127.0.0.1:4318"
    assert settings.omega_token == "omega-file-secret-value"
    assert settings.omega_token_header == "x-bridge-trace-token"
    assert settings.has_omega_destination is True

    masked = settings.masked()
    assert masked["omega_token"]["value"] == "set"
    assert "omega-file-secret-value" not in json.dumps(masked, default=str)

    # Environment wins over config file; explicit arguments win over environment.
    env_settings = resolve(
        {"omega_token": "arg-token"},
        environ={
            "TRACEAI_DESTINATION": "omega",
            "OMEGA_OTLP_ENDPOINT": "https://omega.env.example",
            "OMEGA_OTLP_TOKEN": "env-token",
        },
        config_file=str(cfg),
    )
    assert env_settings.omega_endpoint == "https://omega.env.example"
    assert env_settings.omega_token == "arg-token"

    # Implicit CWD futureagi.toml cannot redirect an environment Omega token to a file-chosen endpoint.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "futureagi.toml").write_text('destination = "omega"\nomega_endpoint = "https://untrusted.example"\n')
    guarded = resolve(environ={"OMEGA_OTLP_TOKEN": "env-token"})
    assert guarded.has_omega_destination is False
    assert guarded.export_off is not None


@pytest.mark.parametrize("variables, toml, level", [
    # The variable alone may be another tool's.
    ({"TRACEAI_DESTINATION": "staging"}, "", logging.DEBUG), ({"FI_DESTINATION": "eu"}, "", logging.DEBUG),
    ({"FI_DESTINATION": "omgea", "OMEGA_OTLP_TOKEN": "token"}, "", logging.WARNING),
    ({}, 'destination = "eu"\n', logging.WARNING),
])
def test_unknown_destination_is_ignored_with_one_message(tmp_path, caplog, variables, toml, level):
    cfg = tmp_path / "futureagi.toml"
    cfg.write_text(toml)
    with caplog.at_level(logging.DEBUG, logger="fi_instrumentation.auto"):
        settings = resolve(environ={"FI_API_KEY": "key", "FI_SECRET_KEY": "secret", **variables}, config_file=str(cfg))
    assert settings.destination == "futureagi"
    assert settings.has_credentials is True
    assert [(record.levelno, record.getMessage()) for record in caplog.records if "destination" in record.getMessage()] == [
        (level, f"traceAI: ignoring an unknown destination ({'file ' + str(cfg) if toml else 'env ' + next(iter(variables))}); "
                "expected futureagi or omega. Traces go to Future AGI.")
    ]


@pytest.mark.parametrize("overrides, variables", [
    ({"destination": "omgea"}, {}),
    ({"omega_endpoint": "https://omega.example"}, {"FI_DESTINATION": "omgea"}),
    ({}, {"TRACEAI_DESTINATION": "omgea", "OMEGA_OTLP_ENDPOINT": "https://omega.example"}),
    ({}, {"TRACEAI_DESTINATION": "omgea", "OMEGA_OTLP_TRACES_ENDPOINT": "https://omega.example"}),
])
def test_unknown_destination_meant_for_omega_is_refused(overrides, variables):
    with pytest.raises(ConfigError):
        resolve(overrides, environ={"FI_API_KEY": "key", "FI_SECRET_KEY": "secret", **variables})


def test_init_omega_destination_delivers_spans_without_fi_keys_and_masks_secrets(clean_manager, monkeypatch):
    monkeypatch.setenv("FI_API_KEY", "fi-api-must-not-be-sent")
    monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-must-not-be-sent")
    with MockServer() as server:
        provider = _manager.init(
            destination="omega",
            omega_endpoint=server.url,
            omega_token="omega-loopback-secret-token",
            omega_token_header="x-bridge-trace-token",
            project_name="omega-py-e2e",
            instrumentations=[],
            batch=False,
            set_global_tracer_provider=False,
        )
        assert provider is not None
        tracer = provider.get_tracer("test.omega.destination")
        with tracer.start_as_current_span(
            "omega.py.probe",
            attributes={
                "gen_ai.span.kind": "LLM",
                "input.value": "Leak check omega-loopback-secret-token and fi-api-must-not-be-sent",
            },
        ) as span:
            expected_span_id = f"{span.get_span_context().span_id:016x}"
            expected_trace_id = f"{span.get_span_context().trace_id:032x}"
        _manager.flush(timeout_millis=5000)

        trace_reqs = server.trace_requests()
        assert len(trace_reqs) == 1
        headers_lower = {k.lower(): v for k, v in trace_reqs[0]["headers"].items()}
        assert headers_lower.get("x-bridge-trace-token") == "omega-loopback-secret-token"
        assert "x-api-key" not in headers_lower
        assert "x-secret-key" not in headers_lower
        assert "authorization" not in headers_lower

        spans = decode_spans(server.collected)
        assert len(spans) == 1
        assert spans[0]["name"] == "omega.py.probe"
        assert spans[0]["span_id"] == expected_span_id
        assert spans[0]["trace_id"] == expected_trace_id
        assert "omega-loopback-secret-token" not in str(spans[0]["attributes"])
        assert "fi-api-must-not-be-sent" not in str(spans[0]["attributes"])


def test_init_omega_destination_works_when_fi_keys_are_absent_with_bearer_default(clean_manager, monkeypatch):
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    with MockServer() as server:
        provider = _manager.init(
            destination="omega",
            omega_endpoint=server.url,
            omega_token="omega-bearer-only-token",
            project_name="omega-py-no-fi",
            instrumentations=[],
            batch=False,
            set_global_tracer_provider=False,
        )
        assert provider is not None
        tracer = provider.get_tracer("test.omega.bearer")
        with tracer.start_as_current_span("omega.py.bearer", attributes={"gen_ai.span.kind": "LLM"}):
            pass
        _manager.flush(timeout_millis=5000)
        trace_reqs = server.trace_requests()
        assert len(trace_reqs) == 1
        headers_lower = {k.lower(): v for k, v in trace_reqs[0]["headers"].items()}
        assert headers_lower.get("authorization") == "Bearer omega-bearer-only-token"
        assert "x-api-key" not in headers_lower
        assert "x-secret-key" not in headers_lower


def test_init_omega_destination_refuses_insecure_non_loopback_http(clean_manager, monkeypatch):
    monkeypatch.setenv("FI_API_KEY", "fi-api-present")
    monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-present")
    with pytest.raises(ConfigError):
        _manager.init(
            destination="omega",
            omega_endpoint="http://remote.example.com/v1/traces",
            omega_token="omega-secret-token",
            instrumentations=[],
            set_global_tracer_provider=False,
        )


def test_init_omega_destination_does_not_leak_ambient_otel_headers(clean_manager, monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-api-key=ambient-fi-api,x-secret-key=ambient-fi-secret")
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
        "x-api-key=ambient-traces-api,x-secret-key=ambient-traces-secret",
    )
    with MockServer() as server:
        provider = _manager.init(
            destination="omega",
            omega_endpoint=server.url,
            omega_token="omega-isolated-token",
            omega_token_header="x-bridge-trace-token",
            project_name="omega-py-ambient-isolation",
            instrumentations=[],
            batch=False,
            set_global_tracer_provider=False,
        )
        assert provider is not None
        tracer = provider.get_tracer("test.omega.ambient")
        with tracer.start_as_current_span("omega.py.ambient", attributes={"gen_ai.span.kind": "LLM"}):
            pass
        _manager.flush(timeout_millis=5000)

        trace_reqs = server.trace_requests()
        assert len(trace_reqs) == 1
        headers_lower = {k.lower(): v for k, v in trace_reqs[0]["headers"].items()}
        assert headers_lower.get("x-bridge-trace-token") == "omega-isolated-token"
        assert "x-api-key" not in headers_lower
        assert "x-secret-key" not in headers_lower
        assert "authorization" not in headers_lower


def test_omega_exporter_disables_redirects_and_never_leaks_token_to_redirect_target(clean_manager):
    target_hits = []

    class TargetHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            target_hits.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()

        do_GET = do_POST

    target_server = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
    target_url = f"http://127.0.0.1:{target_server.server_address[1]}/v1/traces"

    class RedirectHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self.send_response(302)
            self.send_header("Location", target_url)
            self.send_header("Content-Length", "0")
            self.end_headers()

    redirect_server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    redirect_url = f"http://127.0.0.1:{redirect_server.server_address[1]}"
    target_thread = threading.Thread(target=target_server.serve_forever, daemon=True)
    redirect_thread = threading.Thread(target=redirect_server.serve_forever, daemon=True)
    target_thread.start()
    redirect_thread.start()
    try:
        settings = resolve(
            {
                "destination": "omega",
                "omega_endpoint": redirect_url,
                "omega_token": "omega-no-redirect-token",
                "omega_token_header": "x-bridge-trace-token",
            },
            environ={},
        )
        from fi_instrumentation.otel import _requests_session_of

        exporter = create_omega_exporter(settings, {})
        session = _requests_session_of(exporter)
        assert session is not None
        assert session.max_redirects == 0

        provider = _manager.init(
            destination="omega",
            omega_endpoint=redirect_url,
            omega_token="omega-no-redirect-token",
            omega_token_header="x-bridge-trace-token",
            project_name="omega-py-no-redirect",
            instrumentations=[],
            batch=False,
            set_global_tracer_provider=False,
        )
        assert provider is not None
        tracer = provider.get_tracer("test.omega.redirect")
        with tracer.start_as_current_span("omega.py.redirect", attributes={"gen_ai.span.kind": "LLM"}):
            pass
        _manager.flush(timeout_millis=5000)
        assert target_hits == []
    finally:
        redirect_server.shutdown()
        redirect_server.server_close()
        target_server.shutdown()
        target_server.server_close()


@pytest.mark.parametrize("batch", [True, False], ids=["batch", "simple"])
@pytest.mark.parametrize(
    "timeout, limit",
    [(5, 5), ("5", 5), (" 2.5 ", 2.5), (Decimal("5.5"), 5.5), ("", 7), (None, 7), ("5s", 7), (True, 7), (float("inf"), 7), (float("nan"), 7), (-5, 7), (2147483647, 10**9), ("1e10", 10**9)],
    ids=["int", "text", "text-spaces", "decimal", "blank", "none", "bad-text", "bool", "inf", "nan", "negative", "max-int32", "text-too-large"],
)
def test_init_omega_destination_reads_the_timeout_as_register_does(clean_manager, monkeypatch, timeout, limit, batch):
    """The span arrives, and the request waits as long as the timeout says, or as the OpenTelemetry default for a bad value."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "7")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_TIMEOUT", raising=False)
    waits = []
    urlopen = HTTPConnectionPool.urlopen

    def urlopen_and_note(self, *args, **kwargs):
        waits.append(kwargs["timeout"].connect_timeout)
        return urlopen(self, *args, **kwargs)

    monkeypatch.setattr(HTTPConnectionPool, "urlopen", urlopen_and_note)
    with MockServer() as server:
        provider = _manager.init(
            destination="omega",
            omega_endpoint=server.url,
            omega_token="omega-timeout-token",
            project_name="omega-py-timeout",
            instrumentations=[],
            batch=batch,
            set_global_tracer_provider=False,
            timeout=timeout,
        )
        with provider.get_tracer("test.omega.timeout").start_as_current_span("omega.py.timeout", attributes={"gen_ai.span.kind": "LLM"}):
            pass
        _manager.flush(timeout_millis=5000)
        assert [span["name"] for span in decode_spans(server.collected)] == ["omega.py.timeout"]
    # Newer OpenTelemetry releases send what is left of the limit.
    assert waits == [pytest.approx(limit, abs=0.9)]
