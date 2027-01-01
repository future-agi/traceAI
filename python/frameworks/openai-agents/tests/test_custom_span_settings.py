"""The data of a custom span follows the settings for input and for output."""

import inspect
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

    def run(provider_config=None, **settings):
        if provider_config is not None:  # as register(trace_config=...) sets it
            tracer_provider.trace_config = provider_config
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


@pytest.mark.parametrize("setting", SETTINGS)
def test_a_setting_given_to_register_covers_the_data(custom_span, setting):
    attributes = custom_span(TraceConfig(**{setting: True})).attributes
    assert attributes["input.value"] == attributes["output.value"] == "__REDACTED__"


def test_a_setting_in_code_decides_instead_of_the_environment(custom_span, monkeypatch):
    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    attributes = custom_span(TraceConfig(), hide_inputs=False).attributes
    assert json.loads(attributes["output.value"]) == {"given": "first value", "added": "second value"}


def test_the_environment_covers_the_data(custom_span, monkeypatch):
    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    attributes = custom_span(TraceConfig()).attributes
    assert attributes["input.value"] == attributes["output.value"] == "__REDACTED__"


def test_the_settings_of_the_real_register(custom_span, monkeypatch):
    from fi_instrumentation import register

    if "trace_config" not in inspect.signature(register).parameters:
        pytest.skip("register() of this core takes no settings")
    monkeypatch.setenv("FI_BASE_URL", "http://127.0.0.1:9")
    provider = register(
        project_name="test", trace_config=TraceConfig(hide_outputs=True), set_global_tracer_provider=False, verbose=False,
        headers={"X-Api-Key": "synthetic", "X-Secret-Key": "synthetic"},
    )
    try:
        attributes = custom_span(provider.trace_config).attributes
        assert attributes["input.value"] == "__REDACTED__"
    finally:
        provider.shutdown()
