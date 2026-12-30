"""The fields of a recorded request that can hold a credential are left out, everything else stays."""

import json
from typing import Any, Optional

import pydantic
import pytest

from fi_instrumentation import FITracer, TraceConfig, safe_json_dumps
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

INPUT, PARAMETERS, TOOL = "input.value", "gen_ai.request.parameters", "gen_ai.tool.definitions.0.tool.json_schema"
TOKEN, HIDDEN = "synthetic-token", "<redacted>"
MESSAGES = [{"role": "user", "content": "What is api_key?"}]
SERVER = {"type": "mcp", "server_label": "crm", "server_url": "https://mcp.example.com"}
FUNCTION = {
    "type": "function",
    "function": {
        "name": "login", "description": "Uses an api_key",
        "parameters": {"type": "object", "properties": {"api_key": {"type": "string"}, "headers": {"type": "object"}}, "required": ["api_key"]},
    },
}
REQUEST = {"model": "m", "messages": MESSAGES, "temperature": 0.5, "max_tokens": 9, "tools": [FUNCTION], "metadata": {"topic": "demo"}}


def recorded(key, value, **settings):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test"), TraceConfig(**settings))
    with tracer.start_as_current_span("call", attributes={key: value}) as span:
        span.set_attribute("later." + key, "x")
        span.set_attribute(key, value)
    provider.shutdown()
    return exporter.get_finished_spans()[0].attributes.get(key)


@pytest.mark.parametrize(
    "options,kept",
    [
        ({"extra_headers": {"X-Team": TOKEN}}, {}),
        ({"extra_query": {"key": TOKEN}, "timeout": 5}, {"timeout": 5}),
        ({"extra_body": {"api_key": TOKEN, "top_k": 3}}, {"extra_body": {"api_key": HIDDEN, "top_k": 3}}),
        (
            {"extra_body": {"mcp_servers": [{"name": "crm", "url": "https://mcp.example.com", "authorization_token": TOKEN}]}},
            {"extra_body": {"mcp_servers": [{"name": "crm", "url": "https://mcp.example.com", "authorization_token": HIDDEN}]}},
        ),
        (
            {"tools": [{**SERVER, "headers": {"Authorization": TOKEN}, "authorization": TOKEN}, FUNCTION]},
            {"tools": [{**SERVER, "authorization": HIDDEN}, FUNCTION]},
        ),
        ({"api_key": TOKEN, "headers": {"X-Team": TOKEN}, "seed": 1}, {"api_key": HIDDEN, "seed": 1}),
        ({"config": {"http_options": {"headers": {"X-Team": TOKEN}, "timeout": 5}}}, {"config": {"http_options": {"timeout": 5}}}),
        ({"config": {"httpOptions": {"headers": {"X-Team": TOKEN}, "apiVersion": "v1"}}}, {"config": {"httpOptions": {"apiVersion": "v1"}}}),
        (
            {"mcp_servers": [{"command": "crm", "args": ["-v"], "env": {"CRM": TOKEN}}]},
            {"mcp_servers": [{"command": "crm", "args": ["-v"]}]},
        ),
        ({"request_options": {"additional_headers": {"X": TOKEN}, "max_retries": 2}}, {"request_options": {"max_retries": 2}}),
        (
            {"aws_secret_access_key": TOKEN, "azure_ad_token": TOKEN, "region": "eu"},
            {"aws_secret_access_key": HIDDEN, "azure_ad_token": HIDDEN, "region": "eu"},
        ),
    ],
)
@pytest.mark.parametrize("key", [INPUT, PARAMETERS])
def test_the_options_are_left_out_and_the_request_stays(key, options, kept):
    value = recorded(key, safe_json_dumps({**REQUEST, **options}))
    assert json.loads(value) == {**REQUEST, **kept}


def test_the_input_of_a_model_that_takes_a_key():
    value = recorded(INPUT, json.dumps({"prompt": "hello", "openai_api_key": TOKEN, "hf_token": TOKEN, "seed": 3}))
    assert json.loads(value) == {"prompt": "hello", "openai_api_key": HIDDEN, "hf_token": HIDDEN, "seed": 3}


def test_a_tool_server_among_the_tool_definitions():
    server = {**SERVER, "allowed_tools": ["search"], "headers": {"Authorization": TOKEN}, "authorization": TOKEN}
    kept = {**SERVER, "allowed_tools": ["search"], "authorization": HIDDEN}
    assert json.loads(recorded(TOOL, json.dumps(server))) == kept
    assert json.loads(recorded("huggingface.tools", json.dumps([server, FUNCTION]))) == [kept, FUNCTION]


@pytest.mark.parametrize("settings", [{}, {"hide_outputs": True}, {"hide_input_images": True}, {"secret_redaction": False}, {"pii_redaction": True}])
def test_no_setting_brings_them_back(settings):
    value = safe_json_dumps({**REQUEST, "extra_headers": {"X-Team": TOKEN}, "extra_body": {"api_key": TOKEN}})
    for key in (INPUT, PARAMETERS):
        assert TOKEN not in str(recorded(key, value, **settings))


class Transport(pydantic.BaseModel):
    url: str
    headers: Optional[dict] = None


class Server(pydantic.BaseModel):
    name: str
    streamable_http_transport: Transport


class Tool(pydantic.BaseModel):
    mcp_servers: Optional[list[Server]] = None


class Options(pydantic.BaseModel):
    headers: Optional[dict] = None
    timeout: Optional[int] = None


class Config(pydantic.BaseModel):
    http_options: Optional[Options] = None
    tools: Optional[list[Tool]] = None
    temperature: Optional[float] = None


def test_a_model_of_the_sdk_that_is_recorded_as_text():
    transport = Transport(url="https://mcp.example.com", headers={"Authorization": TOKEN})
    config = Config(
        http_options=Options(headers={"X-Team": TOKEN}, timeout=5), temperature=0.5,
        tools=[Tool(mcp_servers=[Server(name="crm", streamable_http_transport=transport)])],
    )
    text = json.loads(safe_json_dumps({"config": config}))["config"]
    clean = config.model_copy(deep=True)
    clean.http_options.headers = clean.tools[0].mcp_servers[0].streamable_http_transport.headers = None
    assert text == str(clean)
    # The object of the application keeps its values.
    assert config.http_options.headers == {"X-Team": TOKEN} and transport.headers == {"Authorization": TOKEN}


class CannotBeCopied(Config):
    def model_copy(self, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic")


def test_recording_does_not_fail_for_an_object_that_cannot_be_copied():
    plain, with_headers = CannotBeCopied(temperature=0.5), CannotBeCopied(http_options=Options(headers={"X-Team": TOKEN}))
    assert json.loads(safe_json_dumps([plain, with_headers])) == [str(plain), "<CannotBeCopied>"]


@pytest.mark.parametrize(
    "value",
    [
        json.dumps(REQUEST),
        # Text, data and tool arguments of the application.
        "What does extra_headers do?",
        '"extra_headers"',
        '{"extra_headers": broken',
        '{"url": "https://example.com",  "headers": {"Accept": "text/html"}, "a": 1.0e5}',
        '{"question": "reset my password", "password": "hunter2"}',
        '[{"role": "user", "content": "{\\"api_key\\": \\"x\\"}"}]',
        '{"messages": [{"role": "user", "content": {"headers": {"a": "b"}, "api_key": "x"}}],"n":1}',
        '{"model": "m", "prompt": {"api_key": "x"}, "stop_token": "</s>", "max_tokens": 5}',
        '{"messages": [], "api_key": "**********", "extra_headers": {}, "extra_query": null}',
        '{"messages": [], "api_key": "[REDACTED]", "extra_headers": "[REDACTED]", "token": "__REDACTED__", "secret": "**REDACTED**"}',
        '{"messages": [], "response_format": {"json_schema": {"properties": {"token": {"type": "string"}}}}}',
        "[" * 5000 + '"extra_headers":',
    ],
)
def test_everything_else_is_recorded_byte_for_byte(value):
    assert recorded(INPUT, value) == value


def test_another_attribute_is_not_a_request():
    value = '{"extra_headers": {"X-Team": "x"}}'
    assert recorded("output.value", value) == value
    assert recorded("metadata", value) == value


def test_half_an_emoji_in_the_request_can_be_exported():
    value = recorded(INPUT, r'{"messages": [{"content": "cut \ud83d"}], "extra_query": {"key": "x"}}')
    value.encode("utf-8")
    assert json.loads(value) == {"messages": [{"content": "cut \ud83d"}]}
