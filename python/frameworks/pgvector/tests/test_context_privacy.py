"""Context attributes on PostgreSQL spans follow the shared privacy settings."""

import sys

import psycopg
import psycopg2
import pytest
from opentelemetry import trace as trace_api

if sys.version_info < (3, 10):
    pytest.skip("the core package needs Python 3.10", allow_module_level=True)

from fi_instrumentation import TraceConfig, using_attributes  # noqa: E402

from .test_instrumentor import SEARCH, open_cursor, telemetry  # noqa: E402, F401

EMAIL, QUESTION = "person@example.com", "synthetic question text"
SECRET = "sk-proj-" + "a1B2c3D4" * 6


@pytest.fixture(params=[psycopg2, psycopg], ids=["psycopg2", "psycopg"])
def execute(request, telemetry, monkeypatch):  # noqa: F811 - imported pytest fixture
    provider, exporter, instrumentor = telemetry
    instrumentor.uninstrument()

    def run(on_provider=None, registered_later=False, **kwargs):
        if on_provider is not None:
            provider.trace_config = on_provider
        if registered_later:
            monkeypatch.setattr(trace_api, "_TRACER_PROVIDER", None)
            instrumentor.instrument(**kwargs)
            monkeypatch.setattr(trace_api, "_TRACER_PROVIDER", provider)
        else:
            instrumentor.instrument(tracer_provider=provider, **kwargs)
        with using_attributes(
            session_id="chat-42",
            metadata={"email": EMAIL, "note": SECRET},
            tags=[EMAIL],
            prompt_template="Answer {question}",
            prompt_template_variables={"question": QUESTION},
        ):
            open_cursor(request.param).execute(SEARCH)
        (span,) = exporter.get_finished_spans()
        return dict(span.attributes)

    return run


@pytest.mark.parametrize("source", ["argument", "provider", "environment"])
def test_hide_and_redaction_settings_apply(execute, monkeypatch, source):
    kwargs = {}
    if source == "argument":
        kwargs["config"] = TraceConfig(hide_inputs=True, pii_redaction=True)
    elif source == "provider":
        # What register(trace_config=...) keeps on the provider.
        kwargs["on_provider"] = TraceConfig(hide_inputs=True, pii_redaction=True)
    else:
        monkeypatch.setenv("FI_HIDE_INPUTS", "true")
        monkeypatch.setenv("FI_PII_REDACTION", "true")
    attributes = execute(**kwargs)
    assert attributes["session.id"] == "chat-42"
    for private in (EMAIL, QUESTION):
        assert private not in str(attributes)


@pytest.mark.parametrize("driver", [psycopg2, psycopg], ids=["psycopg2", "psycopg"])
def test_the_command_runs_with_settings_that_fail(telemetry, driver):  # noqa: F811 - imported pytest fixture
    class Broken(TraceConfig):
        def mask(self, key, value):
            raise RuntimeError("cannot mask")

    provider, exporter, instrumentor = telemetry
    instrumentor.uninstrument()
    instrumentor.instrument(tracer_provider=provider, config=Broken())
    cursor = open_cursor(driver)
    cursor.execute(SEARCH)
    assert len(cursor.calls) == 1
    assert not exporter.get_finished_spans()


def test_settings_of_a_provider_that_comes_after_instrument(execute):
    """instrument(), then register(trace_config=..., set_global_tracer_provider=True)."""
    settings = TraceConfig(hide_inputs=True, pii_redaction=True)
    attributes = execute(on_provider=settings, registered_later=True)
    assert attributes["session.id"] == "chat-42"
    for private in (EMAIL, QUESTION):
        assert private not in str(attributes)


@pytest.mark.skipif(
    not hasattr(TraceConfig(), "secret_redaction"),
    reason="this core release does not redact secrets",
)
def test_secrets_are_redacted_by_default(execute):
    attributes = execute()
    assert EMAIL in attributes["metadata"]
    assert SECRET not in str(attributes)
