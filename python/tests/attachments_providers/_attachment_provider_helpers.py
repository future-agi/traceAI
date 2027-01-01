"""Loopback harness for provider attachment tests: synthetic data only.

- ``f01``: a TLS loopback F01 attachment server (sessions, uploads, content,
  complete). It records every request and uploaded payload.
- ``provider``: a plain-HTTP loopback that answers like the OpenAI, Anthropic
  and Groq APIs (JSON and SSE), so the REAL installed SDKs run end to end.
- ``spans``: an OpenTelemetry provider with an in-memory exporter.
"""

import base64
import io
import json
import os
import ssl
import struct
import subprocess
import sys
import threading
import uuid
import wave
import zlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

pytest.importorskip("fi_instrumentation.attachments.media_capture")

from fi_instrumentation.attachments import AttachmentConfig, AttachmentManager  # noqa: E402
from fi_instrumentation.attachments.protocol import HTTPTransport  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402


def png(width=2, height=2, seed=0) -> bytes:
    """A small valid PNG; ``seed`` changes the pixels so payloads are distinguishable."""
    raw = b"".join(b"\x00" + bytes((seed + x + y) % 256 for x in range(width * 3)) for y in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def wav(frames=800, seed=0) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(8000)
        writer.writeframes(bytes((seed + i) % 256 for i in range(frames * 2)))
    return buffer.getvalue()


PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def expiry(seconds=600):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


class F01:
    def __init__(self, server, thread, cert, state):
        self.server, self.thread, self.cert, self.state = server, thread, cert, state

    @property
    def endpoint(self):
        return "https://localhost:%d" % self.server.server_port

    def transport(self):
        return HTTPTransport(self.endpoint, {"X-API-Key": "SYNTHETIC_KEY", "X-Secret-Key": "SYNTHETIC_SECRET"},
                             ssl_context=ssl.create_default_context(cafile=str(self.cert)))

    def manager(self, **config):
        manager = AttachmentManager(config=AttachmentConfig(enabled=True, **config), project_name="synthetic",
                                    transport=self.transport())
        assert manager.ready(5), manager.status()
        return manager

    @property
    def uploads(self):
        """Initialize bodies (POST .../uploads) in arrival order."""
        return [body for path, body in self.state["requests"] if path.endswith("/uploads")]

    @property
    def payloads(self):
        return list(self.state["payloads"])

    def after_bootstrap(self):
        return [path for path, _ in self.state["requests"] if not path.endswith("attachment-sessions")]


# ------------------------------------------------------------------ provider
def _sse(events):
    return "".join("event: %s\ndata: %s\n\n" % (event.get("type", "message"), json.dumps(event))
                   for event in events).encode()


class ProviderState:
    def __init__(self):
        self.requests = []
        self.speech = wav(seed=7)
        self.image = png(seed=9)
        self.speech_chunk = 256


def _chat(body):
    if body.get("stream"):
        chunks = [{"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "m",
                   "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": None}]},
                  {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "m",
                   "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
        return "text/event-stream", "".join("data: %s\n\n" % json.dumps(c) for c in chunks).encode() + b"data: [DONE]\n\n"
    return "application/json", json.dumps({
        "id": "c1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode()


def _response(state, body, status="completed"):
    output = [{"type": "message", "id": "m1", "status": "completed", "role": "assistant",
               "content": [{"type": "output_text", "text": "ok", "annotations": []}]}]
    if body.get("tools") and any(t.get("type") == "image_generation" for t in body["tools"]):
        output.append({"type": "image_generation_call", "id": "ig1", "status": "completed",
                       "result": b64(state.image)})
    return {"id": "r1", "object": "response", "created_at": 1, "model": "m", "status": status, "output": output,
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "error": None,
            "incomplete_details": None, "instructions": None, "metadata": {}, "temperature": 1.0, "top_p": 1.0,
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
                      "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 0}}}


def _responses(state, body):
    if body.get("stream"):
        final = _response(state, body)
        created = dict(final, status="in_progress", output=[])
        events = [{"type": "response.created", "sequence_number": 0, "response": created}]
        if any(item["type"] == "image_generation_call" for item in final["output"]):
            events.append({"type": "response.image_generation_call.partial_image", "sequence_number": 1,
                           "item_id": "ig1", "output_index": 1, "partial_image_index": 0,
                           "partial_image_b64": b64(png(seed=3))})
        events.append({"type": "response.completed", "sequence_number": 2, "response": final})
        return "text/event-stream", _sse(events)
    return "application/json", json.dumps(_response(state, body)).encode()


def _anthropic(body):
    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": body.get("model", "m"),
               "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "stop_sequence": None,
               "usage": {"input_tokens": 1, "output_tokens": 1}}
    if body.get("stream"):
        events = [{"type": "message_start", "message": dict(message, content=[])},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}},
                  {"type": "content_block_stop", "index": 0},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                   "usage": {"output_tokens": 1}},
                  {"type": "message_stop"}]
        return "text/event-stream", _sse(events)
    return "application/json", json.dumps(message).encode()


def refs(span):
    raw = (span.attributes or {}).get("fi.attachment.refs")
    return json.loads(raw) if raw else []


def wait_uploads(f01, count, timeout=10.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if len(f01.payloads) >= count:
            return
        time.sleep(0.02)


def flush(manager):
    result = manager.flush(10)
    assert result.unfinished == 0, result
