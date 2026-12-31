"""Tests for FI_TRACES_URL in zero-code mode, 401/403 export URL diagnostics, Py3.14+ caps, and wrapper error safety."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from fi_instrumentation.auto._cli import check_collector
from fi_instrumentation.auto._config import resolve
from fi_instrumentation.otel import HTTPSpanExporter

REPO_ROOT = Path(__file__).resolve().parents[2]


def _start_capture_server(status_code: int = 200):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            received.append((self.path, dict(self.headers), body))
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, received


@pytest.mark.parametrize("start_in_code", ["", (
    "import logging\n"
    "logging.basicConfig(level=logging.INFO)\n"
    "import fi_instrumentation\n"
    "fi_instrumentation.init()\n"
)], ids=["fi-instrument", "init"])
def test_spans_go_to_fi_traces_url_and_the_start_writes_nothing(tmp_path, start_in_code):
    api_srv, api_hits = _start_capture_server(status_code=404)
    col_srv, col_hits = _start_capture_server(status_code=200)
    try:
        script = tmp_path / "app.py"
        script.write_text(
            start_in_code +
            "from opentelemetry import trace\n"
            "from fi_instrumentation.auto import flush\n"
            "tracer = trace.get_tracer(\"demo\")\n"
            "with tracer.start_as_current_span(\"hello-span\") as s:\n"
            "    s.set_attribute(\"fi.span.kind\", \"LLM\")\n"
            "    s.set_attribute(\"gen_ai.system\", \"openai\")\n"
            "flush(5000)\n",
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["FI_API_KEY"] = "test_key_12345"
        env["FI_SECRET_KEY"] = "test_secret_12345"
        env["FI_BASE_URL"] = f"http://127.0.0.1:{api_srv.server_port}"
        env["FI_TRACES_URL"] = f"http://127.0.0.1:{col_srv.server_port}"
        env["PYTHONPATH"] = str(REPO_ROOT / "python")
        env.pop("FI_AUTO_INSTRUMENT", None)
        if not start_in_code:
            env["FI_AUTO_INSTRUMENT"] = "true"
            env["PYTHONPATH"] = str(REPO_ROOT / "python" / "fi_instrumentation" / "auto" / "_sitecustomize") + os.pathsep + env["PYTHONPATH"]

        proc = subprocess.run(
            [sys.executable, str(script)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
        # A program that reads this one's output gets its output and nothing else.
        assert (proc.stdout, proc.stderr) == ("", "")
        assert {path for path, _, _ in col_hits} == {"/tracer/v1/traces"}, f"api_hits={len(api_hits)}"
        assert len(api_hits) == 0, f"Spans must NOT be sent to FI_BASE_URL when FI_TRACES_URL is set"
    finally:
        api_srv.shutdown()
        api_srv.server_close()
        col_srv.shutdown()
        col_srv.server_close()


def test_http_span_exporter_logs_url_host_and_env_var_on_401_and_404(caplog):
    srv_401, _ = _start_capture_server(status_code=401)
    srv_404, _ = _start_capture_server(status_code=404)
    try:
        with caplog.at_level(logging.ERROR, logger="fi_instrumentation.otel"):
            exp401 = HTTPSpanExporter(
                endpoint=f"http://127.0.0.1:{srv_401.server_port}/tracer/v1/traces",
                headers={"X-Api-Key": "k", "X-Secret-Key": "s"},
            )
            exp401._export(b"")
            exp401.shutdown()

            exp404 = HTTPSpanExporter(
                endpoint=f"http://127.0.0.1:{srv_404.server_port}/tracer/v1/traces",
                headers={"X-Api-Key": "k", "X-Secret-Key": "s"},
            )
            exp404._export(b"")
            exp404.shutdown()

        joined = "\n".join(r.getMessage() for r in caplog.records)
        assert f"http://127.0.0.1:{srv_401.server_port}/tracer/v1/traces" in joined
        assert f"127.0.0.1:{srv_401.server_port}" in joined
        assert "FI_BASE_URL" in joined
        assert f"http://127.0.0.1:{srv_404.server_port}/tracer/v1/traces" in joined
    finally:
        srv_401.shutdown()
        srv_401.server_close()
        srv_404.shutdown()
        srv_404.server_close()


def test_check_collector_honors_fi_traces_url_and_reports_401_host():
    api_srv, api_hits = _start_capture_server(status_code=404)
    col_srv, col_hits = _start_capture_server(status_code=401)
    try:
        cfg = resolve(
            environ={
                "FI_API_KEY": "k",
                "FI_SECRET_KEY": "s",
                "FI_BASE_URL": f"http://127.0.0.1:{api_srv.server_port}",
                "FI_TRACES_URL": f"http://127.0.0.1:{col_srv.server_port}",
            }
        )
        ok, msg = check_collector(cfg)
        assert ok is False
        assert f"127.0.0.1:{col_srv.server_port}" in msg
        assert "FI_BASE_URL" in msg
        assert len(col_hits) == 1
        assert len(api_hits) == 0
    finally:
        api_srv.shutdown()
        api_srv.server_close()
        col_srv.shutdown()
        col_srv.server_close()


@pytest.mark.parametrize(("overrides", "environ", "expected"), [
    ({"base_url": "http://arg-base"}, {"FI_TRACES_URL": "http://env-traces"}, "http://arg-base"),
    ({}, {"FI_BASE_URL": "http://env-base", "FI_TRACES_URL": "http://env-traces"}, "http://env-traces"),
    ({"base_url": "http://arg-base", "traces_url": "http://arg-traces"}, {}, "http://arg-traces"),
    ({"traces_url": "http://arg-traces"}, {"FI_BASE_URL": "http://env-base"}, "http://arg-traces"),
    ({}, {"FI_BASE_URL": "http://env-base"}, "http://env-base"),
    ({}, {"FI_TRACES_URL": "http://env-traces"}, "http://env-traces"),
], ids=["arg-base-over-env-traces", "env-traces-over-env-base", "arg-traces-over-arg-base",
        "arg-traces-over-env-base", "env-base-only", "env-traces-only"])
def test_collector_base_url_follows_source_precedence(tmp_path, monkeypatch, overrides, environ, expected):
    monkeypatch.chdir(tmp_path)  # no futureagi.toml in the working directory
    cfg = resolve(overrides, environ={"FI_API_KEY": "k", "FI_SECRET_KEY": "s", **environ})
    assert cfg.collector_base_url == expected


def test_collector_base_url_prefers_the_environment_over_a_named_config_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    toml = tmp_path / "fi.toml"
    toml.write_text('traces_url = "http://file-traces"\n', encoding="utf-8")
    cfg = resolve(environ={"FI_API_KEY": "k", "FI_SECRET_KEY": "s", "FI_BASE_URL": "http://env-base",
                           "FI_CONFIG_FILE": str(toml)})
    assert cfg.collector_base_url == "http://env-base"


def test_openai_wrapper_never_breaks_wrapped_call_on_tracing_error():
    openai_mod = pytest.importorskip("openai")
    traceai_openai_req = pytest.importorskip("traceai_openai._request")
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider()
    tracer = provider.get_tracer("test")
    wrapper = traceai_openai_req._Request(tracer=tracer, openai=openai_mod)

    sentinel_response = SimpleNamespace(id="resp_123", choices=[])
    wrapped = MagicMock(return_value=sentinel_response)
    req_opts = SimpleNamespace(json_data={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]})

    class FakeCast:
        pass

    with patch.object(wrapper, "_start_as_current_span", side_effect=AttributeError("simulated SpanAttributes mismatch")):
        out = wrapper(wrapped, SimpleNamespace(), (FakeCast, req_opts), {})
    assert out is sentinel_response
    wrapped.assert_called_once()

    wrapped.reset_mock()
    with patch("traceai_openai._request.add_io_to_span_attributes", side_effect=AttributeError("simulated attr error")):
        out2 = wrapper(wrapped, SimpleNamespace(), (FakeCast, req_opts), {})
    assert out2 is sentinel_response
    wrapped.assert_called_once()


def test_py314_packaging_and_community_links():
    for rel in (
        "python/frameworks/openai/pyproject.toml",
        "python/frameworks/langchain/pyproject.toml",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "<3.14" not in text, f"{rel} still caps Python <3.14"
        assert "Programming Language :: Python :: 3.14" in text
        assert "Programming Language :: Python :: 3.15" in text

    contrib = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "future-agi/traceAI/discussions" not in contrib
    assert "https://github.com/orgs/future-agi/discussions" in contrib

    chooser = (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml").read_text(encoding="utf-8")
    assert "UjZ2gRT5p" not in chooser
    assert "https://discord.gg/n2tCUKBkAw" in chooser
