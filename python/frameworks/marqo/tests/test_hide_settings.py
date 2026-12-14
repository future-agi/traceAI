"""Hide settings and the Marqo-specific result attributes.

Real marqo SDK calls with the HTTP layer stubbed: no Marqo server, no credentials, no network.
The SDK is synchronous and has no streaming calls, so every traced path is a sync, non-stream
call: ``search``, ``get_documents``, ``get_document`` and ``add_documents``.
"""
import contextlib
import json
import socket

import marqo
import pytest
import requests
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_marqo import MarqoInstrumentor

URL = "http://marqo.invalid:8882"

# Synthetic, distinctive values so a search of the exported attributes finds them anywhere.
SEARCH_IDS = ["hit-id-alpha", "hit-id-beta"]
SEARCH_SCORES = [0.875, 0.25]
FOUND_ID = "found-id-gamma"
MISSING_ID = "requested-id-delta"
SINGLE_ID = "single-id-epsilon"
ADDED_ID = "added-id-zeta"

OUTPUT_FLAGS = ("hide_outputs", "hide_output_messages", "hide_output_text")
INPUT_FLAGS = ("hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images")
ENV_SWITCHES = (
    "FI_HIDE_LLM_INVOCATION_PARAMETERS", "FI_HIDE_INPUTS", "FI_HIDE_OUTPUTS", "FI_HIDE_INPUT_MESSAGES",
    "FI_HIDE_OUTPUT_MESSAGES", "FI_HIDE_INPUT_IMAGES", "FI_HIDE_INPUT_TEXT", "FI_HIDE_OUTPUT_TEXT",
    "FI_HIDE_EMBEDDING_VECTORS", "FI_HIDE_ERROR_DETAILS",
)


def respond(request):
    path = request.url.split("?")[0].replace(URL, "")
    if path.endswith("/search"):
        return {
            "hits": [
                {"_id": SEARCH_IDS[0], "_score": SEARCH_SCORES[0], "title": "first"},
                {"_id": SEARCH_IDS[1], "_score": SEARCH_SCORES[1], "title": "second"},
            ],
            "processingTimeMs": 5, "query": "q", "limit": 10, "offset": 0,
        }
    if path.endswith("/documents") and request.method == "POST":
        return {"errors": False, "processingTimeMs": 3.0, "index_name": "idx",
                "items": [{"_id": ADDED_ID, "status": 200}]}
    if path.endswith("/documents"):
        return {"results": [{"_id": FOUND_ID, "_found": True, "title": "found"},
                            {"_id": MISSING_ID, "_found": False}]}
    if "/documents/" in path:
        return {"_id": SINGLE_ID, "title": "single"}
    return {}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    # Only the configs built in these tests decide what is hidden.
    for name in ENV_SWITCHES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def server(monkeypatch):
    def send(self, request, **kwargs):
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(respond(request)).encode()
        response.headers["content-type"] = "application/json"
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)

    def no_network(*a, **k):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", no_network)


@contextlib.contextmanager
def traced(config):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = MarqoInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    try:
        yield exporter, marqo.Client(url=URL).index("idx")
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def only_span(exporter):
    finished = exporter.get_finished_spans()
    assert len(finished) == 1, [s.name for s in finished]
    attributes = dict(finished[0].attributes)
    return attributes, json.dumps(attributes, default=str)


def run(index, call):
    if call == "search":
        index.search("visible query")
    elif call == "get_documents":
        index.get_documents([FOUND_ID, MISSING_ID])
    elif call == "get_document":
        index.get_document(SINGLE_ID)
    else:
        index.add_documents([{"_id": ADDED_ID, "title": "added"}], tensor_fields=["title"])


# Result ids each read call returns, and the scores it returns (only search has scores).
RETURNED = {
    "search": (SEARCH_IDS, SEARCH_SCORES),
    "get_documents": ([FOUND_ID], []),
    "get_document": ([SINGLE_ID], []),
}


@pytest.mark.parametrize("call", sorted(RETURNED))
@pytest.mark.parametrize("flag", OUTPUT_FLAGS)
def test_output_setting_removes_result_ids_and_scores(server, flag, call):
    ids, scores = RETURNED[call]
    with traced(TraceConfig(**{flag: True})) as (exporter, index):
        run(index, call)
        attributes, dumped = only_span(exporter)
    assert "db.vector.results.ids" not in attributes
    assert "db.vector.results.scores" not in attributes
    for value in ids:
        assert value not in dumped, (flag, call, attributes)
    for score in scores:
        assert str(score) not in dumped, (flag, call, attributes)
    # The hit count is not content and is still recorded.
    assert attributes["db.vector.results.count"] == len(ids)


@pytest.mark.parametrize("call", sorted(RETURNED))
def test_result_ids_and_scores_recorded_by_default(server, call):
    ids, scores = RETURNED[call]
    with traced(TraceConfig()) as (exporter, index):
        run(index, call)
        attributes, _ = only_span(exporter)
    assert list(attributes["db.vector.results.ids"]) == ids
    if scores:
        assert list(attributes["db.vector.results.scores"]) == scores
    else:
        assert "db.vector.results.scores" not in attributes
    assert attributes["db.vector.results.count"] == len(ids)


@pytest.mark.parametrize("call", sorted(RETURNED))
@pytest.mark.parametrize("flag", INPUT_FLAGS)
def test_input_settings_keep_result_ids_and_scores(server, flag, call):
    # Returned ids and scores are output: hiding inputs alone does not remove them.
    ids, scores = RETURNED[call]
    with traced(TraceConfig(**{flag: True})) as (exporter, index):
        run(index, call)
        attributes, _ = only_span(exporter)
    assert list(attributes["db.vector.results.ids"]) == ids
    if scores:
        assert list(attributes["db.vector.results.scores"]) == scores


@pytest.mark.parametrize("flag", INPUT_FLAGS)
def test_input_settings_remove_caller_supplied_ids(server, flag):
    # Ids the caller sends (requested ids, ids inside added documents) are input.
    with traced(TraceConfig(**{flag: True})) as (exporter, index):
        index.get_documents([FOUND_ID, MISSING_ID])
        index.add_documents([{"_id": ADDED_ID, "title": "added"}], tensor_fields=["title"])
        finished = exporter.get_finished_spans()
    assert [s.name for s in finished] == ["marqo.get_documents", "marqo.add_documents"]
    dumped = json.dumps([dict(s.attributes) for s in finished], default=str)
    assert MISSING_ID not in dumped
    assert ADDED_ID not in dumped
    assert "input.value" not in finished[1].attributes
    assert finished[1].attributes["db.vector.upsert.count"] == 1


def test_caller_supplied_document_ids_recorded_by_default(server):
    # Control for the test above: the added document, with its id, is the span input.
    with traced(TraceConfig()) as (exporter, index):
        run(index, "add_documents")
        attributes, _ = only_span(exporter)
    assert ADDED_ID in attributes["input.value"]
