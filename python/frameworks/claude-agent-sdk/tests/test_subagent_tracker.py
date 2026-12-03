"""Tests for SubagentTracker."""

import os
import time
from unittest.mock import MagicMock

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    # The span settings can come from FI_* variables.
    for name in list(os.environ):
        if name.startswith("FI_"):
            monkeypatch.delenv(name)


def _tracer():
    """A real tracer whose finished spans go to an in-memory exporter."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider.get_tracer("test"), exporter


class TestSubagentInfo:
    """Test SubagentInfo dataclass."""

    def test_create_subagent_info(self):
        """Test creating SubagentInfo."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentInfo

        mock_span = MagicMock()
        info = SubagentInfo(
            tool_use_id="test-id",
            span=mock_span,
            start_time=time.time(),
            subagent_type="Explore",
        )

        assert info.tool_use_id == "test-id"
        assert info.span is mock_span
        assert info.subagent_type == "Explore"
        assert info.total_input_tokens == 0
        assert info.total_output_tokens == 0

    def test_default_values(self):
        """Test default values in SubagentInfo."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentInfo

        info = SubagentInfo(
            tool_use_id="test",
            span=MagicMock(),
            start_time=time.time(),
        )

        assert info.subagent_type is None
        assert info.description is None
        assert info.prompt is None
        assert info.parent_tool_use_id is None
        assert info.child_subagent_ids == []


class TestSubagentTracker:
    """Test SubagentTracker class."""

    def test_init(self):
        """Test SubagentTracker initialization; its spans reach the given tracer's provider."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, exporter = _tracer()
        tracker = SubagentTracker(tracer)

        assert tracker.active_count == 0
        assert tracker.completed_count == 0

        tracker.start_subagent("tool-123", {"subagent_type": "Explore"})
        tracker.end_subagent("tool-123")
        assert [span.name for span in exporter.get_finished_spans()] == ["claude_agent.subagent.Explore"]

    def test_start_subagent(self):
        """Test starting a subagent."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, exporter = _tracer()
        tracker = SubagentTracker(tracer)

        input_data = {
            "subagent_type": "Explore",
            "description": "Search for files",
            "prompt": "Find all Python files",
        }

        span = tracker.start_subagent("tool-123", input_data)

        assert span.is_recording()
        assert tracker.get_active_subagent("tool-123").span is span
        assert tracker.active_count == 1
        assert exporter.get_finished_spans() == ()

        tracker.end_subagent("tool-123")
        assert [s.name for s in exporter.get_finished_spans()] == ["claude_agent.subagent.Explore"]

    def test_start_subagent_with_parent_span(self):
        """Test starting subagent with parent span."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, exporter = _tracer()
        parent = tracer.start_span("parent")

        tracker = SubagentTracker(tracer)

        span = tracker.start_subagent(
            "tool-123",
            {"subagent_type": "Plan"},
            parent_span=parent,
        )

        assert tracker.get_active_subagent("tool-123").span is span
        tracker.end_subagent("tool-123")
        (child,) = exporter.get_finished_spans()
        assert child.name == "claude_agent.subagent.Plan"
        assert child.parent is not None
        assert child.parent.span_id == parent.get_span_context().span_id
        assert child.context.trace_id == parent.get_span_context().trace_id

    def test_start_nested_subagent(self):
        """Test starting a nested subagent."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)

        # Start parent subagent
        tracker.start_subagent("parent-123", {"subagent_type": "Explore"})

        # Start nested subagent
        tracker.start_subagent(
            "child-456",
            {"subagent_type": "Plan"},
            parent_tool_use_id="parent-123",
        )

        assert tracker.active_count == 2

        # Verify parent has child reference
        parent_info = tracker.get_active_subagent("parent-123")
        assert "child-456" in parent_info.child_subagent_ids

    def test_end_subagent(self):
        """Test ending a subagent."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, exporter = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("tool-123", {"subagent_type": "Explore"})

        info = tracker.end_subagent("tool-123", result="Found 5 files")

        assert info is not None
        assert info.tool_use_id == "tool-123"
        assert tracker.active_count == 0
        assert tracker.completed_count == 1
        (span,) = exporter.get_finished_spans()
        assert span.name == "claude_agent.subagent.Explore"
        assert span.end_time is not None

    def test_end_subagent_with_usage(self):
        """Test ending subagent with usage metrics."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("tool-123", {"subagent_type": "Explore"})

        usage = {
            "input_tokens": 100,
            "output_tokens": 50,
            "total_cost_usd": 0.005,
        }
        info = tracker.end_subagent("tool-123", usage=usage)

        assert info.total_input_tokens == 100
        assert info.total_output_tokens == 50
        assert info.total_cost_usd == 0.005

    def test_end_subagent_with_error(self):
        """Test ending subagent with error."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, exporter = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("tool-123", {"subagent_type": "Explore"})

        error = ValueError("Something went wrong")
        tracker.end_subagent("tool-123", error=error)

        (span,) = exporter.get_finished_spans()
        assert span.status.status_code is StatusCode.ERROR
        events = [event for event in span.events if event.name == "exception"]
        assert len(events) == 1
        assert events[0].attributes["exception.message"] == str(error)

    def test_end_nonexistent_subagent(self):
        """Test ending non-existent subagent."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, exporter = _tracer()
        tracker = SubagentTracker(tracer)

        info = tracker.end_subagent("nonexistent")
        assert info is None
        assert exporter.get_finished_spans() == ()

    def test_get_active_subagent(self):
        """Test getting active subagent info."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("tool-123", {"subagent_type": "Plan"})

        info = tracker.get_active_subagent("tool-123")
        assert info is not None
        assert info.subagent_type == "Plan"

        info = tracker.get_active_subagent("nonexistent")
        assert info is None

    def test_get_parent_subagent_span(self):
        """Test getting parent subagent span."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)
        parent_span = tracker.start_subagent("parent-123", {"subagent_type": "Explore"})

        span = tracker.get_parent_subagent_span("parent-123")
        assert span is parent_span

        span = tracker.get_parent_subagent_span("nonexistent")
        assert span is None

    def test_is_nested_subagent(self):
        """Test checking if subagent is nested."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)

        # Start parent
        tracker.start_subagent("parent-123", {"subagent_type": "Explore"})

        # Start nested child
        tracker.start_subagent(
            "child-456",
            {"subagent_type": "Plan"},
            parent_tool_use_id="parent-123",
        )

        assert not tracker.is_nested_subagent("parent-123")
        assert tracker.is_nested_subagent("child-456")

    def test_record_subagent_turn(self):
        """Test recording turns in subagent."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("tool-123", {"subagent_type": "Explore"})

        tracker.record_subagent_turn("tool-123")
        tracker.record_subagent_turn("tool-123")

        info = tracker.get_active_subagent("tool-123")
        assert info.turns == 2

    def test_record_subagent_tool_call(self):
        """Test recording tool calls in subagent."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("tool-123", {"subagent_type": "Explore"})

        tracker.record_subagent_tool_call("tool-123")
        tracker.record_subagent_tool_call("tool-123")
        tracker.record_subagent_tool_call("tool-123")

        info = tracker.get_active_subagent("tool-123")
        assert info.tool_calls == 3

    def test_get_hierarchy_costs(self):
        """Test getting hierarchy costs."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, _ = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("parent-123", {"subagent_type": "Explore"})

        usage = {
            "input_tokens": 100,
            "output_tokens": 50,
            "total_cost_usd": 0.005,
        }
        tracker.end_subagent("parent-123", usage=usage)

        costs = tracker.get_hierarchy_costs("parent-123")
        assert costs["input_tokens"] == 100
        assert costs["output_tokens"] == 50
        assert costs["total_cost_usd"] == 0.005

    def test_clear(self):
        """Test clearing tracker."""
        from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

        tracer, exporter = _tracer()
        tracker = SubagentTracker(tracer)
        tracker.start_subagent("tool-123", {"subagent_type": "Explore"})

        tracker.clear()

        assert tracker.active_count == 0
        assert tracker.completed_count == 0
        (span,) = exporter.get_finished_spans()
        assert span.name == "claude_agent.subagent.Explore"
        assert span.status.status_code is StatusCode.ERROR


class TestSpanName:
    """Test span name constant."""

    def test_subagent_span_name(self):
        """Test subagent span name."""
        from traceai_claude_agent_sdk._subagent_tracker import SUBAGENT_SPAN_NAME

        assert SUBAGENT_SPAN_NAME == "claude_agent.subagent"
