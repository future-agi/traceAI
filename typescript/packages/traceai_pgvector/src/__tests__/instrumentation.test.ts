import { context, diag, trace, SpanStatusCode } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import {
  BasicTracerProvider,
  InMemorySpanExporter,
  SimpleSpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { createServer } from "http";
import { AddressInfo } from "net";
import { PgVectorInstrumentation, isPatched } from "../instrumentation";

// Real pg query normalization, return contracts, and Pool -> Client delegation.
// Only transport is replaced: nothing connects to a database or vendor.
const versions = [
  ["8.0.0 (floor)", require("pg-floor")],
  ["8.23.1 (current)", require("pg")],
] as const;
const sql = "SELECT id FROM documents ORDER BY embedding <=> $1::vector LIMIT $2";
const result = { rows: [{ id: 1, embedding: "private-result-vector" }], rowCount: 1 };
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

function controlledClient(pg: any, options: Record<string, unknown> = {}) {
  const client = new pg.Client({ host: "127.0.0.1", user: "synthetic", database: "synthetic", ...options });
  const submitted: any[] = [];
  client._pulseQueryQueue = () => {
    const queue = client._queryQueue ?? client.queryQueue;
    if (queue.length) submitted.push(queue.shift());
  };
  return { client, submitted };
}

for (const [version, pg] of versions) {
  describe(`pg ${version}`, () => {
    let instrumentation: PgVectorInstrumentation;
    let exporter: InMemorySpanExporter;
    let provider: BasicTracerProvider;
    let manager: AsyncLocalStorageContextManager;
    let originalQuery: Function;
    let originalPoolQuery: Function;

    beforeEach(() => {
      originalQuery = pg.Client.prototype.query;
      originalPoolQuery = pg.Pool.prototype.query;
      exporter = new InMemorySpanExporter();
      provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
      manager = new AsyncLocalStorageContextManager().enable();
      context.setGlobalContextManager(manager);
      instrumentation = new PgVectorInstrumentation({ instrumentationConfig: { enabled: false } });
      instrumentation.setTracerProvider(provider);
      instrumentation.enable();
      instrumentation.manuallyInstrument(pg);
    });

    afterEach(async () => {
      instrumentation.disable();
      // Also clean up the broken baseline so independent tests still diagnose it.
      pg.Client.prototype.query = originalQuery;
      pg.Pool.prototype.query = originalPoolQuery;
      context.disable();
      manager.disable();
      await provider.shutdown();
    });

    test.each(["argument", "config"])("callback %s retains return and ends on database error", async (form) => {
      const { client, submitted } = controlledClient(pg);
      const callback = jest.fn();
      const returned = form === "argument"
        ? client.query(sql, ["[0.1,0.2]", 5], callback)
        : client.query({ text: sql, values: ["[0.1,0.2]", 5], callback });
      await tick();
      const earlySpans = exporter.getFinishedSpans().length;
      const error = new Error("synthetic database failure");
      submitted[0].callback(error);
      await tick();
      expect(returned).toBeUndefined();
      expect(earlySpans).toBe(0);
      expect(callback).toHaveBeenCalledWith(error);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
      expect(exporter.getFinishedSpans()[0].status.code).toBe(SpanStatusCode.ERROR);
    });

    test("Promise settles with the original result and vector metadata", async () => {
      const { client, submitted } = controlledClient(pg);
      const pending = client.query({ text: sql, values: ["[0.1,0.2,0.3]", 5] });
      expect(pending).toBeInstanceOf(Promise);
      expect(exporter.getFinishedSpans()).toHaveLength(0);
      submitted[0].callback(null, result);
      expect(await pending).toBe(result);
      const [span] = exporter.getFinishedSpans();
      expect(span.name).toBe("pgvector vectorSearch");
      expect(span.attributes).toMatchObject({
        "fi.span.kind": "VECTOR_DB",
        "db.vector.distance_metric": "cosine",
        "db.vector.query.dimensions": 3,
        "db.vector.query.top_k": 5,
        "db.response.returned_rows": 1,
        "db.response.affected_rows": 1,
      });
      expect(span.attributes["db.statement"]).toBeUndefined();
      expect(JSON.stringify(span.attributes)).not.toContain("private-result-vector");
    });

    test("Promise rejection preserves the database error", async () => {
      const { client, submitted } = controlledClient(pg);
      const pending = client.query(sql);
      const error = new Error("synthetic rejected query");
      submitted[0].callback(error);
      await expect(pending).rejects.toBe(error);
      expect(exporter.getFinishedSpans()[0].status.code).toBe(SpanStatusCode.ERROR);
    });

    test("synchronous validation errors stay synchronous", () => {
      const { client } = controlledClient(pg);
      let caught: unknown;
      let returned: any;
      try { returned = client.query(null); } catch (error) { caught = error; }
      // Consume a rejection from the old async wrapper without changing the assertion.
      returned?.catch(() => {});
      expect(caught).toBeInstanceOf(TypeError);
    });

    test.each([false, true])("real Pool delegation produces one execution span (callback=%s)", async (withCallback) => {
      const { client, submitted } = controlledClient(pg);
      const pool = new pg.Pool();
      const release = jest.fn();
      client.release = release;
      pool.connect = (callback: Function) => process.nextTick(() => callback(null, client, release));
      const callback = jest.fn();
      const pending = withCallback ? pool.query(sql, callback) : pool.query(sql);
      await tick();
      submitted[0].callback(null, result);
      if (!withCallback) expect(await pending).toBe(result);
      await tick();
      expect(exporter.getFinishedSpans()).toHaveLength(1);
      expect(release).toHaveBeenCalledTimes(1);
      if (withCallback) {
        expect(pending).toBeUndefined();
        expect(callback).toHaveBeenCalledWith(undefined, result);
      }
      await pool.end();
    });

    test("Query Submittable retains identity and waits for end", () => {
      const { client } = controlledClient(pg);
      const query = new pg.Query(sql);
      const originalEmit = query.emit;
      const onEnd = jest.fn();
      query.on("end", onEnd);
      const returned = client.query(query);
      expect(returned).toBe(query);
      expect(exporter.getFinishedSpans()).toHaveLength(0);
      query.emit("row", { id: 1 });
      expect(exporter.getFinishedSpans()).toHaveLength(0);
      query.emit("end", result);
      expect(query.emit).toBe(originalEmit);
      expect(onEnd).toHaveBeenCalledWith(result);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
    });

    test("emitter-only Query with a client timeout finishes and restores emit", async () => {
      const { client, submitted } = controlledClient(pg, { query_timeout: 5 });
      const query = new pg.Query(sql);
      const originalEmit = query.emit;
      expect(client.query(query)).toBe(query);
      expect(submitted).toHaveLength(1);
      expect(exporter.getFinishedSpans()).toHaveLength(0);
      await new Promise((resolve) => setTimeout(resolve, 40));
      expect(exporter.getFinishedSpans()).toHaveLength(1);
      expect(exporter.getFinishedSpans()[0].status.code).toBe(SpanStatusCode.ERROR);
      expect(exporter.getFinishedSpans()[0].status.message).toBe("Query read timeout");
      expect(query.emit).toBe(originalEmit);
      expect(client._queryQueue ?? client.queryQueue).toHaveLength(0);
      query.emit("end", result);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
    });

    test("emitter-only Query with timeout still finishes on successful end", () => {
      const { client, submitted } = controlledClient(pg, { query_timeout: 100 });
      const query = new pg.Query(sql);
      const originalEmit = query.emit;
      client.query(query);
      submitted[0].callback(null, result); // pg's timeout wrapper clears the timer.
      query.emit("end", result);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
      expect(exporter.getFinishedSpans()[0].status.code).toBe(SpanStatusCode.OK);
      expect(query.emit).toBe(originalEmit);
    });

    test("Query error events retain EventEmitter's unhandled-error contract", () => {
      const { client } = controlledClient(pg);
      const query = new pg.Query(sql);
      client.query(query);
      const error = new Error("synthetic unhandled query error");
      expect(() => new pg.Query(sql).emit("error", error)).toThrow(/synthetic unhandled query error/);
      expect(() => query.emit("error", error)).toThrow(/synthetic unhandled query error/);
      expect(exporter.getFinishedSpans()[0].status.code).toBe(SpanStatusCode.ERROR);
    });

    test("Query callback keeps this, arguments, and thrown application errors", () => {
      const { client, submitted } = controlledClient(pg);
      const applicationError = new Error("application callback failed");
      const receiver = {};
      const callback = jest.fn(function (this: any, ...args: any[]) {
        expect(this).toBe(receiver);
        expect(args).toEqual([null, result]);
        throw applicationError;
      });
      const query = new pg.Query({ text: sql, callback });
      client.query(query);
      expect(() => submitted[0].callback.call(receiver, null, result)).toThrow(applicationError);
      expect(query.callback).toBe(callback);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
      expect(exporter.getFinishedSpans()[0].status.code).toBe(SpanStatusCode.OK);
    });

    test("completion callbacks run under caller context, not the database span", () => {
      const { client, submitted } = controlledClient(pg);
      const parent = provider.getTracer("test").startSpan("caller");
      const seen: string[] = [];
      context.with(trace.setSpan(context.active(), parent), () => {
        client.query(sql, () => seen.push(trace.getActiveSpan()!.spanContext().spanId));
      });
      submitted[0].callback(null, result);
      expect(seen).toEqual([parent.spanContext().spanId]);
      parent.end();
    });

    test("ordinary SQL preserves VECTOR_DB span kind without vector search metadata", async () => {
      const { client, submitted } = controlledClient(pg);
      const pending = client.query("SELECT '<=>' AS operator /* <-> */ FROM documents");
      submitted[0].callback(null, result);
      await pending;
      const span = exporter.getFinishedSpans()[0];
      expect(span.name).toBe("pgvector query");
      expect(span.attributes["fi.span.kind"]).toBe("VECTOR_DB");
      expect(span.attributes["db.operation.type"]).toBeUndefined();
      expect(span.attributes["db.vector.distance_metric"]).toBeUndefined();
    });

    test("disable restores originals and enable can instrument again", async () => {
      expect(isPatched()).toBe(true);
      instrumentation.disable();
      expect(pg.Client.prototype.query).toBe(originalQuery);
      expect(pg.Pool.prototype.query).toBe(originalPoolQuery);
      expect(isPatched()).toBe(false);
      instrumentation.enable();
      instrumentation.manuallyInstrument(pg);
      instrumentation.manuallyInstrument(pg);
      const { client, submitted } = controlledClient(pg);
      const pending = client.query(sql);
      submitted[0].callback(null, result);
      await pending;
      expect(exporter.getFinishedSpans()).toHaveLength(1);
    });

    test("config changes take effect without repatching", async () => {
      const config = { enabled: true, captureQueries: true };
      instrumentation.setConfig(config);
      const { client, submitted } = controlledClient(pg);
      const pending = client.query(sql);
      submitted[0].callback(null, result);
      await pending;
      expect(exporter.getFinishedSpans()[0].attributes["db.statement"]).toBe(sql);
    });

    test("frozen callback configs are not mutated", () => {
      const { client, submitted } = controlledClient(pg);
      const callback = jest.fn();
      const config = Object.freeze({ text: sql, values: ["[1,2]", 5], callback });
      expect(client.query(config)).toBeUndefined();
      submitted[0].callback(null, result);
      expect(config.callback).toBe(callback);
      expect(callback).toHaveBeenCalledWith(null, result);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
    });

    test("a callback config with private fields does the same as without tracing", () => {
      class Config {
        #text = sql;
        get text() { return this.#text; }
        callback = jest.fn();
      }
      const outcome = (query: Function) => {
        const { client, submitted } = controlledClient(pg);
        const config = new Config();
        try { query.call(client, config); } catch (error) { return (error as Error).message; }
        submitted[0].callback(null, result);
        return [submitted[0].text, config.callback.mock.calls];
      };
      // The current pg copies the config itself and cannot read this one.
      expect(outcome(pg.Client.prototype.query)).toEqual(outcome(originalQuery));
    });

    test("a logger that throws does not keep a query or its result from the application", async () => {
      diag.setLogger({ verbose() {}, debug() {}, info() {}, warn() { throw new Error("logger failed"); }, error() {} }, { suppressOverrideMessage: true });
      const getConfig = jest.spyOn(instrumentation, "getConfig").mockImplementation(() => { throw new Error("tracing failed"); });
      try {
        const { client, submitted } = controlledClient(pg);
        const notTraced = client.query(sql);
        submitted[0].callback(null, result);
        expect(await notTraced).toBe(result);
        getConfig.mockRestore();
        const pending = client.query(sql);
        submitted[1].callback(null, { ...result, get rows() { throw new Error("rows failed"); } });
        expect((await pending).rowCount).toBe(1);
      } finally {
        getConfig.mockRestore();
        diag.disable();
      }
    });

    test("callback configs retain inherited and non-enumerable query fields", () => {
      const { client, submitted } = controlledClient(pg);
      const callback = jest.fn();
      const config = Object.create({ text: sql });
      Object.defineProperty(config, "values", { value: ["[1,2]", 5] });
      config.callback = callback;
      expect(client.query(config)).toBeUndefined();
      expect(submitted[0].text).toBe(sql);
      expect(submitted[0].values).toEqual(["[1,2]", 5]);
      submitted[0].callback(null, result);
      expect(config.callback).toBe(callback);
    });

    test("a second instrumentor cannot duplicate or remove the first one's patch", async () => {
      const second = new PgVectorInstrumentation({ instrumentationConfig: { enabled: false } });
      second.setTracerProvider(provider);
      second.enable();
      second.manuallyInstrument(pg);
      second.disable();
      const { client, submitted } = controlledClient(pg);
      const pending = client.query(sql);
      submitted[0].callback(null, result);
      await pending;
      expect(exporter.getFinishedSpans()).toHaveLength(1);
    });

    test("a statement with a file in it reaches the database", async () => {
      const { client, submitted } = controlledClient(pg);
      const text = `INSERT INTO files(body) VALUES ('${"it''s ".repeat(4_000_000)}')`;
      const pending = client.query(text);
      expect(submitted[0].text).toBe(text);
      submitted[0].callback(null, result);
      await pending;
      expect(exporter.getFinishedSpans()[0].attributes["db.collection.name"]).toBe("files");
    });

    describe("an error of the instrumentation does not reach the application", () => {
      const reader = require("../queryAttributes");
      const core = require("@traceai/fi-core");
      const failure = () => { throw new Error("instrumentation failed"); };
      const places: Array<[string, () => void]> = [
        ["isVectorOnlyQuery", () => { jest.spyOn(instrumentation, "vectorOnly", "get").mockReturnValue(true); jest.spyOn(reader, "isVectorOnlyQuery").mockImplementation(failure); }],
        ["queryAttributes", () => { jest.spyOn(reader, "queryAttributes").mockImplementation(failure); }],
        ["startSpan", () => { jest.spyOn(core.FITracer.prototype, "startSpan").mockImplementation(failure); }],
        ["the span at the end", () => { jest.spyOn(core.FITracer.prototype, "startSpan").mockReturnValue({ setAttribute: failure, setStatus: failure, recordException: failure, end: failure, spanContext: failure }); }],
      ];
      afterEach(() => jest.restoreAllMocks());

      test.each(places)("%s", async (_name, breakIt) => {
        breakIt();
        const { client, submitted } = controlledClient(pg);
        const byPromise = client.query({ text: sql, values: [1] });
        const callback = jest.fn();
        client.query(sql, [2], callback);
        expect(submitted.map(query => [query.text, query.values])).toEqual([[sql, [1]], [sql, [2]]]); // Each one once.
        submitted[0].callback(null, result);
        submitted[1].callback(null, result);
        await expect(byPromise).resolves.toBe(result);
        expect(callback.mock.calls).toEqual([[null, result]]);
      });
    });

    test("records its own span next to another instrumentation of pg, and leaves that one in place", async () => {
      instrumentation.disable();
      const original = pg.Client.prototype.query;
      const other = jest.fn(function (this: any, ...args: any[]) { return original.apply(this, args); });
      Object.assign(other, { __wrapped: true, __original: original, __unwrap: () => {} }); // As OpenTelemetry marks its wrappers.
      pg.Client.prototype.query = other;
      try {
        instrumentation.enable();
        const { client, submitted } = controlledClient(pg);
        const pending = client.query(sql);
        submitted[0].callback(null, result);
        await pending;
        expect(other).toHaveBeenCalledTimes(1);
        expect(exporter.getFinishedSpans()).toHaveLength(1);
        instrumentation.disable();
        expect(pg.Client.prototype.query).toBe(other);
      } finally {
        instrumentation.disable();
        pg.Client.prototype.query = original;
      }
    });

    test("in-flight callbacks still complete after disable", () => {
      const { client, submitted } = controlledClient(pg);
      const callback = jest.fn();
      client.query(sql, callback);
      instrumentation.disable();
      submitted[0].callback(null, result);
      expect(callback).toHaveBeenCalledWith(null, result);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
    });

    test("a callback passed alongside a Query preserves identity and precedence", () => {
      const { client, submitted } = controlledClient(pg);
      const callback = jest.fn();
      const ignored = jest.fn();
      const query = new pg.Query({ text: sql, callback });
      expect(client.query(query, ignored)).toBe(query);
      submitted[0].callback(null, result);
      expect(callback).toHaveBeenCalledTimes(1);
      expect(ignored).not.toHaveBeenCalled();
      expect(query.callback).toBe(callback);
    });

    test("Query with callback argument completes without becoming a Promise", () => {
      const { client, submitted } = controlledClient(pg);
      const callback = jest.fn();
      const query = new pg.Query(sql);
      expect(client.query(query, callback)).toBe(query);
      submitted[0].callback(null, result);
      expect(query.callback).toBe(callback);
      expect(callback).toHaveBeenCalledWith(null, result);
      expect(exporter.getFinishedSpans()).toHaveLength(1);
    });

    if (version.startsWith("8.23.1")) {
      test.each(["success", "error"])("Query third-argument callback finishes on %s and restores callback", (outcome) => {
        const { client, submitted } = controlledClient(pg);
        const query = new pg.Query(sql);
        const originalEmit = query.emit;
        const callback = jest.fn();
        expect(client.query(query, undefined, callback)).toBe(query);
        expect(exporter.getFinishedSpans()).toHaveLength(0);
        const error = new Error("synthetic third-argument query failure");
        if (outcome === "error") submitted[0].handleError(error);
        else {
          submitted[0]._results = result;
          submitted[0].handleReadyForQuery();
        }
        expect(callback).toHaveBeenCalledWith(...(outcome === "error" ? [error] : [null, result]));
        expect(query.callback).toBe(callback);
        expect(query.emit).toBe(originalEmit);
        expect(exporter.getFinishedSpans()).toHaveLength(1);
        expect(exporter.getFinishedSpans()[0].status.code).toBe(outcome === "error" ? SpanStatusCode.ERROR : SpanStatusCode.OK);
      });
    }

    if (version.startsWith("8.23.1")) {
      test("Query callback in second argument takes precedence over third", () => {
        const { client, submitted } = controlledClient(pg);
        const query = new pg.Query(sql);
        const preferred = jest.fn();
        const ignored = jest.fn();
        expect(client.query(query, preferred, ignored)).toBe(query);
        submitted[0].handleError(new Error("synthetic failure"));
        expect(preferred).toHaveBeenCalledTimes(1);
        expect(ignored).not.toHaveBeenCalled();
        expect(query.callback).toBe(preferred);
        expect(exporter.getFinishedSpans()).toHaveLength(1);
      });
    }

    test("immutable custom Submittables pass through without inventing completion", () => {
      const { client, submitted } = controlledClient(pg);
      const callback = jest.fn();
      const query = Object.freeze({ submit() {}, callback });
      expect(client.query(query)).toBe(query);
      submitted[0].callback(null, result);
      expect(callback).toHaveBeenCalledWith(null, result);
      expect(exporter.getFinishedSpans()).toHaveLength(0);
    });

    test("captureStatements alias works and explicit captureQueries false wins", async () => {
      const { client, submitted } = controlledClient(pg);
      instrumentation.setConfig({ captureStatements: true });
      const first = client.query(sql);
      submitted[0].callback(null, result);
      await first;
      expect(exporter.getFinishedSpans()[0].attributes["db.statement"]).toBe(sql);
      instrumentation.setConfig({ captureStatements: true, captureQueries: false });
      const second = client.query(sql);
      submitted[1].callback(null, result);
      await second;
      expect(exporter.getFinishedSpans()[1].attributes["db.statement"]).toBeUndefined();
    });

    test("environment privacy settings suppress opt-in SQL and error text", async () => {
      const prior = process.env.FI_HIDE_INPUTS;
      process.env.FI_HIDE_INPUTS = "true";
      try {
        instrumentation.setConfig({ captureQueries: true });
        const { client, submitted } = controlledClient(pg);
        const pending = client.query(sql + " /* private-sql */");
        submitted[0].callback(new Error("private-error"));
        await expect(pending).rejects.toThrow("private-error");
        const [span] = exporter.getFinishedSpans();
        expect(span.attributes["db.statement"]).toBeUndefined();
        expect(span.status.message).toBeUndefined();
        expect(JSON.stringify(span.events)).not.toContain("private-error");
      } finally {
        if (prior === undefined) delete process.env.FI_HIDE_INPUTS;
        else process.env.FI_HIDE_INPUTS = prior;
      }
    });

    test("exports OTLP with one error span and no hidden SQL, vectors, or error text", async () => {
      const bodies: any[] = [];
      const server = createServer((request, response) => {
        const chunks: Buffer[] = [];
        request.on("data", (chunk) => chunks.push(chunk));
        request.on("end", () => {
          bodies.push(JSON.parse(Buffer.concat(chunks).toString()));
          response.writeHead(200, { "content-type": "application/json" });
          response.end("{}");
        });
      });
      await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
      const port = (server.address() as AddressInfo).port;
      const wireExporter = new OTLPTraceExporter({ url: `http://127.0.0.1:${port}/v1/traces` });
      const wireProvider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(wireExporter)] });
      instrumentation.disable();
      instrumentation = new PgVectorInstrumentation({
        instrumentationConfig: { enabled: false, captureQueries: true, captureQueryVectors: true, captureResultVectors: true },
        traceConfig: { hideInputs: true, hideOutputs: true },
      });
      instrumentation.setTracerProvider(wireProvider);
      instrumentation.enable();
      instrumentation.manuallyInstrument(pg);
      try {
        const { client, submitted } = controlledClient(pg);
        const pending = client.query(sql + " /* private-sql-sentinel */", ["[0.12345,0.67890]", 5]);
        submitted[0].callback(new Error("private-error-sentinel"));
        await expect(pending).rejects.toThrow("private-error-sentinel");
        await wireProvider.forceFlush();
        const spans = bodies.flatMap((body) => body.resourceSpans.flatMap((resource: any) =>
          resource.scopeSpans.flatMap((scope: any) => scope.spans)));
        expect(spans).toHaveLength(1);
        expect(spans[0].status.code).toBe(2);
        expect(JSON.stringify(bodies)).not.toMatch(/private-sql-sentinel|private-error-sentinel|0\.12345|db.statement/);
        expect(spans[0].attributes).toEqual(expect.arrayContaining([
          { key: "db.vector.distance_metric", value: { stringValue: "cosine" } },
        ]));
      } finally {
        instrumentation.disable();
        await wireProvider.shutdown();
        await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
      }
    });
  });
}


describe("PgVector vector-only mode", () => {
  let exporter: InMemorySpanExporter;
  let provider: BasicTracerProvider;

  beforeEach(() => {
    exporter = new InMemorySpanExporter();
    provider = new BasicTracerProvider({
      spanProcessors: [new SimpleSpanProcessor(exporter)],
    });
  });

  afterEach(async () => {
    await provider.shutdown();
  });

  function makeInstrumentation(vectorOnly: boolean) {
    const inst = new PgVectorInstrumentation({
      instrumentationConfig: { vectorOnly },
    });
    inst.setTracerProvider(provider);
    inst.enable();
    return inst;
  }

  it("exposes vectorOnly getter matching config", () => {
    expect(makeInstrumentation(true).vectorOnly).toBe(true);
    expect(makeInstrumentation(false).vectorOnly).toBe(false);
  });

  it("skips non-vector SQL and non-pgvector distance queries when vectorOnly is true", async () => {
    const inst = makeInstrumentation(true);
    class FakeClient {
      query(sql: string) {
        return Promise.resolve({ rows: [], rowCount: 0, sql });
      }
    }
    inst.manuallyInstrument({ Client: FakeClient });
    const client = new FakeClient();

    await client.query("SELECT id, name FROM users WHERE id = $1");
    await client.query("SELECT ST_Distance(geom, $1) FROM places ORDER BY geom <-> $1");
    await client.query("SELECT id FROM docs ORDER BY to_tsvector(body) <-> to_tsquery($1)");
    expect(exporter.getFinishedSpans()).toHaveLength(0);
    inst.disable();
  });

  it("traces pgvector operator, cast, and index queries when vectorOnly is true", async () => {
    const inst = makeInstrumentation(true);
    class FakeClient {
      query(sql: string) {
        return Promise.resolve({ rows: [{ id: 1 }], rowCount: 1, sql });
      }
    }
    inst.manuallyInstrument({ Client: FakeClient });
    const client = new FakeClient();

    await client.query("SELECT id FROM items ORDER BY embedding <=> $1 LIMIT 5");
    await client.query("SELECT id FROM items ORDER BY embedding <-> $1::vector LIMIT 5");
    await client.query("CREATE INDEX idx_emb ON items USING hnsw (embedding vector_cosine_ops)");
    expect(exporter.getFinishedSpans()).toHaveLength(3);
    inst.disable();
  });

  function vectorOnlyClient() {
    const inst = makeInstrumentation(true);
    // A traced query returns a new Promise that ends the span; a skipped one
    // returns the driver's own Promise.
    class FakeClient {
      last?: Promise<unknown>;
      query(_sql: unknown, _values?: unknown) {
        this.last = Promise.resolve({ rows: [], rowCount: 0 });
        return this.last;
      }
    }
    inst.manuallyInstrument({ Client: FakeClient });
    return { inst, client: new FakeClient() };
  }

  it("runs ordinary queries without a span and returns the driver's own result", async () => {
    const { inst, client } = vectorOnlyClient();
    for (const text of ["SELECT * FROM users WHERE email = $1", "INSERT INTO orders (total) VALUES ($1)", "UPDATE carts SET items = $1"]) {
      const returned = client.query(text, ["value"]);
      expect(returned).toBe(client.last);
      await returned;
    }
    const returned = client.query({ text: "DELETE FROM sessions" });
    expect(returned).toBe(client.last);
    await returned;
    expect(exporter.getFinishedSpans()).toHaveLength(0);
    inst.disable();
  });

  it.each([
    "SELECT id FROM docs WHERE to_tsvector('english', body) @@ plainto_tsquery($1)",
    "SELECT id FROM docs WHERE array_to_tsvector(tags) @@ to_tsquery($1)",
    "SELECT id FROM docs WHERE body_tsv @@ $1::tsquery AND body_tsv = $2::tsvector",
    "SELECT name FROM places ORDER BY geom <-> ST_SetSRID(ST_MakePoint($1, $2), 4326) LIMIT 5",
    "SELECT name FROM places ORDER BY geom <#> $1::geometry LIMIT 5",
    "SELECT name FROM users ORDER BY name <-> 'jon' LIMIT 3",
    "SELECT name, similarity(name, $1) FROM users ORDER BY name <-> $1 LIMIT 3",
    // pg_trgm word-distance and PostGIS box-distance operators.
    "SELECT name FROM users ORDER BY name <<-> $1 LIMIT 3",
    "SELECT name FROM users ORDER BY name <->> $1 LIMIT 3",
    "SELECT name FROM users ORDER BY name <<<-> $1 LIMIT 3",
    "SELECT name FROM users ORDER BY name <->>> $1 LIMIT 3",
    "SELECT name FROM places ORDER BY geom <<->> $1 LIMIT 5",
    "SELECT name FROM places ORDER BY geom <<#>> $1 LIMIT 5",
    // Typed geometric literals as the other operand.
    "SELECT id FROM shops ORDER BY location <-> point '(1,2)' LIMIT 5",
    "SELECT id FROM zones ORDER BY area <-> circle '<(0,0),1>' LIMIT 5",
    "SELECT name FROM places ORDER BY geom <-> geometry 'SRID=4326;POINT(1 2)' LIMIT 5",
    // Operators that appear only inside literals or comments.
    "SELECT '<=>' AS operator /* <-> */ FROM documents",
  ])("runs full-text, PostGIS and trigram queries without a span: %s", async (text) => {
    const { inst, client } = vectorOnlyClient();
    const returned = client.query(text, ["value"]);
    expect(returned).toBe(client.last);
    await returned;
    expect(exporter.getFinishedSpans()).toHaveLength(0);
    inst.disable();
  });

  it.each([
    "SELECT id FROM items ORDER BY embedding <=> $1 LIMIT 5",
    "INSERT INTO items (embedding) VALUES ($1::vector)",
    "INSERT INTO items (embedding) VALUES (vector($1))",
    "SELECT id FROM items ORDER BY embedding <-> $1 LIMIT 5",
    "SELECT id FROM items ORDER BY embedding <#> '[0.1,0.2]' LIMIT 5",
    "SELECT id FROM items ORDER BY embedding::halfvec(2) <+> $1::halfvec(2) LIMIT 5",
  ])("traces pgvector queries, untyped parameters and vector literals: %s", async (text) => {
    const { inst, client } = vectorOnlyClient();
    await client.query(text, ["[0.1,0.2]"]);
    expect(exporter.getFinishedSpans()).toHaveLength(1);
    inst.disable();
  });
});
