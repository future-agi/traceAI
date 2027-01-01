"""Privacy settings given in code hold whoever made the tracer provider and whichever call gives them.

``init(trace_config=...)`` hides as ``init(config=...)`` does. A later call adds what it hides and never shows more.
Where settings cannot hold, one warning says so.
"""

import copy
import dataclasses
import gc
import json
import logging
import os
import pickle
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import FITracer, TraceConfig, register
from fi_instrumentation.auto import ConfigError, _bootstrap, _manager
from fi_instrumentation.instrumentation import config as config_module
from fi_instrumentation.instrumentation._export_settings import apply_settings
from fi_instrumentation.instrumentation.config import given_settings, stricter
from test_auto_manager import AI_SCOPE, FutureAGIExporter, _future_agi_text
from test_auto_manager import fresh_state as _fresh_state

fresh_state = _fresh_state

QUESTION, ANSWER, MAIL = "umbrella", "raincoat", "joe@shop.example"
HIDE_INPUTS, HIDE_OUTPUTS = {"hide_inputs": True}, {"hide_outputs": True}


class OnlyMask:
    """Settings of an application's own class."""

    def __init__(self, hidden="input."):
        self.hidden = hidden

    def mask(self, key, value):
        return None if key.startswith(self.hidden) else value() if callable(value) else value


@pytest.fixture
def start(fresh_state, monkeypatch):
    """Sets up a provider as an application does, and returns the exporter that stands for Future AGI and ``init``'s arguments."""
    monkeypatch.setenv("FI_API_KEY", "key-1")
    monkeypatch.setenv("FI_SECRET_KEY", "secret-1")
    for name in [name for name in os.environ if name.startswith(("FI_HIDE_", "FI_PII", "FI_BASE64"))]:
        monkeypatch.delenv(name)

    def setup(provider):
        exporter = FutureAGIExporter()
        if provider == "register":
            register(span_exporter=exporter, batch=False, verbose=False, set_global_tracer_provider=True)
            return exporter, {}
        if provider == "own":
            trace_api.set_tracer_provider(TracerProvider())
        return exporter, {"span_exporter": exporter, "batch": False}

    return setup


def _spans():
    """A span of the application, one a library writes with plain OpenTelemetry and one of an integration."""
    import fakeailib

    provider = trace_api.get_tracer_provider()
    content = {"input.value": f"{QUESTION} {MAIL}", "output.value": ANSWER}
    with FITracer(provider.get_tracer(AI_SCOPE)).start_as_current_span("own", attributes=content):
        pass
    with provider.get_tracer("some.library").start_as_current_span("library") as span:
        span.set_attributes({"gen_ai.span.kind": "LLM", **content})
    fakeailib.complete(f"{QUESTION} {MAIL}")


def _readable(exporter, count=3):
    """What can be read in everything that was sent since the last call, and all ``count`` spans have to arrive."""
    assert len(exporter.get_finished_spans()) == count
    text = _future_agi_text(exporter)
    exporter._memory.clear()
    return {name for name, word in (("inputs", QUESTION), ("outputs", ANSWER), ("mail", MAIL)) if word in text}


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and "Overriding" not in r.getMessage()]


@pytest.mark.parametrize("provider", ["none", "own", "register"])
@pytest.mark.parametrize("settings, readable", [
    ({}, {"inputs", "outputs", "mail"}),
    ({"config": TraceConfig(hide_inputs=True)}, {"outputs"}),
    ({"trace_config": TraceConfig(hide_inputs=True)}, {"outputs"}),
    ({"trace_config": HIDE_INPUTS}, {"outputs"}),
    ({"trace_config": {"pii_redaction": True}}, {"inputs", "outputs"}),
    ({"config": HIDE_INPUTS, "trace_config": HIDE_OUTPUTS}, set()),
    ({"config": HIDE_INPUTS, "trace_config": {"hide_inputs": False}}, {"outputs"}),
    ({"config": {"hide_inputs": False}, "trace_config": HIDE_INPUTS}, {"outputs"}),
    ({"config": OnlyMask(), "trace_config": HIDE_OUTPUTS}, set()),
    ({"config": HIDE_OUTPUTS, "trace_config": OnlyMask()}, set()),
], ids=["none", "config", "trace_config", "dict", "pii", "both", "both, one off", "both, other off", "own class", "own class last"])
def test_settings_given_to_init_hold_whoever_made_the_provider(start, caplog, provider, settings, readable):
    exporter, arguments = start(provider)
    _manager.init(**arguments, **settings)
    _spans()
    assert _readable(exporter) == readable
    assert _warnings(caplog) == []


@pytest.mark.parametrize("provider", ["none", "own", "register"])
@pytest.mark.parametrize("name", ["config", "trace_config", "config_file"])
def test_settings_of_a_later_init_hold_as_well(start, caplog, tmp_path, provider, name):
    exporter, arguments = start(provider)
    _manager.init(**arguments, config=HIDE_OUTPUTS)
    _spans()
    assert _readable(exporter) == {"inputs", "mail"}
    (tmp_path / "later.toml").write_text("hide_inputs = true\n")
    given = {name: str(tmp_path / "later.toml") if name == "config_file" else HIDE_INPUTS}
    # Another call with the same settings changes nothing more.
    assert _manager.init(**given) is _manager.init(**given) is _manager._state.provider
    _spans()
    assert _readable(exporter) == set()
    assert _warnings(caplog) == []


def test_settings_of_auto_instrument_and_init_hold_in_any_order(start, caplog):
    exporter, arguments = start("register")
    _manager.auto_instrument(config={"hide_input_images": True})
    _spans()
    assert "outputs" in _readable(exporter)
    _manager.init(trace_config={"pii_redaction": True})
    assert _manager._state.trace_config.pii_redaction
    _manager.auto_instrument(config=HIDE_OUTPUTS)
    _spans()
    assert "outputs" not in _readable(exporter)
    _manager.init(config=HIDE_INPUTS)
    _spans()
    assert _readable(exporter) == set()
    assert _warnings(caplog) == []


def test_a_later_call_cannot_show_what_is_hidden_and_says_so_once(start, caplog):
    exporter, arguments = start("none")
    _manager.init(**arguments, config=HIDE_INPUTS)
    # A setting that is not named asks for nothing.
    _manager.init(config=TraceConfig(pii_redaction=True))
    assert _warnings(caplog) == []
    for _ in range(3):
        _manager.init(config=TraceConfig(hide_inputs=False))
    _spans()
    assert _readable(exporter) == {"outputs"}
    assert _warnings(caplog) == ["traceAI: tracing had started with hide_inputs on; a later call cannot turn it off"]


@pytest.mark.parametrize("given", [{"trace_config": {"hide_input": True}}, {"config": 1}, {"config_file": "missing.toml"}])
def test_a_later_call_with_unusable_settings_does_not_fail(start, caplog, given):
    exporter, arguments = start("none")
    provider = _manager.init(**arguments, config=HIDE_INPUTS)
    assert _manager.init(**given) is provider
    _spans()
    assert _readable(exporter) == {"outputs"}
    warning, = _warnings(caplog)
    assert "the privacy settings of a later call are not used" in warning


@pytest.mark.parametrize("provider", ["none", "own", "register"])
def test_unusable_trace_config_in_the_first_init_is_an_error(start, provider):
    _, arguments = start(provider)
    with pytest.raises(ConfigError, match="trace_config has no setting hide_input;"):
        _manager.init(**arguments, trace_config={"hide_input": True})


def test_a_later_call_while_tracing_is_off_does_nothing(fresh_state, caplog):
    assert _manager.init() is None
    assert _manager.init(config=HIDE_INPUTS) is None
    assert "tracing is off" in _warnings(caplog)[0] and len(_warnings(caplog)) == 1


@pytest.mark.parametrize("provider", ["none", "own", "register"])
def test_trace_config_adds_to_the_settings_file_and_config_replaces_them(start, caplog, tmp_path, provider):
    (tmp_path / "futureagi.toml").write_text("hide_outputs = true\n")
    exporter, arguments = start(provider)
    _manager.init(**arguments, trace_config=HIDE_INPUTS)
    _spans()
    assert _readable(exporter) == set()
    assert _warnings(caplog) == []


@pytest.mark.parametrize("config, trace_config, readable, warned", [
    (HIDE_INPUTS, None, {"outputs"}, True),
    ({"hide_outputs": False}, None, {"inputs", "outputs", "mail"}, False),
    (HIDE_OUTPUTS, None, {"inputs", "mail"}, False),
    (HIDE_INPUTS, HIDE_OUTPUTS, set(), False),
])
def test_a_setting_of_the_file_that_config_replaces_is_named(start, caplog, tmp_path, config, trace_config, readable, warned):
    (tmp_path / "futureagi.toml").write_text("hide_outputs = true\nhide_output_text = 1\n")
    exporter, arguments = start("own")
    _manager.init(**arguments, config=config, trace_config=trace_config)
    _spans()
    # As before: config= given in code replaces the settings of the file.
    assert _readable(exporter) == readable
    if config == {"hide_outputs": False}:
        # The other setting of the file is not named, and it is lost.
        assert "hide_output_text is on in" in _warnings(caplog)[0]
    elif warned:
        warning, = _warnings(caplog)
        assert "hide_outputs, hide_output_text is on in" in warning and "futureagi.toml" in warning
    else:
        assert _warnings(caplog) == []


def test_settings_of_the_environment_still_hold_next_to_trace_config(start, monkeypatch):
    monkeypatch.setenv("FI_HIDE_OUTPUTS", "true")
    exporter, arguments = start("own")
    _manager.init(**arguments, trace_config={"hide_inputs": True, "hide_outputs": False})
    _spans()
    assert _readable(exporter) == set()


def test_trace_config_holds_for_the_omega_destination(start):
    start("none")
    _manager.init(destination="omega", omega_endpoint="http://127.0.0.1:9", omega_token="token-1", batch=False,
                  trace_config={"hide_inputs": True, "pii_redaction": True})
    route, = _manager._state.overlays.values()
    exporter = InMemorySpanExporter()
    route._delegate = SimpleSpanProcessor(exporter)
    _spans()
    assert len(exporter.get_finished_spans()) == 3
    text = _future_agi_text(exporter)
    assert QUESTION not in text and MAIL not in text and ANSWER in text


OTHER_PROVIDER = "the privacy settings given to register() hold for its own provider only"


@pytest.mark.parametrize("asked_for_global", [True, False])
def test_register_after_init_says_that_its_settings_do_not_reach_the_agent(start, caplog, asked_for_global):
    exporter, arguments = start("none")
    _manager.init(**arguments)
    for _ in range(2):
        register(span_exporter=FutureAGIExporter(), verbose=False, trace_config=HIDE_INPUTS,
                 set_global_tracer_provider=asked_for_global)
    _spans()
    assert _readable(exporter) == {"inputs", "outputs", "mail"}
    warning, = _warnings(caplog)
    assert OTHER_PROVIDER in warning


def test_register_while_the_agent_is_being_loaded(start, monkeypatch):
    # Another thread has begun to import it: the module is there and its functions are not.
    monkeypatch.setitem(sys.modules, _manager.__name__, ModuleType(_manager.__name__))
    assert register(span_exporter=FutureAGIExporter(), verbose=False, trace_config=HIDE_INPUTS)
    assert register(span_exporter=FutureAGIExporter(), verbose=False)


def test_register_with_settings_that_the_agent_has_says_nothing(start, caplog):
    _, arguments = start("none")
    _manager.init(**arguments, config=HIDE_INPUTS)
    register(span_exporter=FutureAGIExporter(), verbose=False, trace_config=HIDE_INPUTS)
    assert _warnings(caplog) == []


def test_init_after_a_provider_of_its_own_says_that_its_settings_do_not_reach_the_agent(start, caplog):
    exporter, arguments = start("none")
    mine = register(span_exporter=FutureAGIExporter(), verbose=False, trace_config=HIDE_INPUTS)
    _manager.init(**arguments)
    warning, = _warnings(caplog)
    assert OTHER_PROVIDER in warning
    mine.shutdown()


@pytest.mark.parametrize("asked_for_global", [True, False])
def test_register_after_a_start_from_outside_hides_in_the_agent_too(start, caplog, monkeypatch, asked_for_global):
    exporter, arguments = start("none")
    monkeypatch.setattr(_bootstrap, "_started", True)
    _manager.init(**arguments)
    register(span_exporter=FutureAGIExporter(), verbose=False, trace_config=HIDE_INPUTS,
             set_global_tracer_provider=asked_for_global)
    _spans()
    assert _readable(exporter) == {"outputs"}
    assert _warnings(caplog) == []


@pytest.mark.parametrize("first, second, warned", [
    ({}, {"trace_config": HIDE_INPUTS}, True),
    ({"trace_config": HIDE_INPUTS}, {"trace_config": HIDE_INPUTS}, False),
    ({"trace_config": HIDE_INPUTS}, {}, False),
    ({}, {"trace_config": {"hide_inputs": False}}, False),
])
def test_a_second_global_register_says_that_its_settings_do_not_reach_the_first(start, caplog, first, second, warned):
    for settings in (first, second):
        register(span_exporter=FutureAGIExporter(), verbose=False, set_global_tracer_provider=True, **settings)
    assert [("trace_config holds for the spans of the provider that this call returns" in text)
            for text in _warnings(caplog)] == [True] * warned


def test_register_next_to_a_provider_that_sends_nothing_to_future_agi_says_nothing(start, caplog):
    trace_api.set_tracer_provider(TracerProvider())
    register(span_exporter=FutureAGIExporter(), verbose=False, set_global_tracer_provider=True, trace_config=HIDE_INPUTS)
    assert _warnings(caplog) == []


@pytest.mark.parametrize("later", [False, True])
@pytest.mark.parametrize("own_settings, warned", [({}, True), ({"trace_config": HIDE_INPUTS}, False)])
def test_an_export_next_to_the_agent_that_does_not_use_the_settings_is_named(start, caplog, own_settings, warned, later):
    exporter, _ = start("none")
    register(span_exporter=FutureAGIExporter(), batch=False, verbose=False, set_global_tracer_provider=True, **own_settings)
    if later:
        _manager.init(span_exporter=exporter, batch=False)
        assert not any("does not use the privacy settings" in text for text in _warnings(caplog))
    _manager.init(span_exporter=exporter, batch=False, trace_config=HIDE_INPUTS)
    texts = [text for text in _warnings(caplog) if "own export to Future AGI does not use the privacy settings" in text]
    assert len(texts) == warned


@pytest.mark.parametrize("own_settings, exporter, warned", [
    ({}, FutureAGIExporter, True), ({"trace_config": HIDE_INPUTS}, FutureAGIExporter, False), ({}, InMemorySpanExporter, False),
])
@pytest.mark.parametrize("later", [False, True])
def test_a_provider_that_init_does_not_use_and_that_lacks_its_settings_is_named(start, caplog, own_settings, exporter, warned, later):
    # register() does not set the global provider unless it is asked to, so init() makes another one.
    mine = register(span_exporter=exporter(), batch=False, verbose=False, **own_settings)
    _, arguments = start("none")
    if later:
        _manager.init(**arguments, config=own_settings.get("trace_config"))
        assert _warnings(caplog) == []
    assert _manager.init(**arguments, trace_config=HIDE_INPUTS) is not mine
    assert ["own export to Future AGI does not use the privacy settings" in text for text in _warnings(caplog)] == [True] * warned


@pytest.mark.parametrize("given, own_settings, exporter, warned", [
    ({"trace_config": HIDE_INPUTS}, {}, FutureAGIExporter, True),
    ({"config": HIDE_INPUTS}, {"trace_config": HIDE_OUTPUTS}, FutureAGIExporter, True),
    ({"config": HIDE_INPUTS}, {"trace_config": HIDE_INPUTS}, FutureAGIExporter, False),
    ({"config": HIDE_INPUTS}, {}, InMemorySpanExporter, False),
    ({}, {}, FutureAGIExporter, False),
])
@pytest.mark.parametrize("later", [False, True])
def test_a_provider_made_after_init_that_lacks_its_settings_is_named(start, caplog, given, own_settings, exporter, warned, later):
    _, arguments = start("none")
    _manager.init(**arguments, **({} if later else given))
    if later:
        _manager.init(**given)
    for _ in range(2):
        register(span_exporter=exporter(), batch=False, verbose=False, **own_settings)
    texts = [text for text in _warnings(caplog) if "own export to Future AGI does not use the privacy settings" in text]
    assert len(texts) == warned


@pytest.mark.parametrize("written_with", [None, {"pii_redaction": True}, {"pii_redaction": False}])
@pytest.mark.parametrize("given, replaced", [
    ({"pii_redaction": True}, True), ({"pii_redaction": True, "hide_outputs": True}, True), ({"hide_outputs": True}, False), (None, False),
])
def test_register_replaces_personal_data_on_the_spans_that_traceai_writes(start, given, replaced, written_with):
    start("none")
    exporter = InMemorySpanExporter()
    provider = register(span_exporter=exporter, batch=False, verbose=False, trace_config=given)
    tracer = FITracer(provider.get_tracer("shop"), config=None if written_with is None else TraceConfig(**written_with))
    with pytest.raises(ValueError):
        with tracer.start_as_current_span("own", attributes={"input.value": f"write to {MAIL}", "llm.token_count.total": 12}) as span:
            span.add_event("asked", {"note": f"write to {MAIL}"})
            raise ValueError(f"no answer from {MAIL}")
    with provider.get_tracer("some.library").start_as_current_span("library") as span:
        span.set_attribute("note", f"write to {MAIL}")
    spans = exporter.get_finished_spans()
    before = _future_agi_text(exporter)
    own, library = apply_settings(spans)
    sent = repr([dict(own.attributes), [dict(event.attributes) for event in own.events], own.status.description])
    assert (MAIL not in sent) is (replaced or written_with == {"pii_redaction": True})
    assert own.attributes["llm.token_count.total"] == 12 and "write to" in own.attributes["input.value"]
    # Spans of other libraries stay as they are, and so does what the application's own exporters have.
    assert library.attributes["note"] == f"write to {MAIL}"
    assert _future_agi_text(exporter) == before


def test_register_applies_the_other_replacements_that_the_code_names(start):
    start("none")
    exporter = InMemorySpanExporter()
    key, image = "ghp_" + "a1B2c3D4e5F6" * 3, "data:image/png;base64," + "iVBORw0KGgo" * 40
    weaker = TraceConfig(secret_redaction=False, base64_image_max_length=10_000)
    for named in ({"secret_redaction": True}, {"base64_image_max_length": 100}, {"hide_embedding_vectors": True}):
        provider = register(span_exporter=exporter, batch=False, verbose=False, trace_config=named)
        with FITracer(provider.get_tracer("shop"), config=weaker).start_as_current_span("own") as span:
            span.set_attributes({"note": f"login {key}", "picture": image})
    secret, limit, other = (dict(span.attributes) for span in apply_settings(exporter.get_finished_spans()))
    assert (key in secret["note"], secret["picture"] == image) == (False, False)
    assert limit["picture"] != image
    assert (key in other["note"], other["picture"] == image) == (True, True)


@pytest.mark.parametrize("settings, warned", [({}, False), ({"trace_config": HIDE_INPUTS}, True)])
def test_a_provider_that_is_not_of_the_sdk_is_named(start, caplog, settings, warned):
    start("none")

    class Provider(trace_api.TracerProvider):
        def get_tracer(self, *args, **kwargs):
            return trace_api.NoOpTracer()

    _manager.init(tracer_provider=Provider(), **settings)
    assert ["not one of the OpenTelemetry SDK" in text for text in _warnings(caplog)] == [True] * warned


@pytest.mark.parametrize("config, warned", [
    (HIDE_INPUTS, True), (TraceConfig(hide_inputs=True), True), (TraceConfig(), False), (HIDE_OUTPUTS, False), (None, False),
])
def test_an_instrument_call_after_the_start_says_that_its_settings_are_not_used(start, caplog, config, warned):
    exporter, arguments = start("none")
    _manager.init(**arguments, config=HIDE_OUTPUTS)
    _spans()
    from traceai_fakeailib import CALLS, FakeInstrumentor

    exporter._memory.clear()
    for _ in range(2):
        FakeInstrumentor().instrument(tracer_provider=trace_api.get_tracer_provider(), config=config)
    texts = [text for text in _warnings(caplog) if text.startswith("traceAI")]
    assert len(texts) == warned and all("given to FakeInstrumentor().instrument() are not used" in text for text in texts)
    assert len(CALLS) == 1
    # What the warning says to do works.
    _manager.init(trace_config=HIDE_INPUTS)
    _spans()
    assert _readable(exporter) == set()
    # An integration that the application turned off and on again uses its own settings.
    FakeInstrumentor().uninstrument()
    FakeInstrumentor().instrument(config=TraceConfig(hide_inputs=True, pii_redaction=True))
    assert len(CALLS) == 2 and len([text for text in _warnings(caplog) if text.startswith("traceAI")]) == warned


def test_other_exporters_keep_what_running_integrations_write(start):
    """A later call changes what Future AGI receives, not the spans the application's own exporters get."""
    exporter, arguments = start("own")
    mine = InMemorySpanExporter()
    trace_api.get_tracer_provider().add_span_processor(SimpleSpanProcessor(mine))
    _manager.init(**arguments)
    _spans()
    _manager.init(trace_config=HIDE_INPUTS)
    mine.clear()
    exporter._memory.clear()
    _spans()
    assert _readable(exporter) == {"outputs"}
    assert _future_agi_text(mine).count(QUESTION) == 3


def test_an_upload_follows_the_settings_of_a_later_call(start):
    _, arguments = start("none")
    provider = _manager.init(**arguments)
    policy = provider.attachment_manager.policy
    assert not policy._hidden("hide_inputs")
    _manager.init(trace_config=HIDE_INPUTS)
    assert policy._hidden("hide_inputs")


def test_an_integration_with_rules_of_its_own_takes_later_settings(start):
    exporter, arguments = start("none")
    _manager.init(**arguments)
    route, = _manager._state.overlays.values()
    route.settings_for = lambda span: loose if span.name == "library" else strict
    loose, strict = TraceConfig(), TraceConfig(hide_outputs=True)
    _spans()
    assert _readable(exporter) == {"inputs", "outputs", "mail"}
    _manager.init(config=HIDE_INPUTS)
    route.settings_for(type("Span", (), {"name": "library"}))
    _spans()
    assert _readable(exporter) == {"outputs"}


def test_programs_that_give_settings_with_every_call_do_not_collect_them(start, caplog):
    exporter, arguments = start("none")
    _manager.init(**arguments, config=OnlyMask())
    used = _manager._state.trace_config
    for _ in range(50):
        _manager.init(config=OnlyMask(), trace_config=TraceConfig())
    parts = _manager._state.trace_config._parts
    assert parts[0] is used and len(parts) == 2 and _warnings(caplog) == []
    for number in range(20):
        _manager.init(config=OnlyMask(f"output.{number}"))
    assert len(_manager._state.trace_config._parts) == config_module._MOST_PARTS
    warning, = _warnings(caplog)
    assert "more than 8 settings objects" in warning


def test_which_settings_were_named_is_not_part_of_the_settings():
    config = TraceConfig(hide_inputs=False)
    assert given_settings(config) == {"hide_inputs"} and given_settings(TraceConfig()) == frozenset()
    assert set(vars(config)) == {f.name for f in dataclasses.fields(TraceConfig)}
    assert json.loads(json.dumps(vars(config)))["hide_inputs"] is False
    assert config == TraceConfig() == copy.copy(config) == pickle.loads(pickle.dumps(config))
    # The note goes with the object.
    number = id(config)
    assert number in config_module._given
    del config
    gc.collect()
    assert number not in config_module._given


def test_the_stricter_of_two_settings():
    first = TraceConfig(hide_inputs=True, hide_error_details=False, base64_image_max_length=500, secret_redaction=False)
    assert stricter(first, first) is stricter(first, TraceConfig()) is stricter(first, TraceConfig(base64_image_max_length=900)) is first
    both = stricter(first, TraceConfig(pii_redaction=True, base64_image_max_length=100, secret_redaction=True))
    assert (both.hide_inputs, both.pii_redaction, both.base64_image_max_length, both.secret_redaction) == (True, True, 100, True)
    assert not both.hide_error_details and not both.hide_outputs
    # Hidden contents bring their error details along where nobody decided about these.
    assert stricter(first, TraceConfig(hide_outputs=True)).hide_error_details
    mine = OnlyMask()
    mixed = stricter(TraceConfig(hide_outputs=True), mine)
    assert isinstance(mixed, TraceConfig) and mixed.hide_outputs and mixed.hide_error_details
    assert mixed.mask("input.value", QUESTION) is None and mixed.mask("output.value", ANSWER) == "__REDACTED__"
    assert mixed.mask("shop.name", lambda: "north") == "north"
    assert stricter(mixed, mine) is stricter(mixed, TraceConfig(hide_outputs=True)) is stricter(mixed, mixed) is mixed
    # An integration can take a copy with more switches on; the application's own class still reads every value.
    copied = dataclasses.replace(mixed, hide_embedding_vectors=True, _hide_error_details=True)
    assert copied.hide_embedding_vectors and copied.hide_outputs and copied.mask("input.value", QUESTION) is None

    class Wrapper:
        """Settings around others that pass on every name, as an integration's do."""

        def mask(self, key, value):
            return "short" if key == "shop.name" else mixed.mask(key, value)

        def __getattr__(self, name):
            return getattr(mixed, name)

    wrapped = stricter(Wrapper(), TraceConfig(hide_embedding_vectors=True))
    assert wrapped.mask("shop.name", "north") == "short" and wrapped.hide_embedding_vectors
    assert stricter(mine, OnlyMask()) is mine and stricter(mine, OnlyMask("output.")) is not mine


@pytest.mark.parametrize("code, hidden", [
    ("fi_instrumentation.init(config=C(hide_inputs=True))", True),
    ("fi_instrumentation.init(trace_config=C(hide_inputs=True))", True),
    ("fi_instrumentation.register(verbose=False, trace_config=C(hide_inputs=True))", True),
    ("fi_instrumentation.init()", False),
])
def test_a_program_started_from_outside_hides_what_its_code_says(tmp_path, code, hidden):
    script = tmp_path / "app.py"
    script.write_text(f"""
import fi_instrumentation
from fi_instrumentation import TraceConfig as C
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
{code}
from fi_instrumentation.auto import _manager
route, = _manager._state.overlays.values()
got = InMemorySpanExporter()
route._delegate = SimpleSpanProcessor(got)
with trace.get_tracer("some.library").start_as_current_span("one") as span:
    span.set_attributes({{"gen_ai.span.kind": "LLM", "input.value": "{QUESTION}"}})
print("{QUESTION}" in repr([dict(s.attributes) for s in got.get_finished_spans()]), len(got.get_finished_spans()))
""")
    core = str(Path(_manager.__file__).parents[2])
    env = {name: value for name, value in os.environ.items() if not name.startswith(("FI_", "OTEL_"))}
    env.update(FI_API_KEY="key-1", FI_SECRET_KEY="secret-1", FI_BASE_URL="http://127.0.0.1:9", FI_AUTO_INSTRUMENT="true",
               PYTHONPATH=os.pathsep.join((str(Path(_manager.__file__).parent / "_sitecustomize"), core)))
    run = subprocess.run([sys.executable, str(script)], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert run.stdout.split() == [str(not hidden), "1"]
    assert "privacy settings" not in run.stderr
