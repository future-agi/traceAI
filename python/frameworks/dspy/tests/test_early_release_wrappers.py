"""The method wrappers used with DSPy releases that have no callbacks (2.5.0 to 2.5.8)."""

import json
from types import SimpleNamespace

import dspy
import pytest
from fi_instrumentation import FITracer, TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_dspy import (
    _AdapterCallWrapper,
    _LMCallWrapper,
    _ModuleForwardWrapper,
    _RetrieverForwardWrapper,
    _RetrieverModelCallWrapper,
)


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


@pytest.mark.parametrize(
    ("wrapper", "results", "documents"),
    [
        # ColBERTv2(...)(query, simplify=True) answers with texts
        (_RetrieverModelCallWrapper, ["Paris", "Rome"], [("Paris", None), ("Rome", None)]),
        (_RetrieverModelCallWrapper, [{"pid": 7, "text": "Paris", "score": 0.5}, {"text": "Rome"}], [("Paris", 7), ("Rome", None)]),
        (_RetrieverForwardWrapper, dspy.Prediction(passages=["Paris"]), [("Paris", None)]),
        # DSPy 2.5 answers several queries with a list
        (_RetrieverForwardWrapper, [dspy.Prediction(passages=["Paris"]), dspy.Prediction(passages=["Rome"])], [("Paris", None), ("Rome", None)]),
        (_RetrieverForwardWrapper, None, []),
    ],
)
def test_every_form_of_documents(tracing, wrapper, results, documents):
    tracer, exporter = tracing

    def call(query, **kwargs):
        return results

    assert wrapper(tracer)(call, SimpleNamespace(), (), {"query": "q"}) is results
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code == StatusCode.OK
    for index, (text, pid) in enumerate(documents):
        assert span.attributes[f"retrieval.documents.{index}.document.content"] == text
        assert span.attributes.get(f"retrieval.documents.{index}.document.id") == pid
    assert f"retrieval.documents.{len(documents)}.document.content" not in span.attributes


@pytest.mark.parametrize(
    "wrapper",
    [_LMCallWrapper, _ModuleForwardWrapper, _AdapterCallWrapper, _RetrieverForwardWrapper, _RetrieverModelCallWrapper],
)
def test_key_given_in_code_in_a_failed_step(tracing, wrapper):
    tracer, exporter = tracing
    key = "Mn4Bv7StepKeyCx1Zq8"  # no known form of a provider key

    def call(query=None, **kwargs):
        raise ValueError(f"No such key: {key}")

    _LMCallWrapper(tracer)(lambda **kwargs: [], SimpleNamespace(model="m", kwargs={"api_key": key}), (), {})
    with pytest.raises(ValueError, match=key):  # the application gets the text as it is
        wrapper(tracer)(call, SimpleNamespace(model="m", kwargs={}), (), {"query": "q"})
    span = exporter.get_finished_spans()[-1]
    (event,) = span.events
    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description == "No such key: <API_KEY>"
    assert event.attributes["exception.message"] == "No such key: <API_KEY>"
    assert "ValueError: No such key: <API_KEY>" in event.attributes["exception.stacktrace"]
    assert key not in span.to_json()
