"""The Future AGI content settings apply to the spans LiveKit writes."""

import json
from typing import Any, Dict

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

from traceai_livekit.exporters.base_exporter import BaseMappedSpanExporter

SAID = "caller-said-this"
REPLIED = "agent-replied-this"
FAILED = "failed-because-of-this"

# One span per LiveKit operation, with the attributes livekit-agents 1.9 writes.
SPANS: Dict[str, Dict[str, Any]] = {
    "agent_turn": {
        "lk.pii.user_input": SAID, "lk.pii.instructions": SAID, "lk.pii.response.text": REPLIED,
    },
    "llm_node": {
        "lk.pii.chat_ctx": json.dumps({"items": [SAID]}), "lk.pii.response.text": REPLIED,
        "lk.pii.response.function_calls": json.dumps([{"arguments": REPLIED}]),
    },
    "llm_request": {
        "gen_ai.request.model": "gpt-4o-mini", "gen_ai.usage.input_tokens": 12,
        "gen_ai.input.messages": json.dumps([{"content": SAID}]),
        "gen_ai.system_instructions": SAID,
        "gen_ai.output.messages": json.dumps([{"content": REPLIED}]),
    },
    "function_tool": {
        "lk.function_tool.name": "lookup", "lk.pii.function_tool.arguments": SAID,
        "gen_ai.tool.call.arguments": SAID, "lk.pii.function_tool.output": REPLIED,
        "gen_ai.tool.call.result": REPLIED,
    },
    "rpc": {
        "rpc.method": "lookup", "lk.rpc.request_id": "r-1",
        "lk.pii.rpc.payload": SAID, "lk.pii.rpc.response": REPLIED,
    },
    "session": {"lk.pii.sip.phoneNumber": SAID, "lk.pii.room_name": "room-1"},
    "tts_node": {"lk.input_text": SAID},
}


class _Exporter(BaseMappedSpanExporter, InMemorySpanExporter):
    pass


def _export(config: TraceConfig) -> Dict[str, Any]:
    exporter: SpanExporter = _Exporter(config=config)
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("livekit-agents")
    for name, attributes in SPANS.items():
        with tracer.start_as_current_span(name, attributes=attributes) as span:
            if name == "llm_request":
                span.add_event("gen_ai.user.message", {"content": SAID})
                span.add_event("gen_ai.choice", {"content": REPLIED})
            if name == "function_tool":
                span.record_exception(ValueError(FAILED))
                span.set_attribute("lk.pii.error", FAILED)
                span.set_status(Status(StatusCode.ERROR, FAILED))
    return {span.name: span for span in exporter.get_finished_spans()}


def _text(spans: Dict[str, Any]) -> str:
    return "".join(span.to_json() for span in spans.values())


def test_content_is_exported_without_settings():
    text = _text(_export(TraceConfig()))
    assert SAID in text and REPLIED in text and FAILED in text


@pytest.mark.parametrize("setting", ["hide_inputs", "hide_input_messages", "hide_input_text"])
def test_input_settings_hide_what_the_caller_said(setting):
    text = _text(_export(TraceConfig(**{setting: True}, hide_error_details=False)))
    assert SAID not in text
    assert REPLIED in text and FAILED in text


@pytest.mark.parametrize("setting", ["hide_outputs", "hide_output_messages", "hide_output_text"])
def test_output_settings_hide_what_the_agent_replied(setting):
    text = _text(_export(TraceConfig(**{setting: True}, hide_error_details=False)))
    assert REPLIED not in text
    assert SAID in text and FAILED in text


def test_error_details_are_hidden_and_the_error_is_kept():
    span = _export(TraceConfig(hide_error_details=True))["function_tool"]
    assert FAILED not in span.to_json()
    assert span.status.status_code is StatusCode.ERROR
    assert span.events[0].attributes["exception.type"] == "ValueError"


def test_a_users_transcript_is_hidden_by_either_side():
    for config in (TraceConfig(hide_inputs=True), TraceConfig(hide_outputs=True)):
        mapped = _Exporter(config=config)._content_policy.convert(
            {"lk.pii.user_transcript": SAID, "lk.transcript_confidence": 0.9}, dict
        )
        assert mapped == {"lk.transcript_confidence": 0.9}


def test_the_image_setting_removes_images_and_keeps_text():
    messages = [{"role": "user", "parts": [
        {"type": "text", "content": SAID},
        {"type": "uri", "modality": "image", "uri": "https://example.com/private.png"},
    ]}]
    items = {"items": [{"content": [SAID, {"type": "image_content", "image": "private.png"}]}]}
    exporter = _Exporter(config=TraceConfig(hide_input_images=True))
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("livekit-agents")
    tracer.start_span("llm_request", attributes={
        "gen_ai.request.model": "m", "gen_ai.input.messages": json.dumps(messages)}).end()
    tracer.start_span("llm_node", attributes={"lk.pii.chat_ctx": json.dumps(items)}).end()
    tracer.start_span("llm_node", attributes={"lk.pii.chat_ctx": "not a message list"}).end()
    request, node, unreadable = exporter.get_finished_spans()
    for span in (request, node):
        assert "private.png" not in span.to_json()
    assert SAID in request.attributes["gen_ai.input.messages"]
    assert SAID in node.attributes["input.value"]
    assert "not a message list" not in unreadable.to_json()


def test_several_configurations_all_apply():
    text = _text(_export((TraceConfig(hide_inputs=True), TraceConfig(hide_outputs=True))))
    assert SAID not in text and REPLIED not in text


@pytest.mark.parametrize("source", ["agent", "environment"])
def test_automatic_instrumentation_applies_its_settings(monkeypatch, source):
    import inspect

    import traceai_livekit

    _registry = pytest.importorskip("fi_instrumentation.auto._registry")

    if "config=(" not in inspect.getsource(_registry._livekit_route_mapper):
        pytest.skip("this core release does not pass its settings on")
    agent = TraceConfig(hide_inputs=True, hide_outputs=True) if source == "agent" else TraceConfig()
    if source == "environment":
        monkeypatch.setenv("FI_HIDE_INPUTS", "true")
        monkeypatch.setenv("FI_HIDE_OUTPUTS", "true")
    mapper = _registry._livekit_route_mapper(traceai_livekit, agent)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    for name, attributes in SPANS.items():
        provider.get_tracer("livekit-agents").start_span(name, attributes=attributes).end()
    text = "".join(mapper(span).to_json() for span in exporter.get_finished_spans())
    assert SAID not in text and REPLIED not in text


def test_a_new_livekit_content_attribute_is_hidden():
    policy = _Exporter(config=TraceConfig(hide_inputs=True))._content_policy
    assert policy.convert({"lk.pii.added_later": SAID, "lk.pii.room_name": "r"}, dict) == {
        "lk.pii.room_name": "r"
    }


def test_kinds_names_and_usage_survive_hidden_content():
    shown = _export(TraceConfig())
    hidden = _export(TraceConfig(hide_inputs=True, hide_outputs=True))
    for name, span in shown.items():
        for key in ("gen_ai.span.kind", "gen_ai.tool.name", "gen_ai.request.model",
                    "gen_ai.usage.input_tokens", "gen_ai.conversation.id"):
            assert hidden[name].attributes.get(key) == span.attributes.get(key), (name, key)


def test_a_span_that_cannot_be_mapped_is_not_sent_raw_while_content_is_hidden(monkeypatch):
    def fail(self, span):
        raise RuntimeError("cannot copy")

    monkeypatch.setattr(BaseMappedSpanExporter, "_mapped_copy", fail)
    assert set(_export(TraceConfig())) == set(SPANS)
    assert _export(TraceConfig(hide_inputs=True)) == {}
