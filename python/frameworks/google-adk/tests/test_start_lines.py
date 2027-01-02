"""The lines that instrument() logs about what the spans will hold."""

import logging
import os
import sys

import pytest
from google.adk.version import __version__ as adk_version
from opentelemetry.sdk.trace import TracerProvider

from fi_instrumentation import TraceConfig
from fi_instrumentation.auto import _manager
from traceai_google_adk import GoogleADKInstrumentor

CAPTURE_ENV = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
ADK_CAPTURE_ENV = "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"
HIDDEN = TraceConfig(hide_inputs=True, hide_outputs=True)


def _aligned_schema() -> bool:
    if tuple(map(int, adk_version.split(".")[:2])) < (2, 13):
        return False  # the content is there whatever schema is selected
    return sys.modules["google.adk.telemetry._schema_version"].resolve_schema_version() >= 2


def _lines(
    monkeypatch,
    caplog,
    env=None,
    config=None,
    provider_config=None,
    level=logging.WARNING,
):
    for name in [name for name in os.environ if name.startswith("FI_HIDE_")]:
        monkeypatch.delenv(name)
    for name in (CAPTURE_ENV, ADK_CAPTURE_ENV):
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    provider = TracerProvider()
    if provider_config is not None:
        provider.trace_config = provider_config  # as register() leaves it
    instrumentor = GoogleADKInstrumentor()
    kwargs = {} if config is None else {"config": config}
    try:
        with caplog.at_level(logging.INFO, logger="traceai_google_adk"):
            instrumentor.instrument(tracer_provider=provider, **kwargs)
        records = [r for r in caplog.records if r.name == "traceai_google_adk"]
        assert all(r.levelno == level for r in records)
        return [r.getMessage() for r in records]
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.parametrize("value", ["SPAN_AND_EVENTS", "yes", "s3cret-typing-error"])
def test_an_unknown_value_is_named_without_the_value(monkeypatch, caplog, value):
    (line,) = _lines(monkeypatch, caplog, {CAPTURE_ENV: value}, config=TraceConfig())
    assert CAPTURE_ENV in line
    assert "read as NO_CONTENT" in line
    assert value not in line


@pytest.mark.parametrize("value", ["true", "SPAN_AND_EVENTS"])
def test_the_agent_logs_the_same_line_below_warning(monkeypatch, caplog, value):
    monkeypatch.setattr(_manager._state, "enabling", {"google_adk"})
    lines = _lines(
        monkeypatch,
        caplog,
        {CAPTURE_ENV: value},
        config=TraceConfig(),
        level=logging.INFO,
    )
    assert len(lines) == (1 if _aligned_schema() or value != "true" else 0)


@pytest.mark.parametrize("value", ["true", "1", "EVENT_ONLY"])
def test_a_value_for_log_events_only_is_named(monkeypatch, caplog, value):
    lines = _lines(monkeypatch, caplog, {CAPTURE_ENV: value}, config=TraceConfig())
    if not _aligned_schema():
        assert lines == []  # ADK's legacy spans carry the content
        return
    (line,) = lines
    assert f"{CAPTURE_ENV}={value} " in line
    assert "log events" in line
    assert "SPAN_AND_EVENT, or no value" in line


@pytest.mark.parametrize(
    "settings",
    [
        {"env": {CAPTURE_ENV: "true"}, "config": HIDDEN},
        {"env": {CAPTURE_ENV: "true"}, "provider_config": HIDDEN},
        {"env": {CAPTURE_ENV: "true", ADK_CAPTURE_ENV: "false"}},
        {"env": {CAPTURE_ENV: "SPAN_AND_EVENTS"}, "config": HIDDEN},
        {"env": {CAPTURE_ENV: ""}},
        {"env": {CAPTURE_ENV: "NO_CONTENT"}},
        {"env": {CAPTURE_ENV: " no_content "}},
        {"env": {CAPTURE_ENV: "False"}},
        {"env": {CAPTURE_ENV: "0"}},
        {"env": {CAPTURE_ENV: "off"}},
        {"env": {CAPTURE_ENV: "SPAN_ONLY"}},
        {"env": {CAPTURE_ENV: "SPAN_AND_EVENT"}},
    ],
)
def test_no_line_where_the_value_changes_nothing(monkeypatch, caplog, settings):
    lines = _lines(monkeypatch, caplog, **{"config": TraceConfig(), **settings})
    assert lines == []
