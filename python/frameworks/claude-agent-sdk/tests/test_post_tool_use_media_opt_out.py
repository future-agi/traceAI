"""Unit tests for tool.output inline media omission and legacy opt-out."""

import asyncio
import base64
import random

import pytest
from fi_instrumentation import FITracer, TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_claude_agent_sdk import _hooks


def test_post_tool_use_inline_media_omission_and_legacy_opt_out(monkeypatch):
    recorded_default = {}
    recorded_opt_out = {}

    class _DummySpan:
        def __init__(self, store):
            self.store = store

        def set_attribute(self, key, value):
            self.store[key] = value

        def set_status(self, *args, **kwargs):
            pass

        def end(self, *args, **kwargs):
            pass

    payload = {
        "tool_name": "screenshot",
        "tool_response": {
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": "iVBORw0KGgo=",
                    },
                }
            ]
        },
    }

    hook = _hooks.create_post_tool_use_hook(None)

    monkeypatch.delenv("TRACEAI_CLAUDE_AGENT_KEEP_INLINE_TOOL_MEDIA", raising=False)
    _hooks._active_tool_spans["tu-default"] = (_DummySpan(recorded_default), 0.0, None)
    asyncio.run(hook(payload, "tu-default", None))
    assert "[omitted]" in recorded_default["claude_agent.tool.output"]
    assert "iVBORw0KGgo=" not in recorded_default["claude_agent.tool.output"]

    monkeypatch.setenv("TRACEAI_CLAUDE_AGENT_KEEP_INLINE_TOOL_MEDIA", "true")
    _hooks._active_tool_spans["tu-optout"] = (_DummySpan(recorded_opt_out), 0.0, None)
    asyncio.run(hook(payload, "tu-optout", None))
    assert "iVBORw0KGgo=" in recorded_opt_out["claude_agent.tool.output"]


@pytest.mark.parametrize("length", [100, 3_000, 200_000, 2_000_000])
@pytest.mark.parametrize("limit", [0, 10_000_000])
def test_the_text_next_to_a_kept_picture_stays(monkeypatch, length, limit):
    monkeypatch.setenv("TRACEAI_CLAUDE_AGENT_KEEP_INLINE_TOOL_MEDIA", "true")
    picture = "iVBORw0KGgo" + base64.b64encode(random.Random(1).randbytes(length)).decode()
    source = {"type": "base64", "media_type": "image/png", "data": picture}
    response = [{"type": "text", "text": "Two people in room 7"}, {"type": "image", "source": source}]
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    config = TraceConfig(base64_image_max_length=limit)
    span = FITracer(provider.get_tracer("test"), config=config).start_span("tool")
    _hooks._active_tool_spans["tu-1"] = (span, 0.0, None)
    hook = _hooks.create_post_tool_use_hook(None, config)
    asyncio.run(hook({"tool_name": "camera", "tool_response": response}, "tu-1", None))
    (span,) = exporter.get_finished_spans()
    output = span.attributes["claude_agent.tool.output"]
    assert "Two people in room 7" in output
    assert (picture[:50] in output) == (limit > 0)
    assert len(output) <= 5_000
