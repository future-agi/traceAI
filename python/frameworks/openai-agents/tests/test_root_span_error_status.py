"""Tests that failed openai-agents runs propagate ERROR status to the root workflow span."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from agents.tracing.span_data import (
    AgentSpanData,
    FunctionSpanData,
    GenerationSpanData,
    GuardrailSpanData,
    ResponseSpanData,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from fi_instrumentation import FITracer, TraceConfig
from traceai_openai_agents._processor import FiTracingProcessor


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_processor():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test-openai-agents"), config=TraceConfig())
    return FiTracingProcessor(tracer), exporter


def test_root_span_marked_error_when_generation_and_agent_fail():
    processor, exporter = _make_processor()
    trace = SimpleNamespace(trace_id="trace-fail-1", name="Agent workflow")
    processor.on_trace_start(trace)

    agent_span = SimpleNamespace(
        span_id="span-agent-1",
        trace_id="trace-fail-1",
        parent_id=None,
        started_at=_iso_now(),
        ended_at=_iso_now(),
        span_data=AgentSpanData(name="qa-agent"),
        error={"message": "Error running agent", "data": {"status": 404}},
    )
    gen_span = SimpleNamespace(
        span_id="span-gen-1",
        trace_id="trace-fail-1",
        parent_id="span-agent-1",
        started_at=_iso_now(),
        ended_at=_iso_now(),
        span_data=GenerationSpanData(model="nonexistent-model"),
        error={"message": "Model not found", "data": {"code": 404}},
    )

    processor.on_span_start(agent_span)
    processor.on_span_start(gen_span)
    processor.on_span_end(gen_span)
    processor.on_span_end(agent_span)
    processor.on_trace_end(trace)

    spans = {s.name: s for s in exporter.get_finished_spans()}
    root = spans["Agent workflow"]
    assert root.status.status_code == StatusCode.ERROR
    assert "Model not found" in (root.status.description or "")


def test_root_span_marked_error_when_response_span_fails():
    processor, exporter = _make_processor()
    trace = SimpleNamespace(trace_id="trace-fail-resp", name="Agent workflow")
    processor.on_trace_start(trace)

    resp_span = SimpleNamespace(
        span_id="span-resp-1",
        trace_id="trace-fail-resp",
        parent_id=None,
        started_at=_iso_now(),
        ended_at=_iso_now(),
        span_data=ResponseSpanData(),
        error={"message": "404 NotFoundError", "data": None},
    )
    processor.on_span_start(resp_span)
    processor.on_span_end(resp_span)
    processor.on_trace_end(trace)

    root = [s for s in exporter.get_finished_spans() if s.name == "Agent workflow"][0]
    assert root.status.status_code == StatusCode.ERROR
    assert "404 NotFoundError" in (root.status.description or "")


def test_root_span_marked_error_when_unrecovered_tool_fails_without_output():
    processor, exporter = _make_processor()
    trace = SimpleNamespace(trace_id="trace-fail-tool", name="Agent workflow")
    processor.on_trace_start(trace)

    fn_span = SimpleNamespace(
        span_id="span-fn-1",
        trace_id="trace-fail-tool",
        parent_id=None,
        started_at=_iso_now(),
        ended_at=_iso_now(),
        span_data=FunctionSpanData(name="lookup_weather", input="{}", output=None),
        error={"message": "Tool execution failed", "data": {"reason": "timeout"}},
    )
    processor.on_span_start(fn_span)
    processor.on_span_end(fn_span)
    processor.on_trace_end(trace)

    root = [s for s in exporter.get_finished_spans() if s.name == "Agent workflow"][0]
    assert root.status.status_code == StatusCode.ERROR
    assert "Tool execution failed" in (root.status.description or "")


STEPS = {
    "agent": lambda: AgentSpanData(name="helper"),
    "checker": lambda: AgentSpanData(name="checker"),
    "model": lambda: GenerationSpanData(),
    "response": lambda: ResponseSpanData(),
    "checker-model": lambda: GenerationSpanData(),
    "guardrail": lambda: GuardrailSpanData(name="checker"),
    "tool": lambda: FunctionSpanData(name="lookup", input="{}", output=None),
}


PARENTS = {
    "checker": "guardrail",
    "model": "agent",
    "response": "agent",
    "checker-model": "checker",
    "guardrail": "agent",
    "tool": "agent",
}


# "+step" starts a span, "-step" ends it, "-step!text" ends it with an error.
# openai-agents before 0.19.4 ends the agent span of a failed run without an error.
@pytest.mark.parametrize(
    "events, error",
    [
        pytest.param("+agent +model -model!busy +model -model -agent", None, id="model-call-retried"),
        pytest.param(
            "+agent +model -model!busy -agent!failed +agent +model -model -agent", None, id="run-retried"
        ),
        pytest.param(
            "+agent +response -response!busy -agent +agent +response -response -agent",
            None,
            id="run-retried-older-sdk",
        ),
        pytest.param("+agent -agent!failed +agent -agent", None, id="run-retried-without-model-spans"),
        pytest.param("+agent +tool -tool!timeout +model -model -agent", None, id="tool-error-handled"),
        pytest.param("+agent +model -model!busy -agent!failed", "busy", id="failed"),
        pytest.param("+agent +response -response!busy -agent", "busy", id="failed-older-sdk"),
        pytest.param("+agent +tool -tool!timeout -agent", "timeout", id="tool-ended-the-run"),
        pytest.param("+agent +guardrail -guardrail!blocked -agent", "blocked", id="stopped-by-guardrail"),
        pytest.param(
            "+agent +guardrail +checker +checker-model +model -model!busy "
            "-checker-model -checker -guardrail -agent",
            "busy",
            id="guardrail-agent-answered-after-the-error",
        ),
        pytest.param(
            "+agent +guardrail +model -model!busy -agent "
            "+checker +checker-model -checker-model -checker -guardrail",
            "busy",
            id="guardrail-agent-started-after-the-run",
        ),
        pytest.param(
            "+agent +guardrail +checker +checker-model -checker-model +model -model!busy -agent "
            "+checker-model -checker-model -checker -guardrail",
            "busy",
            id="guardrail-agent-went-on-after-the-run",
        ),
        pytest.param(
            "+agent +guardrail +model -model!busy -agent +checker -checker -guardrail +agent +model -model -agent",
            None,
            id="run-retried-after-a-late-guardrail-agent",
        ),
        pytest.param(
            "+agent +model -model!busy +guardrail +checker +checker-model -checker-model -checker -guardrail -agent",
            None,
            id="guardrail-agent-of-a-run-that-goes-on",
        ),
        pytest.param(
            "+agent +model -model!busy -agent +agent +model -model!down -agent", "down", id="gave-up"
        ),
        pytest.param(
            "+agent +model -model!busy +model -model -agent!turns", "turns", id="failed-after-a-recovery"
        ),
        pytest.param(
            "+agent +model -model -agent +agent +model -model!busy -agent", "busy", id="second-run-failed"
        ),
    ],
)
def test_root_span_has_the_error_that_the_workflow_ended_with(events, error):
    processor, exporter = _make_processor()
    trace = SimpleNamespace(trace_id="trace-1", name="Agent workflow")
    processor.on_trace_start(trace)
    running, span_ids = {}, {}
    for number, event in enumerate(events.split()):
        step, _, message = event[1:].partition("!")
        if event[0] == "+":
            span_ids[step] = f"span-{number}"
            running[step] = SimpleNamespace(
                span_id=span_ids[step],
                trace_id="trace-1",
                parent_id=span_ids.get(PARENTS.get(step)),
                started_at=_iso_now(),
                ended_at=None,
                span_data=STEPS[step](),
                error=None,
            )
            processor.on_span_start(running[step])
        else:
            span = running.pop(step)
            span.ended_at = _iso_now()
            span.error = {"message": message, "data": None} if message else None
            processor.on_span_end(span)
    processor.on_trace_end(trace)

    root = [s for s in exporter.get_finished_spans() if s.name == "Agent workflow"][0]
    assert root.status.status_code == (StatusCode.ERROR if error else StatusCode.OK)
    assert (error or "") in (root.status.description or "")
    assert ("error.type" in root.attributes) == bool(error)


def test_root_span_stays_ok_when_run_succeeds():
    processor, exporter = _make_processor()
    trace = SimpleNamespace(trace_id="trace-ok-1", name="Agent workflow")
    processor.on_trace_start(trace)

    agent_span = SimpleNamespace(
        span_id="span-agent-ok",
        trace_id="trace-ok-1",
        parent_id=None,
        started_at=_iso_now(),
        ended_at=_iso_now(),
        span_data=AgentSpanData(name="qa-agent"),
        error=None,
    )
    processor.on_span_start(agent_span)
    processor.on_span_end(agent_span)
    processor.on_trace_end(trace)

    root = [s for s in exporter.get_finished_spans() if s.name == "Agent workflow"][0]
    assert root.status.status_code == StatusCode.OK
