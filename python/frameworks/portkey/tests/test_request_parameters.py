"""The parameters a caller sets are recorded; credentials, unset values and SDK objects are not."""

import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import portkey_ai
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from traceai_portkey import PortkeyInstrumentor

ANSWER = {
    "id": "synthetic", "object": "chat.completion", "created": 1, "model": "synthetic",
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    "success": True, "data": None, "warning": None,  # required by the prompt calls of older SDKs
}
MESSAGES = [{"role": "user", "content": "input-canary"}]
SETTINGS = {
    "temperature": 0.2, "metadata": {"team": "blue"}, "reasoning_effort": "low", "store": True,
    "modalities": ["text"], "audio": {"voice": "alloy", "format": "wav"},
}
PREDICTION = {"type": "content", "content": "prediction-canary"}


class Gateway(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.server.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        body = json.dumps(ANSWER).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def gateway():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    server.requests = []
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def call(gateway):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = PortkeyInstrumentor()
    options = {"api_key": "synthetic", "base_url": f"http://127.0.0.1:{gateway.server_port}/v1"}

    def run(parameters, *, config=None, asynchronous=False, prompt=False):
        if asynchronous and not hasattr(portkey_ai, "AsyncPortkey"):
            pytest.skip("this SDK has no async client")
        instrumentor.instrument(tracer_provider=provider, config=config or TraceConfig())
        client = (portkey_ai.AsyncPortkey if asynchronous else portkey_ai.Portkey)(**options)
        resource = client.prompts.completions if prompt else client.chat.completions
        try:
            result = resource.create(**parameters)
        except TypeError:
            pass  # older SDKs refuse a parameter they do not know; the span has it all the same
        if asynchronous:
            asyncio.run(_await(result))
        (span,) = exporter.get_finished_spans()
        return span.attributes

    yield run
    instrumentor.uninstrument()
    provider.shutdown()


async def _await(result):
    return await result


def parameters_of(attributes):
    return json.loads(attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS])


@pytest.mark.parametrize("asynchronous", [False, True])
def test_the_parameters_the_caller_sets(call, asynchronous):
    request = {"model": "synthetic", "messages": MESSAGES, **SETTINGS, "prediction": PREDICTION}
    attributes = call(request, asynchronous=asynchronous)
    assert json.loads(attributes[SpanAttributes.INPUT_VALUE]) == request
    del request["messages"]
    assert parameters_of(attributes) == request


def test_only_the_parameters_the_caller_sets(call):
    attributes = call({"model": "synthetic", "messages": MESSAGES})
    assert parameters_of(attributes) == {"model": "synthetic"}


def test_parameters_of_the_provider(call):
    extra = {"user": "u-1", "logprobs": True, "safety_settings": [{"category": "a", "threshold": "b"}],
             "timeout": 30, "extra_body": {"thinking": {"type": "enabled"}}}
    attributes = call({"model": "synthetic", "messages": MESSAGES, **extra})
    assert parameters_of(attributes) == {"model": "synthetic", **extra}


def test_parameters_of_a_saved_prompt(call):
    attributes = call({"prompt_id": "p", "variables": {"q": "x"}, "metadata": {"team": "blue"}}, prompt=True)
    assert parameters_of(attributes) == {"prompt_id": "p", "variables": {"q": "x"}, "metadata": {"team": "blue"}}


def test_credentials_are_left_out(call, gateway):
    secret = "credential-canary"
    attributes = call({
        "model": "synthetic", "messages": MESSAGES,
        "metadata": {"team": "blue", "api_key": secret},
        "extra_headers": {"Authorization": f"Bearer {secret}"},
        "extra_query": {"sig": secret},
        "extra_body": {"X-Api-Key": secret, "options": [{"aws_secret_access_key": secret, "region": "eu"}]},
        "aws_session_token": secret,
        "custom_host": f"https://user:{secret}@host.invalid/v1",
    })
    # The request itself is unchanged, where the SDK sends such a parameter at all.
    assert all(request["aws_session_token"] == secret for request in gateway.requests)
    assert secret not in str(dict(attributes))
    assert parameters_of(attributes) == {
        "model": "synthetic", "metadata": {"team": "blue"}, "extra_body": {"options": [{"region": "eu"}]},
    }


def test_names_that_only_look_like_credentials_are_recorded(call):
    metadata = {"secretary": "Ann", "signature_style": "x", "page_token": "p", "nextPageToken": "n",
                "session_token_count": "3", "author": "Ann", "passenger": "Zoë"}
    extra = {"stop_token": "</s>", "eos_token": "EOS", "signature_model": "m",
             "sync_token": "s", "cursor_token": "c", "input_token": "i", "outputToken": "o"}
    attributes = call({"model": "synthetic", "messages": MESSAGES, "metadata": metadata, **extra})
    assert parameters_of(attributes) == {"model": "synthetic", "metadata": metadata, **extra}


@pytest.mark.parametrize("name", [
    "token", "authToken", "GITHUB_TOKEN", "backendToken", "legendToken", "secret_page_token", "client-secret",
    "clientSecret", "secrets", "SecretAccessKey", "X-Api-Key", "PassWord", "db_password", "X-Amz-Signature",
    "signature_v4", "Set-Cookie", "X-Custom-Headers", "sig", "auth", "async_token", "sync_access_token",
])
def test_names_of_credentials_are_left_out(call, name):
    attributes = call({"model": "synthetic", "messages": MESSAGES, "metadata": {"team": "blue", name: "canary"}})
    assert parameters_of(attributes) == {"model": "synthetic", "metadata": {"team": "blue"}}


def test_sdk_objects_are_left_out(call):
    import httpx

    attributes = call({"model": "synthetic", "messages": MESSAGES, "timeout": httpx.Timeout(5)})
    assert parameters_of(attributes) == {"model": "synthetic"}


@pytest.mark.parametrize("setting", ["hide_inputs", "hide_input_messages", "hide_input_text"])
def test_settings_that_hide_input(call, setting):
    request = {"model": "synthetic", "messages": MESSAGES, **SETTINGS, "prediction": PREDICTION,
               "extra_body": {"system": "system-canary"}}
    config = TraceConfig(**{setting: True})
    attributes = dict(call(request, config=config))
    # The installed core decides about input.value: the oldest supported one knows hide_inputs only.
    value = attributes.pop(SpanAttributes.INPUT_VALUE)
    if config.mask(SpanAttributes.INPUT_VALUE, "text") == "text":
        assert json.loads(value) == request
    else:
        assert value == "__REDACTED__"
    assert "canary" not in str(attributes)
    if setting != "hide_inputs":
        assert parameters_of(attributes) == {"model": "synthetic", **SETTINGS}


def test_setting_that_hides_the_parameters(call):
    attributes = call(
        {"model": "synthetic", "messages": MESSAGES, **SETTINGS},
        config=TraceConfig(hide_llm_invocation_parameters=True),
    )
    assert SpanAttributes.GEN_AI_REQUEST_PARAMETERS not in attributes
