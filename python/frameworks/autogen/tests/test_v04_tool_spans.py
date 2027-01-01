"""Tools an AgentChat agent runs have their own spans."""

import json

import pytest
from autogen_agentchat.agents import AssistantAgent
from autogen_core import CancellationToken, FunctionCall
from autogen_core.models import CreateResult, RequestUsage
from autogen_core.tools import FunctionTool
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from .test_sdk_contract import LocalModel


class ToolModel(LocalModel):
    """Asks for one tool call. The agent answers with the tool's result."""

    def __init__(self, tool):
        super().__init__()
        self.tool = tool

    async def create(self, messages, **kwargs):
        call = FunctionCall(id="call-1", name=self.tool, arguments=json.dumps({"city": "Paris"}))
        return CreateResult(content=[call], finish_reason="function_calls", cached=False,
                            usage=RequestUsage(prompt_tokens=7, completion_tokens=3))

    @property
    def model_info(self):
        return {**super().model_info, "function_calling": True}

    @property
    def capabilities(self):
        return self.model_info


async def get_weather(city: str) -> str:
    """Weather for a city."""
    return f"sunny in {city}"


async def broken(city: str) -> str:
    """Always fails."""
    raise ValueError(f"no weather for {city}")


@pytest.fixture
def run():
    from traceai_autogen import AutogenInstrumentor

    instrumentor = AutogenInstrumentor()

    async def _run(tool, config=None, instrument=True):
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        if instrument:
            instrumentor.instrument(tracer_provider=provider, config=config)
        try:
            agent = AssistantAgent("assistant", model_client=ToolModel(tool.__name__), tools=[tool])
            answer = (await agent.run(task="weather?")).messages[-1].content
        finally:
            if instrument:
                instrumentor.uninstrument()
        return answer, exporter.get_finished_spans()

    return _run


@pytest.mark.asyncio
async def test_agent_tool_call_has_a_span_under_the_agent(run):
    answer, spans = await run(get_weather)
    assert answer == (await run(get_weather, instrument=False))[0]
    (tool,) = [s for s in spans if s.attributes["gen_ai.span.kind"] == "TOOL"]
    (agent,) = [s for s in spans if s.name == "autogen.agent.on_messages_stream.assistant"]
    assert tool.name == "autogen.tool.call.get_weather"
    assert tool.parent.span_id == agent.context.span_id
    assert tool.attributes["gen_ai.tool.name"] == "get_weather"
    assert json.loads(tool.attributes["input.value"]) == {"city": "Paris"}
    assert tool.attributes["output.value"] == "sunny in Paris"
    assert tool.status.is_ok


@pytest.mark.asyncio
async def test_failing_tool_is_an_error_and_the_agent_still_answers(run):
    answer, spans = await run(broken)
    assert answer == (await run(broken, instrument=False))[0]
    (tool,) = [s for s in spans if s.attributes["gen_ai.span.kind"] == "TOOL"]
    assert not tool.status.is_ok
    assert tool.status.description == "no weather for Paris"
    assert tool.attributes["autogen.tool.is_error"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [get_weather, broken])
async def test_tool_spans_follow_the_content_settings(run, tool):
    _, spans = await run(tool, config=TraceConfig(hide_inputs=True, hide_outputs=True))
    (span,) = [s for s in spans if s.attributes["gen_ai.span.kind"] == "TOOL"]
    assert "Paris" not in span.to_json()


@pytest.mark.asyncio
async def test_uninstrument_restores_tools(run):
    from autogen_core.tools import BaseTool

    original = BaseTool.run_json
    await run(get_weather)
    assert BaseTool.run_json is original
    result = await FunctionTool(get_weather, "").run_json({"city": "Rome"}, CancellationToken())
    assert result == "sunny in Rome"
