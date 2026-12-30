// Many spans that end together: each one arrives, with the default processor and a real local collector.
import * as http from "http";
import { AddressInfo } from "net";
import * as grpc from "@grpc/grpc-js";
import { context, createContextKey, Tracer } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { ExportResult, ExportResultCode, isTracingSuppressed, loggingErrorHandler, setGlobalErrorHandler } from "@opentelemetry/core";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-grpc";
import { BasicTracerProvider, ReadableSpan, SimpleSpanProcessor as OTelSimpleSpanProcessor, SpanExporter } from "@opentelemetry/sdk-trace-base";
import { setFlagsFromString } from "v8";
import { runInNewContext } from "vm";
import { createSpanExporter, register, SimpleSpanProcessor, Transport } from "../otel";
import { MAX_WAITING_CHARACTERS, MAX_WAITING_SPANS, MAX_WAITING_UNREPORTED, SendQueue, withSendQueue } from "../send-queue";

setFlagsFromString("--expose-gc");
const collectGarbage: () => void = runInNewContext("gc");

const saved = { ...process.env };
let warnings: string[];
beforeEach(() => {
  for (const key of Object.keys(process.env)) if (/^(FI_|OTEL_)|_proxy$/i.test(key)) delete process.env[key];
  process.env.FI_API_KEY = "synthetic-key";
  process.env.FI_SECRET_KEY = "synthetic-secret";
  warnings = [];
  jest.spyOn(console, "warn").mockImplementation((...text) => { warnings.push(text.join(" ")); });
});
afterEach(() => { jest.restoreAllMocks(); process.env = { ...saved }; });

interface Collector { url: string; names: string[]; requests: number; mostAtOnce: number; close(): Promise<void> }
/** Both collectors refuse a request that holds a span with this name. */
const REFUSED = "refused span";
async function collector(answerAfterMs = 0): Promise<Collector> {
  const seen: Collector = { url: "", names: [], requests: 0, mostAtOnce: 0, close: async () => {} };
  let open = 0;
  const server = http.createServer((req, res) => {
    const body: Buffer[] = [];
    seen.requests += 1; open += 1; seen.mostAtOnce = Math.max(seen.mostAtOnce, open);
    req.on("data", chunk => body.push(chunk));
    req.on("end", () => setTimeout(() => {
      open -= 1;
      const text = Buffer.concat(body).toString();
      if (text.includes(REFUSED)) return void res.writeHead(400).end();
      for (const resource of JSON.parse(text).resourceSpans)
        for (const scope of resource.scopeSpans) for (const span of scope.spans) seen.names.push(span.name);
      res.writeHead(200, { "content-type": "application/json" }).end("{}");
    }, answerAfterMs).unref());
  });
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  seen.url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  seen.close = () => { server.closeAllConnections(); return new Promise(resolve => server.close(() => resolve())); };
  return seen;
}
/** A gRPC collector with the usual limit of 4 MiB for a request; FI_GRPC_URL names it. */
async function grpcCollector(answerAfterMs: number): Promise<{ sent: Buffer[]; close(): void }> {
  const server = new grpc.Server();
  const bytes = (value: Buffer) => value;
  const sent: Buffer[] = [];
  server.addService({ export: { path: "/opentelemetry.proto.collector.trace.v1.TraceService/Export", requestStream: false, responseStream: false,
    requestSerialize: bytes, requestDeserialize: bytes, responseSerialize: bytes, responseDeserialize: bytes } } as any,
  { export: (call: any, done: any) => { setTimeout(() => {
    if (call.request.includes(REFUSED)) return done({ code: grpc.status.INVALID_ARGUMENT });
    sent.push(call.request);
    done(null, Buffer.alloc(0));
  }, answerAfterMs).unref(); } });
  const port = await new Promise<number>((resolve, reject) => server.bindAsync("127.0.0.1:0", grpc.ServerCredentials.createInsecure(), (error, bound) => (error ? reject(error) : resolve(bound))));
  process.env.FI_GRPC_URL = `http://127.0.0.1:${port}`;
  return { sent, close: () => server.forceShutdown() };
}
const names = (count: number) => Array.from({ length: count }, (_, i) => `span ${i}`);
const inOrder = (list: string[]) => [...list].sort((a, b) => Number(a.slice(5)) - Number(b.slice(5)));

describe("spans that end together, register() without options", () => {
  test.each([[200, 0], [2_000, 0], [200, 150], [2_000, 150]])("%i spans arrive once each when the collector answers after %i ms", async (count, delay) => {
    const target = await collector(delay);
    process.env.FI_BASE_URL = target.url;
    const provider = register({ projectName: "burst", setGlobalTracerProvider: false });
    for (const name of names(count)) provider.getTracer("burst").startSpan(name).end();
    await provider.forceFlush();
    expect(inOrder(target.names)).toEqual(names(count));
    expect(target.mostAtOnce).toBeLessThanOrEqual(30);
    // The first ones go out alone and at once, the waiting ones together.
    expect(target.requests).toBeLessThan(35 + count / 30);
    expect(warnings).toEqual([]);
    await provider.shutdown();
    await target.close();
  });

  test("shutdown() alone also sends what waits", async () => {
    const target = await collector(50);
    process.env.FI_BASE_URL = target.url;
    const provider = register({ projectName: "burst", setGlobalTracerProvider: false });
    for (const name of names(500)) provider.getTracer("burst").startSpan(name).end();
    await provider.shutdown();
    expect(inOrder(target.names)).toEqual(names(500));
    await target.close();
  });

  test("one span is one request, sent when it ends", async () => {
    const target = await collector();
    process.env.FI_BASE_URL = target.url;
    const provider = register({ projectName: "burst", setGlobalTracerProvider: false });
    provider.getTracer("burst").startSpan("span 0").end();
    for (let i = 0; i < 100 && target.names.length === 0; i += 1) await new Promise(resolve => setTimeout(resolve, 10));
    expect(target.names).toEqual(["span 0"]);
    await provider.shutdown();
    await target.close();
  });

  test("over gRPC", async () => {
    const { sent, close } = await grpcCollector(20);
    const provider = register({ projectName: "burst", transport: Transport.GRPC, setGlobalTracerProvider: false });
    for (let i = 0; i < 1_000; i += 1) provider.getTracer("burst").startSpan(`grpc-span-${String(i).padStart(4, "0")};`).end();
    await provider.forceFlush();
    const arrived = Buffer.concat(sent).toString("latin1").match(/grpc-span-\d{4};/g) ?? [];
    expect(new Set(arrived).size).toBe(1_000);
    expect(arrived).toHaveLength(1_000);
    expect(sent.length).toBeLessThan(100);
    await provider.shutdown();
    close();
  });

  test("large texts that are not Latin fit into the 4 MiB that a gRPC collector takes", async () => {
    const { sent, close } = await grpcCollector(5);
    const provider = register({ projectName: "burst", transport: Transport.GRPC, setGlobalTracerProvider: false });
    // 30 are sent alone; the others would be one request of 4.8 MB.
    for (let i = 0; i < 62; i += 1) provider.getTracer("burst").startSpan(`grpc-span-${String(i).padStart(4, "0")};`, { attributes: { text: "漢".repeat(50_000) } }).end();
    await provider.forceFlush();
    expect(Buffer.concat(sent).toString("latin1").match(/grpc-span-\d{4};/g)).toHaveLength(62);
    await provider.shutdown();
    close();
  });
});

describe("forceFlush()", () => {
  const setups = [["HTTP", {}], ["HTTP, batch: true", { batch: true }], ["gRPC", { transport: Transport.GRPC }], ["gRPC, batch: true", { transport: Transport.GRPC, batch: true }]] as const;
  async function application(options: object, answerAfterMs: number) {
    const target = "transport" in options ? await grpcCollector(answerAfterMs) : await collector(answerAfterMs);
    if ("url" in target) process.env.FI_BASE_URL = target.url;
    const provider = register({ projectName: "flush", setGlobalTracerProvider: false, ...options });
    let ended = 0;
    return {
      provider,
      end: () => { provider.getTracer("flush").startSpan(`flush ${ended++};`).end(); },
      ended: () => ended,
      /** How many of the first spans have arrived. */
      arrived: (count: number) => {
        const seen = "names" in target ? target.names : Buffer.concat(target.sent).toString("latin1").match(/flush \d+;/g) ?? [];
        expect(new Set(seen).size).toBe(seen.length); // None arrives twice.
        return seen.filter(name => Number(name.slice(6, -1)) < count).length;
      },
      close: async () => { await provider.shutdown(); await target.close(); },
    };
  }

  test.each(setups)("returns while other spans keep ending, with everything that ended before it: %s", async (_name, options) => {
    const app = await application(options, 100);
    // A server that flushes at the end of each of its requests: an export is open at any time.
    const rejected: unknown[] = [];
    const traffic = setInterval(() => { app.end(); app.provider.forceFlush().catch(error => rejected.push(error)); }, 10);
    try {
      await new Promise(resolve => setTimeout(resolve, 300));
      for (let i = 0; i < 5; i += 1) {
        app.end();
        const before = app.ended(), startedAt = Date.now();
        // Several requests of a server flush at once.
        await Promise.all([app.provider.forceFlush(), app.provider.forceFlush(), app.provider.forceFlush()]);
        expect(Date.now() - startedAt).toBeLessThan(2_000);
        expect(app.arrived(before)).toBe(before);
      }
    } finally { clearInterval(traffic); }
    await app.close();
    expect(app.arrived(app.ended())).toBe(app.ended());
    expect(rejected).toEqual([]);
  });

  test("waits for its own spans only, also when more wait than can be sent at once", async () => {
    const app = await application({}, 100);
    for (let i = 0; i < 500; i += 1) app.end();
    const traffic = setInterval(app.end, 5);
    await app.provider.forceFlush();
    clearInterval(traffic);
    expect(app.arrived(500)).toBe(500);
    await app.close();
  });

  test("with a collector that does not answer it ends after one timeout, also a short one", async () => {
    process.env.OTEL_EXPORTER_OTLP_TIMEOUT = "500";
    const app = await application({}, 60_000);
    for (let i = 0; i < 2_000; i += 1) app.end();
    const startedAt = Date.now();
    const flushes = await Promise.allSettled([app.provider.forceFlush(), app.provider.forceFlush()]);
    expect(Date.now() - startedAt).toBeLessThan(3_000);
    expect(flushes.map(flush => flush.status)).toEqual(["rejected", "rejected"]);
    expect(warnings).toEqual([expect.stringContaining("the collector does not accept spans")]);
    await app.close().catch(() => undefined);
  });

  // A server that flushes at the end of each of its requests while the collector does not answer.
  const processors: Array<[string, () => { forceFlush(): Promise<void>; shutdown(): Promise<void>; getTracer(name: string): Tracer }]> = [
    ["register()", () => register({ projectName: "flush", setGlobalTracerProvider: false })],
    ["register(), gRPC", () => register({ projectName: "flush", transport: Transport.GRPC, setGlobalTracerProvider: false })],
    ["SimpleSpanProcessor with an exporter of OpenTelemetry", () => new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(new OTLPTraceExporter({ url: process.env.FI_GRPC_URL }))] })],
    ["SimpleSpanProcessor of OpenTelemetry, createSpanExporter()", () => new BasicTracerProvider({ spanProcessors: [new OTelSimpleSpanProcessor(createSpanExporter())] })],
    ["SimpleSpanProcessor of OpenTelemetry, withSendQueue()", () => new BasicTracerProvider({ spanProcessors: [new OTelSimpleSpanProcessor(withSendQueue(new OTLPTraceExporter({ url: process.env.FI_GRPC_URL })))] })],
  ];
  test.each(processors)("many flushes and many waiting spans do not fill the memory: %s", async (_name, create) => {
    process.env.OTEL_EXPORTER_OTLP_TIMEOUT = "4000";
    const http = await collector(60_000), overGrpc = await grpcCollector(60_000);
    process.env.FI_BASE_URL = http.url;
    const provider = create(), tracer = provider.getTracer("flush");
    for (let i = 0; i < 1_500; i += 1) tracer.startSpan("waits").end();
    await new Promise(resolve => setTimeout(resolve, 50));
    collectGarbage();
    const before = process.memoryUsage().heapUsed;
    const flushes = Array.from({ length: 600 }, () => { tracer.startSpan("waits").end(); return provider.forceFlush().then(() => "ended", () => "ended"); });
    await new Promise(resolve => setTimeout(resolve, 50));
    collectGarbage();
    // One entry for each of the 1,500 to 2,100 waiting spans in each flush would be more than 80 MB.
    expect((process.memoryUsage().heapUsed - before) / 1024 / 1024).toBeLessThan(30);
    expect(new Set(await Promise.all(flushes))).toEqual(new Set(["ended"]));
    await provider.shutdown().catch(() => undefined);
    await http.close();
    overGrpc.close();
  }, 30_000);

  test.each(processors.slice(0, 3))("is rejected when only a span that waited is lost: %s", async (_name, create) => {
    const target = await collector(20), overGrpc = await grpcCollector(20);
    process.env.FI_BASE_URL = target.url;
    const provider = create(), tracer = provider.getTracer("flush");
    const flush = () => provider.forceFlush().then(() => "resolved", () => "rejected");
    for (let i = 0; i < 600; i += 1) tracer.startSpan("span").end();
    const earlier = flush();
    for (let i = 0; i < 400; i += 1) tracer.startSpan(i === 100 ? REFUSED : "span").end();
    const later = flush();
    expect([await earlier, await later, await flush()]).toEqual(["resolved", "rejected", "resolved"]);
    await provider.shutdown();
    await target.close();
    overGrpc.close();
  });

  test("resolves again after an export that failed", async () => {
    process.env.FI_BASE_URL = "http://127.0.0.1:9";
    process.env.OTEL_EXPORTER_OTLP_TIMEOUT = "500";
    const own = createSpanExporter();
    const failure = await new Promise<ExportResult>(resolve => own.export([], resolve));
    expect(failure.code).toBe(ExportResultCode.FAILED);
    await own.forceFlush?.();
    await own.shutdown();
  });

  test.each(setups)("directly followed by shutdown() sends everything once: %s", async (_name, options) => {
    const app = await application(options, 50);
    for (let i = 0; i < 200; i += 1) app.end();
    await Promise.all([app.provider.forceFlush(), app.provider.shutdown()]);
    expect(app.arrived(200)).toBe(200);
    await app.close();
  });
});

describe("an exporter of the application", () => {
  test.each([30, 3])("SimpleSpanProcessor loses nothing when the exporter takes %i requests at a time", async limit => {
    const arrived: string[] = [];
    let open = 0, most = 0;
    // As the OTLP exporters of OpenTelemetry do it.
    const exporter: SpanExporter = {
      export(spans, done) {
        if (open >= limit) return done({ code: ExportResultCode.FAILED, error: new Error("Concurrent export limit reached") });
        open += 1; most = Math.max(most, open);
        setTimeout(() => { open -= 1; arrived.push(...spans.map(span => span.name)); done({ code: ExportResultCode.SUCCESS }); }, 5);
      },
      shutdown: async () => {},
    };
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
    for (const name of names(300)) provider.getTracer("burst").startSpan(name).end();
    await provider.forceFlush();
    expect(inOrder(arrived)).toEqual(names(300));
    expect(most).toBe(limit);
    await provider.shutdown();
  });

  test("one that never reports back gets every span and does not block shutdown", async () => {
    let received = 0;
    const silent = { export: (spans: ReadableSpan[]) => { received += spans.length; }, shutdown: async () => {} } as unknown as SpanExporter;
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(silent)] });
    for (let i = 0; i < 100; i += 1) provider.getTracer("burst").startSpan("silent").end();
    expect(received).toBe(100);
    await provider.shutdown();
  });

  test("exporters that have a queue are not wrapped again", () => {
    const own = createSpanExporter({ endpoint: "http://127.0.0.1:9/tracer/v1/traces" });
    expect(withSendQueue(own)).toBe(own);
    const wrapped = withSendQueue({ export() {}, shutdown: async () => {} } as unknown as SpanExporter);
    expect(withSendQueue(wrapped)).toBe(wrapped);
  });
});

describe("limits", () => {
  const span = (text = "") => ({ name: "span", attributes: { text }, events: [], links: [] }) as unknown as ReadableSpan;
  function manual(limit = 30, everyResult = true) {
    const open: Array<{ spans: ReadableSpan[]; done: (result: ExportResult) => void; suppressed: boolean }> = [];
    const results: ExportResult[] = [];
    const queue = new SendQueue((spans, done) => { open.push({ spans, done, suppressed: isTracingSuppressed(context.active()) }); }, limit);
    if (everyResult) queue.reportEveryResult();
    /** Ends every open request, and those that follow, until nothing is left. */
    const settle = async (result: ExportResult) => {
      let idle = false;
      void queue.idle().then(() => { idle = true; });
      while (!idle) { for (const request of open.splice(0)) request.done(result); await turn(); }
    };
    return { open, results, settle, queue, add: (text?: string) => queue.export([span(text)], result => results.push(result)) };
  }
  const turn = () => new Promise(resolve => setImmediate(resolve));
  const ok: ExportResult = { code: ExportResultCode.SUCCESS };
  const bad: ExportResult = { code: ExportResultCode.FAILED, error: new Error("timeout") };

  test("the number of waiting spans is limited, with one warning", async () => {
    const { open, results, settle, add } = manual();
    for (let i = 0; i < 30 + MAX_WAITING_SPANS + 5; i += 1) add();
    expect(open).toHaveLength(30);
    expect(results).toHaveLength(5);
    expect(results.every(result => result.code === ExportResultCode.FAILED)).toBe(true);
    expect(warnings).toEqual([expect.stringContaining("Spans are dropped: more spans end than the collector takes")]);
    await settle(ok);
    expect(results.filter(result => result.code === ExportResultCode.SUCCESS)).toHaveLength(30 + MAX_WAITING_SPANS);
  });

  test("a processor waits for a limited number of exports; a batch processor is told every result", async () => {
    const lost: unknown[] = [];
    setGlobalErrorHandler(error => { lost.push(error); });
    try {
      const single = manual(30, false), batches = manual();
      for (let i = 0; i < 1_000; i += 1) { single.add(); batches.add(); }
      expect(single.results).toEqual(Array(1_000 - 30 - MAX_WAITING_UNREPORTED).fill(ok));
      expect(batches.results).toEqual([]);
      const flushed = single.queue.flush();
      await batches.settle(ok);
      await single.settle(bad);
      expect(batches.results).toEqual(Array(1_000).fill(ok));
      // Each export is answered once. What was lost after the answer is reported to the flush and the error handler.
      expect(single.results).toHaveLength(1_000);
      expect(await flushed).toBe(bad.error);
      expect(new Set(lost)).toEqual(new Set([bad.error]));
      expect(await single.queue.flush()).toBeUndefined();
    } finally { setGlobalErrorHandler(loggingErrorHandler()); }
  });

  test("a flush ends with the last export before it, in whatever order they end", async () => {
    const { open, add, queue } = manual();
    const ended: string[] = [];
    add(); add(); add();
    void queue.flush().then(() => ended.push("first"));
    add();
    void queue.flush().then(() => ended.push("second"));
    for (const [index, expected] of [[3, []], [0, []], [2, []], [1, ["first", "second"]]] as const) {
      open[index].done(ok);
      await turn();
      expect(ended).toEqual(expected);
    }
    add();
    await expect(Promise.race([queue.flush().then(() => "ended"), turn().then(() => "waits")])).resolves.toBe("waits");
  });

  test("the text of waiting spans is limited", () => {
    const { results, add } = manual();
    const text = "x".repeat(1024 * 1024);
    for (let i = 0; i < 30; i += 1) add();
    for (let i = 0; i < 70; i += 1) add(text);
    expect(results).toHaveLength(70 - Math.floor(MAX_WAITING_CHARACTERS / (text.length + 220)));
  });

  test("waiting spans are joined, but not into a large request", async () => {
    const { open, add } = manual(1);
    add();
    for (let i = 0; i < 6; i += 1) add("x".repeat(256 * 1024));
    for (let i = 0; i < 100; i += 1) add();
    open[0].done(ok);
    await turn();
    expect(open[1].spans).toHaveLength(3);
    open[1].done(ok);
    await turn();
    expect(open[2].spans).toHaveLength(32);
  });

  test("the application gets its turn between two joined requests", async () => {
    const { open, add } = manual();
    for (let i = 0; i < 1_000; i += 1) add();
    for (const request of open.splice(0)) request.done(ok);
    expect(open).toHaveLength(0);
    await turn();
    expect(open.length).toBeLessThanOrEqual(1);
  });

  test("a collector that does not answer costs one timeout, not one after another", async () => {
    const now = jest.spyOn(Date, "now").mockReturnValue(1_000_000);
    const { open, results, settle, add } = manual();
    for (let i = 0; i < 5_000; i += 1) add();
    now.mockReturnValue(1_010_000);
    for (const request of open.splice(0, 29)) request.done(bad);
    await turn();
    expect(open).toHaveLength(1); // Nothing new is sent while the last of them may still be answered.
    await settle(bad);
    expect(results).toHaveLength(5_000);
    expect(warnings).toEqual([expect.stringContaining("the collector does not accept spans")]);
  });

  test("one answer is enough to go on", async () => {
    const now = jest.spyOn(Date, "now").mockReturnValue(1_000_000);
    const { open, results, settle, add } = manual();
    for (let i = 0; i < 1_000; i += 1) add();
    now.mockReturnValue(1_010_000);
    for (const request of open.splice(0, 29)) request.done(bad);
    await settle(ok);
    expect(results.filter(result => result.code === ExportResultCode.SUCCESS)).toHaveLength(971);
    expect(warnings).toEqual([]);
  });

  test("a refused span does not cost the waiting ones", async () => {
    const { open, results, settle, add } = manual();
    for (let i = 0; i < 1_000; i += 1) add();
    open.shift()!.done(bad);
    await settle(ok);
    expect(results.filter(result => result.code === ExportResultCode.SUCCESS)).toHaveLength(999);
    expect(warnings).toEqual([]);
  });

  test("an export that waited is not traced", async () => {
    context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
    try {
      const { open, add } = manual(1);
      add();
      add();
      open[0].done(ok);
      await turn();
      expect(open.map(request => request.suppressed)).toEqual([false, true]);
    } finally { context.disable(); }
  });

  test("an exporter of the application is still called in the context of the span", async () => {
    context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
    try {
      const tenant = createContextKey("tenant");
      const seen: unknown[] = [];
      const exporter = { export: (_spans: ReadableSpan[], done: (result: ExportResult) => void) => { seen.push(context.active().getValue(tenant)); done(ok); }, shutdown: async () => {} } as SpanExporter;
      const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
      context.with(context.active().setValue(tenant, "tenant-7"), () => provider.getTracer("own").startSpan("own").end());
      await provider.shutdown();
      expect(seen).toEqual(["tenant-7"]);
    } finally { context.disable(); }
  });

  test("an exporter that throws ends the export as failed", () => {
    const results: ExportResult[] = [];
    new SendQueue(() => { throw new Error("broken"); }).export([span()], result => results.push(result));
    expect(results).toEqual([{ code: ExportResultCode.FAILED, error: expect.objectContaining({ message: "broken" }) }]);
  });
});
