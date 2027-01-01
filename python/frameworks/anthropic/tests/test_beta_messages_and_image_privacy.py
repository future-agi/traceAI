import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import pytest
from fi_instrumentation.fi_types import SpanAttributes
from fi_instrumentation.instrumentation.config import REDACTED_VALUE, TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_anthropic import AnthropicInstrumentor
from traceai_anthropic._wrappers import _get_image_inputs


def _fake_message():
    return SimpleNamespace(
        id="msg_beta_1",
        model="claude-sonnet-4-6",
        role="assistant",
        content=[SimpleNamespace(type="text", text="ok")],
        stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=5, output_tokens=3),
        model_dump=lambda: {"id": "msg_beta_1", "content": [{"type": "text", "text": "ok"}]},
    )


def test_beta_messages_create_is_traced_and_uninstrumented():
    from anthropic.resources.beta.messages import Messages as BetaMessages

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    orig_create = BetaMessages.create
    instrumentor = AnthropicInstrumentor()
    try:
        # Stub underlying network call on BetaMessages.create before instrumenting
        BetaMessages.create = lambda self, *a, **kw: _fake_message()
        instrumentor.instrument(tracer_provider=provider)
        client = anthropic.Anthropic(api_key="test-key")
        resp = client.beta.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=16,
            messages=[{"role": "user", "content": "hi"}],
        )
        assert resp.id == "msg_beta_1"
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].attributes.get(SpanAttributes.GEN_AI_REQUEST_MODEL) == "claude-sonnet-4-6"
    finally:
        instrumentor.uninstrument()
        BetaMessages.create = orig_create


def test_async_beta_messages_create_is_traced():
    from anthropic.resources.beta.messages import AsyncMessages as AsyncBetaMessages

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    orig_create = AsyncBetaMessages.create
    instrumentor = AnthropicInstrumentor()

    async def fake_create(self, *a, **kw):
        return _fake_message()

    try:
        AsyncBetaMessages.create = fake_create
        instrumentor.instrument(tracer_provider=provider)

        async def run():
            client = anthropic.AsyncAnthropic(api_key="test-key")
            return await client.beta.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=16,
                messages=[{"role": "user", "content": "hi"}],
            )

        resp = asyncio.run(run())
        assert resp.id == "msg_beta_1"
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
    finally:
        instrumentor.uninstrument()
        AsyncBetaMessages.create = orig_create


def test_get_image_inputs_respects_hide_input_images_and_max_length():
    raw_b64 = "A" * 64
    small_b64 = "B" * 8

    # hide_input_images=True omits INPUT_IMAGES completely
    hidden = dict(_get_image_inputs([raw_b64], config=TraceConfig(hide_input_images=True)))
    assert SpanAttributes.INPUT_IMAGES not in hidden

    # hide_inputs=True omits INPUT_IMAGES completely
    hidden_inputs = dict(_get_image_inputs([raw_b64], config=TraceConfig(hide_inputs=True)))
    assert SpanAttributes.INPUT_IMAGES not in hidden_inputs

    # base64_image_max_length caps oversized raw base64 images while keeping small ones
    capped = dict(_get_image_inputs([raw_b64, small_b64], config=TraceConfig(base64_image_max_length=16)))
    imgs = json.loads(capped[SpanAttributes.INPUT_IMAGES])
    assert imgs == [REDACTED_VALUE, small_b64]

    # Without a limit no image data is recorded, with the marker that the core writes.
    without = dict(_get_image_inputs([raw_b64], config=TraceConfig(base64_image_max_length=0)))
    assert json.loads(without[SpanAttributes.INPUT_IMAGES]) == ["[image-redacted]"]


def test_content_attributes_respects_hide_input_images_and_max_length():
    from traceai_anthropic._wrappers import _content_attributes

    args = {
        "model": "claude-sonnet-4-6",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 64}},
                    {"type": "text", "text": "hi"},
                ],
            }
        ],
    }
    hidden = _content_attributes(args, config=TraceConfig(hide_input_images=True))
    assert SpanAttributes.INPUT_IMAGES not in hidden

    capped = _content_attributes(args, config=TraceConfig(base64_image_max_length=16))
    assert json.loads(capped[SpanAttributes.INPUT_IMAGES]) == [REDACTED_VALUE]
