"""Context attributes on Qdrant spans follow the shared privacy settings."""

import sys

import pytest
from opentelemetry import trace as trace_api
from qdrant_client import QdrantClient, models

from traceai_qdrant import QdrantInstrumentor

if sys.version_info < (3, 10):
    pytest.skip("the core package needs Python 3.10", allow_module_level=True)

from fi_instrumentation import TraceConfig, using_attributes  # noqa: E402

EMAIL, QUESTION = "person@example.com", "synthetic question text"
SECRET = "sk-proj-" + "a1B2c3D4" * 6


def upsert(provider, exporter, then=lambda: None, **kwargs):
    instrumentor = QdrantInstrumentor()
    instrumentor.instrument(tracer_provider=provider, **kwargs)
    then()
    client = QdrantClient(":memory:")
    try:
        client.create_collection(
            "documents", vectors_config=models.VectorParams(size=3, distance=models.Distance.COSINE)
        )
        with using_attributes(
            session_id="chat-42",
            metadata={"email": EMAIL, "note": SECRET},
            tags=[EMAIL],
            prompt_template="Answer {question}",
            prompt_template_variables={"question": QUESTION},
        ):
            client.upsert("documents", [models.PointStruct(id=1, vector=[1.0, 0.0, 0.0])])
    finally:
        client.close()
        instrumentor.uninstrument()
    (span,) = exporter.get_finished_spans()
    return dict(span.attributes)


@pytest.mark.parametrize("source", ["argument", "provider", "environment"])
def test_hide_and_redaction_settings_apply(
    tracer_provider, in_memory_span_exporter, monkeypatch, source
):
    kwargs = {}
    if source == "argument":
        kwargs["config"] = TraceConfig(hide_inputs=True, pii_redaction=True)
    elif source == "provider":
        # What register(trace_config=...) keeps on the provider.
        tracer_provider.trace_config = TraceConfig(hide_inputs=True, pii_redaction=True)
    else:
        monkeypatch.setenv("FI_HIDE_INPUTS", "true")
        monkeypatch.setenv("FI_PII_REDACTION", "true")
    attributes = upsert(tracer_provider, in_memory_span_exporter, **kwargs)
    assert attributes["session.id"] == "chat-42"
    for private in (EMAIL, QUESTION):
        assert private not in str(attributes)


def test_settings_of_a_provider_that_comes_after_instrument(
    tracer_provider, in_memory_span_exporter, monkeypatch
):
    """instrument(), then register(trace_config=..., set_global_tracer_provider=True)."""
    monkeypatch.setattr(trace_api, "_TRACER_PROVIDER", None)

    def register():
        tracer_provider.trace_config = TraceConfig(hide_inputs=True, pii_redaction=True)
        monkeypatch.setattr(trace_api, "_TRACER_PROVIDER", tracer_provider)

    attributes = upsert(None, in_memory_span_exporter, then=register)
    assert attributes["session.id"] == "chat-42"
    for private in (EMAIL, QUESTION):
        assert private not in str(attributes)


@pytest.mark.skipif(
    not hasattr(TraceConfig(), "secret_redaction"),
    reason="this core release does not redact secrets",
)
def test_secrets_are_redacted_by_default(tracer_provider, in_memory_span_exporter):
    attributes = upsert(tracer_provider, in_memory_span_exporter)
    assert EMAIL in attributes["metadata"]
    assert SECRET not in str(attributes)


def test_a_failing_mask_leaves_the_attributes_out(tracer_provider, in_memory_span_exporter):
    class Broken(TraceConfig):
        def mask(self, key, value):
            raise RuntimeError("cannot mask")

    attributes = upsert(tracer_provider, in_memory_span_exporter, config=Broken())
    assert "session.id" not in attributes and "metadata" not in attributes
    assert attributes["db.vector.upsert.count"] == 1


def search(provider, exporter, **settings):
    """The db.vector.query attributes of a query with a filter and with chosen names."""
    instrumentor = QdrantInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**settings))
    client = QdrantClient(":memory:")
    body = models.VectorParams(size=2, distance=models.Distance.COSINE)
    owner = models.FieldCondition(key="owner", match=models.MatchValue(value=EMAIL))
    try:
        client.create_collection("documents", vectors_config={"body": body})
        exporter.clear()
        client.query_points(
            "documents",
            query=[1.0, 0.0],
            using="body",
            query_filter=models.Filter(must=[owner]),
            with_payload=["topic"],
            with_vectors=["body"],
        )
    finally:
        client.close()
        instrumentor.uninstrument()
    (span,) = exporter.get_finished_spans()
    return {
        key.rpartition(".")[2]: value
        for key, value in span.attributes.items()
        if key.startswith("db.vector.query.")
    }


needs_query_points = pytest.mark.skipif(
    not hasattr(QdrantClient, "query_points"), reason="this client has no query_points"
)


@needs_query_points
def test_filter_and_names_are_recorded(tracer_provider, in_memory_span_exporter):
    attributes = search(tracer_provider, in_memory_span_exporter)
    assert attributes["has_filter"] is True
    assert "owner" in attributes["filter"] and EMAIL in attributes["filter"]
    assert attributes["with_payload"] == ("topic",)
    assert attributes["with_vectors"] == ("body",)
    redacted = search(tracer_provider, in_memory_span_exporter, pii_redaction=True)
    assert "owner" in redacted["filter"] and EMAIL not in redacted["filter"]


@needs_query_points
@pytest.mark.parametrize(
    "setting", ["hide_inputs", "hide_input_text", "hide_input_messages", "hide_input_images"]
)
def test_hidden_inputs_leave_out_filter_and_names(
    tracer_provider, in_memory_span_exporter, setting
):
    attributes = search(tracer_provider, in_memory_span_exporter, **{setting: True})
    assert attributes == {"top_k": 10, "has_filter": True}
