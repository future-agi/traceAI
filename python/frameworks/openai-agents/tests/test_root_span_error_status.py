"""Tests that failed openai-agents runs propagate ERROR status to the root workflow span."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from agents.tracing.span_data import (
    AgentSpanData,
    FunctionSpanData,
    GenerationSpanData,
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


MODEL, AGENT, TOOL = GenerationSpanData, AgentSpanData, FunctionSpanData


@pytest.mark.parametrize(
    "ended, error",
    [
        pytest.param([(MODEL, "busy"), (MODEL, None), (AGENT, None)], None, id="model-call-retried"),
        pytest.param(
            [(MODEL, "busy"), (AGENT, "failed"), (MODEL, None), (AGENT, None)], None, id="run-retried"
        ),
        pytest.param([(TOOL, "timeout"), (AGENT, None)], None, id="tool-error-handled"),
        pytest.param([(MODEL, "busy"), (AGENT, "failed")] * 2, "busy", id="gave-up"),
        pytest.param(
            [(MODEL, "busy"), (MODEL, None), (AGENT, "too many turns")],
            "too many turns",
            id="failed-after-a-recovery",
        ),
        pytest.param([(AGENT, None), (AGENT, "failed")], "failed", id="second-run-failed"),
    ],
)
def test_root_span_has_the_error_that_the_workflow_ended_with(ended, error):
    processor, exporter = _make_processor()
    trace = SimpleNamespace(trace_id="trace-1", name="Agent workflow")
    processor.on_trace_start(trace)
    for number, (kind, message) in enumerate(ended):
        names = {} if kind is MODEL else {"name": "step"}
        if kind is TOOL:
            names.update(input="{}", output=None)
        span = SimpleNamespace(
            span_id=f"span-{number}",
            trace_id="trace-1",
            parent_id=None,
            started_at=_iso_now(),
            ended_at=_iso_now(),
            span_data=kind(**names),
            error=message and {"message": message, "data": None},
        )
        processor.on_span_start(span)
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
