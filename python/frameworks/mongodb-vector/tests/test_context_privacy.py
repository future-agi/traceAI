"""Context attributes on MongoDB spans follow the shared privacy settings."""

import sys
from datetime import timedelta

import pytest
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.pymongo import PymongoInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pymongo import monitoring

from traceai_mongodb import MongoDBInstrumentor

if sys.version_info < (3, 10):
    pytest.skip("the core package needs Python 3.10", allow_module_level=True)

from fi_instrumentation import TraceConfig, using_attributes  # noqa: E402

EMAIL, QUESTION = "person@example.com", "synthetic question text"
SECRET = "sk-proj-" + "a1B2c3D4" * 6
CONNECTION = ("localhost", 27017)


def find(on_provider=None, registered_later=None, **kwargs):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    if on_provider is not None:
        provider.trace_config = on_provider
    instrumentor = MongoDBInstrumentor()
    if registered_later is not None:
        registered_later.setattr(trace_api, "_TRACER_PROVIDER", None)
        instrumentor.instrument(**kwargs)
        registered_later.setattr(trace_api, "_TRACER_PROVIDER", provider)
    else:
        instrumentor.instrument(tracer_provider=provider, **kwargs)
    try:
        listener = PymongoInstrumentor()._commandtracer_instance
        with using_attributes(
            session_id="chat-42",
            metadata={"email": EMAIL, "note": SECRET},
            tags=[EMAIL],
            prompt_template="Answer {question}",
            prompt_template_variables={"question": QUESTION},
        ):
            listener.started(
                monitoring.CommandStartedEvent({"find": "rows"}, "testdb", 1, CONNECTION, 1)
            )
            listener.succeeded(
                monitoring.CommandSucceededEvent(
                    timedelta(milliseconds=3), {"ok": 1}, "find", 1, CONNECTION, 1
                )
            )
    finally:
        instrumentor.uninstrument()
        provider.shutdown()
    (span,) = exporter.get_finished_spans()
    return dict(span.attributes)


@pytest.mark.parametrize("source", ["argument", "provider", "environment"])
def test_hide_and_redaction_settings_apply(monkeypatch, source):
    kwargs = {}
    if source == "argument":
        kwargs["config"] = TraceConfig(hide_inputs=True, pii_redaction=True)
    elif source == "provider":
        # What register(trace_config=...) keeps on the provider.
        kwargs["on_provider"] = TraceConfig(hide_inputs=True, pii_redaction=True)
    else:
        monkeypatch.setenv("FI_HIDE_INPUTS", "true")
        monkeypatch.setenv("FI_PII_REDACTION", "true")
    attributes = find(**kwargs)
    assert attributes["session.id"] == "chat-42"
    for private in (EMAIL, QUESTION):
        assert private not in str(attributes)


def test_settings_of_a_provider_that_comes_after_instrument(monkeypatch):
    """instrument(), then register(trace_config=..., set_global_tracer_provider=True)."""
    settings = TraceConfig(hide_inputs=True, pii_redaction=True)
    attributes = find(on_provider=settings, registered_later=monkeypatch)
    assert attributes["session.id"] == "chat-42"
    for private in (EMAIL, QUESTION):
        assert private not in str(attributes)


@pytest.mark.skipif(
    not hasattr(TraceConfig(), "secret_redaction"),
    reason="this core release does not redact secrets",
)
def test_secrets_are_redacted_by_default():
    attributes = find()
    assert EMAIL in attributes["metadata"]
    assert SECRET not in str(attributes)


def test_a_failing_mask_leaves_the_attributes_out():
    class Broken(TraceConfig):
        def mask(self, key, value):
            raise RuntimeError("cannot mask")

    attributes = find(config=Broken())
    assert "session.id" not in attributes and "metadata" not in attributes
    assert attributes["db.operation.name"] == "find"
