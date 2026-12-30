"""DSPy 2.5.17 to 2.5.41 have callbacks, but no dspy.Tool, and before 2.5.23 no dspy.BaseLM."""

import importlib.util
import os

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_dspy import DSPyInstrumentor

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("dspy.utils.callback") is None,
    reason="this DSPy release has no callbacks",
)


class Local(dspy.Module):
    def forward(self, question):
        return dspy.Prediction(answer=question)


@pytest.mark.parametrize("missing", [["Tool"], ["Tool", "BaseLM"]])
def test_release_without_newer_names(monkeypatch, missing):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()
    # Newer releases need the names themselves during a call.
    with monkeypatch.context() as older:
        for name in missing:
            older.delattr(dspy, name, raising=False)
        instrumentor.instrument(tracer_provider=provider)
    try:
        assert Local()(question="q").answer == "q"
    finally:
        instrumentor.uninstrument()
    assert [span.name for span in exporter.get_finished_spans()] == ["Local.forward"]
