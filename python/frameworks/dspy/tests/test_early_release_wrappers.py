"""The method wrappers used with DSPy releases that have no callbacks (2.5.0 to 2.5.8)."""

import json
from types import SimpleNamespace

import dspy
import pytest
from fi_instrumentation import FITracer, TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_dspy import _LMCallWrapper, _ModuleForwardWrapper


@pytest.fixture
def tracing():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return FITracer(provider.get_tracer("test"), config=TraceConfig()), exporter


def test_lm_span_kind(tracing):
    tracer, exporter = tracing

    def call(prompt=None, messages=None, **kwargs):
        return ["offline answer"]

    lm = SimpleNamespace(model="offline/model", kwargs={})
    assert _LMCallWrapper(tracer)(call, lm, (), {"prompt": "hello"}) == ["offline answer"]
    (span,) = exporter.get_finished_spans()
    assert span.attributes["gen_ai.span.kind"] == "LLM"


def test_module_whose_forward_does_not_call_its_instance_self(tracing):
    tracer, exporter = tracing

    class Echo(dspy.Module):
        def forward(this, question):  # noqa: N805 - the case under test
            return dspy.Prediction(answer=question)

    module = Echo()
    result = _ModuleForwardWrapper(tracer)(module.forward, module, (), {"question": "hi"})
    assert result.answer == "hi"
    (span,) = exporter.get_finished_spans()
    assert span.attributes["gen_ai.span.kind"] == "CHAIN"
    assert json.loads(span.attributes["input.value"]) == {"question": "hi"}
