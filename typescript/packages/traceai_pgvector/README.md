# @traceai/pgvector

Trace PostgreSQL queries with pgvector distance metrics, vector dimensions, result counts, and database errors using OpenTelemetry.

## Install

Use the JavaScript `pg` driver (8.x) and a PostgreSQL database with the pgvector extension. The example uses Node.js 22 or later.

```bash
npm install @traceai/pgvector pg pgvector @opentelemetry/sdk-node@^0.202.0 @opentelemetry/exporter-trace-otlp-http@^0.202.0
```

## Configure tracing

Start your OpenTelemetry SDK before loading `pg`. Reuse an existing SDK/provider if your application already has one; do not create a second provider. For Future AGI authentication and exporter setup, see [fi-core](../fi-core/README.md).

The standard OTLP exporter reads `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` and `OTEL_EXPORTER_OTLP_TRACES_HEADERS`. Point these at your collector or configured trace endpoint. For a local collector:

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://localhost:4318/v1/traces
```

Save this as `search.cjs`. Set `DATABASE_URL` to your database connection string before running it.

```javascript
const { NodeSDK } = require("@opentelemetry/sdk-node");
const { OTLPTraceExporter } = require("@opentelemetry/exporter-trace-otlp-http");
const { PgVectorInstrumentation } = require("@traceai/pgvector");

const instrumentation = new PgVectorInstrumentation({
  traceConfig: { hideInputs: true, hideOutputs: true },
});
const sdk = new NodeSDK({
  traceExporter: new OTLPTraceExporter(),
  instrumentations: [instrumentation],
});
sdk.start();

const pg = require("pg");
const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });

async function main() {
  try {
    // Dynamic import works with both CommonJS and ESM pgvector releases.
    const pgvector = await import("pgvector");
    const result = await pool.query(
      "SELECT id FROM documents ORDER BY embedding <=> $1::vector LIMIT $2",
      [pgvector.toSql([0.1, 0.2, 0.3]), 5],
    );
    console.log(result.rows);
  } finally {
    await pool.end();
    instrumentation.disable();
    await sdk.shutdown();
  }
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
```

The example expects a `documents` table with an `embedding vector(3)` column. To create sample data:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE documents (id integer PRIMARY KEY, embedding vector(3));
INSERT INTO documents VALUES (1, '[0.1,0.2,0.3]'), (2, '[0.4,0.2,0.1]');
```

Run `node search.cjs`. In your trace viewer, find the `pgvector vectorSearch` span. It includes the cosine distance metric, three query dimensions, the requested limit, and the number of returned rows.

### If pg was already imported

After enabling the instrumentation and registering it with your SDK, call `instrumentation.manuallyInstrument(pg)` with the imported module. This also supports ESM applications whose imports load `pg` before setup. Calling it repeatedly does not add duplicate wrappers. `disable()` restores the query method, and `enable()` restores instrumentation for manually registered modules.

With `@opentelemetry/instrumentation-pg` for the same driver (also through an auto-instrumentation bundle), each query gets a span from both packages. Enable only one of them if you want one span for a query. Register this package after `@opentelemetry/instrumentation-pg`: in the other order each query has two spans of that package.

## Configuration

Pass package settings under `instrumentationConfig`, and privacy settings under `traceConfig`:

```typescript
new PgVectorInstrumentation({
  instrumentationConfig: { captureQueries: false },
  traceConfig: { hideInputs: true, hideOutputs: true },
});
```

| Setting | Behavior |
| --- | --- |
| `enabled` | Enables automatic instrumentation; defaults to `true`. |
| `captureQueries` | Includes SQL text, truncated after 1,000 characters; defaults to `false`. |
| `captureStatements` | Deprecated alias for `captureQueries`. An explicit `captureQueries` value takes precedence. |
| `captureParameters`, `captureQueryVectors`, `captureResultVectors` | Deprecated, ignored settings. Raw parameters, vectors, and row contents are never exported by this package. |
| `vectorOnly` | Traces only queries that look like vector queries (see [Vector-only mode](#vector-only-mode)); every other query runs without a span. Defaults to `false`. `@traceai/auto` turns this on when it enables pgvector. |

`traceConfig.hideInputs` and `hideInputText` suppress SQL even when `captureQueries` is enabled. Use `hideErrorDetails` to suppress exception text and stacks; it is also enabled by default when `hideInputs` or `hideOutputs` is true. These are the real fi-core options, not `maskInputs` or `maskOutputs`. Corresponding fi-core environment settings, including `FI_HIDE_INPUTS` and `FI_HIDE_ERROR_DETAILS`, also apply.

SQL and database error messages can contain sensitive data. Leave statement capture off unless you need it, and enable error-detail hiding for applications that process private content.

### Vector-only mode

With `vectorOnly: true`, the query text decides. Comments and quoted identifiers are ignored, and operators inside string literals do not count. A query is traced when it has:

- a pgvector-only distance operator: `<=>`, `<+>`, `<~>` or `<%>`;
- a cast to `vector`, `halfvec` or `sparsevec`, or one of those names followed by `(`, as in `$1::vector` or `vector(3)`;
- a `CREATE INDEX ... USING hnsw` or `USING ivfflat` statement; or
- the `<->` or `<#>` operator on its own, unless the same query also has one of these:
  - a function call whose name starts with `ST_`, as PostGIS functions do;
  - a cast to `geometry`, `geography`, `box2d`, `box3d`, `box`, `point`, `polygon` or `circle`;
  - one of those type names and a quoted literal right after the operator, such as `<-> point '(1,2)'`;
  - a `similarity`, `word_similarity` or `strict_word_similarity` call;
  - a full-text search function such as `to_tsvector(...)` or `plainto_tsquery(...)`, or a cast to `tsvector` or `tsquery`;
  - a quoted literal right after the operator that does not start with `[`, such as `<-> 'jon'` (a vector literal such as `'[0.1,0.2]'` still counts).

`<->` and `<#>` inside a longer operator do not count: the trigram word-distance operators `<<->`, `<->>`, `<<<->` and `<->>>`, and the PostGIS box-distance operators `<<->>` and `<<#>>`.

A `<->` or `<#>` query whose other operand is an untyped parameter, such as `ORDER BY embedding <-> $1`, is traced, because the query text cannot tell it from vector search. That includes trigram and PostGIS nearest-neighbour queries written that way, such as `ORDER BY name <-> $1` on a text column. Every other query runs without a span.

The same rules decide span metadata when `vectorOnly` is off: a `SELECT` or `WITH` query with a distance operator that counts becomes a `pgvector vectorSearch` span.

## Span behavior

- `Client.query` produces one execution span. `Pool.query` delegates to that method and does not produce a second execution span.
- Promise and callback queries end on completion, not on submission. Callback returns, callback context, synchronous errors, and result/error objects retain the driver's behavior.
- `pg.Query` and EventEmitter-style Submittables end on their callback, `end`, or `error`. Custom Submittables that are immutable or have neither a callback nor an emitter pass through without a span.
- This package does not instrument connection setup or pool acquisition. A pool acquisition failure is not a query execution.
- Every traced query has `fi.span.kind=VECTOR_DB`. Only a `SELECT` or `WITH` query with a pgvector distance operator gets vector search metadata. Vector detection is heuristic: it recognizes distance operators and explicit vector types, not your database schema (see [Vector-only mode](#vector-only-mode)).

| Attribute | Meaning |
| --- | --- |
| `db.system` | `postgresql` |
| `db.operation.name` | `query`, `insert`, `update`, `delete`, or `vectorSearch` |
| `fi.span.kind` | `VECTOR_DB` on every traced query |
| `db.collection.name` | The table that the statement reads or writes first, without its schema. Read from the SQL text without its string literals and comments; omitted when the name is not certain |
| `db.operation.type` | `vector_search` when a distance operator is detected |
| `db.vector.distance_metric` | `l2`, `inner_product`, `cosine`, `l1`, `hamming`, or `jaccard` |
| `db.vector.query.dimensions` | Dimensions of a dense numeric vector parameter directly following a distance operator, including `pgvector.toSql()` strings |
| `db.vector.query.top_k` | A single numeric `LIMIT`, including a bound parameter; omitted when ambiguous |
| `db.response.returned_rows` | Number of rows in a single query result |
| `db.response.affected_rows` | Numeric `rowCount`, when available |
| `db.statement` | Opt-in SQL text |

These attributes are read from the start of the SQL text: up to 1,000,000 characters outside of literals and comments, and up to 200,000 literals, quoted names, comments, and doubled quotes and backslashes in them. In a longer statement, such as one with a million values, an operator or a `LIMIT` after that is not seen. The statement itself always goes to the database unchanged.

No metrics or logs exporter is installed.

## Troubleshooting

**No spans:** register the instrumentation with your SDK and load it before `pg`, or call `manuallyInstrument(pg)` after imports. Await SDK shutdown in short-lived scripts.

**Duplicate query spans:** disable other PostgreSQL query instrumentation in your auto-instrumentation bundle.

**No vector dimensions:** use `pgvector.toSql()` for a dense vector parameter immediately following the distance operator. SQL expressions, column-to-column comparisons, and sparse/bit vectors do not expose dense query dimensions.

## Upgrade notes

Upgrading from 0.1.x changes the span shape:

- Span names are `pgvector vectorSearch` for a `SELECT` or `WITH` query with a pgvector distance operator, and `pgvector insert`, `pgvector update`, `pgvector delete` or `pgvector query` for everything else, named after the SQL command.
- A statement that is not a `SELECT` or `WITH` query is no longer named `pgvector vectorSearch`. For example, an `INSERT` with a `::vector` cast is now `pgvector insert`, with no `db.operation.type=vector_search`.
- A `<->` or `<#>` query that is PostGIS, trigram or full-text distance (see [Vector-only mode](#vector-only-mode)) is now `pgvector query`, not `pgvector vectorSearch`.
- `fi.span.kind=VECTOR_DB` is still set on every traced query.
- `db.collection.name` of `sales.docs` is `docs`; it was the schema, `sales`. A quoted name is complete: `"My docs"` gives `My docs`, it was `My`. For `FROM ONLY docs` the name is `docs`, it was `ONLY`. The name is omitted when it is not certain, for example for a subquery, a function, a name of the query's own `WITH`, or after a plain literal with a backslash directly before a quote. It is also omitted for several statements in one text that start with `BEGIN` or `SET`, for `PREPARE`, `DECLARE … CURSOR`, `CREATE TABLE … AS`, `CREATE VIEW` and `COPY (SELECT …)`, and for a query with `extract(…)` that has brackets inside brackets.
- `db.vector.distance_metric` now also reports `l1`, `hamming` and `jaccard`. `db.vector.query.top_k` now reads a bound `LIMIT` parameter, and `db.vector.query.dimensions` reads only the parameter right after the distance operator.
- `Pool.query` no longer produces a second span for the same query.
- `vectorOnly: true` keeps tracing only pgvector queries. Operators inside string literals and comments no longer count.

## License

Apache-2.0
