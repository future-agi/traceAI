"""One span per tool call next to AutoGen's own, and recording never fails a tool."""

import json

import pytest
from autogen_core import CancellationToken
from autogen_core import tools as core_tools
from autogen_core.tools import BaseTool, FunctionTool
from fi_instrumentation import TraceConfig
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

from traceai_autogen import AutogenInstrumentor

NATIVE = hasattr(core_tools._base, "trace_tool_span")
OURS, THEIRS = "autogen.tool.call.weather", "execute_tool weather"


class City(BaseModel):
    city: str


class Report(BaseModel):
    city: str
    sunny: bool


class UnknownCity(ValueError):
    pass


class NoText:
    def __str__(self):
        raise RuntimeError("no text form")

    __repr__ = __str__


async def weather(city: str) -> str:
    """Weather for a city."""
    if city == "Atlantis":
        raise UnknownCity("no such city")
    return f"sunny in {city}"


def tool():
    return FunctionTool(weather, "Weather for a city.")


async def call(tool, city="Paris", **kwargs):
    return await tool.run_json({"city": city}, CancellationToken(), **kwargs)


def provider_with_exporter():
    provider, exporter = TracerProvider(), InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


@pytest.fixture
def global_exporter(monkeypatch):
    provider, exporter = provider_with_exporter()
    monkeypatch.setattr(trace_api, "get_tracer_provider", lambda: provider)
    exporter.provider = provider
    return exporter


@pytest.fixture
def instrument():
    instrumentor = AutogenInstrumentor()
    original = getattr(core_tools._base, "trace_tool_span", None)
    yield instrumentor.instrument
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
    assert getattr(core_tools._base, "trace_tool_span", None) is original


@pytest.mark.asyncio
@pytest.mark.parametrize("given", [False, True])
async def test_the_global_provider_gets_one_span_per_tool_call(global_exporter, instrument, given):
    instrument(**({"tracer_provider": global_exporter.provider} if given else {}))
    assert await call(tool()) == "sunny in Paris"
    (span,) = global_exporter.get_finished_spans()
    assert span.name == (THEIRS if NATIVE else OURS)
    assert span.attributes["gen_ai.span.kind"] == "TOOL"
    assert json.loads(span.attributes["input.value"]) == {"city": "Paris"}
    assert span.attributes["output.value"] == "sunny in Paris"


@pytest.mark.asyncio
@pytest.mark.skipif(not NATIVE, reason="this autogen-core release writes no tool span")
@pytest.mark.parametrize("city", ["Paris", "Atlantis"])
async def test_what_autogen_records_is_kept(global_exporter, instrument, city):
    async def attempt():
        try:
            await call(tool(), city, call_id="call-1")
        except ValueError:
            pass
        (span,) = global_exporter.get_finished_spans()
        global_exporter.clear()
        return span

    native = await attempt()
    instrument()
    merged = await attempt()
    assert merged.name == native.name
    assert native.attributes.items() <= merged.attributes.items()
    assert merged.status.is_ok == native.status.is_ok == (city == "Paris")
    assert {e.name for e in merged.events} == {e.name for e in native.events}
    if city == "Atlantis":
        # As on every traceAI span, the description is the message without the type.
        assert merged.status.description == "no such city"
        assert merged.attributes["error.type"] == "UnknownCity"


@pytest.mark.asyncio
async def test_another_provider_leaves_autogens_span_alone(global_exporter, instrument):
    provider, exporter = provider_with_exporter()
    instrument(tracer_provider=provider)
    await call(tool())
    assert [s.name for s in exporter.get_finished_spans()] == [OURS]
    assert [s.name for s in global_exporter.get_finished_spans()] == ([THEIRS] if NATIVE else [])


@pytest.mark.asyncio
async def test_a_tool_that_runs_a_tool_gives_two_nested_spans(global_exporter, instrument):
    async def trip(city: str) -> str:
        """Plan a trip."""
        return "go: " + await call(tool(), city)

    instrument()
    assert await call(FunctionTool(trip, "Plan a trip.")) == "go: sunny in Paris"
    inner, outer = global_exporter.get_finished_spans()
    assert inner.name.endswith("weather") and outer.name.endswith("trip")
    assert inner.parent.span_id == outer.context.span_id


class Custom(BaseTool[City, object]):
    def __init__(self, result, text=None):
        super().__init__(City, object, "custom", "Custom tool.")
        self.result, self.text = result, text

    async def run(self, args, cancellation_token):
        return self.result

    def return_value_as_string(self, value):
        return self.text if self.text is not None else super().return_value_as_string(value)


@pytest.mark.asyncio
async def test_a_result_without_a_text_form_reaches_the_agent(global_exporter, instrument):
    result = NoText()
    instrument()
    assert await call(Custom(result, text="fine")) is result
    (span,) = global_exporter.get_finished_spans()
    assert span.status.is_ok and span.attributes["output.value"] == "fine"


@pytest.mark.asyncio
async def test_an_error_without_a_text_form_reaches_the_agent(global_exporter, instrument):
    class Silent(Exception):
        def __str__(self):
            raise RuntimeError("no text form")

    async def broken(city: str) -> str:
        """Fails."""
        raise Silent

    instrument()
    with pytest.raises(Silent):
        await call(FunctionTool(broken, "Fails."))
    (span,) = global_exporter.get_finished_spans()
    assert not span.status.is_ok and span.attributes["autogen.tool.is_error"] is True


@pytest.mark.asyncio
async def test_a_failing_mask_leaves_the_content_out(global_exporter, instrument):
    class Broken(TraceConfig):
        def mask(self, key, value):
            if key.endswith(".content"):
                raise RuntimeError("cannot mask")
            return super().mask(key, value)

    instrument(config=Broken())
    assert await call(tool()) == "sunny in Paris"
    (span,) = global_exporter.get_finished_spans()
    assert span.status.is_ok
    assert "input.value" not in span.attributes and "output.value" not in span.attributes


@pytest.mark.asyncio
async def test_the_output_is_the_text_the_model_gets(global_exporter, instrument):
    instrument()
    await call(Custom(Report(city="Paris", sunny=True)))
    (span,) = global_exporter.get_finished_spans()
    assert json.loads(span.attributes["output.value"]) == {"city": "Paris", "sunny": True}


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(core_tools, "BaseStreamTool"), reason="no streaming tools")
@pytest.mark.parametrize("fails", [False, True])
async def test_a_streaming_tool_has_one_span(global_exporter, instrument, fails):
    class Stream(core_tools.BaseStreamTool[City, str, Report]):
        def __init__(self):
            super().__init__(City, Report, "weather", "Streams.")

        async def run(self, args, cancellation_token):
            raise NotImplementedError

        async def run_stream(self, args, cancellation_token):
            yield "looking"
            if fails:
                raise ValueError("no such city")
            yield Report(city=args.city, sunny=True)

    async def collect():
        items = []
        try:
            async for item in Stream().run_json_stream({"city": "Paris"}, CancellationToken()):
                items.append(item)
        except ValueError as error:
            items.append(str(error))
        return items

    expected = await collect()
    global_exporter.clear()
    instrument()
    assert await collect() == expected
    (span,) = global_exporter.get_finished_spans()
    assert span.name == (THEIRS if NATIVE else OURS)
    assert span.attributes["autogen.tool.is_error"] is fails
    assert span.attributes["autogen.tool.duration_ms"] >= 0
    if not fails:
        assert json.loads(span.attributes["output.value"]) == {"city": "Paris", "sunny": True}
