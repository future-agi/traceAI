"""Unit and loopback delivery tests for the opt-in Omega OTLP destination preset."""

import json
import signal

import pytest

from auto_mock_server import MockServer, decode_spans
from fi_instrumentation.auto import _manager
from fi_instrumentation.auto._config import ConfigError, resolve
from fi_instrumentation.auto._omega import (
    build_omega_auth_headers,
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

    with pytest.raises(ConfigError):
        resolve(environ={"TRACEAI_DESTINATION": "unknown"})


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
