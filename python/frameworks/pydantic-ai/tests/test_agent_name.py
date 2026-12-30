"""Tracing does not change the name Pydantic AI gives an unnamed agent."""

import asyncio

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

pytest.importorskip("pydantic_ai.models.test")
from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.models.test import TestModel  # noqa: E402

from traceai_pydantic_ai import PydanticAIInstrumentor  # noqa: E402
from traceai_pydantic_ai._attributes import PydanticAIAttributes  # noqa: E402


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


async def awaited(**kwargs):
    weather_agent = Agent(TestModel(), **kwargs)
    await weather_agent.run("hello")
    return weather_agent


async def streamed(**kwargs):
    weather_agent = Agent(TestModel(), **kwargs)
    async with weather_agent.run_stream("hello") as result:
        async for _ in result.stream_text():
            pass
    return weather_agent


def synchronous(**kwargs):
    weather_agent = Agent(TestModel(), **kwargs)
    weather_agent.run_sync("hello")
    return weather_agent


CALLS = {
    "run": lambda **kwargs: asyncio.run(awaited(**kwargs)),
    "run_stream": lambda **kwargs: asyncio.run(streamed(**kwargs)),
    "run_sync": synchronous,
}


@pytest.mark.parametrize("method", CALLS)
def test_an_unnamed_agent_gets_the_callers_variable_name(exporter, method):
    assert CALLS[method]().name == "weather_agent"
    (root,) = [span for span in exporter.get_finished_spans() if span.parent is None]
    assert root.attributes[PydanticAIAttributes.GEN_AI_AGENT_NAME] == "weather_agent"


@pytest.mark.parametrize("method", CALLS)
def test_a_given_name_is_kept(exporter, method):
    assert CALLS[method](name="given").name == "given"


def test_an_agent_without_a_variable_stays_unnamed(exporter):
    agents = [Agent(TestModel())]
    asyncio.run(_run_first(agents))
    assert agents[0].name is None


async def _run_first(agents):
    await agents[0].run("hello")


def test_name_inference_can_be_switched_off(exporter):
    weather_agent = Agent(TestModel())
    weather_agent.run_sync("hello", infer_name=False)
    assert weather_agent.name is None
