"""Streams of a provider class that calls the same method of its parent class: the caller gets them, one span has the answer."""

import asyncio
import importlib.util
import logging
import time
from typing import AsyncGenerator, Generator

import pytest
from opentelemetry.trace import StatusCode
from test_stream_usage_contract import ANSWER, MESSAGES, PROMPT, clients, model, traces  # noqa: F401 - fixtures

OpenAILike = pytest.importorskip("llama_index.llms.openai_like").OpenAILike
# Older cores name the inner span after the parent class. It is a span of its own there, and the one with the answer.
FOLDS = importlib.util.find_spec("llama_index_instrumentation") is not None
METHODS = ["stream_chat", "stream_complete", "astream_chat", "astream_complete"]


class OwnLike(OpenAILike):
    """An own class on top: the call is folded twice."""

    def stream_chat(self, messages, **kwargs):
        return super().stream_chat(messages, **kwargs)

    async def astream_chat(self, messages, **kwargs):
        return await super().astream_chat(messages, **kwargs)

    def stream_complete(self, prompt, formatted=False, **kwargs):
        return super().stream_complete(prompt, formatted=formatted, **kwargs)

    async def astream_complete(self, prompt, formatted=False, **kwargs):
        return await super().astream_complete(prompt, formatted=formatted, **kwargs)


@pytest.fixture
def run(traces, clients, caplog):  # noqa: F811
    exporter, instrumentor = traces()
    handler = instrumentor._span_handler
    caplog.set_level(logging.WARNING, logger="traceai_llamaindex")
    yield exporter, handler, lambda cls: model(clients, cls, api_base="https://synthetic.invalid/v1", is_chat_model=True)
    assert not [record.getMessage() for record in caplog.records if record.name.startswith("traceai_llamaindex")]
    # The export queue lets go of a finished span within its next round.
    deadline = time.monotonic() + 3
    while (len(handler._aliased_spans) or handler._export_queue.spans) and time.monotonic() < deadline:
        time.sleep(0.02)
    left = len(handler._aliased_spans), len(handler._export_queue.spans), len(handler.open_spans)
    assert left == (0, 0, 0)


def request(method):
    return MESSAGES if method.endswith("chat") else PROMPT


def read(llm, method):
    """The text of a whole stream."""
    if not method.startswith("a"):
        return "".join(chunk.delta or "" for chunk in getattr(llm, method)(request(method)))

    async def call():
        return "".join([chunk.delta or "" async for chunk in await getattr(llm, method)(request(method))])

    return asyncio.run(call())


def answered(exporter, method, streams=1):
    """The spans with an answer, one for each stream."""
    spans = [span for span in exporter.get_finished_spans() if span.name.endswith("." + method)]
    assert len(spans) == streams if FOLDS else len(spans) >= streams
    spans = [span for span in spans if ANSWER in str(span.attributes.get("output.value"))]
    assert len(spans) == streams
    for span in spans:
        assert span.status.status_code == StatusCode.OK
        assert PROMPT in span.attributes["input.value"]
        assert span.attributes["gen_ai.usage.input_tokens"] == 11
        assert span.attributes["gen_ai.usage.output_tokens"] == 7
        assert [event.name for event in span.events] == ["First Token Stream Event"]
        if method.endswith("chat"):
            assert span.attributes["gen_ai.output.messages.0.message.content"] == ANSWER
    return spans


@pytest.mark.parametrize("cls", [OpenAILike, OwnLike])
@pytest.mark.parametrize("method", METHODS)
def test_a_stream_has_one_span_with_its_answer(run, cls, method):
    exporter, _, make = run
    assert read(make(cls), method) == ANSWER
    (span,) = answered(exporter, method)
    if FOLDS:
        assert span.name == f"{cls.__name__}.{method}"


@pytest.mark.parametrize("cls", [OpenAILike, OwnLike])
def test_a_stream_below_an_engine_has_its_answer(run, cls):
    from llama_index.core import Document, VectorStoreIndex
    from llama_index.core.embeddings import MockEmbedding

    exporter, _, make = run
    embed = MockEmbedding(embed_dim=3)
    index = VectorStoreIndex.from_documents([Document(text="synthetic source")], embed_model=embed)
    engine = index.as_query_engine(llm=make(cls), embed_model=embed, streaming=True)
    assert "".join(engine.query(PROMPT).response_gen) == ANSWER
    answered(exporter, "stream_chat")


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("method", METHODS)
def test_a_reader_that_stops_early(run, method, started):
    exporter, _, make = run
    llm = make(OpenAILike)

    async def stop():
        stream = await getattr(llm, method)(request(method))
        if started:
            await stream.__anext__()
        await stream.aclose()

    if method.startswith("a"):
        asyncio.run(stop())
    else:
        stream = getattr(llm, method)(request(method))
        if started:
            next(stream)
        stream.close()
    spans = exporter.get_finished_spans()
    assert len(spans) == 1 if FOLDS else spans
    assert {span.status.description for span in spans} == {"cancelled"}


def test_a_stream_that_fails_in_the_middle(run, clients):  # noqa: F811
    exporter, _, make = run
    clients[2]["mode"] = "error"
    stream = make(OpenAILike).stream_chat(MESSAGES)
    next(stream)
    with pytest.raises(Exception) as caught:
        next(stream)
    spans = exporter.get_finished_spans()
    assert len(spans) == 1 if FOLDS else spans
    for span in spans:
        assert span.status.status_code == StatusCode.ERROR and str(caught.value) in span.status.description
        assert len([event for event in span.events if event.name == "exception"]) == 1


def test_two_streams_at_once_keep_their_answers(run):
    exporter, handler, make = run
    llm = make(OpenAILike)
    first, second = llm.stream_chat(MESSAGES), llm.stream_chat(MESSAGES)
    next(first)
    next(second)
    assert len(handler._aliased_spans) == (2 if FOLDS else 0)
    list(first)
    answered(exporter, "stream_chat", 1)
    list(second)
    answered(exporter, "stream_chat", 2)


def test_a_stream_keeps_its_kind(run):
    """An outer call, or LlamaIndex, asks with isinstance() what it got."""
    _, _, make = run
    llm = make(OpenAILike)
    stream = llm.stream_chat(MESSAGES)
    assert isinstance(stream, Generator) and not isinstance(stream, AsyncGenerator)
    stream.close()

    async def ask():
        stream = await llm.astream_chat(MESSAGES)
        assert isinstance(stream, AsyncGenerator) and not isinstance(stream, Generator)
        await stream.aclose()

    asyncio.run(ask())
