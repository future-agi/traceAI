"""Regression tests for OTel parent context propagation, message JSON serialization,
and child tool error status propagation in LangChain instrumentation."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import json
import logging
from typing import Any, AsyncIterator, Iterator, List, Optional
from uuid import uuid4

import pytest
from fi_instrumentation import TraceConfig
from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import ToolException, tool
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import BaseModel, Field, computed_field

from traceai_langchain import LangChainInstrumentor

NATIVE_ERROR_POLICY = hasattr(TraceConfig(), "hide_error_details")


@contextlib.contextmanager
def _instrumented(config: Optional[TraceConfig] = None):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = LangChainInstrumentor()
    kwargs: dict[str, Any] = {"tracer_provider": provider}
    if config is not None:
        kwargs["config"] = config
    instrumentor.instrument(**kwargs)
    try:
        yield provider, exporter, instrumentor
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


class _ChildSpanChatModel(BaseChatModel):
    """ChatModel that emits a child OTel span during sync/async/stream calls,
    mirroring provider SDK instrumentors such as traceai-anthropic."""

    provider: Any
    fail: bool = False
    enter_event: Any = None
    release_event: Any = None

    @property
    def _llm_type(self) -> str:
        return "child-span-chat-model"

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        tracer = self.provider.get_tracer("sdk.mock")
        with tracer.start_as_current_span("Messages"):
            if self.fail:
                raise RuntimeError("provider sync failure")
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="sync ok"))])

    async def _agenerate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        tracer = self.provider.get_tracer("sdk.mock")
        with tracer.start_as_current_span("AsyncMessages"):
            if self.enter_event is not None:
                self.enter_event.set()
            if self.release_event is not None:
                await self.release_event.wait()
            if self.fail:
                raise RuntimeError("provider async failure")
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="async ok"))])

    def _stream(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        tracer = self.provider.get_tracer("sdk.mock")
        span = tracer.start_span("MessagesStream")
        try:
            yield ChatGenerationChunk(message=AIMessageChunk(content="part-1 "))
            yield ChatGenerationChunk(message=AIMessageChunk(content="part-2"))
        finally:
            span.end()

    async def _astream(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        tracer = self.provider.get_tracer("sdk.mock")
        span = tracer.start_span("AsyncMessagesStream")
        try:
            yield ChatGenerationChunk(message=AIMessageChunk(content="part-1 "))
            yield ChatGenerationChunk(message=AIMessageChunk(content="part-2"))
        finally:
            span.end()


# ---------------------------------------------------------------------------
# Defect 1: Async/Sync LLM child spans nest under the LangChain parent span
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_chat_model_propagates_otel_context_to_child_spans():
    with _instrumented() as (provider, exporter, _):
        model = _ChildSpanChatModel(provider=provider)

        async def call_model(state):
            reply = await model.ainvoke(state["messages"])
            return {"messages": [reply]}

        chain = RunnableLambda(call_model).with_config(run_name="ReAct Agent")
        await chain.ainvoke({"messages": [HumanMessage(content="hi")]})
        assert not trace_api.get_current_span().get_span_context().is_valid

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    assert {"ReAct Agent", "_ChildSpanChatModel", "AsyncMessages"} <= set(by_name)
    agent_span = by_name["ReAct Agent"]
    llm_span = by_name["_ChildSpanChatModel"]
    sdk_span = by_name["AsyncMessages"]

    assert len({s.context.trace_id for s in spans}) == 1
    assert llm_span.parent is not None and llm_span.parent.span_id == agent_span.context.span_id
    assert sdk_span.parent is not None and sdk_span.parent.span_id == llm_span.context.span_id


def test_sync_chat_model_propagates_otel_context_to_child_spans():
    with _instrumented() as (provider, exporter, _):
        model = _ChildSpanChatModel(provider=provider)

        def call_model(state):
            reply = model.invoke(state["messages"])
            return {"messages": [reply]}

        chain = RunnableLambda(call_model).with_config(run_name="ReAct Agent")
        chain.invoke({"messages": [HumanMessage(content="hi")]})
        assert not trace_api.get_current_span().get_span_context().is_valid

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    assert len({s.context.trace_id for s in spans}) == 1
    assert by_name["Messages"].parent is not None
    assert by_name["Messages"].parent.span_id == by_name["_ChildSpanChatModel"].context.span_id


@pytest.mark.asyncio
async def test_chat_model_stream_and_astream_propagate_otel_context_without_leaking():
    with _instrumented() as (provider, exporter, _):
        model = _ChildSpanChatModel(provider=provider)

        # Async streaming inside a parent agent chain: consumer context must never hold the LLM span across yield.
        async def run_stream(state):
            chunks = []
            async for chunk in model.astream(state["messages"]):
                assert not trace_api.get_current_span().get_span_context().is_valid
                chunks.append(chunk.content)
            return {"output": "".join(chunks)}

        result = await RunnableLambda(run_stream).with_config(run_name="ReAct Agent").ainvoke(
            {"messages": [HumanMessage(content="hi")]}
        )
        assert result["output"] == "part-1 part-2"
        assert not trace_api.get_current_span().get_span_context().is_valid

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    assert len({s.context.trace_id for s in spans}) == 1
    assert by_name["_ChildSpanChatModel"].parent is not None
    assert by_name["_ChildSpanChatModel"].parent.span_id == by_name["ReAct Agent"].context.span_id
    assert by_name["AsyncMessagesStream"].parent is not None
    assert by_name["AsyncMessagesStream"].parent.span_id == by_name["_ChildSpanChatModel"].context.span_id

    # Early break + aclose must close all spans and detach context cleanly.
    with _instrumented() as (provider, exporter, instrumentor):
        model = _ChildSpanChatModel(provider=provider)
        stream = model.astream([HumanMessage(content="hi")])
        async for _ in stream:
            break
        await stream.aclose()
        assert not trace_api.get_current_span().get_span_context().is_valid
        assert len(instrumentor._tracer._spans_by_run) == 0

    # Sync streaming as well.
    with _instrumented() as (provider, exporter, _):
        model = _ChildSpanChatModel(provider=provider)
        chunks = []
        for chunk in model.stream([HumanMessage(content="hi")]):
            assert not trace_api.get_current_span().get_span_context().is_valid
            chunks.append(chunk.content)
        assert "".join(chunks) == "part-1 part-2"

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    assert len({s.context.trace_id for s in spans}) == 1
    assert by_name["MessagesStream"].parent is not None
    assert by_name["MessagesStream"].parent.span_id == by_name["_ChildSpanChatModel"].context.span_id


@pytest.mark.asyncio
async def test_concurrent_async_chat_models_keep_isolated_trace_contexts():
    enter_a, release_a = asyncio.Event(), asyncio.Event()
    enter_b, release_b = asyncio.Event(), asyncio.Event()

    with _instrumented() as (provider, exporter, _):
        model_a = _ChildSpanChatModel(provider=provider, enter_event=enter_a, release_event=release_a)
        model_b = _ChildSpanChatModel(provider=provider, enter_event=enter_b, release_event=release_b)

        async def run_agent(model, name):
            async def call(state):
                return {"messages": [await model.ainvoke(state["messages"])]}

            return await RunnableLambda(call).with_config(run_name=name).ainvoke(
                {"messages": [HumanMessage(content=name)]}
            )

        task_a = asyncio.create_task(run_agent(model_a, "AgentA"))
        task_b = asyncio.create_task(run_agent(model_b, "AgentB"))
        await asyncio.wait_for(enter_a.wait(), timeout=5)
        await asyncio.wait_for(enter_b.wait(), timeout=5)
        release_a.set()
        release_b.set()
        await asyncio.gather(task_a, task_b)
        assert not trace_api.get_current_span().get_span_context().is_valid

    spans = exporter.get_finished_spans()
    trace_ids = {s.context.trace_id for s in spans}
    assert len(trace_ids) == 2
    by_trace: dict[int, list[Any]] = {}
    for s in spans:
        by_trace.setdefault(s.context.trace_id, []).append(s)
    for trace_spans in by_trace.values():
        names = {s.name: s for s in trace_spans}
        assert "AsyncMessages" in names
        assert "_ChildSpanChatModel" in names
        assert names["AsyncMessages"].parent is not None
        assert names["AsyncMessages"].parent.span_id == names["_ChildSpanChatModel"].context.span_id


@pytest.mark.asyncio
async def test_chat_model_exception_detaches_otel_context():
    with _instrumented() as (provider, exporter, _):
        model = _ChildSpanChatModel(provider=provider, fail=True)
        with pytest.raises(RuntimeError, match="provider async failure"):
            await model.ainvoke([HumanMessage(content="hi")])
        assert not trace_api.get_current_span().get_span_context().is_valid


@pytest.mark.asyncio
async def test_chat_model_stream_and_astream_accept_string_run_id():
    with _instrumented() as (provider, exporter, _):
        model = _ChildSpanChatModel(provider=provider)
        chunks = [c.content async for c in model.astream([HumanMessage(content="hi")], config={"run_id": str(uuid4())})]
        assert "".join(chunks) == "part-1 part-2"
        assert not trace_api.get_current_span().get_span_context().is_valid

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    assert len({s.context.trace_id for s in spans}) == 1
    assert by_name["AsyncMessagesStream"].parent is not None
    assert by_name["AsyncMessagesStream"].parent.span_id == by_name["_ChildSpanChatModel"].context.span_id

    with _instrumented() as (provider, exporter, _):
        model = _ChildSpanChatModel(provider=provider)
        chunks = [c.content for c in model.stream([HumanMessage(content="hi")], config={"run_id": str(uuid4())})]
        assert "".join(chunks) == "part-1 part-2"
        assert not trace_api.get_current_span().get_span_context().is_valid

    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    assert len({s.context.trace_id for s in spans}) == 1
    assert by_name["MessagesStream"].parent is not None
    assert by_name["MessagesStream"].parent.span_id == by_name["_ChildSpanChatModel"].context.span_id


def test_uninstrument_and_reinstrument_restores_chat_and_llm_wrappers():
    from langchain_core.language_models.llms import BaseLLM

    orig_chat_gen = BaseChatModel._generate_with_cache
    orig_chat_agen = BaseChatModel._agenerate_with_cache
    orig_chat_stream = BaseChatModel.stream
    orig_chat_astream = BaseChatModel.astream
    orig_llm_gen = BaseLLM._generate_helper
    orig_llm_agen = BaseLLM._agenerate_helper

    for _ in range(2):
        with _instrumented() as (provider, exporter, _):
            assert BaseChatModel._generate_with_cache is not orig_chat_gen
            assert BaseChatModel._agenerate_with_cache is not orig_chat_agen
            assert BaseChatModel.stream is not orig_chat_stream
            assert BaseChatModel.astream is not orig_chat_astream
            assert BaseLLM._generate_helper is not orig_llm_gen
            assert BaseLLM._agenerate_helper is not orig_llm_agen
            _ChildSpanChatModel(provider=provider).invoke([HumanMessage(content="ok")])
            assert len({s.context.trace_id for s in exporter.get_finished_spans()}) == 1

        assert BaseChatModel._generate_with_cache is orig_chat_gen
        assert BaseChatModel._agenerate_with_cache is orig_chat_agen
        assert BaseChatModel.stream is orig_chat_stream
        assert BaseChatModel.astream is orig_chat_astream
        assert BaseLLM._generate_helper is orig_llm_gen
        assert BaseLLM._agenerate_helper is orig_llm_agen


@pytest.mark.asyncio
async def test_async_anthropic_inside_langchain_chat_model_nests_without_warnings(caplog):
    anthropic = pytest.importorskip("anthropic")
    httpx = pytest.importorskip("httpx")
    traceai_anthropic = pytest.importorskip("traceai_anthropic")
    AnthropicInstrumentor = traceai_anthropic.AnthropicInstrumentor

    payload = {
        "id": "msg_nested",
        "type": "message",
        "role": "assistant",
        "model": "claude-test",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_nested",
                "name": "search",
                "input": {"query": "otel"},
            }
        ],
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "usage": {"input_tokens": 8, "output_tokens": 4},
    }

    class _MockChatAnthropic(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "mock-chat-anthropic"

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise NotImplementedError

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
            async with anthropic.AsyncAnthropic(
                api_key="test-key",
                max_retries=0,
                http_client=httpx.AsyncClient(transport=transport),
            ) as client:
                msg = await client.messages.create(
                    model="claude-test",
                    max_tokens=64,
                    messages=[{"role": "user", "content": "Search otel"}],
                )
            block = msg.content[0]
            ai = AIMessage(
                content="",
                tool_calls=[{"name": block.name, "args": block.input, "id": block.id, "type": "tool_call"}],
            )
            return ChatResult(generations=[ChatGeneration(message=ai)])

    with _instrumented() as (provider, exporter, _):
        anth_inst = AnthropicInstrumentor()
        anth_inst.instrument(tracer_provider=provider)
        try:
            async def call_model(state):
                reply = await _MockChatAnthropic().ainvoke(state["messages"])
                return {"messages": [reply]}

            with caplog.at_level(logging.WARNING):
                await RunnableLambda(call_model).with_config(run_name="ReAct Agent").ainvoke(
                    {"messages": [HumanMessage(content="Search otel")]}
                )
        finally:
            anth_inst.uninstrument()

    invalid_warnings = [r.getMessage() for r in caplog.records if "Invalid type" in r.getMessage()]
    assert not invalid_warnings, invalid_warnings

    spans = exporter.get_finished_spans()
    roots = [s for s in spans if s.parent is None]
    assert [r.name for r in roots] == ["ReAct Agent"]
    assert len({s.context.trace_id for s in spans}) == 1
    by_name = {s.name: s for s in spans}
    assert by_name["AsyncMessages"].parent.span_id == by_name["_MockChatAnthropic"].context.span_id


# ---------------------------------------------------------------------------
# Defect 2: Structured JSON serialization instead of raw Python repr()
# ---------------------------------------------------------------------------


@dataclass
class _AgentState:
    messages: list[BaseMessage]


def test_chain_and_tool_io_serialize_messages_and_dataclasses_as_json():
    @tool
    def lookup(query: str) -> str:
        """Lookup query."""
        return f"Found result for {query}"

    with _instrumented() as (_, exporter, _):
        def run_agent(state: _AgentState):
            tool_msg = lookup.invoke(
                {"name": "lookup", "args": {"query": "tokyo"}, "id": "call_1", "type": "tool_call"}
            )
            reply = AIMessage(
                content="Tokyo is sunny.",
                additional_kwargs={},
                response_metadata={"model_name": "claude-test"},
                tool_calls=[],
            )
            return {"messages": [*state.messages, tool_msg, reply]}

        RunnableLambda(run_agent).with_config(run_name="ReAct Agent").invoke(
            _AgentState(messages=[HumanMessage(content="What is the weather in Tokyo?")])
        )

    by_name = {s.name: s for s in exporter.get_finished_spans()}
    agent_attrs = by_name["ReAct Agent"].attributes
    tool_attrs = by_name["lookup"].attributes

    for raw_json in (agent_attrs["input.value"], agent_attrs["output.value"], tool_attrs["output.value"]):
        assert "AIMessage(" not in raw_json
        assert "HumanMessage(" not in raw_json
        assert "ToolMessage(" not in raw_json
        assert "additional_kwargs={}" not in raw_json
        assert "response_metadata={" not in raw_json

    agent_in = json.loads(agent_attrs["input.value"])
    assert len(agent_in["input"]["messages"]) == 1
    assert agent_in["input"]["messages"][0]["role"] == "user"
    assert agent_in["input"]["messages"][0]["content"] == "What is the weather in Tokyo?"

    agent_out = json.loads(agent_attrs["output.value"])
    assert agent_out["messages"][0]["role"] == "user"
    assert agent_out["messages"][0]["content"] == "What is the weather in Tokyo?"
    assert agent_out["messages"][1]["role"] == "tool"
    assert agent_out["messages"][1]["name"] == "lookup"
    assert agent_out["messages"][1]["content"] == "Found result for tokyo"
    assert agent_out["messages"][1]["tool_call_id"] == "call_1"
    assert agent_out["messages"][2]["role"] == "assistant"
    assert agent_out["messages"][2]["content"] == "Tokyo is sunny."
    assert agent_out["messages"][2]["response_metadata"] == {"model_name": "claude-test"}
    assert "additional_kwargs" not in agent_out["messages"][2]

    tool_out = json.loads(tool_attrs["output.value"])
    assert tool_out["output"]["role"] == "tool"
    assert tool_out["output"]["content"] == "Found result for tokyo"


def test_pydantic_excluded_and_non_repr_fields_and_bytes_are_not_leaked():
    class _SecretState(BaseModel):
        public_label: str
        messages: list[BaseMessage]
        payload: bytes
        api_token: str = Field(exclude=True)
        internal_secret: str = Field(repr=False)

        @computed_field(repr=False)
        @property
        def hidden_computed(self) -> str:
            return "SECRET_COMPUTED_VAL"

    state = _SecretState(
        public_label="ok",
        messages=[HumanMessage(content="hello")],
        payload=b"\x00\x01\x02\x03",
        api_token="SECRET_EXCLUDED_TOKEN",
        internal_secret="SECRET_REPR_FALSE",
    )

    with _instrumented() as (_, exporter, _):
        RunnableLambda(lambda s: s).with_config(run_name="SecretChain").invoke(state)

    span = next(s for s in exporter.get_finished_spans() if s.name == "SecretChain")
    for attr_key in ("input.value", "output.value"):
        raw = span.attributes[attr_key]
        assert "SECRET_EXCLUDED_TOKEN" not in raw
        assert "SECRET_REPR_FALSE" not in raw
        assert "SECRET_COMPUTED_VAL" not in raw
        parsed = json.loads(raw)
        body = parsed.get("input", parsed.get("output", parsed))
        assert body["public_label"] == "ok"
        assert body["payload"] == "<bytes len=4>"
        assert body["messages"][0]["role"] == "user"
        assert body["messages"][0]["content"] == "hello"


def test_self_referential_io_does_not_crash_serialization():
    with _instrumented() as (_, exporter, _):
        def make_cycle(_):
            cyclic: dict[str, Any] = {"label": "loop"}
            cyclic["self"] = cyclic
            return cyclic

        RunnableLambda(make_cycle).with_config(run_name="CyclicChain").invoke({"x": 1})

    span = next(s for s in exporter.get_finished_spans() if s.name == "CyclicChain")
    assert span.status.status_code is StatusCode.OK
    parsed = json.loads(span.attributes["output.value"])
    assert parsed["label"] == "loop"


# ---------------------------------------------------------------------------
# Tool errors fail the tool, and not the steps and runs that go on after them
# ---------------------------------------------------------------------------


def test_caught_tool_exception_fails_only_the_tool():
    @tool
    def search(query: str) -> str:
        """Search web."""
        raise RuntimeError("search 401 unauthorized")

    with _instrumented() as (_, exporter, _):
        def tools_node(_):
            try:
                search.invoke({"name": "search", "args": {"query": "news"}, "id": "c1", "type": "tool_call"})
            except RuntimeError as exc:
                return {
                    "messages": [
                        ToolMessage(
                            content=f"Error: {exc}",
                            name="search",
                            tool_call_id="c1",
                            status="error",
                        )
                    ]
                }

        def call_model_after(_):
            return {"messages": [AIMessage(content="Search failed, sorry.")]}

        def agent(state):
            tool_out = RunnableLambda(tools_node).with_config(run_name="tools").invoke(state)
            reply = RunnableLambda(call_model_after).with_config(run_name="call_model").invoke(tool_out)
            return {"messages": [*state["messages"], *tool_out["messages"], *reply["messages"]]}

        RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke(
            {"messages": [HumanMessage(content="latest news")]}
        )

    by_name = {s.name: s for s in exporter.get_finished_spans()}
    assert by_name["search"].status.status_code is StatusCode.ERROR
    assert "401 unauthorized" in (by_name["search"].status.description or "")
    for name in ("tools", "call_model", "ReAct Agent"):
        assert by_name[name].status.status_code is StatusCode.OK
        assert "error.type" not in by_name[name].attributes


def test_tool_exception_that_nobody_catches_fails_the_run():
    @tool
    def search(query: str) -> str:
        """Search web."""
        raise RuntimeError("search 401 unauthorized")

    with _instrumented() as (_, exporter, _):
        def agent(_):
            return search.invoke({"name": "search", "args": {"query": "news"}, "id": "c1", "type": "tool_call"})

        with pytest.raises(RuntimeError):
            RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke({"input": "news"})

    for span in exporter.get_finished_spans():
        assert span.status.status_code is StatusCode.ERROR
        assert "401 unauthorized" in (span.status.description or "")


def test_tool_returning_error_tool_message_fails_only_the_tool():
    @tool
    def search(query: str) -> str:
        """Search web."""
        raise ToolException("search quota exceeded")

    search.handle_tool_error = True

    with _instrumented() as (_, exporter, _):
        def agent(_):
            msg = search.invoke({"name": "search", "args": {"query": "news"}, "id": "c2", "type": "tool_call"})
            return {"messages": [msg, AIMessage(content="Quota hit.")]}

        RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke({"input": "news"})

    by_name = {s.name: s for s in exporter.get_finished_spans()}
    assert by_name["search"].status.status_code is StatusCode.ERROR
    assert "quota exceeded" in (by_name["search"].status.description or "")
    assert by_name["ReAct Agent"].status.status_code is StatusCode.OK


def test_error_message_of_a_step_does_not_fail_the_step():
    with _instrumented() as (_, exporter, _):
        def tools_node(_):
            return {
                "messages": [
                    ToolMessage(
                        content="Error: nonexistent is not a valid tool",
                        name="nonexistent",
                        tool_call_id="c3",
                        status="error",
                    )
                ]
            }

        def format_reply(state):
            # Passes prior messages through unchanged without creating a new tool error.
            return {"messages": [*state["messages"], AIMessage(content="Done.")]}

        def agent(_):
            t = RunnableLambda(tools_node).with_config(run_name="tools").invoke({"messages": []})
            return RunnableLambda(format_reply).with_config(run_name="format_reply").invoke(t)

        RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke({"messages": []})

    for span in exporter.get_finished_spans():
        assert span.status.status_code is StatusCode.OK


@pytest.mark.skipif(not NATIVE_ERROR_POLICY, reason="explicit hide_error_details requires core >=1.2")
def test_hidden_error_details_leave_out_new_tool_errors_and_keep_a_passthrough():
    with _instrumented(TraceConfig(hide_error_details=True)) as (_, exporter, _):
        # Input has id=None; reducer assigns an id in output -> still passthrough (OK).
        def reducer_passthrough(state):
            old = state["messages"][0]
            assigned = old.model_copy(update={"id": "lc_auto_assigned_1"})
            return {"messages": [assigned, AIMessage(content="ack")]}

        RunnableLambda(reducer_passthrough).with_config(run_name="PassthroughWithNewId").invoke(
            {
                "messages": [
                    ToolMessage(
                        content="prior error",
                        name="search",
                        tool_call_id="c_same",
                        id=None,
                        status="error",
                    )
                ]
            }
        )

        # Input has multimodal error; output produces a distinct multimodal error with same tool_call_id -> ERROR.
        def new_multimodal_error(state):
            return {
                "messages": [
                    ToolMessage(
                        content=[{"type": "text", "text": "fresh rate-limit error"}],
                        name="search",
                        tool_call_id="c_same",
                        status="error",
                    )
                ]
            }

        RunnableLambda(new_multimodal_error).with_config(run_name="FreshMultimodalError").invoke(
            {
                "messages": [
                    ToolMessage(
                        content=[{"type": "text", "text": "older error"}],
                        name="search",
                        tool_call_id="c_same",
                        status="error",
                    )
                ]
            }
        )

    by_name = {s.name: s for s in exporter.get_finished_spans()}
    assert "ack" in by_name["PassthroughWithNewId"].attributes["output.value"]
    fresh = by_name["FreshMultimodalError"]
    assert fresh.status.status_code is StatusCode.OK
    assert "fresh rate-limit error" not in str(dict(fresh.attributes))


def test_hide_outputs_does_not_leak_tool_error_content_in_status_description():
    if not NATIVE_ERROR_POLICY:
        pytest.skip("explicit hide_error_details=False requires core >=1.2")

    secret = "SECRET_OUTPUT_ERROR_7744"

    @tool
    def search(query: str) -> str:
        """Search web."""
        raise ToolException(f"failed with {secret}")

    search.handle_tool_error = True

    with _instrumented(TraceConfig(hide_outputs=True, hide_error_details=False)) as (_, exporter, _):
        def agent(_):
            msg = search.invoke({"name": "search", "args": {"query": "q"}, "id": "c_hide", "type": "tool_call"})
            return {"messages": [msg]}

        RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke({"input": "q"})

    by_name = {s.name: s for s in exporter.get_finished_spans()}
    for name, status in (("search", StatusCode.ERROR), ("ReAct Agent", StatusCode.OK)):
        span = by_name[name]
        assert span.status.status_code is status
        assert secret not in (span.status.description or "")
        for val in (span.attributes or {}).values():
            assert secret not in str(val)


@pytest.mark.parametrize(
    "config_kwargs",
    [
        {"hide_inputs": True, "hide_outputs": True},
        {"hide_error_details": True},
    ],
    ids=["derived-io-hidden", "explicit-hide-error-details"],
)
def test_tool_error_propagation_respects_error_hiding_privacy(config_kwargs):
    if "hide_error_details" in config_kwargs and not NATIVE_ERROR_POLICY:
        pytest.skip("explicit hide_error_details requires core >=1.2")

    secret = "SECRET_TOOL_TOKEN_9911"

    @tool
    def search(query: str) -> str:
        """Search web."""
        raise ToolException(f"auth failed with {secret}")

    search.handle_tool_error = True

    with _instrumented(TraceConfig(**config_kwargs)) as (_, exporter, _):
        def agent(_):
            msg = search.invoke({"name": "search", "args": {"query": "q"}, "id": "c4", "type": "tool_call"})
            return {"messages": [msg]}

        RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke({"input": "q"})

    by_name = {s.name: s for s in exporter.get_finished_spans()}
    for name, status in (("search", StatusCode.ERROR), ("ReAct Agent", StatusCode.OK)):
        span = by_name[name]
        assert span.status.status_code is status
        assert span.status.description is None
        for val in (span.attributes or {}).values():
            assert secret not in str(val)


def test_child_error_bookkeeping_is_drained():
    from fi_instrumentation import suppress_tracing

    @tool
    def boom(query: str) -> str:
        """Always fails."""
        raise RuntimeError("boom")

    with _instrumented() as (_, _, instrumentor):
        def agent(_):
            try:
                boom.invoke({"name": "boom", "args": {"query": "x"}, "id": "c5", "type": "tool_call"})
            except RuntimeError:
                return {"messages": []}

        RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke({"input": "x"})
        assert len(instrumentor._tracer._child_errors_by_run) == 0

        with suppress_tracing():
            RunnableLambda(agent).with_config(run_name="ReAct Agent").invoke({"input": "x"})
        assert len(instrumentor._tracer._child_errors_by_run) == 0
