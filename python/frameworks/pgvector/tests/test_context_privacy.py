"""Context attributes on PostgreSQL spans follow the shared privacy settings."""

import sys
from types import SimpleNamespace

import psycopg
import psycopg2
import pytest
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_pgvector import PgVectorInstrumentor

if sys.version_info < (3, 10):
    pytest.skip("the core package needs Python 3.10", allow_module_level=True)

from fi_instrumentation import TraceConfig, using_attributes  # noqa: E402

EMAIL, QUESTION = "person@example.com", "synthetic question text"
SECRET = "sk-proj-" + "a1B2c3D4" * 6


class _Cursor:
    def __init__(self, connection):
        self._connection = connection

    @property
    def connection(self):
        return self._connection

    def execute(self, *args, **kwargs):
        return self

    def __del__(self):
        pass


class Cursor2(_Cursor, psycopg2.extensions.cursor):
    pass


class Cursor3(_Cursor, psycopg.Cursor):
    pass


class Connection:
    info = SimpleNamespace(dbname="db", user="user", host="host", port=5432)

    def __init__(self, cursor_factory):
        self.cursor_factory = cursor_factory

    def cursor(self):
        return self.cursor_factory(self)


@pytest.fixture(params=[(psycopg2, Cursor2), (psycopg, Cursor3)], ids=["psycopg2", "psycopg"])
def execute(request, monkeypatch):
    driver, factory = request.param
    monkeypatch.setattr(driver, "connect", lambda *a, **k: Connection(k["cursor_factory"]))
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    def run(on_provider=None, registered_later=False, **kwargs):
        if on_provider is not None:
            provider.trace_config = on_provider
        instrumentor = PgVectorInstrumentor()
        if registered_later:
            monkeypatch.setattr(trace_api, "_TRACER_PROVIDER", None)
            instrumentor.instrument(**kwargs)
            monkeypatch.setattr(trace_api, "_TRACER_PROVIDER", provider)
        else:
            instrumentor.instrument(tracer_provider=provider, **kwargs)
        try:
            with using_attributes(
                session_id="chat-42",
                metadata={"email": EMAIL, "note": SECRET},
                tags=[EMAIL],
                prompt_template="Answer {question}",
                prompt_template_variables={"question": QUESTION},
            ):
                driver.connect(cursor_factory=factory).cursor().execute("SELECT 1")
        finally:
            instrumentor.uninstrument()
        (span,) = exporter.get_finished_spans()
        return dict(span.attributes)

    yield run
    provider.shutdown()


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


def test_a_failing_mask_leaves_the_attributes_out(execute):
    class Broken(TraceConfig):
        def mask(self, key, value):
            raise RuntimeError("cannot mask")

    attributes = execute(config=Broken())
    assert "session.id" not in attributes and "metadata" not in attributes
    assert attributes["db.system"] == "postgresql"
