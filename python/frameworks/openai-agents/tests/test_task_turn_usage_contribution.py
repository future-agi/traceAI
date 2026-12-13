from types import SimpleNamespace

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_openai_agents._processor import FiTracingProcessor


def test_task_and_turn_wrapper_spans_mark_usage_contribution_none():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test-openai-agents")
    proc = FiTracingProcessor(tracer)

    for span_type in ("task", "turn"):
        span_id = f"span-{span_type}"
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
        span_data = SimpleNamespace(
            type=span_type,
            name=f"{span_type}-step",
            usage=usage,
            turn=1,
            agent_name="assistant",
            metadata=None,
        )
        fake_span = SimpleNamespace(
            span_id=span_id,
            trace_id="trace-1",
            parent_id=None,
            span_data=span_data,
            error=None,
            started_at="2026-12-13T00:00:00Z",
            ended_at="2026-12-13T00:00:01Z",
        )
        proc.on_span_start(fake_span)
        proc.on_span_end(fake_span)

    spans = {s.attributes.get("openai.agents.turn", "task"): s for s in exporter.get_finished_spans()}
    assert len(exporter.get_finished_spans()) == 2
    for sp in exporter.get_finished_spans():
        assert sp.attributes.get("fi.usage.contribution") == "none"
        assert sp.attributes.get("gen_ai.usage.total_tokens") == 15
