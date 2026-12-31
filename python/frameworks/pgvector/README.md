# traceAI-pgvector

Trace the pgvector commands that your program sends to PostgreSQL with psycopg2 or psycopg in Future AGI.

## Install

The default installation includes psycopg2 and the pgvector Python type adapters:

```bash
pip install traceAI-pgvector
```

For psycopg 3, including asynchronous connections:

```bash
pip install 'traceAI-pgvector[psycopg]'
```

Your PostgreSQL database must have the pgvector extension installed. Set `DATABASE_URL` to your database connection string and configure `FI_API_KEY` and `FI_SECRET_KEY` for Future AGI. Keep these values in your environment, not in source code.

## Trace a vector search

With psycopg2, enable instrumentation **before opening connections or starting a connection pool**.

```python
import os

import psycopg2
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from traceai_pgvector import PgVectorInstrumentor

provider = register(project_name="pgvector-search", project_type=ProjectType.OBSERVE)
instrumentor = PgVectorInstrumentor()
instrumentor.instrument(tracer_provider=provider)

connection = psycopg2.connect(os.environ["DATABASE_URL"])
try:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cursor.execute(
                "CREATE TEMP TABLE documents (id integer, embedding vector(3))"
            )
            # Explicit casts work without registering Python type adapters.
            cursor.executemany(
                "INSERT INTO documents VALUES (%s, %s::vector)",
                iter([(1, "[0.1,0.2,0.3]"), (2, "[0.4,0.5,0.6]")]),
            )
            cursor.execute(
                "SELECT id FROM documents ORDER BY embedding <-> %s::vector LIMIT 5",
                ("[0.1,0.2,0.3]",),
            )
            print(cursor.fetchall())
finally:
    connection.close()
    provider.force_flush()
    instrumentor.uninstrument()
```

Open the **pgvector-search** project in Future AGI to inspect the database spans. Queries inside an existing application span appear as its children.

If you already use `pgvector.psycopg2.register_vector()` or `pgvector.psycopg.register_vector()`, keep that setup: type registration controls data adaptation, not tracing.

## Psycopg 3 and async queries

Use the same instrumentation setup above. Both `psycopg.connect()` and `psycopg.Connection.connect()` are supported. For async applications, use `psycopg.AsyncConnection.connect()`:

```python
import asyncio
import os

import psycopg
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from traceai_pgvector import PgVectorInstrumentor

provider = register(
    project_name="pgvector-async-search", project_type=ProjectType.OBSERVE
)
PgVectorInstrumentor().instrument(tracer_provider=provider)


async def search():
    async with await psycopg.AsyncConnection.connect(
        os.environ["DATABASE_URL"]
    ) as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                query="SELECT '[0.1,0.2,0.3]'::vector <=> %s::vector",
                params=("[0.4,0.5,0.6]",),
            )
            print(await cursor.fetchone())


try:
    asyncio.run(search())
finally:
    provider.force_flush()
    PgVectorInstrumentor().uninstrument()
```

This example expects the `vector` extension to be enabled in your database.

## Captured data

- Each `execute` or `executemany` call with a pgvector operator produces one CLIENT span: `pgvector query`, `pgvector insert`, `pgvector update` or `pgvector delete`. Other SQL, such as CREATE or an INSERT without an operator, gets no span. To record it too, enable the OpenTelemetry instrumentor of your driver (`PsycopgInstrumentor` or `Psycopg2Instrumentor`) next to this one, before or after it.
- The operator is recorded as `db.vector.operator` and `db.vector.distance_type`: `<->` (L2), `<=>` (cosine), `<#>` (inner product), `<+>` (L1), `<~>` (Hamming), and `<%>` (Jaccard). Quoted literals and comments do not count.
- `db.vector.collection.name` holds the first table of the command, unless its name is quoted. `ORDER BY` searches add `db.vector.query.type`, and a literal numeric `LIMIT` adds `db.vector.query.top_k`; parameterized limits are not inferred from parameter values.
- `executemany` adds `db.vector.batch.size` when the rows are a list or another collection with a length. Iterators are left to the driver and not counted.
- A failed command sets the status ERROR with the text `<class>: <message>` and records the exception. The message of PostgreSQL can quote a value of the command; set `FI_HIDE_ERROR_DETAILS=true` or a hide setting for inputs or outputs to leave it out. Your application gets the original exception.
- The query text, parameter values, embeddings and database connection details are not recorded.
- Every span has the attribute `gen_ai.span.kind` with the value `VECTOR_DB`.
- On Python 3.10 and later, spans also carry what you set with `using_attributes` and the related context managers: session, user, metadata, tags, and the prompt template with its variables. The `FI_HIDE_*` and redaction settings, `register(trace_config=...)` (`fi-instrumentation-otel` 1.5.3 or later) and `instrument(config=TraceConfig(...))` apply to these values and to error messages. `register()` may come before or after `instrument()`.

## Connection lifecycle and scope

With psycopg (version 3), connections that are already open are traced too. With psycopg2, only connections opened after `instrument()` are traced. Custom cursor factories passed to `connect(cursor_factory=...)` are preserved. For psycopg2, a cursor class chosen for one cursor or by a connection class such as `RealDictConnection` is not traced. Server-side cursors, COPY operations and other drivers such as asyncpg are outside this package's tracing scope.

`uninstrument()` restores the drivers and stops tracing on connections that remain open.

## License

Apache License 2.0
