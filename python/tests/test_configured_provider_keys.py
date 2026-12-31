"""The values of the usual provider key variables are replaced in the spans register() exports."""

import gzip
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fi_instrumentation import FITracer, TraceConfig, register
from fi_instrumentation.fi_types import ProjectType
from fi_instrumentation.instrumentation import _configured_keys
from fi_instrumentation.instrumentation.pii_redaction import redact_pii_in_string, redact_secrets_in_string

# No provider prefix and no recognisable shape.
KEY = "Zq7" + "mPlainKeyWithoutAShape" + "91x"
LONGER_KEY = KEY + "-and-more"


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for name in _configured_keys.KEY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_configured_keys, "_keys", ())
    monkeypatch.setattr(_configured_keys, "_pattern", None, raising=False)


@pytest.fixture
def collector(monkeypatch):
    """The bodies an OTLP/HTTP collector on 127.0.0.1 receives."""
    bodies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            bodies.append(gzip.decompress(body) if self.headers.get("Content-Encoding") == "gzip" else body)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("FI_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
    monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-PLACEHOLDER")
    yield bodies
    server.shutdown()
    server.server_close()
    thread.join()


def _export_a_refused_call(config):
    provider = register(project_name="keys", project_type=ProjectType.OBSERVE, batch=False,
                        set_global_tracer_provider=False)
    tracer = FITracer(provider.get_tracer("keys"), config=config)
    message = f"Error code: 401 - Incorrect API key provided: {KEY}."
    with pytest.raises(PermissionError):
        with tracer.start_as_current_span("chat") as span:
            span.set_attribute("output.value", json.dumps({"error": message, "path": "C:\\temp"}))
            span.add_event("retry", {"reason": message})
            raise PermissionError(message)
    provider.shutdown()


def test_a_configured_key_is_replaced_everywhere_in_an_exported_span(collector, monkeypatch, caplog):
    monkeypatch.setenv("MISTRAL_API_KEY", KEY)
    with caplog.at_level(logging.DEBUG):
        _export_a_refused_call(TraceConfig())
    exported = b"".join(collector)
    assert KEY.encode() not in exported
    # The attribute, the event, the exception message and stack trace, and the status.
    assert exported.count(b"Incorrect API key provided: <API_KEY>.") >= 5
    assert KEY not in caplog.text


def test_the_secret_setting_turns_the_replacement_off(collector, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", KEY)
    _export_a_refused_call(TraceConfig(secret_redaction=False))
    assert KEY.encode() in b"".join(collector)


def test_only_remembered_keys_of_enough_length_are_replaced(monkeypatch):
    monkeypatch.setenv("COHERE_API_KEY", f" {KEY}\n")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", LONGER_KEY)
    monkeypatch.setenv("OPENAI_API_KEY", "not-needed")
    text = f"{LONGER_KEY} {KEY} is not-needed"
    assert redact_secrets_in_string(text) == text
    _configured_keys.remember_configured_keys()
    for redact in (redact_secrets_in_string, redact_pii_in_string):
        assert redact(text) == "<API_KEY> <API_KEY> is not-needed"
    # A key that was rotated in the environment stays remembered.
    monkeypatch.delenv("COHERE_API_KEY")
    _configured_keys.remember_configured_keys()
    assert redact_secrets_in_string(KEY) == "<API_KEY>"


@pytest.mark.parametrize(
    "value,text",
    [
        ("0" * 16, '{"order_id": "0000000000000000007", "trace": "00000000000000000000000000000007"}'),
        ("A" * 16, "iVBORw0KGgo" + "A" * 80 + "gAAB"),
        ("1234567890123456", "card 1234567890123456"),
        ("abc1" * 5, "abc1" * 10),
        ("your-api-key-here", 'MISTRAL_API_KEY="your-api-key-here"'),
        ("sk-no-key-required", "start the server with sk-no-key-required"),
        ("acme-internal-llm-gateway", "acme-internal-llm-gateway.example.com is up"),
        ("http://localhost:11434", "GET http://localhost:11434/api/tags"),
        ("/run/secrets/openai_api_key_2", "cannot read /run/secrets/openai_api_key_2"),
        ("~/keys/openai-2026.txt", "cannot read ~/keys/openai-2026.txt"),
        ("C:\\keys\\openai2026.txt", "cannot read C:\\keys\\openai2026.txt"),
        ("set me 1 before use please", "set me 1 before use please"),
    ],
)
def test_a_value_that_is_no_key_is_not_replaced(monkeypatch, value, text):
    monkeypatch.setenv("OPENAI_API_KEY", value)
    _configured_keys.remember_configured_keys()
    assert redact_secrets_in_string(text) == text


def test_a_key_is_replaced_only_where_it_stands_on_its_own(monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "/Zq7mPlain+Key/WithoutAShape91xAbCdEfGh3")
    monkeypatch.setenv("VLLM_API_KEY", KEY)
    _configured_keys.remember_configured_keys()
    assert redact_secrets_in_string("/Zq7mPlain+Key/WithoutAShape91xAbCdEfGh3") == "<API_KEY>"
    for around in ("({})", '"{}"', "key={}&x=1", "\\n{}\\n", "%20{}%20", "\\u201c{}\\u201d", "\\x1b{}.", "_{}_", "\u4e2d{}\u4e2d", "Bearer {}"):
        assert KEY not in redact_secrets_in_string(around.format(KEY)), around
    for word in (f"a{KEY}", f"{KEY}7"):
        assert redact_secrets_in_string(word) == word
