"""The conversation span holds what the run used: every model call, counted once.

``model_usage`` and ``total_cost_usd`` are running totals of the session, as the SDK sends them.
"""

import json
import os
import re
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_claude_agent_sdk import ClaudeAgentInstrumentor
from traceai_claude_agent_sdk._client_wrapper import wrap_claude_query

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
    env: Dict[str, str] = field(default_factory=dict)
    extra_args: Dict[str, Any] = field(default_factory=dict)
    session_store: Any = None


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


def write_state(msg, folder=None):
    """What Claude Code adds to a session's transcript when a run ends."""
    folder = Path(os.environ["CLAUDE_CONFIG_DIR"], "projects", folder or re.sub("[^a-zA-Z0-9]", "-", os.path.realpath(".")))
    folder.mkdir(parents=True, exist_ok=True)
    said = {"type": "user", "message": {"content": 'about "cost-state" lines'}}
    state = {"type": "cost-state", "sessionId": msg.session_id, "totalCostUSD": msg.total_cost_usd,
             "modelUsage": msg.model_usage}
    with open(folder / f"{msg.session_id}.jsonl", "a") as transcript:
        transcript.write(json.dumps(said) + "\n" + (json.dumps(state) + "\n" if msg.model_usage else ""))


@pytest.fixture
def sdk(monkeypatch, tmp_path):
    """The two entry points of the SDK, with results that the test sets."""
    module = types.ModuleType("claude_agent_sdk")
    module.HookMatcher = HookMatcher
    module.turns = []
    module.writes_state = True
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))

    async def query(prompt, options=None):
        turns = module.turns.pop(0)
        for turn in turns:
            yield turn
        if module.writes_state:
            write_state(turns[-1])

    class ClaudeSDKClient:
        def __init__(self, options=None):
            self.options = options

        async def connect(self):
            pass

        async def query(self, prompt):
            pass

        async def receive_response(self):
            for turn in module.turns.pop(0):
                yield turn

    module.query, module.ClaudeSDKClient = query, ClaudeSDKClient
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", module)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_instance", None)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_is_instrumented", False)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = ClaudeAgentInstrumentor()
    instrumentor.instrument(tracer_provider=provider, skip_dep_check=True)
    module.spans = exporter.get_finished_spans
    module.tracer = provider.get_tracer("test")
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


async def chat(sdk, options, *results):
    """A client that gets one result for each message."""
    client = sdk.ClaudeSDKClient(options=options)
    sdk.turns = [[message] for message in results]
    for _ in results:
        await client.query("hi")
        [m async for m in client.receive_response()]


@pytest.mark.asyncio
@pytest.mark.parametrize("goes_on", [False, True], ids=["from 0.2.120", "0.1.66 to 0.2.119"])
async def test_a_client_that_clears_counts_each_session_once(sdk, goes_on):
    """After /clear the totals start again, or in some releases go on; its own result tells which."""
    def after(first, turn, own, cost, session_id):
        total = tuple(a + b for a, b in zip(first[:2], own)) if goes_on else own
        return result(turn, session=total if any(total) else None, session_id=session_id,
                      cost=first[2] + cost if goes_on else cost)

    small, both = (20, 5, 0.5), (90, 21, 1.75)
    await chat(
        sdk, Options(),
        result((20, 5), session=(20, 5), cost=0.5),
        after(small, (0, 0), (0, 0), 0, "s2"),
        after(small, (30, 6), (70, 16), 1.25, "s2"),
        after(both, (0, 0), (0, 0), 0, "s3"),
        after(both, (10, 2), (10, 2), 0.25, "s3"),
    )
    found = used(sdk)
    assert [v[:2] for v in found] == [(20, 5), (0, 0), (70, 16), (0, 0), (10, 2)]
    assert [v[2] or 0 for v in found] == [0.5, 0, 1.25, 0, 0.25]
    assert not any(v[3] for v in found)


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    Options(resume="s1"), Options(resume="s1", fork_session=True), Options(continue_conversation=True),
])
async def test_a_resumed_client_that_clears_first_starts_from_zero(sdk, options):
    write_state(result((20, 5), session=(40, 9), cost=0.5))
    await chat(
        sdk, options,
        result((0, 0), session_id="s2", cost=0),
        result((30, 6), session=(70, 16), cost=1.25, session_id="s2"),
    )
    assert used(sdk)[1] == (70, 16, 1.25, None)


@pytest.mark.asyncio
async def test_another_session_without_the_result_of_clear_gives_no_number(sdk):
    await chat(
        sdk, Options(),
        result((20, 5), session=(20, 5), cost=0.5),
        result((30, 6), session=(70, 16), cost=1.25, session_id="s2"),
        result((10, 2), session=(80, 18), cost=1.5, session_id="s2"),
    )
    assert used(sdk)[1:] == [(None, None, None, True), (10, 2, 0.25, None)]


@pytest.mark.asyncio
async def test_a_session_that_another_process_went_on_with_counts_what_is_new(sdk):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5))
    write_state(result((9, 1), session=(140, 29), cost=1.5))
    await run(sdk, result((10, 2), session=(152, 32), cost=1.75), options=Options(resume="s1"))
    assert used(sdk)[1] == (12, 3, 0.25, None)


@pytest.mark.asyncio
async def test_a_run_that_was_killed_is_not_part_of_the_next_start(sdk):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5))
    sdk.writes_state = False
    await run(sdk, result((30, 6), session=(70, 15), cost=1.0), options=Options(resume="s1"))
    await run(sdk, result((10, 2), session=(60, 13), cost=0.75), options=Options(resume="s1"))
    assert used(sdk)[1:] == [(30, 6, 0.5, None), (20, 4, 0.25, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [Options(resume="s1"), Options(continue_conversation=True)])
async def test_two_runs_of_a_session_at_the_same_time_give_no_number(sdk, options):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5))
    sdk.turns = [[result((10, 2), session=(52, 12), cost=0.75)]]
    messages = sdk.query(prompt="hi", options=options)
    original = sdk.turns[0]

    class Late(list):
        def __iter__(self):
            write_state(result((9, 1), session=(49, 10), cost=0.6))
            return super().__iter__()

    sdk.turns[0] = Late(original)
    [m async for m in messages]
    assert used(sdk)[1] == (None, None, None, True)


@pytest.mark.asyncio
async def test_a_client_that_connects_again_starts_from_the_transcript(sdk):
    await run(sdk, result((20, 5), session=(40, 9), cost=0.5))
    client = sdk.ClaudeSDKClient(options=Options(resume="s1"))
    for total, cost in (((50, 11), 0.75), ((65, 14), 1.0)):
        await client.connect()
        sdk.turns = [[result((10, 2), session=total, cost=cost)]]
        await client.query("hi")
        [m async for m in client.receive_response()]
        write_state(result((10, 2), session=total, cost=cost))
    assert used(sdk)[1:] == [(10, 2, 0.25, None), (15, 3, 0.25, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    Options(resume="elsewhere"),
    Options(resume="../s1"),
    Options(resume="s1", session_store=object()),
    Options(resume="s1", env={"CLAUDE_CONFIG_DIR": "other"}),
    Options(continue_conversation=True, fork_session=True),
    Options(extra_args={"resume": "elsewhere"}),
])
async def test_without_the_earlier_total_there_is_no_number(sdk, options):
    write_state(result((20, 5), session=(40, 9), cost=0.5))
    await run(sdk, result((10, 2), session=(52, 12), cost=0.75), options=options)
    assert used(sdk) == [(None, None, None, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"resume": "s1"}, {"continue": None}])
async def test_a_session_resumed_with_extra_arguments_counts_what_is_new(sdk, extra):
    write_state(result((20, 5), session=(40, 9), cost=0.5))
    await run(sdk, result((10, 2), session=(52, 12), cost=0.75), options=Options(extra_args=extra))
    assert used(sdk) == [(12, 3, 0.25, None)]


@pytest.mark.asyncio
async def test_a_damaged_transcript_gives_no_number(sdk):
    write_state(result((20, 5), session=(40, 9), cost=0.5))
    (transcript,) = Path(os.environ["CLAUDE_CONFIG_DIR"]).rglob("s1.jsonl")
    with open(transcript, "a") as out:
        out.write('{"type":"cost-state", "totalCo\n')
    await run(sdk, result((10, 2), session=(52, 12), cost=0.75), options=Options(resume="s1"))
    assert used(sdk) == [(None, None, None, True)]


@pytest.mark.asyncio
async def test_a_transcript_in_two_projects_is_taken_from_the_working_directory(sdk):
    write_state(result((20, 5), session=(40, 9), cost=0.5))
    write_state(result((20, 5), session=(45, 10), cost=0.6), folder="-another-project")
    await run(sdk, result((10, 2), session=(52, 12), cost=0.75), options=Options(resume="s1"))
    assert used(sdk) == [(12, 3, 0.25, None)]


@pytest.mark.asyncio
async def test_after_an_unknown_start_later_turns_count(sdk):
    options = Options(resume="elsewhere")
    await run(sdk, result((10, 2), session=(52, 12), cost=0.5), result((8, 1), session=(60, 13), cost=0.75),
              options=options)
    assert used(sdk) == [(8, 1, 0.25, True)]


@pytest.mark.asyncio
async def test_a_release_that_writes_no_totals_counts_from_zero(sdk):
    sdk.writes_state = False
    write_state(ResultMessage(session_id="s1"))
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


def test_a_long_transcript_is_read_from_its_end(sdk, monkeypatch):
    from traceai_claude_agent_sdk import _session_start
    from traceai_claude_agent_sdk._usage import running_totals

    write_state(result((20, 5), session=(40, 9), cost=0.5))
    for sizes, known in (((60, 1000), True), ((60, 120), False)):
        monkeypatch.setattr(_session_start, "_READ_BYTES", sizes)
        start = _session_start.SessionStart(Options(resume="s1"), running_totals)
        # When the part that is read has no whole line with the totals, they are not known.
        totals = start.totals("s1", {})
        assert (totals["input_tokens"], totals["cost_usd"]) == (40, 0.5) if known else totals is None


@pytest.mark.asyncio
async def test_a_transcript_that_was_replaced_gives_no_number(sdk):
    write_state(result((20, 5), session=(40, 9), cost=0.5))
    (transcript,) = Path(os.environ["CLAUDE_CONFIG_DIR"]).rglob("s1.jsonl")
    sdk.turns = [[result((10, 2), session=(52, 12), cost=0.75)]]
    messages = sdk.query(prompt="hi", options=Options(resume="s1"))
    original = sdk.turns[0]

    class Replaced(list):
        def __iter__(self):
            transcript.write_text("")
            return super().__iter__()

    sdk.turns[0] = Replaced(original)
    [m async for m in messages]
    assert used(sdk) == [(None, None, None, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("elsewhere, expected", [(True, (None, None, None, True)), (False, (52, 12, 0.75, None))])
async def test_continue_with_a_session_that_is_not_in_the_folder(sdk, elsewhere, expected):
    write_state(result((20, 5), session=(20, 5), cost=0.5, session_id="s0"))
    if elsewhere:
        write_state(result((20, 5), session=(40, 9), cost=0.5), folder="-another-project")
    await run(sdk, result((10, 2), session=(52, 12), cost=0.75), options=Options(continue_conversation=True))
    assert used(sdk) == [expected]


@dataclass
class AssistantMessage:
    content: List[Any] = field(default_factory=list)
    model: str = "claude-sonnet-4-5"


def usage_unknown(sdk):
    """The mark of each conversation; no other span has it."""
    marks = {span.name: [] for span in sdk.spans()}
    for span in sdk.spans():
        marks[span.name].append(span.attributes.get("claude_agent.usage.unknown"))
    assert not any(any(found) for name, found in marks.items() if name != CONVERSATION)
    return marks[CONVERSATION]


COUNTED = result((20, 5), session=(40, 9), cost=0.5)


@pytest.mark.asyncio
@pytest.mark.parametrize("messages, expected", [
    ([AssistantMessage()], True),
    ([AssistantMessage(), COUNTED, AssistantMessage()], True),
    ([AssistantMessage(), result((0, 0), cost=0.0)], True),
    # A streamed prompt: the second of three answers is in no result.
    ([AssistantMessage(), COUNTED, AssistantMessage(), COUNTED,
      AssistantMessage(), result((10, 2), session=(50, 11), cost=0.75)], True),
    ([AssistantMessage(), COUNTED], None),
    ([AssistantMessage(), COUNTED, AssistantMessage(), result((10, 2), session=(50, 11), cost=0.75)], None),
    ([AssistantMessage(), result((20, 5))], None),
    ([AssistantMessage(model="<synthetic>"), result((0, 0), cost=0.0)], None),
    ([], None),
])
@pytest.mark.parametrize("entry", ["query", "client"])
async def test_an_answer_without_its_usage_is_marked(sdk, entry, messages, expected):
    sdk.writes_state = False
    if entry == "client":
        sdk.turns = [messages]
        assert [m async for m in sdk.ClaudeSDKClient(options=Options()).receive_response()] == messages
    else:
        assert await run(sdk, *messages, ResultMessage(session_id="s1")) == [*messages, ResultMessage(session_id="s1")]
    assert usage_unknown(sdk) == [expected]


@dataclass
class StreamEvent:
    event: Dict[str, Any]


@pytest.mark.asyncio
@pytest.mark.parametrize("first, expected", [
    (AssistantMessage(), True),
    (StreamEvent({"type": "message_start"}), True),
    (StreamEvent({"type": "ping"}), None),
])
@pytest.mark.parametrize("entry", ["query", "client"])
async def test_a_loop_that_is_left_early_is_marked_when_the_model_has_begun_to_answer(sdk, entry, first, expected):
    sdk.turns = [[first, COUNTED]]
    client = sdk.ClaudeSDKClient(options=Options())
    messages = client.receive_response() if entry == "client" else sdk.query(prompt="hi")
    async for _ in messages:
        break
    await messages.aclose()
    assert usage_unknown(sdk) == [expected]
    assert used(sdk) == [(None, None, None, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("left_first", [True, False])
async def test_turns_of_a_client_that_overlap_have_their_own_marks(sdk, left_first):
    """The next receive_response() starts before the earlier one is closed."""
    client = sdk.ClaudeSDKClient(options=Options())
    left, complete = [AssistantMessage(), COUNTED], [AssistantMessage(), COUNTED]
    sdk.turns = [left, complete] if left_first else [complete, left]

    async def read(messages, until):
        async for message in messages:
            if message is until:
                break

    first, second = client.receive_response(), client.receive_response()
    await read(first, left[0] if left_first else complete[1])
    await read(second, complete[1] if left_first else left[0])
    await second.aclose()
    await first.aclose()
    # The spans in the order they ended.
    assert usage_unknown(sdk) == ([None, True] if left_first else [True, None])


@pytest.mark.asyncio
async def test_a_turn_whose_result_adds_nothing_is_marked(sdk):
    """Some releases report no usage for a turn that was interrupted while the model answered."""
    client = sdk.ClaudeSDKClient(options=Options())
    sdk.turns = [
        [AssistantMessage(), COUNTED],
        [AssistantMessage(), result((0, 0), session=(40, 9), cost=0.5)],
        [AssistantMessage(), result((10, 2), session=(50, 11), cost=0.75)],
    ]
    for _ in range(3):
        [m async for m in client.receive_response()]
    assert usage_unknown(sdk) == [None, True, None]
    assert [v[:3] for v in used(sdk)] == [(40, 9, 0.5), (0, 0, 0.0), (10, 2, 0.25)]


@pytest.mark.asyncio
async def test_a_resumed_turn_without_the_earlier_total_has_its_own_mark_only(sdk):
    await run(sdk, AssistantMessage(), COUNTED, options=Options(resume="elsewhere"))
    assert usage_unknown(sdk) == [None]
    assert used(sdk)[0][3] is True


@pytest.mark.asyncio
async def test_closing_the_query_closes_the_query_of_the_sdk_after_the_span_has_ended(sdk):
    ended = []

    async def query(prompt, options=None):
        try:
            yield AssistantMessage()
            yield COUNTED
        finally:
            ended.append(len(sdk.spans()))

    messages = wrap_claude_query(query, sdk.tracer)(prompt="hi")
    async for _ in messages:
        break
    await messages.aclose()
    assert ended == [2]  # the turn and the conversation
