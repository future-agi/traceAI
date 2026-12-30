"""`messages.stream()`, `messages.parse()` and beta event streams, with the real SDK and a synthetic transport."""

import asyncio
import json
from typing import Any

import anthropic
import pydantic
import pytest
from anthropic.lib.streaming import MessageStreamManager
from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_anthropic import AnthropicInstrumentor, _wrappers

try:
    import httpx2 as httpx
except ImportError:
    import httpx

PARAMS = dict(model="local-test", max_tokens=16, messages=[{"role": "user", "content": "synthetic prompt"}])
MESSAGE = {
    "id": "msg_local",
    "type": "message",
    "role": "assistant",
    "content": [{"type": "text", "text": '{"answer": 4}'}],
    "model": "local-test",
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 3, "output_tokens": 1},
}
TOOL = {"type": "tool_use", "id": "toolu_1", "name": "add", "input": {}}
EVENTS = [
    {"type": "message_start", "message": {**MESSAGE, "content": [], "stop_reason": None}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "synthetic "}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "answer"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1, "content_block": TOOL},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"a": 2}'}},
    {"type": "content_block_stop", "index": 1},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "tool_use", "stop_sequence": None},
        "usage": {"output_tokens": 7},
    },
    {"type": "message_stop"},
]


SENT = []


def respond(request):
    SENT.append(request)
    if request.url.path.endswith("/count_tokens"):
        return httpx.Response(200, json={"input_tokens": 3})
    if "fail" in request.content.decode():
        error = {"type": "error", "error": {"type": "overloaded_error", "message": "synthetic error"}}
        return httpx.Response(529, json=error)
    if json.loads(request.content).get("stream"):
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in EVENTS)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
    return httpx.Response(200, json=MESSAGE)


@pytest.fixture
def traced():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = AnthropicInstrumentor()

    def start(config=None):
        instrumentor.instrument(tracer_provider=provider, config=config)
        return exporter

    yield start
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
    provider.shutdown()


def client(asynchronous=False):
    transport = httpx.MockTransport(respond)
    options = dict(api_key="synthetic", base_url="http://localhost", max_retries=0)
    if asynchronous:
        return anthropic.AsyncAnthropic(**options, http_client=httpx.AsyncClient(transport=transport))
    return anthropic.Anthropic(**options, http_client=httpx.Client(transport=transport))


def messages(asynchronous=False, beta=False):
    resource = client(asynchronous)
    resource = (resource.beta if beta else resource).messages
    if not hasattr(resource, "stream"):
        pytest.skip("this SDK version has no beta stream helper")
    return resource


def consume(asynchronous, beta, use):
    """Open `messages.stream()`, run `use(stream)` in the block and return the final message."""
    resource = messages(asynchronous, beta)
    if not asynchronous:
        with resource.stream(**PARAMS) as stream:
            use(stream)
            return stream.get_final_message()

    async def run():
        async with resource.stream(**PARAMS) as stream:
            use(stream)
            return await stream.get_final_message()

    return asyncio.run(run())


def only_span(exporter):
    (span,) = exporter.get_finished_spans()
    return span


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("beta", [False, True])
def test_stream_helper_records_request_output_and_usage(traced, asynchronous, beta):
    exporter = traced()
    final = consume(asynchronous, beta, lambda stream: None)
    assert final.content[0].text == "synthetic answer"

    span = only_span(exporter)
    attributes = span.attributes
    assert span.name == ("AsyncMessages" if asynchronous else "Messages")
    assert span.status.status_code is StatusCode.OK
    assert attributes[SpanAttributes.GEN_AI_SPAN_KIND] == "LLM"
    assert attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] == "local-test"
    assert "synthetic prompt" in attributes[SpanAttributes.INPUT_VALUE]
    assert "synthetic answer" in attributes[SpanAttributes.OUTPUT_VALUE]
    assert attributes[SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS] == 3
    assert attributes[SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS] == 7
    assert [value for key, value in attributes.items() if key.endswith("tool_call.function.name")] == ["add"]


def test_stream_helper_keeps_the_sdk_types_and_sends_nothing_until_entered(traced):
    exporter = traced()
    manager = messages().stream(**PARAMS)
    assert isinstance(manager, MessageStreamManager)
    assert exporter.get_finished_spans() == ()
    with manager as stream:
        assert type(stream).__module__.startswith("anthropic.")
        assert "".join(stream.text_stream) == "synthetic answer"
    only_span(exporter)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_stream_helper_records_an_error_raised_in_the_block(traced, asynchronous):
    exporter = traced()
    failure = KeyError("application failure")

    def fail(stream):
        raise failure

    with pytest.raises(KeyError) as raised:
        consume(asynchronous, False, fail)
    assert raised.value is failure
    assert only_span(exporter).status.status_code is StatusCode.ERROR


@pytest.mark.parametrize("asynchronous", [False, True])
def test_stream_helper_records_a_refused_request(traced, monkeypatch, asynchronous):
    exporter = traced()
    monkeypatch.setitem(PARAMS, "model", "fail")
    with pytest.raises(anthropic.APIStatusError):
        consume(asynchronous, False, lambda stream: None)
    span = only_span(exporter)
    assert span.status.status_code is StatusCode.ERROR
    assert [event.name for event in span.events] == ["exception"]


def test_stream_helper_left_early_ends_the_span_with_what_arrived(traced):
    exporter = traced()
    with messages().stream(**PARAMS) as stream:
        for event in stream:
            if event.type == "content_block_delta":
                break
    assert "synthetic " in only_span(exporter).attributes[SpanAttributes.OUTPUT_VALUE]


def test_stream_helper_follows_the_hide_settings(traced):
    exporter = traced(TraceConfig(hide_inputs=True, hide_outputs=True))
    consume(False, False, lambda stream: None)
    exported = only_span(exporter).to_json()
    assert "synthetic prompt" not in exported
    assert "synthetic answer" not in exported


@pytest.mark.parametrize("asynchronous", [False, True])
def test_beta_event_stream_records_output_and_usage(traced, asynchronous):
    exporter = traced()
    if asynchronous:

        async def run():
            async for _ in await client(True).beta.messages.create(**PARAMS, stream=True):
                pass

        asyncio.run(run())
    else:
        for _ in client().beta.messages.create(**PARAMS, stream=True):
            pass
    attributes = only_span(exporter).attributes
    assert "synthetic answer" in attributes[SpanAttributes.OUTPUT_VALUE]
    assert attributes[SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS] == 7


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("beta", [False, True])
def test_parse_records_the_message(traced, asynchronous, beta):
    exporter = traced()
    resource = client(asynchronous)
    resource = (resource.beta if beta else resource).messages
    if not hasattr(resource, "parse"):
        pytest.skip("this SDK version has no parse helper")
    message = resource.parse(**PARAMS)
    if asynchronous:
        message = asyncio.run(_wait_for(message))
    assert message.content[0].text == '{"answer": 4}'
    assert "answer" in only_span(exporter).attributes[SpanAttributes.OUTPUT_VALUE]


async def _wait_for(awaitable):
    return await awaitable


@pytest.mark.parametrize("beta", [False, True])
def test_parse_records_text_and_tool_calls_as_output_messages(traced, monkeypatch, beta):
    exporter = traced()
    resource = (client().beta if beta else client()).messages
    if not hasattr(resource, "parse"):
        pytest.skip("this SDK version has no parse helper")
    monkeypatch.setitem(MESSAGE, "content", [*MESSAGE["content"], {**TOOL, "input": {"a": 2}}])
    resource.parse(**PARAMS)
    attributes = only_span(exporter).attributes
    prefix = f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.message"
    assert attributes[f"{prefix}.content"] == '{"answer": 4}'
    assert attributes[f"{prefix}.tool_calls.0.tool_call.function.name"] == "add"


class ApplicationMessage(pydantic.BaseModel):
    role: str
    content: Any


def call(name, asynchronous, beta=False, **arguments):
    """Run one Messages method to its end."""
    resource = messages(asynchronous, beta)
    if not hasattr(resource, name):
        pytest.skip(f"this SDK version has no {name}")
    arguments = {**PARAMS, **arguments}
    if name == "count_tokens":
        arguments.pop("max_tokens")
    result = getattr(resource, name)(**arguments)
    if name != "stream":
        return asyncio.run(_wait_for(result)) if asynchronous else result
    if not asynchronous:
        with result as stream:
            return stream.get_final_message()

    async def run():
        async with result as stream:
            return await stream.get_final_message()

    return asyncio.run(run())


METHODS = [("stream", False), ("stream", True), ("parse", False), ("parse", True), ("create", False), ("create", True)]


@pytest.mark.parametrize("name,asynchronous", [*METHODS, ("count_tokens", False)])
@pytest.mark.parametrize("form", ["model", "tuple", "generator"])
def test_every_form_of_messages_is_sent_and_recorded(traced, name, asynchronous, form):
    exporter = traced()
    message = {"role": "user", "content": "synthetic prompt"}
    forms = {"model": [ApplicationMessage(**message)], "tuple": (message,), "generator": (m for m in [message])}
    SENT.clear()
    call(name, asynchronous, messages=forms[form])
    assert [json.loads(request.content)["messages"] for request in SENT] == [[message]]
    attributes = only_span(exporter).attributes
    assert json.loads(attributes[SpanAttributes.INPUT_VALUE]) == "synthetic prompt"
    assert attributes[f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.0.message.content"] == "synthetic prompt"


@pytest.mark.parametrize("name,asynchronous", METHODS)
def test_a_request_that_tracing_cannot_read_still_succeeds(traced, monkeypatch, name, asynchronous):
    def unreadable(messages):
        raise ValueError("synthetic")

    monkeypatch.setattr(_wrappers, "_readable_messages", unreadable)
    exporter = traced()
    call(name, asynchronous)
    span = only_span(exporter)
    assert span.status.status_code is StatusCode.OK
    assert span.attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] == "local-test"


@pytest.mark.parametrize("name,asynchronous", METHODS)
def test_input_holds_the_arguments_without_extra_headers(traced, name, asynchronous):
    exporter = traced()
    # No text to record, so the input is the request itself.
    image = {"type": "image", "source": {"type": "url", "url": "http://localhost/image.png"}}
    message = {"role": "user", "content": [image]}
    options = {"extra_headers": {"X-Synthetic": "header-value"}, "extra_body": {"option": "body-value"}, "timeout": 7}
    call(name, asynchronous, messages=[message], **options)
    recorded = json.loads(only_span(exporter).attributes[SpanAttributes.INPUT_VALUE])
    assert "header-value" not in str(recorded)
    assert (recorded["model"], recorded["extra_body"], recorded["timeout"]) == ("local-test", {"option": "body-value"}, 7)


def test_mcp_servers_are_recorded_without_their_token():
    server = {"type": "url", "name": "tools", "url": "http://localhost", "authorization_token": "synthetic-token"}
    ((_, recorded),) = _wrappers._get_raw_input({"model": "local-test", "mcp_servers": [server]})
    assert json.loads(recorded)["mcp_servers"] == [{"type": "url", "name": "tools", "url": "http://localhost"}]


@pytest.mark.parametrize("beta", [False, True])
@pytest.mark.parametrize("name,asynchronous", METHODS)
def test_no_attribute_holds_a_credential_of_the_request(traced, name, asynchronous, beta):
    exporter = traced()
    SENT.clear()
    document = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0xLjQ="}}
    server = {"type": "url", "name": "tools", "url": "http://localhost", "authorization_token": "synthetic-body-token"}
    options = {
        "extra_headers": {"X-Synthetic": "synthetic-header-token"},
        "extra_query": {"key": "synthetic-query-token"},
        "extra_body": {"mcp_servers": [server], "option": "body-value"},
    }
    call(name, asynchronous, beta, messages=[{"role": "user", "content": [document]}], system="Extract the total.", **options)
    # The provider still gets them.
    (request,) = SENT
    assert "synthetic-query-token" in str(request.url) and "synthetic-body-token" in request.content.decode()
    attributes = only_span(exporter).attributes
    assert "-token" not in str(dict(attributes))
    recorded = json.loads(attributes[SpanAttributes.INPUT_VALUE])
    assert recorded["extra_body"] == {
        "option": "body-value", "mcp_servers": [{"type": "url", "name": "tools", "url": "http://localhost"}],
    }


def test_a_stream_without_the_known_event_source_is_returned_unchanged(traced, monkeypatch):
    exporter = traced()
    stream = object()
    monkeypatch.setattr(MessageStreamManager, "__enter__", lambda self: stream)
    monkeypatch.setattr(MessageStreamManager, "__exit__", lambda self, *exc: None)
    with messages().stream(**PARAMS) as received:
        assert received is stream
    assert only_span(exporter).status.status_code is StatusCode.OK


def test_uninstrument_restores_the_helpers(traced):
    from anthropic.resources.messages import AsyncMessages, Messages

    before = (vars(Messages)["stream"], vars(AsyncMessages)["stream"])
    exporter = traced()
    assert vars(Messages)["stream"] is not before[0]
    AnthropicInstrumentor().uninstrument()
    assert (vars(Messages)["stream"], vars(AsyncMessages)["stream"]) == before
    consume(False, False, lambda stream: None)
    assert exporter.get_finished_spans() == ()
