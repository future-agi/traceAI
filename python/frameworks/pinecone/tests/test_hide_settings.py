"""Hide settings apply to Pinecone-specific attributes, through a loopback endpoint.

Each case runs with the setting given either as a TraceConfig passed to
``instrument()`` or through the FI_HIDE_* environment variables. The
"nothing hidden" cases are controls: the same attributes must be present.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fi_instrumentation.instrumentation import TraceConfig
from opentelemetry.trace import StatusCode

try:
    from pinecone import Index
except ImportError:
    from pinecone.db_data import Index

from traceai_pinecone import PineconeInstrumentor

_VECTOR_ID = "synthetic-vector-id-7f3a"
_NAMESPACE = "synthetic-tenant-ns"
_FILTER = {"tenant": "synthetic-filter-value"}
_RESULT_ID = "synthetic-result-id-9c1d"
_RESULT_SCORE = 0.8125
_ERROR_TEXT = "synthetic-error-detail"

_HIDE_ENV = (
    "FI_HIDE_INPUTS",
    "FI_HIDE_OUTPUTS",
    "FI_HIDE_INPUT_MESSAGES",
    "FI_HIDE_OUTPUT_MESSAGES",
    "FI_HIDE_INPUT_TEXT",
    "FI_HIDE_OUTPUT_TEXT",
    "FI_HIDE_INPUT_IMAGES",
    "FI_HIDE_EMBEDDING_VECTORS",
    "FI_HIDE_LLM_INVOCATION_PARAMETERS",
    "FI_HIDE_ERROR_DETAILS",
    "FI_PII_REDACTION",
)

SOURCES = ("config", "environment")
# Hide settings by short name; each maps to TraceConfig(hide_<name>=...) and
# to the FI_HIDE_<NAME> environment variable.
_SETTINGS = (
    "inputs",
    "outputs",
    "input_text",
    "input_messages",
    "input_images",
    "output_text",
    "output_messages",
)
# Any of these omits the caller-supplied values (namespace, filter, update id).
_INPUT_SETTINGS = {"inputs", "input_text", "input_messages", "input_images"}
# Any of these omits the returned values (result ids and scores).
_OUTPUT_SETTINGS = {"outputs", "output_text", "output_messages"}

# Settings that also hide error details by default in the core TraceConfig.
CONTENT_HIDDEN = ((), ("inputs",), ("outputs",), ("inputs", "outputs"))
HIDDEN = CONTENT_HIDDEN + (
    ("input_text",),
    ("input_messages",),
    ("input_images",),
    ("output_text",),
    ("output_messages",),
)


def _inputs_hidden(hidden):
    return bool(_INPUT_SETTINGS.intersection(hidden))


def _outputs_hidden(hidden):
    return bool(_OUTPUT_SETTINGS.intersection(hidden))


@pytest.fixture
def endpoint():
    requests = []
    state = {"error": False}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
            requests.append((self.path, payload))
            responses = {
                "/query": {
                    "matches": [{"id": _RESULT_ID, "score": _RESULT_SCORE}],
                    "namespace": _NAMESPACE,
                },
                "/vectors/upsert": {"upsertedCount": 1},
                "/vectors/delete": {},
                "/vectors/update": {},
                "/describe_index_stats": {"totalVectorCount": 2, "dimension": 3, "namespaces": {}},
            }
            assert self.path in responses, self.path
            self.send_response(400 if state["error"] else 200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            response = {"code": 3, "message": _ERROR_TEXT} if state["error"] else responses[self.path]
            self.wfile.write(json.dumps(response).encode())

        def do_GET(self):
            # fetch is the one GET route: /vectors/fetch?ids=...&namespace=...
            requests.append((self.path, None))
            assert self.path.startswith("/vectors/fetch?"), self.path
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"vectors": {}, "namespace": _NAMESPACE}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests, state
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


@pytest.fixture
def make_index(endpoint, tracer_provider, in_memory_span_exporter, monkeypatch):
    """Instrument with the requested hide settings and return a real Index.

    The instrumentor is a singleton, so this fixture owns the only
    instrument()/uninstrument() pair of the test.
    """
    instrumentors = []
    indexes = []

    def make(source, hidden):
        for name in _HIDE_ENV:
            monkeypatch.delenv(name, raising=False)
        options = {}
        if source == "environment":
            # Read by TraceConfig() inside instrument(), so set before it.
            for name in _SETTINGS:
                monkeypatch.setenv(f"FI_HIDE_{name.upper()}", str(name in hidden).lower())
        else:
            options["config"] = TraceConfig(
                **{f"hide_{name}": name in hidden for name in _SETTINGS}
            )
        instrumentor = PineconeInstrumentor()
        instrumentor.instrument(tracer_provider=tracer_provider, **options)
        instrumentors.append(instrumentor)
        index = Index(api_key="test-not-a-secret", host=endpoint[0])
        indexes.append(index)
        return index

    try:
        yield make
    finally:
        for index in indexes:
            if hasattr(index, "close"):
                index.close()
        for instrumentor in instrumentors:
            instrumentor.uninstrument()
        in_memory_span_exporter.clear()


def _only_span(exporter):
    span, = exporter.get_finished_spans()
    return span


def _assert_absent(span, *values):
    exported = json.dumps(dict(span.attributes), default=str)
    for value in values:
        assert value not in exported


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("hidden", HIDDEN)
def test_update_id_and_namespace_follow_hide_inputs(make_index, endpoint, in_memory_span_exporter, source, hidden):
    index = make_index(source, hidden)
    index.update(id=_VECTOR_ID, set_metadata={"genre": "synthetic"}, namespace=_NAMESPACE)

    # The call itself is unchanged by the hide settings.
    path, payload = endpoint[1][-1]
    assert path == "/vectors/update"
    assert payload["id"] == _VECTOR_ID

    span = _only_span(in_memory_span_exporter)
    assert span.name == "pinecone update"
    assert span.status.status_code == StatusCode.OK
    assert span.attributes["db.operation.name"] == "update"
    assert span.attributes["db.vector.update.has_metadata"] is True
    if _inputs_hidden(hidden):
        assert "db.vector.update.id" not in span.attributes
        assert "db.vector.namespace" not in span.attributes
        _assert_absent(span, _VECTOR_ID, _NAMESPACE)
    else:
        assert span.attributes["db.vector.update.id"] == _VECTOR_ID
        assert span.attributes["db.vector.namespace"] == _NAMESPACE


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("hidden", HIDDEN)
def test_query_inputs_and_results_follow_hide_settings(make_index, endpoint, in_memory_span_exporter, source, hidden):
    index = make_index(source, hidden)
    result = index.query(vector=[0.1, 0.2, 0.3], top_k=5, namespace=_NAMESPACE, filter=_FILTER)

    # The application still receives the full result.
    assert result.matches[0].id == _RESULT_ID
    assert endpoint[1][-1][1]["filter"] == _FILTER

    span = _only_span(in_memory_span_exporter)
    assert span.name == "pinecone query"
    assert span.status.status_code == StatusCode.OK
    # Counts and request parameters are kept in every case.
    assert span.attributes["db.vector.query.top_k"] == 5
    assert span.attributes["db.vector.results.count"] == 1

    if _inputs_hidden(hidden):
        assert "db.vector.namespace" not in span.attributes
        assert "db.vector.query.filter" not in span.attributes
        _assert_absent(span, _NAMESPACE, "synthetic-filter-value")
    else:
        assert span.attributes["db.vector.namespace"] == _NAMESPACE
        assert json.loads(span.attributes["db.vector.query.filter"]) == _FILTER

    if _outputs_hidden(hidden):
        assert "db.vector.results.ids" not in span.attributes
        assert "db.vector.results.scores" not in span.attributes
        _assert_absent(span, _RESULT_ID)
    else:
        assert json.loads(span.attributes["db.vector.results.ids"]) == [_RESULT_ID]
        assert json.loads(span.attributes["db.vector.results.scores"]) == [_RESULT_SCORE]


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("hidden", HIDDEN)
def test_delete_filter_and_namespace_follow_hide_inputs(make_index, endpoint, in_memory_span_exporter, source, hidden):
    index = make_index(source, hidden)
    index.delete(filter=_FILTER, namespace=_NAMESPACE)
    assert endpoint[1][-1][0] == "/vectors/delete"
    assert endpoint[1][-1][1]["filter"] == _FILTER

    span = _only_span(in_memory_span_exporter)
    assert span.name == "pinecone delete"
    assert span.attributes["db.vector.delete.all"] is False
    if _inputs_hidden(hidden):
        assert "db.vector.namespace" not in span.attributes
        assert "db.vector.query.filter" not in span.attributes
        _assert_absent(span, _NAMESPACE, "synthetic-filter-value")
    else:
        assert span.attributes["db.vector.namespace"] == _NAMESPACE
        assert json.loads(span.attributes["db.vector.query.filter"]) == _FILTER


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("hidden", HIDDEN)
def test_describe_index_stats_filter_follows_hide_inputs(make_index, endpoint, in_memory_span_exporter, source, hidden):
    index = make_index(source, hidden)
    index.describe_index_stats(filter=_FILTER)
    assert endpoint[1][-1][0] == "/describe_index_stats"

    span = _only_span(in_memory_span_exporter)
    assert span.name == "pinecone describe_index_stats"
    assert span.attributes["db.vector.stats.total_count"] == 2
    if _inputs_hidden(hidden):
        assert "db.vector.query.filter" not in span.attributes
        _assert_absent(span, "synthetic-filter-value")
    else:
        assert json.loads(span.attributes["db.vector.query.filter"]) == _FILTER


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("hidden", HIDDEN)
def test_upsert_namespace_follows_hide_inputs(make_index, in_memory_span_exporter, source, hidden):
    index = make_index(source, hidden)
    index.upsert(vectors=[{"id": "v1", "values": [0.1, 0.2, 0.3]}], namespace=_NAMESPACE)

    span = _only_span(in_memory_span_exporter)
    assert span.name == "pinecone upsert"
    assert span.attributes["db.vector.upsert.count"] == 1
    if _inputs_hidden(hidden):
        assert "db.vector.namespace" not in span.attributes
        _assert_absent(span, _NAMESPACE)
    else:
        assert span.attributes["db.vector.namespace"] == _NAMESPACE


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("hidden", HIDDEN)
def test_fetch_namespace_follows_hide_inputs(make_index, endpoint, in_memory_span_exporter, source, hidden):
    index = make_index(source, hidden)
    index.fetch(ids=[_VECTOR_ID], namespace=_NAMESPACE)
    assert endpoint[1][-1][0].startswith("/vectors/fetch?")

    span = _only_span(in_memory_span_exporter)
    assert span.name == "pinecone fetch"
    # The number of ids is not content and is kept.
    assert span.attributes["db.vector.fetch.ids_count"] == 1
    if _inputs_hidden(hidden):
        assert "db.vector.namespace" not in span.attributes
        _assert_absent(span, _NAMESPACE)
    else:
        assert span.attributes["db.vector.namespace"] == _NAMESPACE


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("hidden", CONTENT_HIDDEN)
def test_spans_use_the_configured_fi_tracer(make_index, endpoint, in_memory_span_exporter, source, hidden):
    """Error details follow the TraceConfig, which only the FI tracer applies.

    With a content hide setting on and FI_HIDE_ERROR_DETAILS unset, error
    details are hidden by default; with nothing hidden they are kept.
    """
    index = make_index(source, hidden)
    endpoint[2]["error"] = True
    with pytest.raises(Exception, match=_ERROR_TEXT):
        index.query(vector=[0.1, 0.2, 0.3], top_k=1)

    span = _only_span(in_memory_span_exporter)
    assert span.status.status_code == StatusCode.ERROR
    exception_events = [event for event in span.events if event.name == "exception"]
    assert exception_events
    for event in exception_events:
        assert "exception.type" in event.attributes

    if hidden:
        assert span.status.description is None
        for event in exception_events:
            assert "exception.message" not in event.attributes
            assert "exception.stacktrace" not in event.attributes
            assert _ERROR_TEXT not in json.dumps(dict(event.attributes), default=str)
        _assert_absent(span, _ERROR_TEXT)
    else:
        assert any(
            _ERROR_TEXT in event.attributes.get("exception.message", "")
            for event in exception_events
        )
