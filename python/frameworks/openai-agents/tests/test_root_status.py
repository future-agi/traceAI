"""Offline root span status with fake SDK spans and real in-memory export."""

from types import SimpleNamespace

from agents.tracing.span_data import AgentSpanData, FunctionSpanData
from opentelemetry.trace import StatusCode
from traceai_openai_agents._processor import FiTracingProcessor

TRACE_ID = "trace_fake_status"
TRACE_NAME = "status workflow"


def _sdk_span(span_id, data, parent_id=None, error=None):
    return SimpleNamespace(
        span_id=span_id,
        trace_id=TRACE_ID,
        parent_id=parent_id,
        span_data=data,
        started_at="2025-01-01T00:00:00+00:00",
        ended_at="2025-01-01T00:00:01+00:00",
        error=error,
    )


def _workflow():
    return SimpleNamespace(name=TRACE_NAME, trace_id=TRACE_ID)


def _spans_by_name(exporter):
    return {span.name: span for span in exporter.get_finished_spans()}


def test_root_span_error_when_top_level_agent_span_fails(tracer_provider, in_memory_span_exporter):
    processor = FiTracingProcessor(tracer_provider.get_tracer(__name__))
    workflow = _workflow()
    agent = _sdk_span(
        "span_fake_agent",
        AgentSpanData(name="assistant"),
        error={"message": "Error in agent run", "data": "secret"},
    )

    processor.on_trace_start(workflow)
    processor.on_span_start(agent)
    processor.on_span_end(agent)
    processor.on_trace_end(workflow)

    root = _spans_by_name(in_memory_span_exporter)[TRACE_NAME]
    assert root.status.status_code is StatusCode.ERROR
    assert root.status.description == "Error in agent run"
    assert "secret" not in root.status.description
    assert not root.events


def test_root_span_ok_when_only_nested_tool_span_fails(tracer_provider, in_memory_span_exporter):
    processor = FiTracingProcessor(tracer_provider.get_tracer(__name__))
    workflow = _workflow()
    agent = _sdk_span("span_fake_agent", AgentSpanData(name="assistant"))
    tool = _sdk_span(
        "span_fake_tool",
        FunctionSpanData(name="lookup", input="{}", output=None),
        parent_id=agent.span_id,
        error={"message": "Error running tool", "data": "secret"},
    )

    processor.on_trace_start(workflow)
    processor.on_span_start(agent)
    processor.on_span_start(tool)
    processor.on_span_end(tool)
    processor.on_span_end(agent)
    processor.on_trace_end(workflow)

    spans = _spans_by_name(in_memory_span_exporter)
    assert spans[TRACE_NAME].status.status_code is StatusCode.OK
    assert spans["lookup"].status.status_code is StatusCode.ERROR


def test_trace_error_state_cleared(tracer_provider, in_memory_span_exporter):
    processor = FiTracingProcessor(tracer_provider.get_tracer(__name__))
    failing = _sdk_span(
        "span_fake_agent_1",
        AgentSpanData(name="assistant"),
        error={"message": "Error in agent run", "data": None},
    )
    clean = _sdk_span("span_fake_agent_2", AgentSpanData(name="assistant"))

    for agent in (failing, clean):
        workflow = _workflow()
        processor.on_trace_start(workflow)
        processor.on_span_start(agent)
        processor.on_span_end(agent)
        processor.on_trace_end(workflow)

    roots = [s for s in in_memory_span_exporter.get_finished_spans() if s.name == TRACE_NAME]
    assert [root.status.status_code for root in roots] == [StatusCode.ERROR, StatusCode.OK]
    assert processor._trace_errors == {}


def test_root_span_error_uses_first_failed_top_level_span(
    tracer_provider, in_memory_span_exporter
):
    processor = FiTracingProcessor(tracer_provider.get_tracer(__name__))
    workflow = _workflow()
    first = _sdk_span(
        "span_fake_agent_1",
        AgentSpanData(name="triage"),
        error={"message": "Max turns exceeded", "data": None},
    )
    second = _sdk_span(
        "span_fake_agent_2",
        AgentSpanData(name="assistant"),
        error={"message": "", "data": "secret"},
    )

    processor.on_trace_start(workflow)
    for agent in (first, second):
        processor.on_span_start(agent)
        processor.on_span_end(agent)
    processor.on_trace_end(workflow)

    root = _spans_by_name(in_memory_span_exporter)[TRACE_NAME]
    assert root.status.status_code is StatusCode.ERROR
    assert root.status.description == "Max turns exceeded"


def test_root_span_error_without_message(tracer_provider, in_memory_span_exporter):
    processor = FiTracingProcessor(tracer_provider.get_tracer(__name__))
    workflow = _workflow()
    agent = _sdk_span(
        "span_fake_agent",
        AgentSpanData(name="assistant"),
        error={"message": "", "data": "secret"},
    )

    processor.on_trace_start(workflow)
    processor.on_span_start(agent)
    processor.on_span_end(agent)
    processor.on_trace_end(workflow)

    root = _spans_by_name(in_memory_span_exporter)[TRACE_NAME]
    assert root.status.status_code is StatusCode.ERROR
    assert root.status.description == "Agent run failed"


def test_trace_error_state_cleared_without_root_span(tracer_provider, in_memory_span_exporter):
    processor = FiTracingProcessor(tracer_provider.get_tracer(__name__))
    workflow = _workflow()
    agent = _sdk_span(
        "span_fake_agent",
        AgentSpanData(name="assistant"),
        error={"message": "Error in agent run", "data": None},
    )

    # The trace start was missed, so there is no root span to set a status on.
    processor.on_span_start(agent)
    processor.on_span_end(agent)
    assert processor._trace_errors == {TRACE_ID: "Error in agent run"}
    processor.on_trace_end(workflow)

    assert processor._trace_errors == {}
