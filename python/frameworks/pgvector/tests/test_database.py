"""Optional real-driver tests against a disposable localhost pgvector database.

Set PGVECTOR_TEST_PORT only for a database created for these tests. All data is
synthetic, all tables are temporary, and the only accepted host is localhost.
"""

import asyncio
import os

import psycopg
import psycopg2
import psycopg2.extras
import pytest
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.instrumentation.psycopg2 import Psycopg2Instrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_pgvector import PgVectorInstrumentor

PORT = os.environ.get("PGVECTOR_TEST_PORT")
pytestmark = pytest.mark.skipif(
    not PORT, reason="Requires disposable localhost pgvector database"
)
SEARCH = "SELECT id FROM items ORDER BY embedding <-> %s::vector LIMIT 1"


@pytest.fixture
def traced():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield provider, exporter
    PgVectorInstrumentor().uninstrument()
    provider.shutdown()


@pytest.fixture
def dsn():
    dsn = f"host=127.0.0.1 port={int(PORT)} dbname=postgres user=postgres password=synthetic-local-only"
    # Extension creation is a one-time setup operation, not an application span.
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
    return dsn


def fill(cursor):
    cursor.execute("CREATE TEMP TABLE items (id integer, embedding vector(3))")
    cursor.executemany(
        "INSERT INTO items VALUES (%s, %s::vector)",
        iter([(1, "[1,2,3]"), (2, "[2,3,4]")]),
    )


@pytest.mark.parametrize("driver", [psycopg2, psycopg])
def test_real_sync_driver_and_type_registration(dsn, traced, driver):
    provider, exporter = traced
    if driver is psycopg2:
        from pgvector.psycopg2 import register_vector
    else:
        from pgvector.psycopg import register_vector
    PgVectorInstrumentor().instrument(tracer_provider=provider)
    connection = driver.connect(dsn)
    try:
        register_vector(connection)
        cursor = connection.cursor()
        fill(cursor)
        cursor.execute(SEARCH, ("[1,2,3]",))
        assert cursor.fetchone()[0] == 1
        with pytest.raises(driver.Error):
            cursor.execute(SEARCH, ("[1,2]",))
    finally:
        connection.close()
    search, failed = exporter.get_finished_spans()
    assert search.name == "pgvector query"
    assert search.attributes["db.vector.collection.name"] == "items"
    assert search.attributes["db.vector.query.top_k"] == 1
    assert failed.status.description.startswith("DataException: different vector dimensions 3 and 2")


def test_a_psycopg_connection_that_is_open_already(dsn, traced):
    provider, exporter = traced
    with psycopg.connect(dsn) as connection:
        PgVectorInstrumentor().instrument(tracer_provider=provider)
        fill(connection.cursor())
        assert connection.execute(SEARCH, ("[1,2,3]",)).fetchone()[0] == 1
    (span,) = exporter.get_finished_spans()
    assert span.name == "pgvector query"


def test_rows_of_a_dict_connection_stay_dicts(dsn, traced):
    PgVectorInstrumentor().instrument(tracer_provider=traced[0])
    connection = psycopg2.connect(dsn, connection_factory=psycopg2.extras.RealDictConnection)
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT 1 AS one")
        assert cursor.fetchone() == {"one": 1}
    finally:
        connection.close()


@pytest.mark.parametrize("opentelemetry_first", [True, False])
@pytest.mark.parametrize("driver", [psycopg2, psycopg])
def test_next_to_the_opentelemetry_instrumentors(dsn, traced, driver, opentelemetry_first):
    provider, exporter = traced
    others = Psycopg2Instrumentor() if driver is psycopg2 else PsycopgInstrumentor()
    instrumentors = [others, PgVectorInstrumentor()]
    try:
        for instrumentor in instrumentors if opentelemetry_first else reversed(instrumentors):
            instrumentor.instrument(tracer_provider=provider, skip_dep_check=True)
        connection = driver.connect(dsn)
        try:
            cursor = connection.cursor()
            fill(cursor)
            exporter.clear()
            cursor.execute(SEARCH, ("[1,2,3]",))
            assert cursor.fetchone()[0] == 1
            names = sorted(span.name for span in exporter.get_finished_spans())
        finally:
            connection.close()
    finally:
        others.uninstrument()
    assert names == ["SELECT", "pgvector query"]


@pytest.mark.parametrize("query", ["   ", "/* comment only */"])
def test_real_driver_tokenless_query_contract(dsn, traced, query):
    provider, exporter = traced
    PgVectorInstrumentor().instrument(tracer_provider=provider)
    with (
        psycopg2.connect(dsn) as connection,
        connection.cursor() as cursor,
        pytest.raises(psycopg2.ProgrammingError),
    ):
        cursor.execute(query)
    with psycopg.connect(dsn) as connection, connection.cursor() as cursor:
        cursor.execute(query)
    assert not exporter.get_finished_spans()


def test_real_async_driver_and_type_registration(dsn, traced):
    provider, exporter = traced
    from pgvector.psycopg import register_vector_async

    PgVectorInstrumentor().instrument(tracer_provider=provider)

    async def run():
        async with await psycopg.AsyncConnection.connect(dsn) as connection:
            await register_vector_async(connection)
            async with connection.cursor() as cursor:
                await cursor.execute(
                    "CREATE TEMP TABLE items (id integer, embedding vector(3))"
                )
                await cursor.executemany(
                    query="INSERT INTO items VALUES (%s, %s::vector)",
                    params_seq=iter([(1, "[1,2,3]"), (2, "[2,3,4]")]),
                )
                await cursor.execute(query=SEARCH, params=("[1,2,3]",))
                assert (await cursor.fetchone())[0] == 1

    asyncio.run(run())
    (span,) = exporter.get_finished_spans()
    assert span.attributes["db.vector.distance_type"] == "l2_distance"
