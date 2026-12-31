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


PHONE = "+1 415-555-0132"
MEASURED = {
    "lk.llm_metrics": '{"timestamp":1735689600.6648784,"ttft":0.029933639999853767,"request_id":"chatcmpl-1"}',
    "lk.tts_metrics": '{"timestamp":1735689601.7800033,"ttfb":0.0005248200000096404,"label":"tts"}',
    "lk.stt.events": '[{"received_at": 1735689602.0995362, "type": "final_transcript", "transcript_length": 26}]',
    "lk.session_usage": json.dumps([{"provider": "10.20.30.40:8080", "input_tokens": 1234567890123}]),
}


def _pii_spans(exporter: Any, tracer_provider: Any, scope: str = "livekit-agents") -> Any:
    tracer_provider.get_tracer(scope).start_span("llm_request", attributes={
        **MEASURED, "gen_ai.request.model": "m", "lk.transcription_delay": 0.5123456789012345,
        "lk.agent_label": "agent for " + PHONE, "lk.pii.sip.phoneNumber": PHONE,
        "metadata": json.dumps({"customer": 4155550132, "note": "call " + PHONE}),
        "input.value": json.dumps({"phone": 4155550132}),
    }).end()
    span, = exporter.get_finished_spans()
    return span


def _check_pii(attributes: Any) -> None:
    metadata = json.loads(attributes["metadata"])
    for key in ("lk.llm_metrics", "lk.tts_metrics", "lk.stt.events"):
        assert attributes[key] == MEASURED[key]
    for copy in ("lk.llm_metrics", "lk.tts_metrics"):
        assert metadata[copy] == MEASURED[copy]
    assert metadata["lk.transcription_delay"] == 0.5123456789012345
    assert metadata["customer"] == "<PHONE_NUMBER>"
    assert "4155550132" not in str(attributes) and "555-0132" not in str(attributes)


@pytest.mark.parametrize("source", ["register", "environment"])
def test_the_pii_setting_redacts_text_and_keeps_measurements(monkeypatch, source):
    if source == "environment":
        monkeypatch.setenv("FI_PII_REDACTION", "true")
    exporter = _Exporter(config=TraceConfig(pii_redaction=True) if source == "register" else None)
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    attributes = _pii_spans(exporter, provider).attributes
    _check_pii(attributes)
    # Text inside a measurement is still redacted.
    assert json.loads(attributes["lk.session_usage"]) == [
        {"provider": "<IP_ADDRESS>:8080", "input_tokens": 1234567890123}]


def test_automatic_instrumentation_keeps_text_and_measurements(monkeypatch):
    manager = pytest.importorskip("fi_instrumentation.auto._manager")
    _registry = pytest.importorskip("fi_instrumentation.auto._registry")
    import traceai_livekit

    config = TraceConfig(pii_redaction=True, hide_input_images=True)
    exporter = InMemorySpanExporter()
    route = manager._ResourceOverlayProcessor(SimpleSpanProcessor(exporter), config=config)
    if not hasattr(route, "settings_for"):
        pytest.skip("this core release does not ask the package")
    route.scopes += ("livekit-agents",)
    provider = TracerProvider()
    provider.add_span_processor(route)
    monkeypatch.setitem(manager._state.overlays, provider, route)
    monkeypatch.setattr(traceai_livekit, "flush_on_job_shutdown", lambda provider: None)
    _registry._exporter_mapping(traceai_livekit, provider, config)
    attributes = _pii_spans(exporter, provider).attributes
    _check_pii(attributes)
    assert attributes["input.value"] != "__REDACTED__"


def test_automatic_instrumentation_hides_a_known_secret_with_a_provider_key_in_it(monkeypatch):
    manager = pytest.importorskip("fi_instrumentation.auto._manager")
    _registry = pytest.importorskip("fi_instrumentation.auto._registry")
    keys = pytest.importorskip("fi_instrumentation.instrumentation._configured_keys")
    import traceai_livekit
    from fi_instrumentation.instrumentation import pii_redaction

    key = "q7Wx9" + "Lm2Vb4Nc6Rt8Yz1"
    monkeypatch.setattr(keys, "_keys", ())
    monkeypatch.setattr(keys, "_pattern", None)
    monkeypatch.setenv("MISTRAL_API_KEY", key)
    monkeypatch.setenv("SHOP_SECRET", f"{key}:wJalrXUtnFEMI")
    keys.remember_configured_keys()
    # What init() does.
    monkeypatch.setattr(pii_redaction, "_check_first", manager._check_text)
    manager._privacy.seed_known_secrets(None, None)
    config, exporter = TraceConfig(), InMemorySpanExporter()
    route = manager._ResourceOverlayProcessor(SimpleSpanProcessor(exporter), config=config)
    route.scopes += ("livekit-agents",)
    provider = TracerProvider()
    provider.add_span_processor(route)
    monkeypatch.setitem(manager._state.overlays, provider, route)
    monkeypatch.setattr(traceai_livekit, "flush_on_job_shutdown", lambda provider: None)
    _registry._exporter_mapping(traceai_livekit, provider, config)
    provider.get_tracer("livekit-agents").start_span(
        "llm_request", attributes={"gen_ai.request.model": "m", "input.value": f"my login is {key}:wJalrXUtnFEMI"}).end()
    (span,) = exporter.get_finished_spans()
    assert "wJalrXUtnFEMI" not in str(dict(span.attributes))


def test_a_measurement_that_is_not_json_is_redacted_as_text():
    settings = _Exporter(config=TraceConfig(pii_redaction=True))._content_policy
    cut = '{"label": "' + PHONE
    mapped = settings.convert({"lk.llm_metrics": cut, "lk.note": PHONE, "metadata": cut}, dict)
    assert PHONE not in str(mapped) and "<PHONE_NUMBER>" in mapped["lk.llm_metrics"]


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
