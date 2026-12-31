"""Streams, cancellation and hide settings of the OpenAI-compatible provider packages, with the real openai SDK."""

import asyncio
import gc
import importlib
import json

import httpx
import openai
import pydantic
import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from test_defaults import PROVIDERS

TOOL_CALL = {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"q": "secret-city"}'}}
MESSAGES = [{"role": "user", "content": "hi"}]


def _chunk(delta, finish_reason=None):
    choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
    return {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "m", "choices": [choice]}


CHUNKS = [
    _chunk({"role": "assistant", "content": "first "}),
    _chunk({"content": "second"}),
    _chunk({"tool_calls": [{"index": 0, **TOOL_CALL}]}),
    _chunk({}, "tool_calls"),
]


def _respond(request):
    if json.loads(request.content).get("stream"):
        body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in CHUNKS) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
    message = {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}
    choice = {"index": 0, "finish_reason": "tool_calls", "message": message}
    return httpx.Response(200, json={
        "id": "c1", "object": "chat.completion", "created": 1, "model": "m", "choices": [choice],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    })


async def _never_responds(request):
    await asyncio.sleep(60)


@pytest.fixture(params=sorted(PROVIDERS))
def provider(request):
    return request.param


@pytest.fixture
def traced(provider):
    import importlib

    exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    _, module, entry, _ = PROVIDERS[provider]
    instrumentor = getattr(importlib.import_module(module), entry)()

    def start(config=None):
        instrumentor.instrument(tracer_provider=tracer_provider, config=config)
        return exporter

    yield start
    instrumentor.uninstrument()


def _create(provider, respond=_respond):
    client = openai.OpenAI(
        api_key="k", base_url=PROVIDERS[provider][0], http_client=httpx.Client(transport=httpx.MockTransport(respond)))
    return client.chat.completions.create


def _async_create(provider, respond=_respond):
    client = openai.AsyncOpenAI(
        api_key="k", base_url=PROVIDERS[provider][0],
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    return client.chat.completions.create


def test_stream_keeps_the_sdk_interface(provider, traced):
    exporter = traced()
    stream = _create(provider)(model="m", messages=MESSAGES, stream=True)
    assert isinstance(stream, openai.Stream)
    assert stream.response.status_code == 200
    with stream as events:
        assert len(list(events)) == len(CHUNKS)
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.OK
    assert "first second" in json.dumps(dict(span.attributes))


def test_async_stream_keeps_the_sdk_interface(provider, traced):
    exporter = traced()

    async def run():
        stream = await _async_create(provider)(model="m", messages=MESSAGES, stream=True)
        assert isinstance(stream, openai.AsyncStream)
        async with stream as events:
            return [event async for event in events]

    assert len(asyncio.run(run())) == len(CHUNKS)
    assert len(exporter.get_finished_spans()) == 1


def test_stream_closed_early_records_what_arrived(provider, traced):
    exporter = traced()
    stream = _create(provider)(model="m", messages=MESSAGES, stream=True)
    next(stream)
    stream.close()
    (span,) = exporter.get_finished_spans()
    assert "first " in json.dumps(dict(span.attributes))


@pytest.mark.parametrize("provider", ["minimax", "xai", "deepseek", "vllm"])
def test_stream_dropped_after_the_first_chunk_is_exported(provider, traced):
    exporter = traced()
    for _ in _create(provider)(model="m", messages=MESSAGES, stream=True):
        break
    gc.collect()
    (span,) = exporter.get_finished_spans()
    assert "first " in json.dumps(dict(span.attributes))


@pytest.mark.parametrize("provider", ["minimax", "xai", "deepseek", "vllm"])
def test_async_stream_dropped_after_the_first_chunk_is_exported(provider, traced):
    exporter = traced()

    async def run():
        async for _ in await _async_create(provider)(model="m", messages=MESSAGES, stream=True):
            break
        gc.collect()

    asyncio.run(run())
    (span,) = exporter.get_finished_spans()
    assert "first " in json.dumps(dict(span.attributes))


@pytest.mark.parametrize("provider", ["minimax", "xai", "deepseek"])
def test_raw_streaming_response_reaches_the_application(provider, traced):
    exporter = traced()
    raw_create = _create(provider).__self__.with_raw_response.create
    raw = raw_create(model="m", messages=MESSAGES, stream=True)
    assert raw.http_response.status_code == 200
    assert len(list(raw.parse())) == len(CHUNKS)
    assert len(exporter.get_finished_spans()) == 1


class _Message(pydantic.BaseModel):
    role: str
    content: str


@pytest.mark.parametrize("provider", ["minimax", "xai", "deepseek"])
@pytest.mark.parametrize("form", ["model", "tuple", "generator"])
def test_every_form_of_messages_is_sent_as_it_would_be_without_tracing(provider, traced, form):
    exporter = traced()
    sent = []

    def respond(request):
        sent.append(json.loads(request.content)["messages"])
        return _respond(request)

    message = {"role": "user", "content": "hi"}
    messages = {"model": [_Message(**message)], "tuple": (message,), "generator": (m for m in [message])}[form]
    _create(provider, respond)(model="m", messages=messages)
    assert sent == [[message]]
    (span,) = exporter.get_finished_spans()
    assert "hi" in json.dumps(dict(span.attributes))


@pytest.mark.parametrize("provider", ["minimax", "deepseek"])
def test_a_message_that_tracing_cannot_read_leaves_the_call_and_its_span(provider, traced):
    exporter = traced()
    unreadable = {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "function": None}]}
    answer = _create(provider)(model="m", messages=[*MESSAGES, unreadable])
    assert answer.id == "c1"
    (span,) = exporter.get_finished_spans()
    assert span.attributes["gen_ai.provider.name"] == provider
    assert span.attributes["gen_ai.input.messages.0.message.content"] == "hi"


class _StateWithoutSpan:
    def __init__(self):
        self.finished = 0

    def process(self, chunk):
        pass

    def finish(self, error=None, *, completed=False):
        self.finished += 1


class _FirstSdkStream:
    """The first openai 1.x releases: a stream that can only be read."""

    def __iter__(self):
        return iter(("chunk",))

    async def __aiter__(self):
        yield "chunk"


@pytest.mark.parametrize("package", ["traceai_minimax", "traceai_xai"])
def test_close_works_when_the_sdk_stream_has_no_close(package):
    module = importlib.import_module(f"{package}._stream")
    state, async_state = _StateWithoutSpan(), _StateWithoutSpan()
    stream = module._Stream(_FirstSdkStream(), state)
    assert next(stream) == "chunk"
    stream.close()

    async def run():
        async_stream = module._AsyncStream(_FirstSdkStream(), async_state)
        assert await async_stream.__anext__() == "chunk"
        await async_stream.close()

    asyncio.run(run())
    assert (state.finished, async_state.finished) == (1, 1)


def test_cancelled_async_call_ends_its_span(provider, traced):
    exporter = traced()

    async def run():
        call = asyncio.ensure_future(_async_create(provider, _never_responds)(model="m", messages=MESSAGES))
        await asyncio.sleep(0.05)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(run())
    assert len(exporter.get_finished_spans()) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_hidden_content_stays_out_of_every_attribute(provider, traced, stream):
    exporter = traced(TraceConfig(hide_inputs=True, hide_outputs=True))
    tool = {"type": "function", "function": {"name": "lookup", "description": "secret-description"}}
    response = _create(provider)(model="m", messages=MESSAGES, tools=[tool], stream=stream)
    if stream:
        list(response)
    (span,) = exporter.get_finished_spans()
    exported = json.dumps(dict(span.attributes))
    assert "secret-city" not in exported
    assert "secret-description" not in exported


def test_conversation_with_the_sdk_message_object_is_traced(provider, traced):
    exporter = traced()
    create = _create(provider)
    message = create(model="m", messages=MESSAGES).choices[0].message
    result = {"role": "tool", "tool_call_id": "call_1", "content": "sunny"}
    create(model="m", messages=[*MESSAGES, message, result])
    first, second = exporter.get_finished_spans()
    assert "sunny" in json.dumps(dict(second.attributes))
