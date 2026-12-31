"""The data of a custom span follows the settings for input and for output."""

import json

import pytest
from agents import set_trace_processors, set_tracing_disabled, tracing
from fi_instrumentation import TraceConfig

from traceai_openai_agents import OpenAIAgentsInstrumentor

SETTINGS = [
    "hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images",
    "hide_outputs", "hide_output_messages", "hide_output_text",
]


@pytest.fixture
def custom_span(tracer_provider, in_memory_span_exporter):
    set_trace_processors([])
    set_tracing_disabled(False)
    instrumentor = OpenAIAgentsInstrumentor()

    def run(**settings):
        instrumentor.instrument(tracer_provider=tracer_provider, config=TraceConfig(**settings))
        with tracing.trace("workflow", metadata={"tenant": "acme"}):
            with tracing.custom_span("custom", data={"given": "first value"}) as span:
                span.span_data.data["added"] = "second value"
        spans = {span.name: span for span in in_memory_span_exporter.get_finished_spans()}
        assert spans["workflow"].attributes["metadata"] == json.dumps({"tenant": "acme"})
        return spans["custom"]

    yield run
    set_trace_processors([])
    instrumentor.uninstrument()


def test_the_data_is_recorded(custom_span):
    attributes = custom_span().attributes
    assert json.loads(attributes["input.value"]) == {"given": "first value"}
    assert json.loads(attributes["output.value"]) == {"given": "first value", "added": "second value"}
    assert attributes["input.mime_type"] == attributes["output.mime_type"] == "application/json"


@pytest.mark.parametrize("setting", SETTINGS)
def test_a_setting_for_input_or_output_covers_the_data(custom_span, setting):
    span = custom_span(**{setting: True})
    assert span.attributes["input.value"] == span.attributes["output.value"] == "__REDACTED__"
    assert "first value" not in str(dict(span.attributes)) and "second value" not in str(dict(span.attributes))
    assert span.attributes["gen_ai.span.kind"] == "CHAIN"
