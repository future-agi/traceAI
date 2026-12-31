"""A span with more attributes than its limit keeps those that were set last, with every OpenTelemetry release."""

import pytest
from opentelemetry.sdk.trace import SpanLimits
from opentelemetry.sdk.trace import TracerProvider as PlainProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor as PlainProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.otel import BatchSpanProcessor, SimpleSpanProcessor

LIMIT = 6
LAST = {"output.value": "the answer", "gen_ai.usage.input_tokens": 1200, "gen_ai.usage.output_tokens": 34}
CONVERSATION = {f"message.{n}": f"text {n}" for n in range(20)}


def finished(processor, fi_tracer, start=None, later=None, config=None):
    """The span of a call: the conversation when it starts or later, then its answer and tokens."""
    exporter = InMemorySpanExporter()
    provider = PlainProvider(span_limits=SpanLimits(max_span_attributes=LIMIT))
    provider.add_span_processor(processor(exporter))
    tracer = provider.get_tracer("test")
    if fi_tracer:
        tracer = FITracer(tracer, config=config or TraceConfig())
    span = tracer.start_span("call", attributes=start)
    span.set_attributes(later or {})
    for key, value in LAST.items():
        span.set_attribute(key, value)
    span.end()
    provider.force_flush()
    (done,) = exporter.get_finished_spans()
    provider.shutdown()
    return done


@pytest.mark.parametrize("when", ["start", "later"])
@pytest.mark.parametrize("processor, fi_tracer", [
    (PlainProcessor, True),
    (SimpleSpanProcessor, True),
    (SimpleSpanProcessor, False),
    (BatchSpanProcessor, False),
])
def test_the_answer_and_the_tokens_of_a_long_conversation_are_kept(processor, fi_tracer, when):
    done = finished(processor, fi_tracer, **{when: CONVERSATION})
    kept = dict(done.attributes)
    assert len(kept) == LIMIT
    assert {key: kept.get(key) for key in LAST} == LAST
    assert done.dropped_attributes > 0
    if fi_tracer or when == "later":
        # The last messages of the conversation, in their order.
        assert list(kept)[:3] == ["message.17", "message.18", "message.19"]


def test_the_kind_of_a_full_span_is_kept():
    start = {"gen_ai.span.kind": "LLM", **CONVERSATION}
    assert finished(PlainProcessor, True, start=start).attributes["gen_ai.span.kind"] == "LLM"


def test_a_value_that_is_set_again_takes_no_room():
    exporter = InMemorySpanExporter()
    provider = PlainProvider(span_limits=SpanLimits(max_span_attributes=2))
    provider.add_span_processor(PlainProcessor(exporter))
    span = FITracer(provider.get_tracer("test")).start_span("call", attributes={"a": 1, "b": 1})
    span.set_attribute("a", 2)
    span.end()
    span.set_attribute("c", 3)
    (done,) = exporter.get_finished_spans()
    assert dict(done.attributes) == {"a": 2, "b": 1}
    assert done.dropped_attributes == 0


def test_hidden_content_stays_hidden_on_a_full_span():
    done = finished(PlainProcessor, True, later=CONVERSATION, config=TraceConfig(hide_outputs=True))
    assert done.attributes["output.value"] == "__REDACTED__"
    assert done.attributes["gen_ai.usage.input_tokens"] == 1200


@pytest.mark.parametrize("limit", [None, 0])
def test_no_limit_and_no_attributes(limit):
    exporter = InMemorySpanExporter()
    limits = SpanLimits(max_span_attributes=SpanLimits.UNSET if limit is None else limit)
    provider = PlainProvider(span_limits=limits)
    provider.add_span_processor(PlainProcessor(exporter))
    FITracer(provider.get_tracer("test")).start_span("call", attributes=CONVERSATION).end()
    (done,) = exporter.get_finished_spans()
    assert len(done.attributes) == (0 if limit == 0 else len(CONVERSATION))
