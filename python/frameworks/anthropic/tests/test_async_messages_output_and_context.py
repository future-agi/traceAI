"""Regression tests for async Messages output serialization and parent context nesting."""

import asyncio
import json
import logging
import sys
import types

import anthropic
from anthropic.types import ToolUseBlock
import pytest
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_anthropic import AnthropicInstrumentor

try:
    import httpx2 as httpx
except ImportError:
    import httpx


TOOL_ONLY_MESSAGE = {
    "id": "msg_tool_only",
    "type": "message",
    "role": "assistant",
    "model": "claude-test",
    "content": [
        {
            "type": "tool_use",
            "id": "toolu_01",
            "name": "search",
            "input": {"query": "weather"},
        }
    ],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {"input_tokens": 10, "output_tokens": 5},
}

MIXED_MESSAGE = {
    "id": "msg_mixed",
    "type": "message",
    "role": "assistant",
    "model": "claude-test",
    "content": [
        {"type": "text", "text": "Checking weather now."},
        {
            "type": "tool_use",
            "id": "toolu_02",
            "name": "search",
            "input": {"query": "weather"},
        },
    ],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {"input_tokens": 12, "output_tokens": 9},
}


def _make_async_client(payload):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    return anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=transport),
    )


def _setup():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = AnthropicInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    return provider, exporter, instrumentor


def _invalid_type_warnings(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if "Invalid type" in record.getMessage()
    ]


def test_async_messages_tool_use_only_serializes_output_without_invalid_type_warning(caplog):
    provider, exporter, instrumentor = _setup()

    async def run():
        async with _make_async_client(TOOL_ONLY_MESSAGE) as client:
            return await client.messages.create(
                model="claude-test",
                max_tokens=64,
                messages=[{"role": "user", "content": "Check the weather."}],
            )

    try:
        with caplog.at_level(logging.WARNING):
            result = asyncio.run(run())
        assert result.id == "msg_tool_only"
        assert not _invalid_type_warnings(caplog), _invalid_type_warnings(caplog)

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        attrs = spans[0].attributes
        assert isinstance(attrs.get("output.value"), str)
        parsed = json.loads(attrs["output.value"])
        assert parsed["id"] == "msg_tool_only"
        assert parsed["content"][0]["type"] == "tool_use"
        assert parsed["content"][0]["name"] == "search"
        assert attrs.get("output.mime_type") == "application/json"
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def test_async_messages_text_and_tool_use_serializes_valid_json(caplog):
    provider, exporter, instrumentor = _setup()

    async def run():
        async with _make_async_client(MIXED_MESSAGE) as client:
            return await client.messages.create(
                model="claude-test",
                max_tokens=64,
                messages=[{"role": "user", "content": "Check the weather."}],
            )

    try:
        with caplog.at_level(logging.WARNING):
            asyncio.run(run())
        assert not _invalid_type_warnings(caplog), _invalid_type_warnings(caplog)

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        attrs = spans[0].attributes
        parsed = json.loads(attrs["output.value"])
        assert parsed["id"] == "msg_mixed"
        assert parsed["content"][0]["text"] == "Checking weather now."
        assert parsed["content"][1]["name"] == "search"
        assert attrs.get("output.mime_type") == "application/json"
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def test_async_messages_tool_result_and_sdk_block_inputs_are_valid_json(caplog):
    provider, exporter, instrumentor = _setup()

    async def run():
        async with _make_async_client(MIXED_MESSAGE) as client:
            return await client.messages.create(
                model="claude-test",
                max_tokens=64,
                messages=[
                    {
                        "role": "assistant",
                        "content": [
                            ToolUseBlock(
                                type="tool_use",
                                id="toolu_prev",
                                name="search",
                                input={"query": "tokyo"},
                            )
                        ],
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_prev",
                                "content": "Sunny 22C",
                            }
                        ],
                    },
                ],
            )

    try:
        with caplog.at_level(logging.WARNING):
            asyncio.run(run())
        assert not _invalid_type_warnings(caplog), _invalid_type_warnings(caplog)

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        input_val = spans[0].attributes.get("input.value")
        assert isinstance(input_val, str) and input_val
        assert "ToolUseBlock(" not in input_val
        parsed = json.loads(input_val)
        assert parsed["messages"][0]["content"][0]["name"] == "search"
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def test_async_messages_falls_back_to_langchain_current_span_when_otel_context_empty(monkeypatch):
    provider, exporter, instrumentor = _setup()
    tracer = provider.get_tracer(__name__)

    async def run_with_fallback(parent_span):
        fake_lc = types.ModuleType("traceai_langchain")
        fake_lc.get_current_span = lambda: parent_span
        monkeypatch.setitem(sys.modules, "traceai_langchain", fake_lc)
        async with _make_async_client(TOOL_ONLY_MESSAGE) as client:
            await client.messages.create(
                model="claude-test",
                max_tokens=64,
                messages=[{"role": "user", "content": "Hello"}],
            )

    try:
        # Simulate LangChain's detached span: started without attaching to OTel context.
        parent_span = tracer.start_span("ReAct Agent")
        try:
            asyncio.run(run_with_fallback(parent_span))
        finally:
            parent_span.end()

        spans = exporter.get_finished_spans()
        by_name = {s.name: s for s in spans}
        assert set(by_name) == {"ReAct Agent", "AsyncMessages"}
        agent_span = by_name["ReAct Agent"]
        msg_span = by_name["AsyncMessages"]
        assert msg_span.context.trace_id == agent_span.context.trace_id
        assert msg_span.parent is not None
        assert msg_span.parent.span_id == agent_span.context.span_id
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def test_async_messages_prefers_active_otel_span_over_langchain_fallback(monkeypatch):
    provider, exporter, instrumentor = _setup()
    tracer = provider.get_tracer(__name__)

    async def run(otel_parent, lc_parent):
        fake_lc = types.ModuleType("traceai_langchain")
        fake_lc.get_current_span = lambda: lc_parent
        monkeypatch.setitem(sys.modules, "traceai_langchain", fake_lc)
        with trace_api.use_span(otel_parent, end_on_exit=False):
            async with _make_async_client(TOOL_ONLY_MESSAGE) as client:
                await client.messages.create(
                    model="claude-test",
                    max_tokens=64,
                    messages=[{"role": "user", "content": "Hello"}],
                )

    try:
        lc_parent = tracer.start_span("LangChainParent")
        otel_parent = tracer.start_span("ExplicitOtelParent")
        try:
            asyncio.run(run(otel_parent, lc_parent))
        finally:
            otel_parent.end()
            lc_parent.end()

        by_name = {s.name: s for s in exporter.get_finished_spans()}
        msg_span = by_name["AsyncMessages"]
        assert msg_span.context.trace_id == by_name["ExplicitOtelParent"].context.trace_id
        assert msg_span.parent is not None
        assert msg_span.parent.span_id == by_name["ExplicitOtelParent"].context.span_id
    finally:
        instrumentor.uninstrument()
        provider.shutdown()
