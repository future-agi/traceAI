"""Cross-SDK conformance tests for session, conversation, user, tags, and metadata attributes."""

from __future__ import annotations

import json
from pathlib import Path

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import (
    FITracer,
    TraceConfig,
    using_attributes,
)

FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / "spec"
    / "fixtures"
    / "context_tags_conformance.json"
)


def _assert_canonical_attributes(attrs: dict, expected: dict) -> None:
    assert attrs["session.id"] == expected["session.id"]
    assert attrs["gen_ai.conversation.id"] == expected["gen_ai.conversation.id"]
    assert attrs["user.id"] == expected["user.id"]

    raw_tags = attrs["tag.tags"]
    if isinstance(raw_tags, str):
        parsed_tags = json.loads(raw_tags)
    else:
        parsed_tags = list(raw_tags)
    assert parsed_tags == expected["tag.tags_parsed"]

    raw_meta = attrs["metadata"]
    parsed_meta = json.loads(raw_meta) if isinstance(raw_meta, str) else dict(raw_meta)
    assert parsed_meta == expected["metadata_parsed"]


def test_python_openai_and_anthropic_spans_match_cross_sdk_conformance_fixture():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    inp = fixture["input"]
    expected = fixture["expected_attributes"]

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("cross-sdk-conformance"), config=TraceConfig())

    with using_attributes(
        session_id=inp["session_id"],
        user_id=inp["user_id"],
        tags=inp["tags"],
        metadata=inp["metadata"],
    ):
        with tracer.start_as_current_span(
            "openai.chat.completions.create",
            attributes={"gen_ai.system": "openai", "gen_ai.operation.name": "chat"},
        ):
            pass
        with tracer.start_as_current_span(
            "anthropic.messages.create",
            attributes={"gen_ai.system": "anthropic", "gen_ai.operation.name": "chat"},
        ):
            pass

    spans = exporter.get_finished_spans()
    assert len(spans) == 2
    by_name = {s.name: s for s in spans}
    _assert_canonical_attributes(dict(by_name["openai.chat.completions.create"].attributes), expected)
    _assert_canonical_attributes(dict(by_name["anthropic.messages.create"].attributes), expected)


def test_python_preserves_phone_shaped_correlation_ids_when_pii_redaction_enabled():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(
        provider.get_tracer("cross-sdk-pii-conformance"),
        config=TraceConfig(pii_redaction=True),
    )

    phone_session_id = "session-415-555-0199"
    phone_user_id = "415-555-0142"
    with using_attributes(
        session_id=phone_session_id,
        user_id=phone_user_id,
        tags=["tier-1", "pii-check"],
    ):
        with tracer.start_as_current_span(
            "openai.chat.completions.create",
            attributes={"input.value": "call me at 415-555-0199"},
        ):
            pass

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    attrs = dict(spans[0].attributes)
    assert attrs["session.id"] == phone_session_id
    assert attrs["gen_ai.conversation.id"] == phone_session_id
    assert attrs["user.id"] == phone_user_id
    assert attrs["input.value"] == "call me at <PHONE_NUMBER>"
