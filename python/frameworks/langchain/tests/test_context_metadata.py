"""``using_metadata(...)`` reaches LangChain spans next to the run's own metadata."""

import json

import pytest
from fi_instrumentation import using_metadata
from langchain_core.runnables import RunnableLambda
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_langchain import LangChainInstrumentor


@pytest.mark.parametrize(
    ("run_metadata", "expected"),
    [
        ({}, {"tenant": "acme", "tier": "pro"}),
        ({"step": "one"}, {"tenant": "acme", "tier": "pro", "step": "one"}),
        ({"tier": "free"}, {"tenant": "acme", "tier": "free"}),
    ],
    ids=["no-run-metadata", "both", "run-value-wins"],
)
def test_context_metadata_is_kept(run_metadata, expected):
    assert _exported_metadata({"tenant": "acme", "tier": "pro"}, run_metadata) == expected


@pytest.mark.parametrize("context_metadata", [["a"], "text", 3])
def test_other_context_values_do_not_replace_the_runs_metadata(context_metadata):
    assert _exported_metadata(context_metadata, {"step": "one"}) == {"step": "one"}


def _exported_metadata(context_metadata, run_metadata):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        with using_metadata(context_metadata):
            RunnableLambda(lambda x: x).invoke(1, {"metadata": run_metadata})
    finally:
        instrumentor.uninstrument()
    (span,) = exporter.get_finished_spans()
    return json.loads(span.attributes["metadata"])
