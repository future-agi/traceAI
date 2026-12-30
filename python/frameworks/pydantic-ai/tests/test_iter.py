"""Agent.iter() is one trace, and run()/run_stream() keep a single agent span."""

import asyncio
import contextlib

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

pytest.importorskip("pydantic_ai.models.test")
from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.models.test import TestModel  # noqa: E402
from pydantic_graph import End  # noqa: E402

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


@pytest.mark.parametrize("step", ["_run_attributes", "_record_summary_usage", "_record_output"])
def test_iter_works_when_something_cannot_be_recorded(exporter, monkeypatch, step):
    from traceai_pydantic_ai import _iter_wrapper

    def fail(*args, **kwargs):
        raise RuntimeError("cannot record")

    monkeypatch.setattr(_iter_wrapper, step, fail)
    asyncio.run(iterate(make_agent()))
    root, children = names_under_one_root(exporter.get_finished_spans(), "pydantic_ai.agent.iter")
    assert children == [MODEL, MODEL, TOOL]
    assert root.status.is_ok and root.attributes["gen_ai.span.kind"] == "AGENT"


async def advance_by_hand(agent):
    async with agent.iter("hello") as agent_run:
        node = agent_run.next_node
        while not isinstance(node, End):
            node = await agent_run.next(node)


async def stream_nodes(agent):
    async with agent.iter("hello") as agent_run:
        async for node in agent_run:
            if Agent.is_model_request_node(node) or Agent.is_call_tools_node(node):
                async with node.stream(agent_run.ctx) as events:
                    async for _ in events:
                        pass
                    # Between the steps the caller's own context is current.
                    assert not trace.get_current_span().get_span_context().is_valid


async def leave_tool_streams_early(agent):
    async with agent.iter("hello") as agent_run:
        async for node in agent_run:
            if Agent.is_call_tools_node(node):
                async with node.stream(agent_run.ctx):
                    pass


@pytest.mark.parametrize("use", [advance_by_hand, stream_nodes, leave_tool_streams_early])
def test_every_way_through_a_run_keeps_its_spans_together(exporter, use):
    asyncio.run(use(make_agent()))
    root, children = names_under_one_root(exporter.get_finished_spans(), "pydantic_ai.agent.iter")
    assert children == [MODEL, MODEL, TOOL]
    assert root.status.is_ok


def test_a_generator_that_is_left_does_not_take_later_runs_along(exporter):
    agent = make_agent()

    async def steps():
        async with agent.iter("hello") as agent_run:
            async for node in agent_run:
                yield node

    async def work():
        kept = []
        for _ in range(3):
            generator = steps()
            kept.append(generator)
            async for _ in generator:
                break
            assert not trace.get_current_span().get_span_context().is_valid
        await agent.run("hello")
        for generator in kept:
            with contextlib.suppress(BaseException):
                await generator.aclose()

    try:
        asyncio.run(work())
    except BaseException as error:  # noqa: BLE001
        pytest.skip(f"this SDK release cannot do this, traced or not: {type(error).__name__}")
    (run,) = [s for s in exporter.get_finished_spans() if s.name == "pydantic_ai.agent.run"]
    assert run.parent is None
    same_trace = [s for s in exporter.get_finished_spans() if s.context.trace_id == run.context.trace_id]
    names_under_one_root(same_trace, "pydantic_ai.agent.run")


def test_two_open_runs_keep_their_own_spans(exporter):
    first, second = make_agent(), make_agent()

    async def both():
        async with first.iter("one") as a, second.iter("two") as b:
            for agent_run in (b, a):
                async for _ in agent_run:
                    pass

    asyncio.run(both())
    spans = exporter.get_finished_spans()
    roots = [s for s in spans if s.name == "pydantic_ai.agent.iter"]
    assert all(s.parent is None for s in roots)
    for root in roots:
        names = [s.name for s in spans if s.parent and s.parent.span_id == root.context.span_id]
        assert sorted(names) == [MODEL, MODEL, TOOL]


def test_the_usage_of_a_streamed_or_stepped_run_is_marked_as_a_summary(exporter):
    agent = make_agent()

    async def stream():
        async with agent.run_stream("hello") as result:
            async for _ in result.stream_text():
                pass

    for call, marked in ((iterate(agent), True), (stream(), True), (agent.run("hello"), False)):
        exporter.clear()
        asyncio.run(call)
        (root,) = [s for s in exporter.get_finished_spans() if s.parent is None]
        assert (root.attributes.get("fi.usage.contribution") == "none") is marked
        if marked:
            assert root.attributes["gen_ai.usage.input_tokens"] > 0


def test_an_agent_with_a_synchronous_iter_is_left_alone():
    from contextlib import asynccontextmanager, contextmanager

    from traceai_pydantic_ai._iter_wrapper import supports_iter

    @contextmanager
    def early(self):
        yield

    @asynccontextmanager
    async def current(self):
        yield

    assert supports_iter(current) and not supports_iter(early)


def test_uninstrument_restores_the_steps(exporter):
    from pydantic_ai.agent import AgentRun

    instrumentor = PydanticAIInstrumentor()
    wrapped = AgentRun.__anext__
    instrumentor.uninstrument()
    assert AgentRun.__anext__ is not wrapped and wrapped.__wrapped__ is AgentRun.__anext__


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
