"""Offline driver-contract tests; no PostgreSQL or vendor credentials required."""

import asyncio

import psycopg
import psycopg2
import pytest
from fi_instrumentation import TraceConfig, using_attributes
from opentelemetry import trace
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.instrumentation.psycopg2 import Psycopg2Instrumentor
from opentelemetry.instrumentation.utils import suppress_instrumentation
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_pgvector import PgVectorInstrumentor
from traceai_pgvector._wrappers import query_attributes

SEARCH = "SELECT * FROM documents ORDER BY embedding <-> %s LIMIT 5"
BATCH = "UPDATE documents SET seen = true WHERE embedding <=> %s < 0.5"


class SyntheticDriverError(Exception):
    pass


class SyntheticCursor:
    """Stands in for the network part of a driver cursor."""

    def __init__(self, connection=None):
        self._connection = connection
        self.calls = []

    def execute(self, query, params=None, **kwargs):
        self.calls.append((query, params, kwargs))
        if params == "FAIL":
            raise SyntheticDriverError("vector must have 3 dimensions")
        return self

    def executemany(self, query, params_seq=None, **kwargs):
        if params_seq is None:
            params_seq = kwargs["vars_list"]
        self.calls.append((query, list(params_seq), kwargs))
        return self

    def __del__(self):
        pass


# A real psycopg2 C-extension subclass: no immutable type is modified, and
# custom cursor factories stay usable.
class Cursor2(SyntheticCursor, psycopg2.extensions.cursor):
    pass


# psycopg cursors run psycopg.Cursor.execute, which the fixture replaces.
class Cursor3(psycopg.Cursor):
    __init__ = SyntheticCursor.__init__
    __del__ = SyntheticCursor.__del__


class AsyncCursor3(psycopg.AsyncCursor):
    __init__ = SyntheticCursor.__init__
    __del__ = SyntheticCursor.__del__


async def execute_async(self, *args, **kwargs):
    await asyncio.sleep(5 if "SLOW" in args else 0)
    return SyntheticCursor.execute(self, *args, **kwargs)


async def executemany_async(self, *args, **kwargs):
    await asyncio.sleep(0)
    return SyntheticCursor.executemany(self, *args, **kwargs)


class Connection:
    def __init__(self, cursor_factory):
        self.cursor_factory = cursor_factory

    def cursor(self):
        return self.cursor_factory(self)


def open_cursor(driver):
    if driver is psycopg:
        return Cursor3()
    return psycopg2.connect(cursor_factory=Cursor2).cursor()


@pytest.fixture
def telemetry(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(psycopg2, "connect", lambda **kwargs: Connection(kwargs["cursor_factory"]))
    monkeypatch.setattr(psycopg.Cursor, "execute", SyntheticCursor.execute)
    monkeypatch.setattr(psycopg.Cursor, "executemany", SyntheticCursor.executemany)
    monkeypatch.setattr(psycopg.AsyncCursor, "execute", execute_async)
    monkeypatch.setattr(psycopg.AsyncCursor, "executemany", executemany_async)
    instrumentor = PgVectorInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        yield provider, exporter, instrumentor
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


both_drivers = pytest.mark.parametrize("driver", [psycopg2, psycopg])


@both_drivers
@pytest.mark.parametrize("keyword", [False, True])
def test_a_search_gets_one_span(telemetry, driver, keyword):
    provider, exporter, _ = telemetry
    cursor = open_cursor(driver)
    parameters = ([0.1, 0.2],)
    with provider.get_tracer("test").start_as_current_span("parent") as parent:
        if keyword:
            result = cursor.execute(query=SEARCH, params=parameters)
        else:
            result = cursor.execute(SEARCH, parameters)
    assert result is cursor
    assert cursor.calls == [(SEARCH, parameters, {})]
    span, _ = exporter.get_finished_spans()
    assert span.parent.span_id == parent.get_span_context().span_id
    assert span.kind == trace.SpanKind.CLIENT
    assert span.name == "pgvector query"
    assert span.status.status_code == trace.StatusCode.OK
    assert dict(span.attributes) == {
        "gen_ai.span.kind": "VECTOR_DB",
        "db.system": "postgresql",
        "db.operation.name": "query",
        "db.vector.collection.name": "documents",
        "db.vector.extension": "pgvector",
        "db.vector.operator": "<->",
        "db.vector.distance_type": "l2_distance",
        "db.vector.query.metric": "l2_distance",
        "db.vector.query.type": "similarity_search",
        "db.vector.query.top_k": 5,
    }


@both_drivers
def test_context_attributes(telemetry, driver):
    _, exporter, _ = telemetry
    cursor = open_cursor(driver)
    with using_attributes(session_id="chat-42", user_id="user-7"):
        cursor.execute(SEARCH)
    cursor.execute(SEARCH)
    inside, outside = exporter.get_finished_spans()
    assert inside.attributes["session.id"] == "chat-42"
    assert inside.attributes["user.id"] == "user-7"
    assert "session.id" not in outside.attributes


@both_drivers
@pytest.mark.parametrize(
    "query",
    [
        "CREATE TABLE documents (embedding vector(3))",
        "INSERT INTO documents (embedding) VALUES (%s)",
        "SELECT 1",
        "   ",
        "/* comment only */",
        "-- comment only\n",
    ],
)
def test_other_commands_get_no_span(telemetry, driver, query):
    _, exporter, _ = telemetry
    cursor = open_cursor(driver)
    assert cursor.execute(query) is cursor
    assert cursor.executemany(query, iter([(1,), (2,)])) is cursor
    assert cursor.calls == [(query, None, {}), (query, [(1,), (2,)], {})]
    assert not exporter.get_finished_spans()


@both_drivers
def test_batch_size(telemetry, driver):
    _, exporter, _ = telemetry
    cursor = open_cursor(driver)
    rows = [([1, 2],), ([3, 4],), ([5, 6],)]
    name = "vars_list" if driver is psycopg2 else "params_seq"
    cursor.executemany(BATCH, rows)
    cursor.executemany(BATCH, **{name: rows})
    cursor.executemany(BATCH, iter(rows))
    assert [params for _, params, _ in cursor.calls] == [rows] * 3
    spans = exporter.get_finished_spans()
    assert {span.name for span in spans} == {"pgvector update"}
    # The rows of an iterator belong to the driver and are not counted.
    assert [span.attributes.get("db.vector.batch.size") for span in spans] == [3, 3, None]


def test_async_execute_batch_and_context_isolation(telemetry):
    provider, exporter, _ = telemetry

    async def run():
        async def query(operator):
            cursor = AsyncCursor3()
            with provider.get_tracer("test").start_as_current_span("parent"):
                assert await cursor.execute(query=f"SELECT embedding {operator} %s") is cursor
                assert await cursor.executemany(BATCH, [(1,), (2,)]) is cursor

        await asyncio.gather(query("<->"), query("<#>"))

    asyncio.run(run())
    spans = exporter.get_finished_spans()
    assert len(spans) == 6
    queries = [s for s in spans if s.name == "pgvector query"]
    assert {s.attributes["db.vector.distance_type"] for s in queries} == {
        "l2_distance",
        "inner_product",
    }
    assert len({s.parent.span_id for s in queries}) == 2


def test_async_span_lasts_as_long_as_the_query(telemetry):
    _, exporter, _ = telemetry

    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(AsyncCursor3().execute(SEARCH, "SLOW"), timeout=0.05)

    asyncio.run(run())
    (span,) = exporter.get_finished_spans()
    assert span.end_time - span.start_time >= 45_000_000
    assert span.status.description == "CancelledError: "


@both_drivers
def test_error_text(telemetry, driver):
    _, exporter, _ = telemetry
    with pytest.raises(SyntheticDriverError):
        open_cursor(driver).execute(SEARCH, "FAIL")
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code == trace.StatusCode.ERROR
    assert span.status.description == "SyntheticDriverError: vector must have 3 dimensions"
    assert span.attributes["error.type"].endswith("SyntheticDriverError")
    (event,) = span.events
    assert event.attributes["exception.message"] == "vector must have 3 dimensions"


@both_drivers
@pytest.mark.parametrize("hidden", [{"hide_error_details": True}, {"hide_inputs": True}])
def test_hidden_error_details_stay_hidden(telemetry, driver, hidden):
    provider, exporter, instrumentor = telemetry
    instrumentor.uninstrument()
    instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**hidden))
    with pytest.raises(SyntheticDriverError):
        open_cursor(driver).execute(SEARCH, "FAIL")
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code == trace.StatusCode.ERROR
    assert span.status.description is None
    assert "dimensions" not in str([dict(event.attributes) for event in span.events])


def test_suppression_and_double_instrument(telemetry):
    provider, exporter, instrumentor = telemetry
    instrumentor.instrument(tracer_provider=provider)
    cursor = open_cursor(psycopg2)
    with suppress_instrumentation():
        cursor.execute(SEARCH)
    assert not exporter.get_finished_spans()
    cursor.execute(SEARCH)
    assert len(exporter.get_finished_spans()) == 1


def test_uninstrument_stops_open_connections(telemetry):
    provider, exporter, instrumentor = telemetry
    cursors = [open_cursor(psycopg2), open_cursor(psycopg)]
    instrumentor.uninstrument()
    for cursor in cursors:
        cursor.execute(SEARCH)
    assert not exporter.get_finished_spans()
    instrumentor.instrument(tracer_provider=provider)
    open_cursor(psycopg2).execute(SEARCH)
    # A psycopg cursor needs no new connection.
    cursors[1].execute(SEARCH)
    assert len(exporter.get_finished_spans()) == 2


@pytest.mark.parametrize("first", [True, False])
def test_opentelemetry_driver_instrumentors_can_be_enabled_too(telemetry, first):
    provider, _, instrumentor = telemetry
    instrumentor.uninstrument()
    drivers = [Psycopg2Instrumentor(), PsycopgInstrumentor()]

    def enable_drivers():
        for driver in drivers:
            # Early releases do not recognize the installed psycopg2-binary.
            driver.instrument(tracer_provider=provider, skip_dep_check=True)

    try:
        if first:
            enable_drivers()
        instrumentor.instrument(tracer_provider=provider)
        if not first:
            enable_drivers()
        assert instrumentor.is_instrumented_by_opentelemetry
        assert all(driver.is_instrumented_by_opentelemetry for driver in drivers)
    finally:
        for driver in drivers:
            driver.uninstrument()


def test_originals_are_restored():
    def current():
        return (
            psycopg2.connect,
            psycopg.connect,
            psycopg.Cursor.execute,
            psycopg.Cursor.executemany,
            psycopg.AsyncCursor.execute,
            psycopg.AsyncCursor.executemany,
        )

    before = current()
    instrumentor = PgVectorInstrumentor()
    instrumentor.instrument(tracer_provider=TracerProvider())
    instrumentor.uninstrument()
    assert all(original is restored for original, restored in zip(before, current()))


def test_a_connection_class_keeps_its_cursors(telemetry, monkeypatch):
    """RealDictConnection and similar pick their cursor while cursor_factory is None."""
    _, _, instrumentor = telemetry
    provider = telemetry[0]

    class RowsAsDicts(Connection):
        def cursor(self):
            return (self.cursor_factory or Cursor2)(self)

    instrumentor.uninstrument()
    monkeypatch.setattr(psycopg2, "connect", lambda: RowsAsDicts(None))
    instrumentor.instrument(tracer_provider=provider)
    assert type(psycopg2.connect().cursor()) is Cursor2


@pytest.mark.parametrize(
    "query",
    [
        "SELECT '<->' FROM items",
        'SELECT "<->" FROM items',
        "SELECT 1 /* <-> */",
        "SELECT 1 -- <->\n",
        "SELECT $$<->$$",
        "SELECT $tag$<->$tag$",
        "SELECT 1 /* outer /* <-> */ comment */",
    ],
)
def test_literals_and_comments_are_not_vector_operations(query):
    assert query_attributes(query) == {}


@pytest.mark.parametrize(
    "operator,distance",
    [
        ("<->", "l2_distance"),
        ("<=>", "cosine_distance"),
        ("<#>", "inner_product"),
        ("<+>", "l1_distance"),
        ("<~>", "hamming_distance"),
        ("<%>", "jaccard_distance"),
    ],
)
def test_all_vector_operators(operator, distance):
    attributes = query_attributes(
        f"SELECT * FROM items ORDER BY embedding {operator} %s LIMIT 5"
    )
    assert attributes["db.vector.distance_type"] == distance
    assert attributes["db.vector.query.metric"] == distance
    assert attributes["db.vector.query.type"] == "similarity_search"
    assert attributes["db.vector.query.top_k"] == 5


@pytest.mark.parametrize(
    "query,operation,table",
    [
        ("SELECT id FROM docs ORDER BY e <-> %s", "query", "docs"),
        ("WITH near AS (SELECT id FROM docs ORDER BY e <-> %s) SELECT * FROM near", "query", "docs"),
        ("INSERT INTO near SELECT id FROM docs WHERE e <-> %s < 1", "insert", "near"),
        ("UPDATE docs SET n = 1 WHERE e <-> %s < 1", "update", "docs"),
        ("DELETE FROM docs WHERE e <-> %s < 1", "delete", "docs"),
        ("SELECT updated_at FROM docs ORDER BY e <-> %s", "query", "docs"),
        ('SELECT id FROM "Docs" ORDER BY e <-> %s', "query", None),
        ("SELECT %s <-> %s", "query", None),
        ("TABLE docs ORDER BY e <-> %s", "unknown", None),
    ],
)
def test_operation_and_table(query, operation, table):
    attributes = query_attributes(query)
    assert attributes["db.operation.name"] == operation
    assert attributes.get("db.vector.collection.name") == table


@pytest.mark.parametrize(
    "query,top_k",
    [
        (
            (
                "SELECT id FROM items WHERE category IN "
                "(SELECT category FROM allowed LIMIT 1) "
                "ORDER BY embedding <-> %s::vector LIMIT 10"
            ),
            10,
        ),
        (
            (
                "SELECT id FROM items WHERE category IN "
                "(SELECT category FROM allowed LIMIT 1) "
                "ORDER BY embedding <-> %s::vector"
            ),
            None,
        ),
        (
            (
                "SELECT id FROM items ORDER BY embedding <=> %s LIMIT 10 "
                "OFFSET (SELECT count(*) FROM allowed LIMIT 1)"
            ),
            10,
        ),
        ("SELECT 1 - (embedding <=> %s) AS score FROM items ORDER BY score LIMIT 7", 7),
        ("SELECT embedding <-> %s FROM items LIMIT 5;", 5),
        ("SELECT embedding <-> %s FROM items; SELECT 1 LIMIT 1", None),
        ("SELECT * FROM (SELECT embedding <-> %s FROM items LIMIT 1) sub LIMIT 10", 1),
        ("SELECT * FROM (SELECT embedding <-> %s AS d FROM items) sub LIMIT 10", None),
        (
            (
                "SELECT embedding <-> %s FROM items WHERE id IN "
                "(SELECT id FROM allowed LIMIT 1) LIMIT 10"
            ),
            10,
        ),
    ],
)
def test_vector_top_k_respects_query_level(query, top_k):
    assert query_attributes(query).get("db.vector.query.top_k") == top_k


def test_long_inline_vectors():
    vector = str([0.123456789] * 4000)
    attributes = query_attributes(
        f"SELECT 1 - (e <=> '{vector}') FROM docs ORDER BY e <=> '{vector}' LIMIT 3"
    )
    assert attributes["db.vector.query.top_k"] == 3
    assert "0.123" not in str(attributes)


def test_bytes_and_composed():
    composed = psycopg.sql.SQL("SELECT embedding <#> %s FROM {}").format(
        psycopg.sql.SQL("docs")
    )
    assert query_attributes(b"SELECT embedding <=> %s")["db.vector.operator"] == "<=>"
    assert query_attributes(composed)["db.vector.collection.name"] == "docs"


@pytest.mark.parametrize("query", [None, "", b"", object()])
def test_unknown_query_metadata_is_empty(query):
    assert query_attributes(query) == {}


def test_failed_metadata_conversion_logs_without_private_error(caplog):
    class Query:
        def as_string(self, cursor):
            raise ValueError("secret query cannot render")

    assert query_attributes(Query()) == {}
    assert "Could not enrich pgvector query metadata" in caplog.text
    assert "secret" not in caplog.text


def test_partial_install_rolls_back(telemetry, monkeypatch):
    import traceai_pgvector

    provider, _, instrumentor = telemetry
    instrumentor.uninstrument()
    original = psycopg.Cursor.execute
    real_wrap = traceai_pgvector.wrap_function_wrapper
    calls = 0

    def failing_wrap(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic installation failure")
        return real_wrap(*args)

    monkeypatch.setattr(traceai_pgvector, "wrap_function_wrapper", failing_wrap)
    with pytest.raises(RuntimeError, match="synthetic installation failure"):
        instrumentor.instrument(tracer_provider=provider)
    assert psycopg.Cursor.execute is original
    assert not instrumentor.is_instrumented_by_opentelemetry
