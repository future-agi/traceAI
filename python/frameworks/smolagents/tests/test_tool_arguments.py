"""Tracing must not change which tools an agent can use."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from smolagents import OpenAIServerModel, ToolCallingAgent, tool
from smolagents.models import (
    ChatMessage,
    ChatMessageToolCall,
    ChatMessageToolCallFunction,
)
from traceai_smolagents import SmolagentsInstrumentor


def _module_level_helper(city):
    return f"sunny in {city}"


@tool
def get_weather(city: str) -> str:
    """Weather for a city.

    Args:
        city: the city
    """
    return _module_level_helper(city)


def _answer(self, messages, stop_sequences=None, response_format=None,
            tools_to_call_from=None, **kwargs):
    assert get_weather in tools_to_call_from
    return ChatMessage(
        role="assistant", content="",
        tool_calls=[ChatMessageToolCall(
            id="call-1", type="function",
            function=ChatMessageToolCallFunction(
                name="final_answer", arguments={"answer": "done"}),
        )],
    )


def test_agent_runs_with_a_tool_that_cannot_be_exported(monkeypatch):
    with pytest.raises(Exception, match="_module_level_helper"):
        get_weather.to_dict()

    # The instrumentor wraps the model classes smolagents exports.
    (model_class,) = [c for c in OpenAIServerModel.__mro__ if "generate" in vars(c)][:1]
    monkeypatch.setattr(model_class, "generate", _answer)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = SmolagentsInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        model = OpenAIServerModel("offline-model", api_key="offline", api_base="http://127.0.0.1:1")
        assert ToolCallingAgent(tools=[get_weather], model=model).run("task") == "done"
    finally:
        instrumentor.uninstrument()

    (model_span,) = [s for s in exporter.get_finished_spans() if s.name.endswith(".generate")]
    assert "get_weather" in model_span.attributes["input.value"]
