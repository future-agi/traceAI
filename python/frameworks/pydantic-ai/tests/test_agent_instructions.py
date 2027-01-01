"""The instructions and the output type on the span of an agent run."""

import asyncio
import functools
from types import SimpleNamespace
from typing import List, NewType, Optional, TypedDict, Union

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_pydantic_ai import PydanticAIInstrumentor
from traceai_pydantic_ai._agent_wrapper import _run_attributes
from traceai_pydantic_ai._attributes import PydanticAIAttributes as A


class SdkAgent:
    """An agent as the SDK builds it: ``instructions`` is a decorator, and a private field has the instructions."""

    def __init__(self, instructions):
        self._instructions = instructions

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


class City:
    pass


class Address(TypedDict):
    street: str


UserId = NewType("UserId", int)


def save(name: str) -> str:
    return name


class Store:
    def __repr__(self):
        return "Store(region='eu')"

    def save(self, name: str) -> str:
        return name

    def __call__(self, name: str) -> str:
        return name


def recorded_type(output_type):
    return _run_attributes(SimpleNamespace(output_type=output_type), ("hello",), {}, "run").get(A.AGENT_RESULT_TYPE)


@pytest.mark.parametrize(
    "output_type,expected",
    [
        (save, "save"),
        (Store().save, "Store.save"),
        (Store(), "Store"),
        (functools.partial(Store().save, name="a"), "Store.save"),
        ([City, Store().save, save], f"[{City!r}, Store.save, save]"),
        ((City, Store().save), f"({City!r}, Store.save)"),
        ([[Store().save]], "[[Store.save]]"),
    ],
    ids=["function", "method", "object", "partial", "list", "tuple", "nested"],
)
def test_a_function_as_output_type_is_recorded_by_its_name(output_type, expected):
    assert recorded_type(output_type) == expected


@pytest.mark.parametrize("output_type", [City, [City, int], (City, int), List[City], Union[City, int], Optional[City], Address, UserId])
def test_a_type_is_recorded_as_before(output_type):
    assert recorded_type(output_type) == str(output_type)


@pytest.mark.parametrize("marker", ["NativeOutput", "PromptedOutput", "ToolOutput", "TextOutput"])
def test_a_marker_of_the_sdk(marker):
    make = getattr(pytest.importorskip("pydantic_ai"), marker)
    types = make(City)
    assert recorded_type(types) == str(types)
    functions = make(Store().save)
    before = str(functions)
    assert recorded_type(functions) == before.replace(repr(Store().save), "Store.save")
    assert "Store.save" in recorded_type([City, functions])
    # The marker of the application stays as it is.
    assert str(functions) == before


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

    return Agent(TestModel(), **options)


@pytest.mark.parametrize("method", ["run", "run_sync", "run_stream"])
def test_the_span_of_a_run(traced, method):
    exporter = traced()
    run(an_agent(instructions=["Be concise.", computed], output_type=Store().save), method)
    run(an_agent(), method)
    spans = [span for span in exporter.get_finished_spans() if A.RUN_METHOD in span.attributes]
    assert [span.attributes.get(A.AGENT_INSTRUCTIONS) for span in spans] == ["Be concise.", None]
    assert [span.attributes.get(A.AGENT_RESULT_TYPE) for span in spans] == ["Store.save", None]


def test_a_hide_setting_covers_the_instructions(traced):
    exporter = traced(hide_inputs=True)
    run(an_agent(instructions="Be concise."), "run")
    assert not any("Be concise." in span.to_json() for span in exporter.get_finished_spans())
