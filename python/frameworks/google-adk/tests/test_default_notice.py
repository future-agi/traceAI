"""The line that instrument() logs when no setting says what to record."""

import logging
import os

import pytest
from opentelemetry.sdk.trace import TracerProvider

from fi_instrumentation import TraceConfig
from traceai_google_adk import GoogleADKInstrumentor

CAPTURE_ENV = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
ADK_CAPTURE_ENV = "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"


def _lines(monkeypatch, caplog, env=None, config=None, provider_config=None):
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
        return [r for r in caplog.records if r.name == "traceai_google_adk"]
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.parametrize("provider_config", [None, TraceConfig()])
def test_one_line_names_the_settings(monkeypatch, caplog, provider_config):
    (line,) = _lines(monkeypatch, caplog, provider_config=provider_config)
    assert line.levelno == logging.WARNING
    assert line.getMessage() == (
        "Google ADK prompts, answers and tool data are recorded unless your settings "
        "hide them. FI_HIDE_INPUTS=true and FI_HIDE_OUTPUTS=true switch it off."
    )


@pytest.mark.parametrize(
    "settings",
    [
        {"config": TraceConfig()},
        {"config": TraceConfig(hide_inputs=True)},
        {"provider_config": TraceConfig(hide_inputs=True, hide_outputs=True)},
        {"env": {"FI_HIDE_INPUTS": "true"}},
        {"env": {"FI_HIDE_INPUTS": "false"}},
        {"env": {CAPTURE_ENV: "NO_CONTENT"}},
        {"env": {CAPTURE_ENV: "SPAN_ONLY"}},
        {"env": {ADK_CAPTURE_ENV: "false"}},
    ],
)
def test_no_line_when_a_setting_says_what_to_record(monkeypatch, caplog, settings):
    assert _lines(monkeypatch, caplog, **settings) == []
