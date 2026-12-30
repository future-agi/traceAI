"""`messages.stream()`, `messages.parse()` and beta event streams, with the real SDK and a synthetic transport."""

import asyncio
import json

import anthropic
import pytest
from anthropic.lib.streaming import MessageStreamManager
from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_anthropic import AnthropicInstrumentor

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


def respond(request):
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


def test_uninstrument_restores_the_helpers(traced):
    from anthropic.resources.messages import AsyncMessages, Messages

    before = (vars(Messages)["stream"], vars(AsyncMessages)["stream"])
    exporter = traced()
    assert vars(Messages)["stream"] is not before[0]
    AnthropicInstrumentor().uninstrument()
    assert (vars(Messages)["stream"], vars(AsyncMessages)["stream"]) == before
    consume(False, False, lambda stream: None)
    assert exporter.get_finished_spans() == ()
