"""Agent.iter() is one trace, and run()/run_stream() keep a single agent span."""

import asyncio

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

pytest.importorskip("pydantic_ai.models.test")
from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.models.test import TestModel  # noqa: E402

from traceai_pydantic_ai import PydanticAIInstrumentor  # noqa: E402

MODEL = "pydantic_ai.model.request"
TOOL = "pydantic_ai.tool.call.lookup"


@pytest.fixture
def exporter(monkeypatch):
    monkeypatch.setattr(PydanticAIInstrumentor, "_instance", None)
    monkeypatch.setattr(PydanticAIInstrumentor, "_is_instrumented", False)
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = PydanticAIInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        yield exporter
    finally:
        instrumentor.uninstrument()


def make_agent():
    agent = Agent(TestModel(custom_output_text="done"))

    @agent.tool_plain
    def lookup(city: str) -> str:
        return "sunny"

    return agent


async def iterate(agent, stop_after=None):
    seen = 0
    async with agent.iter("hello") as agent_run:
        async for _ in agent_run:
            seen += 1
            if seen == stop_after:
                break


def names_under_one_root(spans, root_name):
    (root,) = [s for s in spans if s.parent is None]
    assert root.name == root_name
    assert all(s.parent.span_id == root.context.span_id for s in spans if s is not root)
    return root, sorted(s.name for s in spans if s is not root)


def test_iter_has_one_agent_span_with_its_children(exporter):
    asyncio.run(iterate(make_agent()))
    root, children = names_under_one_root(exporter.get_finished_spans(), "pydantic_ai.agent.iter")
    assert children == [MODEL, MODEL, TOOL]
    assert root.attributes["gen_ai.span.kind"] == "AGENT"
    assert root.attributes["input.value"] == "hello"
    assert root.attributes["output.value"] == "done"
    assert root.attributes["gen_ai.usage.input_tokens"] > 0


def test_iter_stopped_early_ends_its_span_without_an_output(exporter):
    asyncio.run(iterate(make_agent(), stop_after=1))
    (root,) = [s for s in exporter.get_finished_spans() if s.parent is None]
    assert root.name == "pydantic_ai.agent.iter"
    assert root.status.is_ok and "output.value" not in root.attributes


def test_closing_the_callers_generator_early_is_not_an_error(exporter):
    async def steps():
        async with make_agent().iter("hello") as agent_run:
            async for node in agent_run:
                yield node

    async def take_one():
        generator = steps()
        await generator.__anext__()
        try:
            await generator.aclose()
        except GeneratorExit:
            return False
        return True

    if not asyncio.run(take_one()):
        pytest.skip("this SDK release cannot close iter() this way, traced or not")
    (root,) = [s for s in exporter.get_finished_spans() if s.parent is None]
    assert root.name == "pydantic_ai.agent.iter"
    assert root.status.is_ok and not root.events


@pytest.mark.parametrize("step", ["_run_attributes", "_record_usage", "_record_output"])
def test_iter_works_when_something_cannot_be_recorded(exporter, monkeypatch, step):
    from traceai_pydantic_ai import _iter_wrapper

    def fail(*args, **kwargs):
        raise RuntimeError("cannot record")

    monkeypatch.setattr(_iter_wrapper, step, fail)
    asyncio.run(iterate(make_agent()))
    root, children = names_under_one_root(exporter.get_finished_spans(), "pydantic_ai.agent.iter")
    assert children == [MODEL, MODEL, TOOL]
    assert root.status.is_ok and root.attributes["gen_ai.span.kind"] == "AGENT"


def test_iter_records_the_callers_error(exporter):
    async def fail():
        async with make_agent().iter("hello"):
            raise ValueError("stop here")

    with pytest.raises(ValueError, match="stop here"):
        asyncio.run(fail())
    (span,) = exporter.get_finished_spans()
    assert not span.status.is_ok
    assert [e.name for e in span.events] == ["exception"]


def test_run_methods_do_not_add_an_iter_span(exporter):
    agent = make_agent()

    async def stream():
        async with agent.run_stream("hello") as result:
            async for _ in result.stream_text():
                pass

    for call, root_name in (
        (lambda: asyncio.run(agent.run("hello")), "pydantic_ai.agent.run"),
        (lambda: agent.run_sync("hello"), "pydantic_ai.agent.run"),
        (lambda: asyncio.run(stream()), "pydantic_ai.agent.run_stream"),
    ):
        exporter.clear()
        call()
        _, children = names_under_one_root(exporter.get_finished_spans(), root_name)
        assert children == [MODEL, MODEL, TOOL]


def test_iter_of_the_same_agent_inside_a_tool_has_its_own_span(exporter):
    agent = Agent(TestModel(custom_output_text="done"))
    entered = []

    @agent.tool_plain
    async def lookup(city: str) -> str:
        if not entered:
            entered.append(city)
            await iterate(agent)
        return "sunny"

    asyncio.run(agent.run("hello"))
    spans = exporter.get_finished_spans()
    (inner,) = [s for s in spans if s.name == "pydantic_ai.agent.iter"]
    outer_tool = [s for s in spans if s.context.span_id == inner.parent.span_id]
    assert [s.name for s in outer_tool] == [TOOL]
    assert len([s for s in spans if s.parent is None]) == 1
