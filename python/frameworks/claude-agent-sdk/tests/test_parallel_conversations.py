"""Conversations that run at the same moment keep their own tool spans.

The stand-in SDK calls the hooks as the real one does: from a task that starts while the client
connects, or while ``query()`` gives its first message.
"""

import asyncio
import sys
import threading
import types
from dataclasses import dataclass, field
from typing import Any, Dict, List

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from traceai_claude_agent_sdk import ClaudeAgentAttributes, ClaudeAgentInstrumentor
from traceai_claude_agent_sdk._hooks import _outside, current_scope

CONVERSATION = "claude_agent.conversation"


@dataclass
class HookMatcher:
    matcher: Any = None
    hooks: List[Any] = field(default_factory=list)


@dataclass
class Options:
    hooks: Any = None
    mcp_servers: Any = None


@dataclass
class TextBlock:
    text: str


@dataclass
class AssistantMessage:
    content: List[Any]
    model: str = "sonnet"


@dataclass
class ResultMessage:
    session_id: str = "s1"
    is_error: bool = False


class Reader:
    """Reads prompts and runs their steps in one task of its own, as the SDK does.

    A prompt is a list of steps: ``("pre", tool_use_id, tool, more)``, ``("post", ...)``,
    ``("start", None, "", more)``, ``("wait", seconds)`` or a message.
    """

    def __init__(self, options):
        self.hooks = {
            name: [hook for matcher in matchers for hook in matcher.hooks]
            for name, matchers in ((options and options.hooks) or {}).items()
        }
        self.prompts: asyncio.Queue = asyncio.Queue()
        self.messages: asyncio.Queue = asyncio.Queue()
        self.task = asyncio.create_task(self.read())

    async def call(self, event, tool_use_id, tool, more):
        data = {"tool_name": tool, "tool_input": {}, "tool_response": {}, **more}
        for hook in self.hooks.get(event, ()):
            # The SDK answers each hook request in a task that the reading task starts.
            await asyncio.create_task(hook(data, tool_use_id, None))

    async def read(self):
        while True:
            for step in await self.prompts.get():
                if not isinstance(step, tuple):
                    self.messages.put_nowait(step)
                elif step[0] == "wait":
                    await asyncio.sleep(step[1])
                else:
                    kind, tool_use_id, tool, *more = step
                    event = {"pre": "PreToolUse", "post": "PostToolUse", "start": "SubagentStart"}[kind]
                    await self.call(event, tool_use_id, tool, more[0] if more else {})

    async def answers(self):
        while True:
            message = await self.messages.get()
            yield message
            if isinstance(message, ResultMessage):
                return


class ClaudeSDKClient:
    def __init__(self, options=None):
        self.options = options

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc):
        await self.disconnect()

    async def connect(self):
        self.reader = Reader(self.options)

    async def disconnect(self):
        self.reader.task.cancel()

    async def query(self, prompt):
        self.reader.prompts.put_nowait(prompt)

    async def receive_response(self):
        async for message in self.reader.answers():
            yield message


async def plain_query(prompt, options=None):
    reader = Reader(options)
    reader.prompts.put_nowait(prompt)
    try:
        async for message in reader.answers():
            yield message
    finally:
        reader.task.cancel()


@pytest.fixture
def sdk(monkeypatch):
    module = types.ModuleType("claude_agent_sdk")
    module.HookMatcher = HookMatcher
    module.ClaudeSDKClient, module.query = ClaudeSDKClient, plain_query
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", module)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_instance", None)
    monkeypatch.setattr(ClaudeAgentInstrumentor, "_is_instrumented", False)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = ClaudeAgentInstrumentor()
    instrumentor.instrument(tracer_provider=provider, skip_dep_check=True)
    module.spans = exporter.get_finished_spans
    yield module
    instrumentor.uninstrument()


def talk(n, tools=2, seconds=0.002):
    """Tool calls that overlap with those of the other conversations; the first ones end first."""
    steps: List[Any] = [AssistantMessage([TextBlock(f"working on {n}")])]
    for i in range(tools + n):
        steps += [("pre", f"c{n}-t{i}", "Bash"), ("wait", seconds), ("post", f"c{n}-t{i}", "Bash")]
    return [*steps, AssistantMessage([TextBlock(f"answer {n}")]), ResultMessage(f"s{n}")]


async def by_client(sdk, n, options):
    async with sdk.ClaudeSDKClient(options=options) as client:
        await client.query(talk(n))
        async for _ in client.receive_response():
            await asyncio.sleep(0)


async def by_query(sdk, n, options):
    async for _ in sdk.query(prompt=talk(n), options=options):
        await asyncio.sleep(0)


def tool_spans(sdk) -> Dict[str, Any]:
    return {s.attributes["claude_agent.tool.use_id"]: s for s in sdk.spans() if s.name.startswith("tool.")}


def conversation_of(sdk, session):
    (span,) = [s for s in sdk.spans()
               if s.name == CONVERSATION and s.attributes.get(ClaudeAgentAttributes.AGENT_SESSION_ID) == session]
    return span


def check(sdk, count):
    """Every tool span ended well, under the conversation that made the call."""
    spans = tool_spans(sdk)
    assert len(spans) == sum(2 + n for n in range(count))
    for n in range(count):
        conversation = conversation_of(sdk, f"s{n}")
        for i in range(2 + n):
            span = spans[f"c{n}-t{i}"]
            assert span.parent is not None, span.attributes["claude_agent.tool.use_id"]
            assert span.parent.span_id == conversation.context.span_id
            assert span.status.status_code is StatusCode.OK
            assert conversation.start_time <= span.start_time <= span.end_time <= conversation.end_time
    assert len({s.context.trace_id for s in sdk.spans()}) == count


@pytest.mark.parametrize("count", [2, 8])
@pytest.mark.parametrize("shared", [False, True], ids=["own-options", "shared-options"])
@pytest.mark.parametrize("ask", [by_client, by_query])
def test_conversations_in_one_loop(sdk, ask, shared, count):
    one = Options()

    async def main():
        await asyncio.gather(*(ask(sdk, n, one if shared else Options()) for n in range(count)))

    asyncio.run(main())
    check(sdk, count)


@pytest.mark.parametrize("count", [2, 8])
@pytest.mark.parametrize("shared", [False, True], ids=["own-options", "shared-options"])
@pytest.mark.parametrize("ask", [by_client, by_query])
def test_conversations_in_threads(sdk, ask, shared, count):
    one = Options()
    together = threading.Barrier(count)
    failed: List[BaseException] = []

    def work(n):
        try:
            together.wait(10)
            asyncio.run(ask(sdk, n, one if shared else Options()))
        except BaseException as error:
            failed.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not failed
    check(sdk, count)


def test_subagents_of_two_conversations_nest_their_own_tools(sdk):
    def launch(n):
        agent = {"agent_id": f"a{n}", "agent_type": "reader"}
        wait = ("wait", 0.003)
        return [
            ("pre", f"c{n}-launch", "Agent", {"tool_input": {"subagent_type": "reader"}}), wait,
            ("start", None, "", agent), wait,
            ("pre", f"c{n}-read", "Read", agent), wait, ("post", f"c{n}-read", "Read", agent), wait,
            ("post", f"c{n}-launch", "Agent"), ResultMessage(f"s{n}"),
        ]

    async def ask(n):
        async with sdk.ClaudeSDKClient(options=Options()) as client:
            await client.query(launch(n))
            assert [m async for m in client.receive_response()]

    async def main():
        await asyncio.gather(ask(0), ask(1))

    asyncio.run(main())
    spans = tool_spans(sdk)
    for n in range(2):
        assert spans[f"c{n}-read"].parent.span_id == spans[f"c{n}-launch"].context.span_id
        assert spans[f"c{n}-launch"].parent.span_id == conversation_of(sdk, f"s{n}").context.span_id


def test_a_tool_that_asks_another_agent_keeps_its_own_conversation(sdk):
    """A conversation inside a tool call: the outer one goes on with its own tools after it."""
    options = Options()

    async def main():
        async with sdk.ClaudeSDKClient(options=options) as outer:
            await outer.query([
                AssistantMessage([TextBlock("x")]), ("pre", "outer-1", "Bash"), ("wait", 0.02),
                ("post", "outer-1", "Bash"), ("pre", "outer-2", "Bash"), ("post", "outer-2", "Bash"),
                ResultMessage("outer"),
            ])
            async for message in outer.receive_response():
                if isinstance(message, AssistantMessage):
                    await by_query(sdk, 0, options)

    asyncio.run(main())
    spans = tool_spans(sdk)
    outer, inner = conversation_of(sdk, "outer"), conversation_of(sdk, "s0")
    assert {k: s.parent.span_id for k, s in spans.items()} == {
        "outer-1": outer.context.span_id, "outer-2": outer.context.span_id,
        "c0-t0": inner.context.span_id, "c0-t1": inner.context.span_id,
    }
    assert all(s.status.status_code is StatusCode.OK for s in spans.values())


def test_each_client_attributes_tools_to_its_own_mcp_servers(sdk):
    async def ask(name, server):
        steps = [("wait", 0.003), ("pre", name, "mcp__files__read"), ("post", name, "mcp__files__read"), ResultMessage(name)]
        async with sdk.ClaudeSDKClient(options=Options(mcp_servers={server: {}})) as client:
            await client.query(steps)
            assert [m async for m in client.receive_response()]

    async def main():
        await asyncio.gather(ask("with", "files"), ask("without", "mail"))

    asyncio.run(main())
    sources = {k: s.attributes["claude_agent.tool.source"] for k, s in tool_spans(sdk).items()}
    assert sources == {"with": "mcp", "without": "custom"}


def test_mcp_servers_can_be_the_path_of_a_file(sdk):
    steps = [("pre", "t", "mcp__files__read"), ("post", "t", "mcp__files__read"), ResultMessage()]

    async def main():
        return [m async for m in sdk.query(prompt=steps, options=Options(mcp_servers="servers.json"))]

    assert asyncio.run(main())
    assert tool_spans(sdk)["t"].status.status_code is StatusCode.OK


def test_an_earlier_loop_that_closes_late_leaves_the_next_conversation_alone(sdk):
    async def main():
        async with sdk.ClaudeSDKClient(options=Options()) as client:
            await client.query([AssistantMessage([TextBlock("x")]), ("pre", "left", "Bash"), ("wait", 0.01)])
            first = client.receive_response()
            await first.__anext__()
            await asyncio.sleep(0.005)
            await client.query([
                AssistantMessage([TextBlock("y")]), ("pre", "open", "Bash"), ("wait", 0.01),
                ("post", "open", "Bash"), ("pre", "next", "Bash"), ("post", "next", "Bash"), ResultMessage("s2"),
            ])
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    await asyncio.sleep(0.005)
                    await first.aclose()

    asyncio.run(main())
    spans, second = tool_spans(sdk), conversation_of(sdk, "s2")
    assert spans["left"].status.description == "Tool span not completed (conversation ended)"
    assert spans["left"].parent.span_id != second.context.span_id
    for name in ("open", "next"):
        assert spans[name].status.status_code is StatusCode.OK
        assert spans[name].parent.span_id == second.context.span_id


def test_a_tool_that_is_open_at_the_disconnect_ends(sdk):
    async def main():
        async with sdk.ClaudeSDKClient(options=Options()) as client:
            await client.query([("pre", "open", "Bash")])
            await asyncio.sleep(0.005)

    asyncio.run(main())
    assert tool_spans(sdk)["open"].status.status_code is StatusCode.ERROR


def test_the_program_outside_a_client_has_no_scope(sdk):
    seen = []

    async def main():
        async with sdk.ClaudeSDKClient(options=Options()) as client:
            seen.append(current_scope())
            await client.query([AssistantMessage([TextBlock("x")]), ResultMessage()])
            async for _ in client.receive_response():
                seen.append(current_scope())
        async for _ in sdk.query(prompt=talk(0), options=Options()):
            seen.append(current_scope())

    asyncio.run(main())
    assert len(seen) == 6
    assert all(scope is _outside for scope in seen)
    assert not _outside.active
