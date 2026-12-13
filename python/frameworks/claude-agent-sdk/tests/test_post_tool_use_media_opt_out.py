"""Unit tests for tool.output inline media omission and legacy opt-out."""

import asyncio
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
