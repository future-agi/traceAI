"""The fields of a recorded request that can hold a credential show a marker, everything else stays."""

import json
import time
from typing import Any, Optional

import pydantic
import pytest

from fi_instrumentation import FITracer, TraceConfig, safe_json_dumps
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

INPUT, PARAMETERS, TOOL = "input.value", "gen_ai.request.parameters", "gen_ai.tool.definitions.0.tool.json_schema"
TOKEN, HIDDEN = "synthetic-token", "<redacted>"
NAMES_ONLY = {"X-Team": HIDDEN}
# Made-up values that look like keys.
KEY, HEX = "a8F3kd92Ls0qPz81XvTn", "3f9a1bc77de204f86a5c"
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
        ({"extra_headers": {"X-Team": TOKEN, "X-Size": 1, "X-None": None}}, {"extra_headers": {"X-Team": HIDDEN, "X-Size": HIDDEN, "X-None": None}}),
        ({"extra_headers": [["X-Team", TOKEN]]}, {"extra_headers": HIDDEN}),
        ({"extra_query": {"k": TOKEN}, "timeout": 5}, {"extra_query": {"k": HIDDEN}, "timeout": 5}),
        ({"extra_body": {"api_key": TOKEN, "top_k": 3}}, {"extra_body": {"api_key": HIDDEN, "top_k": 3}}),
        (
            {"extra_body": {"mcp_servers": [{"name": "crm", "url": "https://mcp.example.com", "authorization_token": TOKEN}]}},
            {"extra_body": {"mcp_servers": [{"name": "crm", "url": "https://mcp.example.com", "authorization_token": HIDDEN}]}},
        ),
        (
            {"tools": [{**SERVER, "headers": {"X-Team": TOKEN}, "authorization": TOKEN}, FUNCTION]},
            {"tools": [{**SERVER, "headers": NAMES_ONLY, "authorization": HIDDEN}, FUNCTION]},
        ),
        (
            {"api_key": TOKEN, "extraHeaders": {"X-Team": TOKEN}, "seed": 1},
            {"api_key": HIDDEN, "extraHeaders": NAMES_ONLY, "seed": 1},
        ),
        (
            {"extra_body": {"headers": {"X-Team": TOKEN}, "cookies": {"a": TOKEN}, "top_k": 3}},
            {"extra_body": {"headers": NAMES_ONLY, "cookies": {"a": HIDDEN}, "top_k": 3}},
        ),
        (
            {"config": {"http_options": {"headers": {"X-Team": TOKEN}, "timeout": 5}}},
            {"config": {"http_options": {"headers": NAMES_ONLY, "timeout": 5}}},
        ),
        (
            {"config": {"httpOptions": {"headers": {"X-Team": TOKEN}, "apiVersion": "v1"}}},
            {"config": {"httpOptions": {"headers": NAMES_ONLY, "apiVersion": "v1"}}},
        ),
        (
            {"mcp_servers": [{"command": "crm", "args": ["-v"], "env": {"CRM": TOKEN}}]},
            {"mcp_servers": [{"command": "crm", "args": ["-v"], "env": {"CRM": HIDDEN}}]},
        ),
        ({"kwargs": {"headers": {"X-Team": TOKEN}, "user": "ann"}}, {"kwargs": {"headers": NAMES_ONLY, "user": "ann"}}),
        (
            {"extra_body": {"provider": {"token": TOKEN, "order": ["a"]}, "list": [{"secret": TOKEN}]}},
            {"extra_body": {"provider": {"token": HIDDEN, "order": ["a"]}, "list": [{"secret": HIDDEN}]}},
        ),
        (
            {"extra_body": {"data_sources": [{"type": "search", "parameters": {"index_name": "docs", "authentication": {"type": "api_key", "key": TOKEN}}}]}},
            {"extra_body": {"data_sources": [{"type": "search", "parameters": {"index_name": "docs", "authentication": HIDDEN}}]}},
        ),
        (
            {"mcp_servers": {"crm": {"url": f"https://mcp.example.com/{KEY}", "headers": {"X-Team": TOKEN}}}},
            {"mcp_servers": {"crm": {"url": f"https://mcp.example.com/{HIDDEN}", "headers": NAMES_ONLY}}},
        ),
        (
            {"tools": [{"type": "mcp", "server_url": f"https://ann:{TOKEN}@mcp.example.com/{KEY}/crm?k={TOKEN}"}]},
            {"tools": [{"type": "mcp", "server_url": f"https://{HIDDEN}@mcp.example.com/{HIDDEN}/crm?k={HIDDEN}"}]},
        ),
        # The address of a document is not one of a tool server.
        ({"extra_body": {"url": f"https://example.com/{KEY}?page=2"}}, {"extra_body": {"url": f"https://example.com/{KEY}?page=2"}}),
        (
            {"request_options": {"additional_headers": {"X-Team": TOKEN}, "max_retries": 2}},
            {"request_options": {"additional_headers": NAMES_ONLY, "max_retries": 2}},
        ),
        (
            {"extra_body": {name: TOKEN for name in ("api_secret", "db_password", "github_token", "signing_key", "Cookie", "region")}},
            {"extra_body": {**{name: HIDDEN for name in ("api_secret", "db_password", "github_token", "signing_key", "Cookie")}, "region": TOKEN}},
        ),
        (
            {"aws_secret_access_key": TOKEN, "azure_ad_token": TOKEN, "region": "eu"},
            {"aws_secret_access_key": HIDDEN, "azure_ad_token": HIDDEN, "region": "eu"},
        ),
    ],
)
@pytest.mark.parametrize("key", [INPUT, PARAMETERS])
def test_the_options_are_hidden_and_the_request_stays(key, options, kept):
    value = recorded(key, safe_json_dumps({**REQUEST, **options}))
    assert json.loads(value) == {**REQUEST, **kept}


def test_headers_next_to_the_model():
    value = safe_json_dumps({**REQUEST, "headers": {"X-Team": TOKEN}})
    as_object = safe_json_dumps({**REQUEST, "headers": f"Headers({{'x-team': '{TOKEN}'}})"})
    for key in (INPUT, PARAMETERS):
        assert json.loads(recorded(key, value)) == {**REQUEST, "headers": NAMES_ONLY}
        assert json.loads(recorded(key, as_object)) == {**REQUEST, "headers": HIDDEN}
    # Without a model it can be the state of an application.
    state = {"messages": MESSAGES, "headers": {"From": "ann@example.com", "Authorization": TOKEN}}
    assert json.loads(recorded(INPUT, json.dumps(state)))["headers"] == {"From": "ann@example.com", "Authorization": HIDDEN}


def test_the_input_of_a_model_that_takes_a_key():
    value = recorded(INPUT, json.dumps({"prompt": "hello", "openai_api_key": TOKEN, "hf_token": TOKEN, "seed": 3}))
    assert json.loads(value) == {"prompt": "hello", "openai_api_key": HIDDEN, "hf_token": HIDDEN, "seed": 3}


@pytest.mark.parametrize("key", [INPUT, "raw.input"])
@pytest.mark.parametrize(
    "name",
    [
        "api_key", "openai_api_key", "openaiApiKey", "X-Api-Key", "access_token", "hub_access_token", "hf_token", "auth_token",
        "service_auth_token", "client_secret", "app_client_secret",
    ],
)
def test_the_name_of_a_key_among_other_inputs(key, name):
    inputs = {"audio_file": "https://example.com/a.wav", "seed": 3, "options": {name: TOKEN}, "rows": [{name: TOKEN}]}
    assert json.loads(recorded(key, json.dumps({name: TOKEN, **inputs}))) == {name: HIDDEN, **inputs}
    for field in (0, 5, 1.5, True, False, None, "", "**********", [TOKEN], {"a": TOKEN}):
        value = json.dumps({name: field, **inputs})
        assert recorded(key, value) == value
    # The output of a step, and a list of inputs.
    for other, value in (("output.value", {name: TOKEN}), (key, [{name: TOKEN}])):
        assert recorded(other, json.dumps(value)) == json.dumps(value)


def test_a_name_that_can_be_ordinary_data_among_other_inputs():
    words = ("token", "auth", "secret", "password", "key", "credentials", "account_key", "private_key", "db_password", "refresh_token")
    value = json.dumps({"question": "Where?", **{name: "NOUN" for name in words}, "api_keys": "two", "access_token_count": "5", "my_hf_token": "a"})
    assert recorded(INPUT, value) == value


STORED = [
    {"type": "static_bearer", "mcp_server_url": "https://mcp.example.com", "token": TOKEN},
    {"type": "mcp_oauth", "access_token": TOKEN, "expires_at": "2030-01-01T00:00:00Z", "refresh": {"refresh_token": TOKEN, "token_endpoint_auth": {"client_secret": TOKEN}}},
    {"type": "environment_variable", "secret_name": "CRM", "secret_value": TOKEN},
]


@pytest.mark.parametrize("auth", STORED)
def test_a_credential_that_the_provider_stores(auth):
    call, kept = {"auth": auth, "name": "crm"}, {"auth": HIDDEN, "name": "crm"}
    for key in (INPUT, "raw.input", PARAMETERS, "llm.invocation_parameters", TOOL):
        assert json.loads(recorded(key, json.dumps(call))) == kept
        assert json.loads(recorded(key, json.dumps({"list": [{"item": call}]}))) == {"list": [{"item": kept}]}
    for state in ({"messages": MESSAGES}, {"question": "Where?"}, {"prompt": "hello"}):
        assert json.loads(recorded(INPUT, json.dumps({**state, "account": call}))) == {**state, "account": kept}


@pytest.mark.parametrize("auth", ["none", "static_bearer", ["mcp_oauth"], {"type": "two steps", "by": "mail"}, {"type": ["mcp_oauth"]}, {"type": None}, {"kind": "mcp_oauth"}])
def test_another_auth_of_an_application_stays(auth):
    for state in ({"auth": auth}, {"messages": MESSAGES, "auth": auth}, {"rows": [{"auth": auth}]}):
        assert recorded(INPUT, json.dumps(state)) == json.dumps(state)


def test_the_env_of_a_local_tool_server_and_of_a_hosted_environment():
    def session(value):
        local = {"type": "stdio", "command": "npx", "args": ["-y", "crm"], "cwd": "/srv", "env": {"TEAM": value}, "env_vars": ["HOME"]}
        environment = {"type": "openai_hosted", "container_size": "small", "env": {"TEAM": value}, "packages": {"npm": ["crm"]}, "network": {"access": "disabled"}}
        return {
            "agent": {"model": "m", "tools": [{"type": "mcp", "server_label": "crm", "transport": local}, FUNCTION]},
            "environment": environment, "default_environment": environment, "input": "hello",
        }

    for key in (INPUT, PARAMETERS):
        assert json.loads(recorded(key, json.dumps(session(TOKEN)))) == session(HIDDEN)
    tool, kept = (session(value)["agent"]["tools"][0] for value in (TOKEN, HIDDEN))
    assert json.loads(recorded(TOOL, json.dumps(tool))) == kept
    # Other objects with a type or an environment.
    for state in (
        {"environment": {"type": "self_hosted", "env": {"language": "en"}}}, {"job": {"type": "stdio", "env": {"language": "en"}}},
        {"environment": {"type": "openai_hosted", "env": "production", "token": "NOUN"}}, {"env": {"language": "en"}, "command": "ls"},
    ):
        assert recorded(INPUT, json.dumps(state)) == json.dumps(state)


def test_the_arguments_of_a_call_next_to_its_messages():
    call = {"messages": MESSAGES, "additional_kwargs": {"api_key": TOKEN, "headers": {"X-Team": TOKEN}, "tools": [FUNCTION]}}
    kept = {"messages": MESSAGES, "additional_kwargs": {"api_key": HIDDEN, "headers": NAMES_ONLY, "tools": [FUNCTION]}}
    assert json.loads(recorded(INPUT, json.dumps(call))) == kept
    call = {"args": [MESSAGES], "api_key": TOKEN, "kwargs": {**REQUEST, "headers": {"X-Team": TOKEN}}}
    kept = {"args": [MESSAGES], "api_key": HIDDEN, "kwargs": {**REQUEST, "headers": NAMES_ONLY}}
    assert json.loads(recorded(INPUT, json.dumps(call))) == kept


def test_a_tool_server_among_the_tool_definitions():
    server = {**SERVER, "allowed_tools": ["search"], "headers": {"X-Team": TOKEN}, "authorization": TOKEN}
    kept = {**SERVER, "allowed_tools": ["search"], "headers": NAMES_ONLY, "authorization": HIDDEN}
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
    timeout: Optional[int] = None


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
    transport = Transport(url="https://mcp.example.com", headers={"X-Team": TOKEN})
    config = Config(
        http_options=Options(headers={"X-Team": TOKEN}, timeout=5), temperature=0.5,
        tools=[Tool(mcp_servers=[Server(name="crm", streamable_http_transport=transport)])],
    )
    text = json.loads(safe_json_dumps({"config": config}))["config"]
    clean = config.model_copy(deep=True)
    clean.http_options.headers = clean.tools[0].mcp_servers[0].streamable_http_transport.headers = NAMES_ONLY
    assert text == str(clean)
    # The object of the application keeps its values.
    assert config.http_options.headers == transport.headers == {"X-Team": TOKEN}


def test_a_model_of_the_sdk_in_a_dict():
    options, transport = Options(headers={"X-Team": TOKEN}, timeout=5), Transport(url="https://mcp.example.com", headers={"X-Team": TOKEN})
    tools = [{"mcp_servers": [{"name": "crm", "streamable_http_transport": transport}]}]
    value = safe_json_dumps({"model": "m", "contents": "hello", "config": {"http_options": options, "tools": tools, "temperature": 0.5}})
    hidden_transport = str(transport.model_copy(update={"headers": NAMES_ONLY}))
    for key in (INPUT, PARAMETERS):
        assert json.loads(recorded(key, value))["config"] == {
            "http_options": str(options.model_copy(update={"headers": NAMES_ONLY})),
            "tools": [{"mcp_servers": [{"name": "crm", "streamable_http_transport": hidden_transport}]}],
            "temperature": 0.5,
        }


class Plain(pydantic.BaseModel):
    """Nothing but its field says what this object is."""

    url: str = "https://mcp.example.com"
    headers: Optional[dict] = None


@pytest.mark.parametrize(
    "place",
    [
        lambda options: {"http_options": options},
        lambda options: {"request_options": [options]},
        lambda options: {"mcp_servers": [options, options]},
        lambda options: {"mcp_servers": {"crm": options}},
        lambda options: {"tools": [{"mcp_servers": [{"name": "crm", "streamable_http_transport": options}]}]},
    ],
)
def test_the_field_says_what_an_object_is(place):
    options = Plain(headers={"X-Team": TOKEN})
    hidden = str(options.model_copy(update={"headers": NAMES_ONLY}))
    value = safe_json_dumps({**REQUEST, "config": place(options), "messages": [{"role": "user", "content": options}]})
    assert json.loads(value) == {**REQUEST, "config": place(hidden), "messages": [{"role": "user", "content": str(options)}]}
    assert options.headers == {"X-Team": TOKEN}


class Mail(pydantic.BaseModel):
    headers: dict
    body: str


def test_a_model_of_the_application_stays():
    mail = Mail(headers={"From": "ann@example.com"}, body="Hello")
    assert json.loads(safe_json_dumps({"messages": [], "mail": mail}))["mail"] == str(mail)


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


@pytest.mark.parametrize(
    "state",
    [
        {"messages": [["user", "Is this spam?"]], "headers": {"From": "ann@example.com", "Subject": "Your invoice"}, "body": "Hello"},
        {"messages": [["user", "Which column is a date?"]], "headers": ["name", "born"], "rows": [["Ann", "1990-01-01"]]},
        {"messages": [], "env": {"language": "en"}, "cookies": ["oat", "almond"], "token": "NOUN", "secret": "a surprise"},
        {"prompt": "Summarize this table", "table": {"headers": ["Name", "Age"], "rows": [["Ann", 3]], "credentials": "MD"}},
        {"model": "m", "messages": [], "headers": ["name", "born"], "table": {"headers": ["a"], "env": {"b": "c"}}},
        {"messages": [["user", "Where?"]], "data_sources": [{"name": "crm", "token": "NOUN", "auth": "none", "headers": {"From": "Ann"}}], "auth": "none"},
        {"question": "Where?", "data_sources": [{"name": "crm", "token": "NOUN"}], "auth": "none", "lm": "large", "connector": {"type": "connector", "token": "a"}},
    ],
)
def test_the_state_of_an_application_stays(state):
    value = json.dumps(state)
    assert recorded(INPUT, value) == value


NAMES = (
    "Token", "Credentials", "password", "api_key", "authorization", "headers", "cookies", "env", "oauth_token", "service_token",
    "account_key", "passphrase", "auth", "secret", "private_key", "aws_secret_access_key", "domain_secrets", "data_sources", "lm",
    "exa_ai_search", "parallel_ai_search", "wolfram_settings",
)
SCHEMA = {
    "type": "object", "$defs": {name: {"type": "object", "properties": {name: {"type": "string"}}} for name in NAMES},
    "properties": {name: {"$ref": f"#/$defs/{name}"} for name in NAMES},
}


@pytest.mark.parametrize(
    "described",
    [
        {"format": SCHEMA},
        {"extra_body": {"guided_json": SCHEMA}},
        {"extra_body": {"structured_outputs": {"json": SCHEMA}}},
        {"tools": [{"name": "login", "parameter_definitions": {name: {"type": "str", "required": True} for name in NAMES}}]},
        {"tools": [{"name": "login", "input_schema": SCHEMA, "input_examples": [{name: "x" for name in NAMES}]}]},
        {"pad_token": "<pad>", "valid_token": "a", "thread_token": "b"},
        # One tool with these parameters in the form of each provider.
        {"tools": [{"type": "function", "function": {"name": "login", "parameters": SCHEMA}}]},
        {"tools": [{"type": "function", "name": "login", "parameters": SCHEMA, "strict": True}]},
        {"tools": [{"function_declarations": [{"name": "login", "parameters": SCHEMA}]}]},
        {"tools": [{"functionDeclarations": [{"name": "login", "parametersJsonSchema": SCHEMA}]}]},
        {"toolConfig": {"tools": [{"toolSpec": {"name": "login", "inputSchema": {"json": SCHEMA}}}]}},
        {"functions": [{"name": "login", "parameters": SCHEMA}]},
        {"tools": [{"name": "login", "inputs": {name: {"type": "string", "description": "d"} for name in NAMES}}]},
        {"tools": [{"name": "login", "args": {name: {"title": name, "type": "string"} for name in NAMES}}]},
    ],
)
def test_a_schema_and_a_tool_keep_every_name(described):
    value = json.dumps({**REQUEST, **described})
    assert recorded(INPUT, value) == recorded(PARAMETERS, value) == value
    for tool in described.get("tools", ()):
        assert json.loads(recorded(TOOL, json.dumps(tool))) == tool


def address(url):
    """The recorded address of the same server in the two forms of a request."""
    value = json.dumps({**REQUEST, "tools": [{**SERVER, "server_url": url}], "mcp_servers": [{"type": "url", "url": url}]})
    request = json.loads(recorded(INPUT, value))
    assert request["tools"][0]["server_url"] == request["mcp_servers"][0]["url"]
    return request["tools"][0]["server_url"]


HOST = "https://mcp.example.com"


# The same cases as in the TypeScript packages, typescript/packages/fi-core/src/__tests__/mcpCredentials.test.ts.
@pytest.mark.parametrize(
    "url",
    [
        HOST, "http://localhost:3000/mcp", "localhost:3000/sse", "stdio:///opt/tools/server",
        *(HOST + path for path in (
            "/", "/api/v2/github", "/v1.12.3/sse", "/v2.1.0-beta.20261231/sse", "/2026-12-31/mcp", "/2026-12-31T22:00:00Z/mcp",
            "/20261231T220000Z/mcp", "/release-2026-12-31/mcp", "/workspace-1234567890/mcp",
            "/workspaces/3f2504e0-4f89-41d3-9a0c-0305e82c3301/mcp", "/3F2504E0-4F89-41D3-9A0C-0305E82C3301",
            "/internationalization-and-localization/mcp", "/Donaudampfschifffahrtsgesellschaft/mcp", "/my-company-mcp-server-v2/sse",
            "/myCompanyServer2024/sse", "/customer_support_eu1_prod/sse", "/gpt-4o-mini-2024-07-18/mcp", "/ACME-support-2024-01/mcp",
            "/team%20alpha%20workspace%2012/mcp", "/12345678901234567890/mcp", "/@modelcontextprotocol/server-everything2/mcp",
            "/mcp?stream", "/docs#part-2",
        )),
        " https://mcp.example.com/mcp ", "https://mcp.example.com:8443/@modelcontextprotocol/server/mcp", "http://[::1]:3000/@team/mcp",
    ],
)
def test_an_ordinary_address_of_a_tool_server_stays(url):
    assert address(url) == url


@pytest.mark.parametrize(
    "url,expected",
    [
        (f"{HOST}/s/{KEY}/mcp", f"{HOST}/s/{HIDDEN}/mcp"),
        (f"{HOST}/s/{HEX}", f"{HOST}/s/{HIDDEN}"),
        (f"{HOST}/tenant-{HEX}/mcp", f"{HOST}/{HIDDEN}/mcp"),
        (f"{HOST}/production-customer-support-team-{KEY}/mcp", f"{HOST}/{HIDDEN}/mcp"),
        (f"{HOST}/Xk3-9fLq2mZpR7tB_w/mcp", f"{HOST}/{HIDDEN}/mcp"),
        (f"{HOST}/ABCD-1234-EF56-7890/mcp", f"{HOST}/{HIDDEN}/mcp"),
        (f"{HOST}/ab12-cd34-ef56-ab78/mcp", f"{HOST}/{HIDDEN}/mcp"),
        (f"{HOST}/a8F3kd92%2DLs0qPz81/mcp", f"{HOST}/{HIDDEN}/mcp"),
        (f"{HOST}/sk-proj-abcdefghijklmnopqrstuvwxyz/mcp", f"{HOST}/{HIDDEN}/mcp"),
        ("https://key@mcp.example.com/mcp", f"https://{HIDDEN}@mcp.example.com/mcp"),
        (f"{HOST}/mcp?a=1&b=&c=x=y&stream#t=1", f"{HOST}/mcp?a={HIDDEN}&b=&c={HIDDEN}&stream#t={HIDDEN}"),
        (f"{HOST}/mcp?{KEY}", f"{HOST}/mcp?{HIDDEN}"),
        (f"localhost:3000/s/{KEY}/mcp", f"localhost:3000/s/{HIDDEN}/mcp"),
        (f"/{KEY}/mcp", f"/{HIDDEN}/mcp"),
        # Not an address as it is written: a blank in front, or a character in the password that ends the host.
        ("  https://ann:pw@mcp.example.com/mcp\n", f"https://{HIDDEN}@mcp.example.com/mcp"),
        (f" {HOST}/mcp?a=1", f"{HOST}/mcp?a={HIDDEN}"),
        ("https://ann:p/w@mcp.example.com/mcp?a=1", f"https://{HIDDEN}@mcp.example.com/mcp?a={HIDDEN}"),
        ("https://ann:p#w@mcp.example.com:8443/mcp", f"https://{HIDDEN}@mcp.example.com:8443/mcp"),
        ("https://ann:p?w@mcp.example.com/mcp", f"https://{HIDDEN}@mcp.example.com/mcp"),
        ("https://ann:/w@mcp.example.com/mcp", f"https://{HIDDEN}@mcp.example.com/mcp"),
        ("https://ann:p/w@x/y@mcp.example.com", f"https://{HIDDEN}@mcp.example.com"),
    ],
)
def test_what_can_be_a_key_in_the_address_of_a_tool_server(url, expected):
    assert address(url) == expected
    # What is recorded once does not change when it is read again.
    assert address(expected) == expected


@pytest.mark.parametrize("kind", ["mcp", "mcp_server"])
def test_a_tool_server_with_nothing_but_an_address(kind):
    tool, kept = ({"type": kind, "url": f"https://{user}@mcp.example.com/mcp"} for user in (f"ann:{TOKEN}", HIDDEN))
    assert json.loads(recorded(TOOL, json.dumps(tool))) == kept
    for key in (INPUT, PARAMETERS):
        assert json.loads(recorded(key, json.dumps({"model": "m", "input": "hello", "tools": [tool]})))["tools"] == [kept]


def test_a_long_address_is_read_in_linear_time():
    start = time.process_time()
    address(f"{HOST}/{'a-' * 50_000}/{'Ab1' * 30_000}?{'x&' * 50_000}")
    assert time.process_time() - start < 10


NAMED = (
    "webhook_secret", "clientSecret", "db_password", "smtp_passwd", "dbpassword", "OPENAI_API_KEY", "xApiKey", "access_token",
    "auth_token", "refreshToken", "github_token", "proxy_authorization", "Proxy-Authorization", "oauth_token", "oauthToken",
    "service_token", "account_key", "key_passphrase", "aws_secret_access_key", "private_key", "virtual_key", "oci_key",
)
COUNTS = {
    "max_tokens": 5, "prompt_tokens": 3, "token_count": 8, "stop_token_ids": [1, 2], "eos_token": "</s>", "max_token": "9",
    "prompt_cache_key": "chat-1", "sort_key": "date", "secret_name": "db", "password_policy": "strong", "next_page_token": "p2",
}


@pytest.mark.parametrize("key", [INPUT, PARAMETERS])
def test_the_end_of_a_name_says_that_it_is_a_credential(key):
    options = {**{name: TOKEN for name in NAMED}, **COUNTS}
    hidden = {**{name: HIDDEN for name in NAMED}, **COUNTS}
    value = json.dumps({**REQUEST, **options, "extra_body": options, "service": options})
    assert json.loads(recorded(key, value)) == {**REQUEST, **hidden, "extra_body": hidden, "service": hidden}


@pytest.mark.parametrize("name", ["token", "secret", "credentials", "aws_secret_access_key", "private_key", "auth", "passphrase"])
def test_a_whole_name_in_the_settings_of_a_request(name):
    for key in (INPUT, PARAMETERS):
        value = json.dumps({**REQUEST, name: TOKEN, "extra_body": {name: TOKEN, "service": {name: TOKEN}}})
        assert json.loads(recorded(key, value)) == {**REQUEST, name: HIDDEN, "extra_body": {name: HIDDEN, "service": {name: HIDDEN}}}
    # What the model reads, tool arguments and the data of an application.
    call = {"role": "assistant", "tool_calls": [{"function": {"name": "login", "arguments": {name: "x"}}}]}
    for value in (
        {**REQUEST, "messages": [{"role": "user", "content": {name: "x"}}]},
        {"state": {name: "x"}, "rows": [{name: "x"}], "headers": {"From": "a"}},
        {"tool": "login", "arguments": {name: "x"}, "headers": {"From": "a"}},
        {"query": {name: "x"}, "top_k": 3},
    ):
        assert recorded(INPUT, json.dumps(value)) == json.dumps(value)
    assert recorded("gen_ai.tool.call.arguments", json.dumps({name: "x"})) == json.dumps({name: "x"})
    assert recorded("gen_ai.output.messages", json.dumps([call])) == json.dumps([call])


# A tool that the provider runs, with the key of the application for it. Each is an example of the provider's documentation.
OPTIONS_OF_A_SEARCH = {"numResults": 5, "contents": {"highlights": True}}
PROVIDER_TOOLS = [
    ({"exa_ai_search": {"api_key": TOKEN, "custom_configs": OPTIONS_OF_A_SEARCH}}, {"exa_ai_search": {"api_key": HIDDEN, "custom_configs": OPTIONS_OF_A_SEARCH}}),
    ({"exaAiSearch": {"apiKey": TOKEN}}, {"exaAiSearch": {"apiKey": HIDDEN}}),
    (
        {"parallel_ai_search": {"api_key": TOKEN, "custom_configs": {"max_results": 3}}},
        {"parallel_ai_search": {"api_key": HIDDEN, "custom_configs": {"max_results": 3}}},
    ),
    ({"parallelAiSearch": {"apiKey": TOKEN}}, {"parallelAiSearch": {"apiKey": HIDDEN}}),
    (
        {"retrieval": {"external_api": {"api_spec": "SIMPLE_SEARCH", "endpoint": "https://example.com/s", "api_auth": {"apiKeyConfig": {"apiKeyString": TOKEN}}}}},
        {"retrieval": {"external_api": {"api_spec": "SIMPLE_SEARCH", "endpoint": "https://example.com/s", "api_auth": HIDDEN}}},
    ),
    (
        {"type": "shell", "environment": {"network_policy": {"allowed_domains": ["a.com"], "domain_secrets": [{"domain": "a.com", "name": "API_KEY", "value": TOKEN}]}}},
        {"type": "shell", "environment": {"network_policy": {"allowed_domains": ["a.com"], "domain_secrets": HIDDEN}}},
    ),
    (
        {"type": "connector", "connector_id": "gmail", "authorization": {"type": "oauth2-token", "value": TOKEN}},
        {"type": "connector", "connector_id": "gmail", "authorization": HIDDEN},
    ),
    (
        {"type": "mcp_server", "name": "crm", "url": f"https://mcp.example.com/{KEY}", "headers": {"X-Team": TOKEN}},
        {"type": "mcp_server", "name": "crm", "url": f"https://mcp.example.com/{HIDDEN}", "headers": NAMES_ONLY},
    ),
]


@pytest.mark.parametrize("tool,kept", PROVIDER_TOOLS)
def test_the_key_for_a_tool_that_the_provider_runs(tool, kept):
    assert json.loads(recorded(TOOL, json.dumps(tool))) == kept
    for key in (INPUT, PARAMETERS):
        for request in ({**REQUEST, "tools": [tool, FUNCTION]}, {"model": "m", "contents": "hello", "config": {"tools": [tool, FUNCTION]}}):
            expected = json.loads(json.dumps(request).replace(json.dumps(tool), json.dumps(kept)))
            assert json.loads(recorded(key, json.dumps(request))) == expected


@pytest.mark.parametrize(
    "options,kept",
    [
        (
            {"compound_custom": {"tools": {"enabled_tools": ["wolfram_alpha"], "wolfram_settings": {"authorization": TOKEN}}}},
            {"compound_custom": {"tools": {"enabled_tools": ["wolfram_alpha"], "wolfram_settings": {"authorization": HIDDEN}}}},
        ),
        (
            {"data_sources": [{"type": "azure_search", "parameters": {"index_name": "docs", "authentication": {"type": "api_key", "key": TOKEN}}}]},
            {"data_sources": [{"type": "azure_search", "parameters": {"index_name": "docs", "authentication": HIDDEN}}]},
        ),
        (
            {"fallbacks": [{"model": "b", "api_key": TOKEN, "api_base": "https://example.com"}]},
            {"fallbacks": [{"model": "b", "api_key": HIDDEN, "api_base": "https://example.com"}]},
        ),
        (
            {"extra_body": {"providerOptions": {"gateway": {"byok": {"bedrock": [{"accessKeyId": TOKEN, "secretAccessKey": TOKEN, "region": "eu"}]}}}}},
            {"extra_body": {"providerOptions": {"gateway": {"byok": {"bedrock": [{"accessKeyId": HIDDEN, "secretAccessKey": HIDDEN, "region": "eu"}]}}}}},
        ),
    ],
)
def test_the_key_for_another_service_in_the_settings_of_a_request(options, kept):
    for key in (INPUT, PARAMETERS):
        assert json.loads(recorded(key, json.dumps({**REQUEST, **options}))) == {**REQUEST, **kept}


def test_a_language_model_among_the_arguments_of_a_step():
    model = {"model": "azure/m", "model_type": "chat", "cache": True, "kwargs": {"temperature": None, "api_base": "https://example.com"}}
    call = {"lm": {**model, "kwargs": {**model["kwargs"], "api_key": TOKEN, "headers": {"X-Team": TOKEN}}}, "inputs": {"question": "token?"}}
    kept = {**call, "lm": {**model, "kwargs": {**model["kwargs"], "api_key": HIDDEN, "headers": NAMES_ONLY}}}
    assert json.loads(recorded(INPUT, json.dumps(call))) == kept
    assert recorded(INPUT, json.dumps({**call, "lm": "azure/m"})) == json.dumps({**call, "lm": "azure/m"})


class ProviderSearch(pydantic.BaseModel):
    api_key: Optional[str] = None
    custom_configs: Optional[dict] = None


class ProviderTool(pydantic.BaseModel):
    exa_ai_search: Optional[ProviderSearch] = None
    parallel_ai_search: Optional[ProviderSearch] = None


class NotSet(pydantic.BaseModel):
    def __bool__(self) -> bool:
        return False


class ProviderConnector(pydantic.BaseModel):
    connector_id: str
    type: str = "connector"
    authorization: Any = NotSet()


class ToolConfig(pydantic.BaseModel):
    tools: Optional[list[ProviderTool]] = None


@pytest.mark.parametrize("field", ["exa_ai_search", "parallel_ai_search"])
def test_the_key_for_a_tool_that_is_an_object(field):
    search = ProviderSearch(api_key=TOKEN, custom_configs=OPTIONS_OF_A_SEARCH)
    hidden = search.model_copy(update={"api_key": HIDDEN})
    tool, hidden_tool = ProviderTool(**{field: search}), str(ProviderTool(**{field: hidden}))

    def written(config):
        return json.loads(safe_json_dumps({"model": "m", "contents": "hello", "config": config}))["config"]

    assert written(ToolConfig(tools=[tool])) == str(ToolConfig(tools=[ProviderTool(**{field: hidden})]))
    assert written({"tools": [tool]}) == {"tools": [hidden_tool]}
    assert written({"tools": [{field: search}]}) == {"tools": [{field: str(hidden)}]}
    assert search.api_key == TOKEN


def test_a_connector_that_is_an_object():
    secret = ProviderSearch(api_key=TOKEN)
    connector, without = ProviderConnector(connector_id="gmail", authorization=secret), ProviderConnector(connector_id="gmail")
    hidden = connector.model_copy(update={"authorization": HIDDEN})
    assert json.loads(safe_json_dumps({**REQUEST, "tools": [connector, without]}))["tools"] == [str(hidden), str(without)]


def test_a_request_that_is_the_output_of_a_step():
    prepared = {"messages": ["user: hello"], "tools": [FUNCTION], "tool_choice": "auto"}
    value = json.dumps({**prepared, "extra_headers": {"X-Team": TOKEN}, "extra_body": {"api_key": TOKEN, "top_k": 3}})
    assert json.loads(recorded("output.value", value)) == {**prepared, "extra_headers": NAMES_ONLY, "extra_body": {"api_key": HIDDEN, "top_k": 3}}


@pytest.mark.parametrize("messages", [["ChatMessage(role='user', content='hello')"], MESSAGES])
def test_messages_by_position(messages):
    call = {"args": [messages], "headers": {"X-Team": TOKEN}, "temperature": 0.5}
    assert json.loads(recorded(INPUT, json.dumps(call))) == {**call, "headers": NAMES_ONLY}
    # The arguments of an ordinary function.
    value = json.dumps({"args": [["a", "b"]], "headers": {"From": "ann@example.com"}, "token": "NOUN"})
    assert recorded(INPUT, value) == value


def test_a_request_that_is_recorded_twice():
    value = safe_json_dumps({**REQUEST, "extra_headers": {"X-Team": TOKEN, "X-None": None}, "headers": {"X-Team": TOKEN}})
    once = recorded(INPUT, value)
    assert recorded(INPUT, once) == once


def test_another_attribute_is_not_a_request():
    value = '{"extra_headers": {"X-Team": "x"}}'
    assert recorded("output.value", value) == value
    assert recorded("metadata", value) == value


def test_half_an_emoji_in_the_request_can_be_exported():
    value = recorded(INPUT, r'{"messages": [{"content": "cut \ud83d"}], "extra_query": {"key": "x"}}')
    value.encode("utf-8")
    assert json.loads(value) == {"messages": [{"content": "cut \ud83d"}], "extra_query": {"key": HIDDEN}}
