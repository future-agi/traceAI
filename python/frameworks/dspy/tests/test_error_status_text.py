"""The status of a failed span has the error message, unless error details are hidden."""

import asyncio
import importlib.util
import os

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_dspy import DSPyInstrumentor

embedder_only = pytest.mark.skipif(
    not hasattr(dspy, "Embedder"), reason="this DSPy release has no Embedder"
)


class Unprintable(Exception):
    def __str__(self):
        raise RuntimeError("no text")


class Failing(dspy.Module):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def forward(self, question):
        raise self.error


@pytest.fixture
def traced():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()

    def start(**config):
        instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**config))
        return exporter.get_finished_spans

    yield start
    instrumentor.uninstrument()


def status(spans):
    (span,) = spans()
    assert span.status.status_code == StatusCode.ERROR
    return span.status.description


def test_failed_call(traced):
    spans = traced()
    with pytest.raises(ValueError):
        Failing(ValueError("no such customer"))(question="q")
    assert status(spans) == "no such customer"


@pytest.mark.parametrize("hidden", [{"hide_error_details": True}, {"hide_inputs": True}])
def test_hidden_details_stay_hidden(traced, hidden):
    spans = traced(**hidden)
    with pytest.raises(ValueError):
        Failing(ValueError("no such customer"))(question="q")
    assert status(spans) is None


@embedder_only
def test_failed_embedding(traced):
    def embed(texts):
        raise ValueError("no such model")

    spans = traced()
    with pytest.raises(ValueError):
        dspy.Embedder(embed, caching=False)(["text"])
    assert status(spans) == "no such model"


@embedder_only
@pytest.mark.skipif(
    not hasattr(getattr(dspy, "Embedder", None), "acall"),
    reason="this DSPy release has no async Embedder",
)
def test_failed_async_embedding(traced):
    def embed(texts):
        raise ValueError("no such model")

    spans = traced()
    with pytest.raises(ValueError):
        asyncio.run(dspy.Embedder(embed, caching=False).acall(["text"]))
    assert status(spans) == "no such model"


@pytest.mark.skipif(
    importlib.util.find_spec("dspy.utils.callback") is None,
    reason="without DSPy callbacks, OpenTelemetry itself writes the status",
)
def test_error_without_a_text(traced):
    spans = traced()
    with pytest.raises(Unprintable):
        Failing(Unprintable())(question="q")
    status(spans)
