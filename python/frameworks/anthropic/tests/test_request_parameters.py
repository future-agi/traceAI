"""The system prompt is recorded once, under the key the input hide settings cover."""

import json

import anthropic
import pytest
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_anthropic import AnthropicInstrumentor

try:
    import httpx2 as httpx
except ImportError:
    import httpx

SYSTEM = "synthetic system prompt"
MESSAGE = {
    "id": "msg_local",
    "type": "message",
    "role": "assistant",
    "content": [{"type": "text", "text": "4"}],
    "model": "local-test",
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 3, "output_tokens": 1},
}


@pytest.mark.parametrize("system", [SYSTEM, [{"type": "text", "text": SYSTEM}]], ids=["text", "blocks"])
def test_the_system_prompt_is_not_a_request_parameter(system):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=MESSAGE)

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = AnthropicInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        client = anthropic.Anthropic(
            api_key="synthetic",
            base_url="http://localhost",
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )
        client.messages.create(
            model="local-test",
            max_tokens=16,
            system=system,
            messages=[{"role": "user", "content": "2+2"}],
        )
    finally:
        instrumentor.uninstrument()
        provider.shutdown()

    attributes = exporter.get_finished_spans()[0].attributes
    parameters = json.loads(attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS])
    assert parameters == {"model": "local-test", "max_tokens": 16}
    assert json.loads(attributes[SpanAttributes.GEN_AI_PROMPTS]) == system
    assert sent[0]["system"] == system
