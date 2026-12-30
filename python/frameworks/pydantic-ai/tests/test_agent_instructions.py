"""The span of an agent run has the instructions the agent was given as text, and nothing else of the agent."""

import asyncio
from types import SimpleNamespace

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_pydantic_ai import PydanticAIInstrumentor
from traceai_pydantic_ai._agent_wrapper import _run_attributes
from traceai_pydantic_ai._attributes import PydanticAIAttributes as A

SETTING = "synthetic-setting"


class SdkAgent:
    """An agent as the SDK builds it: ``instructions`` is a decorator, and the text of the object has its settings."""

    def __init__(self, instructions):
        self._instructions = instructions

    def __repr__(self):
        return f"Agent(model_settings={{'extra_headers': {{'X-Team': '{SETTING}'}}}})"

    def instructions(self, function):
        return function


def computed(context):
    return "computed"


def recorded(agent):
    return _run_attributes(agent, ("hello",), {}, "run").get(A.AGENT_INSTRUCTIONS)


@pytest.mark.parametrize(
    "kept,expected",
    [
        ("Be concise.", "Be concise."),
        (["Be concise.", computed, "Be kind."], "Be concise.\n\nBe kind."),
        ([SimpleNamespace(instruction="Be concise."), SimpleNamespace(instruction=computed)], "Be concise."),
        ([SimpleNamespace(instruction=SimpleNamespace(content="Be concise."))], "Be concise."),
        ([computed], None),
        ([], None),
        (None, None),
    ],
    ids=["text", "list", "with-source", "part", "only-computed", "empty", "none"],
)
def test_the_instructions_given_as_text(kept, expected):
    assert recorded(SdkAgent(kept)) == expected


@pytest.mark.parametrize("instructions,expected", [("Be concise.", "Be concise."), (None, None), (computed, None)])
def test_an_agent_with_the_instructions_in_a_public_field(instructions, expected):
    assert recorded(SimpleNamespace(instructions=instructions)) == expected


def test_an_agent_without_instructions():
    assert recorded(object()) is None


@pytest.fixture
def traced():
    pytest.importorskip("pydantic_ai")
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = PydanticAIInstrumentor()

    def start(**settings):
        instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**settings))
        return exporter

    yield start
    instrumentor.uninstrument()
    provider.shutdown()


def run(agent, method):
    async def stream():
        async with agent.run_stream("hello") as result:
            await result.get_output()

    if method == "run_sync":
        agent.run_sync("hello")
    else:
        asyncio.run(agent.run("hello") if method == "run" else stream())


def an_agent(**options):
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel

    settings = {"extra_headers": {"X-Team": SETTING}, "extra_body": {"team_code": SETTING}}
    return Agent(TestModel(), model_settings=settings, **options)


@pytest.mark.parametrize("method", ["run", "run_sync", "run_stream"])
def test_a_run_of_the_sdk(traced, method):
    exporter = traced()
    agent = an_agent(instructions=["Be concise.", computed])
    run(agent, method)
    run(an_agent(), method)
    spans = [span for span in exporter.get_finished_spans() if A.RUN_METHOD in span.attributes]
    assert [span.attributes.get(A.AGENT_INSTRUCTIONS) for span in spans] == ["Be concise.", None]
    assert not any(SETTING in span.to_json() for span in exporter.get_finished_spans())


def test_a_hide_setting_covers_the_instructions(traced):
    exporter = traced(hide_inputs=True)
    run(an_agent(instructions="Be concise."), "run")
    assert not any("Be concise." in span.to_json() for span in exporter.get_finished_spans())
