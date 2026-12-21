'''Zero-optional-dependency unit tests for BaseMappedSpanExporter privacy policy.

These tests run unconditionally in the locked Poetry CI environment without
requiring pipecat-ai or httpx to be installed.
'''

import json
import os

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

from traceai_pipecat.exporters.base_exporter import BaseMappedSpanExporter

SAMPLE_IMAGE = "data:image/png;base64,UElQRUNBVC1QUklWQVRFLUlNQUdFLTcyZg=="
REMOTE_IMAGE = "https://images.invalid/private-sample.png"


class _MappedMemoryExporter(BaseMappedSpanExporter, InMemorySpanExporter):
    pass


class _FailingBaseMappedExporter(BaseMappedSpanExporter, InMemorySpanExporter):
    def _convert_attributes(self, attributes):
        raise RuntimeError("secret-payload-must-not-leak")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("FI_HIDE_") or key in (
            "FI_BASE64_IMAGE_MAX_LENGTH",
            "FI_PII_REDACTION",
        ):
            monkeypatch.delenv(key)


def _export_span(attrs, *, config=None, status=None, events=()):
    mapped = _MappedMemoryExporter(config=config)
    sibling = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(mapped))
    provider.add_span_processor(SimpleSpanProcessor(sibling))
    try:
        with provider.get_tracer("unit").start_as_current_span("llm") as span:
            for k, v in attrs.items():
                span.set_attribute(k, v)
            for name, ev_attrs in events:
                span.add_event(name, ev_attrs)
            if status is not None:
                span.set_status(status)
        return mapped.get_finished_spans()[0], sibling.get_finished_spans()[0]
    finally:
        provider.shutdown()


def test_transcript_direction_respects_input_and_output_policies():
    span_in, _ = _export_span(
        {"transcript": "user speech", "transcript.is_input": True, "text_output": "assistant reply"},
        config=TraceConfig(hide_inputs=True),
    )
    assert "transcript" not in span_in.attributes
    assert "input.value" not in span_in.attributes
    assert span_in.attributes["output.value"] == "assistant reply"

    span_out, _ = _export_span(
        {"transcript": "user speech", "transcript.is_input": True, "text_output": "assistant reply"},
        config=TraceConfig(hide_outputs=True),
    )
    assert span_out.attributes["input.value"] == "user speech"
    assert "text_output" not in span_out.attributes
    assert "output.value" not in span_out.attributes


def test_native_aliases_and_metadata_redacted_without_mutating_sibling():
    native_attrs = {
        "instructions": "secret system prompt",
        "session.instructions": "secret realtime instructions",
        "context_system_instruction": "secret gemini instruction",
        "tool.arguments": '{"secret": 1}',
        "tool.result": '{"answer": 2}',
        "metadata": json.dumps({
            "safe": "kept",
            "instructions": "nested secret",
            "output": "nested reply",
        }),
    }
    mapped_span, sibling_span = _export_span(
        native_attrs,
        config=TraceConfig(hide_inputs=True, hide_outputs=True),
    )
    for forbidden in (
        "instructions",
        "session.instructions",
        "context_system_instruction",
        "tool.arguments",
        "tool.result",
    ):
        assert forbidden not in mapped_span.attributes
    meta = json.loads(mapped_span.attributes["metadata"])
    assert meta == {"safe": "kept"}

    assert sibling_span.attributes["instructions"] == "secret system prompt"
    assert sibling_span.attributes["tool.result"] == '{"answer": 2}'


def test_hide_input_images_redacts_structured_blocks_and_drops_raw_input():
    content = [
        {"type": "text", "text": "describe image"},
        {"type": "image_url", "image_url": {"url": SAMPLE_IMAGE, "detail": "low"}},
        {"type": "image_url", "image_url": {"url": REMOTE_IMAGE}},
        {"inline_data": {"mime_type": "audio/pcm", "data": "audio-kept"}},
    ]
    payload = json.dumps([{"role": "user", "content": content}])
    mapped_span, _ = _export_span(
        {"input": payload, "raw.input": payload},
        config=TraceConfig(hide_input_images=True),
    )
    if "raw.input" in mapped_span.attributes:
        assert "__REDACTED__" in mapped_span.attributes["raw.input"]
    input_val = mapped_span.attributes["input.value"]
    assert input_val == "__REDACTED__" or "describe image" in input_val
    assert "describe image" in mapped_span.attributes["input"]
    assert "audio-kept" in mapped_span.attributes["input"]
    exported_repr = repr(dict(mapped_span.attributes))
    assert SAMPLE_IMAGE not in exported_repr
    assert REMOTE_IMAGE not in exported_repr


def test_hide_invocation_parameters_strips_native_prefixes_and_keeps_model():
    mapped_span, _ = _export_span(
        {
            "gen_ai.request.model": "gpt-4o-mini",
            "gen_ai.request.temperature": 0.7,
            "settings.temperature": 0.7,
            "param.top_p": 0.9,
            "extra.custom": "drop-me",
            "session.temperature": 0.7,
            "session.instructions": "keep-instructions",
        },
        config=TraceConfig(hide_llm_invocation_parameters=True),
    )
    assert mapped_span.attributes["gen_ai.request.model"] == "gpt-4o-mini"
    assert mapped_span.attributes["session.instructions"] == "keep-instructions"
    for dropped in (
        "gen_ai.request.temperature",
        "settings.temperature",
        "param.top_p",
        "extra.custom",
        "session.temperature",
    ):
        assert dropped not in mapped_span.attributes


def test_hide_error_details_strips_messages_and_preserves_error_type(monkeypatch):
    monkeypatch.setenv("FI_HIDE_ERROR_DETAILS", "true")
    mapped_span, _ = _export_span(
        {
            "error.type": "ValueError",
            "error.message": "sensitive error text",
            "exception.message": "sensitive exception text",
            "exception.stacktrace": "Traceback ...",
        },
        config=TraceConfig(),
        status=Status(StatusCode.ERROR, "sensitive status description"),
        events=[
            (
                "exception",
                {
                    "exception.type": "ValueError",
                    "exception.message": "event secret",
                    "exception.stacktrace": "stack secret",
                },
            )
        ],
    )
    assert mapped_span.status.status_code == StatusCode.ERROR
    assert not mapped_span.status.description
    assert mapped_span.attributes["error.type"] == "ValueError"
    assert "error.message" not in mapped_span.attributes
    assert "exception.message" not in mapped_span.attributes
    assert "exception.stacktrace" not in mapped_span.attributes
    ev_attrs = mapped_span.events[0].attributes
    assert ev_attrs["exception.type"] == "ValueError"
    assert "exception.message" not in ev_attrs
    assert "exception.stacktrace" not in ev_attrs


def test_export_fails_closed_when_conversion_raises():
    exporter = _FailingBaseMappedExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        with provider.get_tracer("unit").start_as_current_span("llm") as span:
            span.set_attribute("input", "must-not-export")
        assert exporter.get_finished_spans() == ()
    finally:
        provider.shutdown()
