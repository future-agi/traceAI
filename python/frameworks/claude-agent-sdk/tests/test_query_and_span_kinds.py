"""Regression tests for OME-1697: query() tracing and gen_ai.span.kind mapping."""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any, Dict, List

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_claude_agent_sdk._attributes import ClaudeAgentAttributes
from traceai_claude_agent_sdk._hooks import (
    clear_active_tool_spans,
    clear_parent_span,
    create_post_tool_use_hook,
    create_pre_tool_use_hook,
)
from traceai_claude_agent_sdk._instrumentor import ClaudeAgentInstrumentor


@dataclass
class TextBlock:
    text: str


@dataclass
class AssistantMessage:
    content: List[Any]
    model: str = "claude-sonnet-4-5"


# The SDK passes the API's usage object on as a plain dict.
USAGE = {
    "input_tokens": 12, "output_tokens": 8,
    "cache_read_input_tokens": 5, "cache_creation_input_tokens": None,
}


RECORDED_USAGE = {
    "gen_ai.usage.input_tokens": 12, "gen_ai.usage.output_tokens": 8,
    "gen_ai.usage.total_tokens": 20,
    "gen_ai.usage.cache_read_tokens": 5, "gen_ai.usage.cache_creation_tokens": 0,
}


def usage_per_span(spans):
    """Token counts by span name. Observe adds them up over a trace, so one span has them."""
    found = {}
    for span in spans:
        usage = {k: v for k, v in span.attributes.items() if k.startswith("gen_ai.usage.")}
        if usage:
            assert span.name not in found
            found[span.name] = usage
    return found


@dataclass
class ResultMessage:
    usage: Dict[str, Any] = field(default_factory=lambda: dict(USAGE))
    total_cost_usd: float = 0.001
    duration_ms: int = 100
    duration_api_ms: int = 80
    session_id: str = "sess-1"
    num_turns: int = 1
    is_error: bool = False


@dataclass
class HookMatcher:
    matcher: Any = None
    hooks: List[Any] = field(default_factory=list)


@dataclass
class FakeOptions:
    model: str = "claude-sonnet-4-5"
    hooks: Dict[str, List[Any]] = field(default_factory=dict)
    allowed_tools: List[str] = field(default_factory=lambda: ["Read"])


@pytest.mark.asyncio
async def test_query_entry_point_is_traced_and_sets_gen_ai_span_kind(monkeypatch):
    """OME-1697: claude_agent_sdk.query() emits AGENT conversation and LLM turn spans with gen_ai.span.kind."""
    fake_mod = types.ModuleType("claude_agent_sdk")

    class FakeClient:
        def __init__(self, options=None):
            self.options = options

        async def query(self, prompt):
            self._p = prompt

        async def receive_response(self):
            yield AssistantMessage(content=[TextBlock("hello")])
            yield ResultMessage()

    async def fake_query(prompt, options=None):
        yield AssistantMessage(content=[TextBlock(f"echo: {prompt}")])
        yield ResultMessage()

    fake_mod.ClaudeSDKClient = FakeClient
    fake_mod.query = fake_query
    fake_mod.HookMatcher = HookMatcher
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake_mod)

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    # Reset singleton for clean test isolation
    ClaudeAgentInstrumentor._instance = None
    ClaudeAgentInstrumentor._is_instrumented = False
    instrumentor = ClaudeAgentInstrumentor()

    instrumentor.instrument(tracer_provider=provider, skip_dep_check=True)
    try:
        opts = FakeOptions()
        received = [msg async for msg in fake_mod.query(prompt="hi", options=opts)]
        assert len(received) == 2
        assert "PreToolUse" in opts.hooks and len(opts.hooks["PreToolUse"]) == 1

        spans = exporter.get_finished_spans()
        by_name = {s.name: s for s in spans}
        assert "claude_agent.conversation" in by_name
        assert "claude_agent.assistant_turn" in by_name

        conv = by_name["claude_agent.conversation"]
        turn = by_name["claude_agent.assistant_turn"]
        assert conv.attributes[ClaudeAgentAttributes.GEN_AI_SPAN_KIND] == "AGENT"
        assert conv.attributes[ClaudeAgentAttributes.SPAN_KIND] == "conversation"
        assert turn.attributes[ClaudeAgentAttributes.GEN_AI_SPAN_KIND] == "LLM"
        assert turn.attributes[ClaudeAgentAttributes.SPAN_KIND] == "assistant_turn"
        assert turn.parent.span_id == conv.context.span_id
        assert usage_per_span(spans) == {"claude_agent.conversation": RECORDED_USAGE}
        for span in (conv, turn):
            assert span.attributes["output.value"] == "echo: hi"
        assert conv.attributes["input.value"] == "hi"
        assert turn.attributes["gen_ai.request.model"] == "claude-sonnet-4-5"
    finally:
        instrumentor.uninstrument()
        assert fake_mod.query is fake_query
        assert fake_mod.ClaudeSDKClient is FakeClient
        ClaudeAgentInstrumentor._instance = None
        ClaudeAgentInstrumentor._is_instrumented = False


@pytest.mark.asyncio
async def test_tool_and_subagent_hooks_set_gen_ai_span_kind():
    """OME-1697: Tool hooks set gen_ai.span.kind=TOOL and subagent launches set AGENT."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test-hooks")

    clear_parent_span()
    clear_active_tool_spans()
    pre = create_pre_tool_use_hook(tracer)
    post = create_post_tool_use_hook(tracer)

    await pre({"tool_name": "Read", "tool_input": {"file_path": "/tmp/a"}}, "tu-1", None)
    await post({"tool_name": "Read", "tool_response": "ok"}, "tu-1", None)

    await pre({"tool_name": "Task", "tool_input": {"subagent_type": "explore", "prompt": "check"}}, "tu-2", None)
    await post({"tool_name": "Task", "tool_response": "done"}, "tu-2", None)

    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert spans["tool.Read"].attributes[ClaudeAgentAttributes.GEN_AI_SPAN_KIND] == "TOOL"
    assert spans["tool.Read"].attributes["input.value"] == '{"file_path": "/tmp/a"}'
    assert spans["tool.Read"].attributes["output.value"] == "ok"
    assert spans["tool.Task"].attributes[ClaudeAgentAttributes.GEN_AI_SPAN_KIND] == "AGENT"


@pytest.mark.asyncio
async def test_claude_sdk_client_sets_gen_ai_span_kind(monkeypatch):
    """ClaudeSDKClient conversation and assistant_turn spans carry gen_ai.span.kind."""
    fake_mod = types.ModuleType("claude_agent_sdk")

    class FakeClient:
        def __init__(self, options=None):
            self.options = options

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def query(self, prompt):
            self._p = prompt

        async def receive_response(self):
            yield AssistantMessage(content=[TextBlock(f"reply: {self._p}")])
            yield ResultMessage()

    async def fake_query(prompt, options=None):
        yield AssistantMessage(content=[TextBlock(prompt)])
        yield ResultMessage()

    fake_mod.ClaudeSDKClient = FakeClient
    fake_mod.query = fake_query
    fake_mod.HookMatcher = HookMatcher
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake_mod)

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    ClaudeAgentInstrumentor._instance = None
    ClaudeAgentInstrumentor._is_instrumented = False
    instrumentor = ClaudeAgentInstrumentor()

    instrumentor.instrument(tracer_provider=provider, skip_dep_check=True)
    try:
        async with fake_mod.ClaudeSDKClient(options=FakeOptions()) as client:
            await client.query("hello client")
            received = [msg async for msg in client.receive_response()]
        assert len(received) == 2

        spans = exporter.get_finished_spans()
        by_name = {s.name: s for s in spans}
        assert "claude_agent.conversation" in by_name
        assert "claude_agent.assistant_turn" in by_name
        conv = by_name["claude_agent.conversation"]
        turn = by_name["claude_agent.assistant_turn"]
        assert conv.attributes[ClaudeAgentAttributes.GEN_AI_SPAN_KIND] == "AGENT"
        assert turn.attributes[ClaudeAgentAttributes.GEN_AI_SPAN_KIND] == "LLM"
        assert usage_per_span(spans) == {"claude_agent.conversation": RECORDED_USAGE}
    finally:
        instrumentor.uninstrument()
        ClaudeAgentInstrumentor._instance = None
        ClaudeAgentInstrumentor._is_instrumented = False


async def run_query(monkeypatch, prompt, messages):
    """The messages the caller gets and the spans, for a stand-in query() with these messages."""
    fake_mod = types.ModuleType("claude_agent_sdk")

    async def fake_query(prompt, options=None):
        for message in messages:
            yield message

    fake_mod.query = fake_query
    fake_mod.HookMatcher = HookMatcher
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake_mod)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_instance", None)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_is_instrumented", False)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = ClaudeAgentInstrumentor()
    instrumentor.instrument(tracer_provider=provider, skip_dep_check=True)
    try:
        received = [m async for m in fake_mod.query(prompt=prompt, options=FakeOptions())]
    finally:
        instrumentor.uninstrument()
    return received, exporter.get_finished_spans()


@pytest.mark.asyncio
async def test_a_streamed_prompt_adds_up_its_results_and_has_no_input_text(monkeypatch):
    """One result per user turn: usage is per turn, the cost is a running total."""

    async def prompt():
        yield {"type": "user"}

    messages = [
        AssistantMessage([TextBlock("one")]), ResultMessage(total_cost_usd=0.001),
        AssistantMessage([TextBlock("two")]), ResultMessage(total_cost_usd=0.002),
    ]
    received, spans = await run_query(monkeypatch, prompt(), messages)
    assert received == messages
    assert usage_per_span(spans) == {
        "claude_agent.conversation": {k: 2 * v for k, v in RECORDED_USAGE.items()}
    }
    (conversation,) = [s for s in spans if s.name == "claude_agent.conversation"]
    assert conversation.attributes["claude_agent.cost.total_usd"] == 0.002
    assert "input.value" not in conversation.attributes


@pytest.mark.asyncio
async def test_unexpected_messages_reach_the_caller(monkeypatch):
    class Odd:
        """Usage as an object, or anything else a transport may put there."""

        input_tokens, output_tokens = 12, 8
        cache_read_input_tokens, cache_creation_input_tokens = 5, "unknown"

    class NoText:
        @property
        def text(self):
            raise RuntimeError("cannot read")

    messages = [AssistantMessage([NoText()]), ResultMessage(usage=Odd())]
    received, spans = await run_query(monkeypatch, "hi", messages)
    assert received == messages
    assert usage_per_span(spans) == {"claude_agent.conversation": RECORDED_USAGE}


def test_repeated_query_calls_do_not_duplicate_tracing_hooks():
    """Reusing one options object across multiple query() calls must inject tracing hooks once."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from traceai_claude_agent_sdk._client_wrapper import inject_tracing_hooks

    class _FakeHookMatcher:
        def __init__(self, matcher=None, hooks=None):
            self.matcher = matcher
            self.hooks = hooks or []

    fake_sdk = SimpleNamespace(HookMatcher=_FakeHookMatcher)
    import sys

    prev = sys.modules.get("claude_agent_sdk")
    sys.modules["claude_agent_sdk"] = fake_sdk  # type: ignore[assignment]
    try:
        opts = SimpleNamespace(hooks={"PreToolUse": [_FakeHookMatcher(hooks=[lambda *a: None])]})
        tracer = MagicMock()
        for _ in range(3):
            inject_tracing_hooks(opts, tracer)
        assert len(opts.hooks["PreToolUse"]) == 2  # 1 tracing hook + 1 user hook
        assert len(opts.hooks["PostToolUse"]) == 1
        assert len(opts.hooks["PostToolUseFailure"]) == 1
        assert len(opts.hooks["SubagentStart"]) == 1
    finally:
        if prev is None:
            sys.modules.pop("claude_agent_sdk", None)
        else:
            sys.modules["claude_agent_sdk"] = prev


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["query", "client"])
@pytest.mark.parametrize("settings, shown", [
    ({}, True),
    ({"hide_error_details": True}, False),
    ({"hide_outputs": True}, False),
    ({"hide_outputs": True, "hide_error_details": False}, False),
])
async def test_a_failed_tool_records_its_error(monkeypatch, entry, settings, shown):
    """The SDK reports a tool that raised through PostToolUseFailure, not PostToolUse."""
    from fi_instrumentation import TraceConfig

    call = {"tool_name": "mcp__srv__lookup", "tool_input": {"id": 1}}

    async def run_tool(options):
        for event, data in (("PreToolUse", call),
                            ("PostToolUseFailure", {**call, "error": "lookup broke"})):
            for matcher in options.hooks[event]:
                for hook in matcher.hooks:
                    await hook(data, "tu-1", None)

    class FakeClient:
        def __init__(self, options=None):
            self.options = options

        async def query(self, prompt):
            pass

        async def receive_response(self):
            await run_tool(self.options)
            yield ResultMessage()

    async def fake_query(prompt, options=None):
        await run_tool(options)
        yield ResultMessage()

    fake_mod = types.ModuleType("claude_agent_sdk")
    fake_mod.query, fake_mod.ClaudeSDKClient = fake_query, FakeClient
    fake_mod.HookMatcher = HookMatcher
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake_mod)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_instance", None)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_is_instrumented", False)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = ClaudeAgentInstrumentor()
    instrumentor.instrument(
        tracer_provider=provider, config=TraceConfig(**settings), skip_dep_check=True
    )
    try:
        if entry == "query":
            messages = fake_mod.query(prompt="hi", options=FakeOptions())
        else:
            client = fake_mod.ClaudeSDKClient(options=FakeOptions())
            await client.query("hi")
            messages = client.receive_response()
        assert len([m async for m in messages]) == 1
    finally:
        instrumentor.uninstrument()

    (span,) = [s for s in exporter.get_finished_spans() if s.name.startswith("tool.")]
    assert span.status.status_code.name == "ERROR"
    assert span.attributes[ClaudeAgentAttributes.TOOL_IS_ERROR] is True
    assert ClaudeAgentAttributes.TOOL_OUTPUT not in span.attributes
    assert ClaudeAgentAttributes.OUTPUT_VALUE not in span.attributes
    if shown:
        assert span.status.description == "lookup broke"
        assert span.attributes[ClaudeAgentAttributes.TOOL_ERROR_MESSAGE] == "lookup broke"
    else:
        assert "lookup broke" not in span.to_json()
