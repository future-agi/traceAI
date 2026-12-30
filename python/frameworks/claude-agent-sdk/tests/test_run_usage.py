"""The conversation span holds what the run used: every model call, counted once.

``model_usage`` and ``total_cost_usd`` are running totals of the session, as the SDK sends them.
"""

import sys
import types
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_claude_agent_sdk import ClaudeAgentInstrumentor, _usage

CONVERSATION = "claude_agent.conversation"


@dataclass
class HookMatcher:
    matcher: Any = None
    hooks: List[Any] = field(default_factory=list)


@dataclass
class Options:
    hooks: Any = None
    mcp_servers: Any = None
    resume: Optional[str] = None
    continue_conversation: bool = False
    fork_session: bool = False


@dataclass
class ResultMessage:
    usage: Optional[Dict[str, Any]] = None
    model_usage: Optional[Dict[str, Any]] = None
    total_cost_usd: Optional[float] = None
    session_id: str = "s1"
    is_error: bool = False


def result(turn, session=None, cost=None, session_id="s1", **models):
    """A result: (input, output) of the turn's main loop, and of the whole session so far."""
    usage = {"input_tokens": turn[0], "output_tokens": turn[1],
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    totals = {"sonnet": session, **models} if session else models
    return ResultMessage(
        usage, session_id=session_id, total_cost_usd=cost,
        model_usage={
            name: {"inputTokens": i, "outputTokens": o, "cacheReadInputTokens": 0,
                   "cacheCreationInputTokens": 0, "costUSD": 1.0}
            for name, (i, o) in totals.items()
        } or None,
    )


@pytest.fixture
def sdk(monkeypatch):
    """The two entry points of the SDK, with results that the test sets."""
    module = types.ModuleType("claude_agent_sdk")
    module.HookMatcher = HookMatcher
    module.turns = []

    async def query(prompt, options=None):
        for turn in module.turns.pop(0):
            yield turn

    class ClaudeSDKClient:
        def __init__(self, options=None):
            self.options = options

        async def query(self, prompt):
            pass

        async def receive_response(self):
            for turn in module.turns.pop(0):
                yield turn

    module.query, module.ClaudeSDKClient = query, ClaudeSDKClient
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", module)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_instance", None)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_is_instrumented", False)
    monkeypatch.setattr(_usage, "SESSIONS", _usage.SessionTotals(capacity=2))
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = ClaudeAgentInstrumentor()
    instrumentor.instrument(tracer_provider=provider, skip_dep_check=True)
    module.spans = exporter.get_finished_spans
    yield module
    instrumentor.uninstrument()


async def run(sdk, *results, options=None):
    """One query() that gives these results."""
    sdk.turns = [results]
    return [m async for m in sdk.query(prompt="hi", options=options or Options())]


def used(sdk):
    """(input, output, cost, unknown) of each conversation; no other span has any of it."""
    names = ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.cost.total",
             "claude_agent.usage.baseline_unknown")
    found = []
    for span in sdk.spans():
        values = tuple(span.attributes.get(name) for name in names)
        if span.name == CONVERSATION:
            if values[0] is not None:
                assert span.attributes["gen_ai.usage.total_tokens"] == values[0] + values[1]
            found.append(values)
        else:
            assert values == (None,) * 4
    return found


@pytest.mark.asyncio
async def test_all_models_of_a_run_are_counted(sdk):
    """The main loop used 20 of 45 input tokens; a subagent and a side call used the rest."""
    message = result((20, 5), session=(40, 9), haiku=(5, 1), cost=0.3)
    assert await run(sdk, message) == [message]
    assert used(sdk) == [(45, 10, 0.3, None)]


@pytest.mark.asyncio
async def test_a_client_counts_each_turn_once(sdk):
    client = sdk.ClaudeSDKClient(options=Options())
    sdk.turns = [
        [result((20, 5), session=(40, 9), cost=0.5)],
        [result((10, 2), session=(50, 11), cost=0.75)],
        # A compaction: the turn's own main loop shows nothing.
        [result((0, 0), session=(80, 20), cost=1.0)],
    ]
    for _ in range(3):
        await client.query("hi")
        assert len([m async for m in client.receive_response()]) == 1
    assert used(sdk) == [(40, 9, 0.5, None), (10, 2, 0.25, None), (30, 9, 0.25, None)]


@pytest.mark.asyncio
async def test_a_streamed_prompt_has_the_latest_total(sdk):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5), result((10, 2), session=(50, 11), cost=0.75))
    assert used(sdk) == [(50, 11, 0.75, None)]


@pytest.mark.asyncio
async def test_a_cleared_session_counts_both_sides(sdk):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5), result((10, 2), session=(15, 3), cost=0.25))
    assert used(sdk) == [(55, 12, 0.75, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("options, session_id", [
    (Options(resume="s1"), "s1"),
    (Options(resume="s1", fork_session=True), "s2"),
    (Options(continue_conversation=True), "s1"),
])
async def test_a_resumed_session_counts_what_is_new(sdk, options, session_id):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5))
    await run(sdk, result((10, 2), session=(52, 12), cost=0.75, session_id=session_id), options=options)
    assert used(sdk) == [(40, 9, 0.5, None), (12, 3, 0.25, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    Options(resume="elsewhere"),
    Options(continue_conversation=True),
    Options(continue_conversation=True, fork_session=True),
])
async def test_without_the_earlier_total_there_is_no_number(sdk, options):
    await run(sdk, result((10, 2), session=(52, 12), cost=0.75), options=options)
    assert used(sdk) == [(None, None, None, True)]


@pytest.mark.asyncio
async def test_after_an_unknown_start_later_turns_count(sdk):
    options = Options(resume="elsewhere")
    await run(sdk, result((10, 2), session=(52, 12), cost=0.5), result((8, 1), session=(60, 13), cost=0.75),
              options=options)
    assert used(sdk) == [(8, 1, 0.25, True)]


@pytest.mark.asyncio
async def test_a_total_that_is_the_turn_itself_needs_no_earlier_one(sdk):
    """Some releases count a resumed session from zero."""
    await run(sdk, result((30, 5), session=(30, 5), cost=0.5))
    await run(sdk, result((40, 6), session=(40, 6), cost=0.6), options=Options(resume="s1"))
    # The same release: this total starts from zero too, with a subagent in it.
    await run(sdk, result((20, 3), session=(90, 12), cost=0.9), options=Options(resume="s1"))
    assert used(sdk) == [(30, 5, 0.5, None), (40, 6, 0.6, None), (90, 12, 0.9, None)]


@pytest.mark.asyncio
async def test_a_total_that_does_not_fit_the_known_one_gives_no_number(sdk):
    await run(sdk, result((30, 5), session=(30, 5), cost=0.5))
    await run(sdk, result((20, 6), session=(40, 16), cost=0.6), options=Options(resume="s1"))
    assert used(sdk)[1] == (None, None, None, True)


@pytest.mark.asyncio
async def test_without_model_usage_the_turns_are_added_up(sdk):
    await run(sdk, result((20, 5), cost=0.5), result((10, 2), cost=0.75))
    assert used(sdk) == [(30, 7, 0.75, None)]


@pytest.mark.asyncio
async def test_a_run_that_could_not_start_leaves_the_session_as_it_was(sdk):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5))
    await run(sdk, result((0, 0), cost=0.0), options=Options(resume="s1"))
    await run(sdk, result((10, 2), session=(50, 11), cost=0.75), options=Options(resume="s1"))
    assert used(sdk)[1][:2] == (0, 0)
    assert used(sdk)[2] == (10, 2, 0.25, None)


@pytest.mark.asyncio
async def test_odd_values_do_not_reach_the_program(sdk):
    message = ResultMessage(usage="none", model_usage={"a": None, "b": {"inputTokens": "x"}}, total_cost_usd="free")
    assert await run(sdk, message) == [message]


def test_the_number_of_remembered_sessions_is_limited():
    sessions = _usage.SessionTotals(capacity=2)
    for name in ("a", "b", "c"):
        sessions.update(name, {"input_tokens": 1})
    assert sessions.get("a") is None and sessions.get("c") == {"input_tokens": 1}
