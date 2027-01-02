"""Agents are traced on an installation that cannot import agno.workflow."""

import sys

import httpx
from agno.agent import Agent
from agno.models.openai import OpenAIChat
from openai import OpenAI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_agno import configure_agno_tracing


def _answer(request):
    return httpx.Response(200, json={
        "id": "chatcmpl-test", "created": 0, "model": "offline", "object": "chat.completion",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "Paris"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    })


def test_agent_spans_without_workflow_support(monkeypatch):
    for name in [m for m in sys.modules if m == "agno.workflow" or m.startswith("agno.workflow.")]:
        monkeypatch.delitem(sys.modules, name)
    # Importing agno.workflow raises, as it does without FastAPI on some Agno releases.
    monkeypatch.setitem(sys.modules, "agno.workflow", None)

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    client = OpenAI(api_key="offline", base_url="https://model.invalid/v1",
                    http_client=httpx.Client(transport=httpx.MockTransport(_answer)))
    agent = Agent(name="geo", model=OpenAIChat(id="offline", client=client), telemetry=False)

    tracing = configure_agno_tracing(tracer_provider=provider)
    try:
        assert agent.run("Capital of France?").content == "Paris"
    finally:
        tracing.uninstrument()
    kinds = {s.name: s.attributes["openinference.span.kind"] for s in exporter.get_finished_spans()}
    assert kinds == {"geo.run": "AGENT", "OpenAIChat.invoke": "LLM"}

    exporter.clear()
    agent.run("Capital of France?")
    assert not exporter.get_finished_spans()
