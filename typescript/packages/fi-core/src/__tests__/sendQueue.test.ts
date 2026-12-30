// Many spans that end together: each one arrives, with the default processor and a real local collector.
import * as http from "http";
import { AddressInfo } from "net";
import * as grpc from "@grpc/grpc-js";
import { context } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { ExportResult, ExportResultCode, isTracingSuppressed } from "@opentelemetry/core";
import { BasicTracerProvider, ReadableSpan, SpanExporter } from "@opentelemetry/sdk-trace-base";
import { createSpanExporter, register, SimpleSpanProcessor, Transport } from "../otel";
import { MAX_WAITING_CHARACTERS, MAX_WAITING_SPANS, SendQueue, withSendQueue } from "../send-queue";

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
async function collector(answerAfterMs = 0): Promise<Collector> {
  const seen: Collector = { url: "", names: [], requests: 0, mostAtOnce: 0, close: async () => {} };
  let open = 0;
  const server = http.createServer((req, res) => {
    const body: Buffer[] = [];
    seen.requests += 1; open += 1; seen.mostAtOnce = Math.max(seen.mostAtOnce, open);
    req.on("data", chunk => body.push(chunk));
    req.on("end", () => setTimeout(() => {
      open -= 1;
      for (const resource of JSON.parse(Buffer.concat(body).toString()).resourceSpans)
        for (const scope of resource.scopeSpans) for (const span of scope.spans) seen.names.push(span.name);
      res.writeHead(200, { "content-type": "application/json" }).end("{}");
    }, answerAfterMs));
  });
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  seen.url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  seen.close = () => { server.closeAllConnections(); return new Promise(resolve => server.close(() => resolve())); };
  return seen;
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
    let calls = 0;
    const server = new grpc.Server();
    const bytes = (value: Buffer) => value;
    const sent: Buffer[] = [];
    server.addService({ export: { path: "/opentelemetry.proto.collector.trace.v1.TraceService/Export", requestStream: false, responseStream: false,
      requestSerialize: bytes, requestDeserialize: bytes, responseSerialize: bytes, responseDeserialize: bytes } } as any,
    { export: (call: any, done: any) => { calls += 1; sent.push(call.request); setTimeout(() => done(null, Buffer.alloc(0)), 20); } });
    const port = await new Promise<number>((resolve, reject) => server.bindAsync("127.0.0.1:0", grpc.ServerCredentials.createInsecure(), (error, bound) => (error ? reject(error) : resolve(bound))));
    process.env.FI_GRPC_URL = `http://127.0.0.1:${port}`;
    const provider = register({ projectName: "burst", transport: Transport.GRPC, setGlobalTracerProvider: false });
    for (let i = 0; i < 1_000; i += 1) provider.getTracer("burst").startSpan(`grpc-span-${String(i).padStart(4, "0")};`).end();
    await provider.forceFlush();
    const arrived = Buffer.concat(sent).toString("latin1").match(/grpc-span-\d{4};/g) ?? [];
    expect(new Set(arrived).size).toBe(1_000);
    expect(arrived).toHaveLength(1_000);
    expect(calls).toBeLessThan(100);
    await provider.shutdown();
    server.forceShutdown();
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
  function manual(limit = 30) {
    const open: Array<{ spans: ReadableSpan[]; done: (result: ExportResult) => void; suppressed: boolean }> = [];
    const results: ExportResult[] = [];
    const queue = new SendQueue((spans, done) => { open.push({ spans, done, suppressed: isTracingSuppressed(context.active()) }); }, limit);
    /** Ends every open request, and those that follow, until nothing is left. */
    const settle = async (result: ExportResult) => {
      let idle = false;
      void queue.idle().then(() => { idle = true; });
      while (!idle) { for (const request of open.splice(0)) request.done(result); await turn(); }
    };
    return { open, results, settle, add: (text?: string) => queue.export([span(text)], result => results.push(result)) };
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
    for (let i = 0; i < 6; i += 1) add("x".repeat(1024 * 1024));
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
    expect(warnings).toEqual([expect.stringContaining("the collector does not answer")]);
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

  test("a waiting export is not traced", async () => {
    context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
    try {
      const { open, add } = manual(1);
      add();
      add();
      open[0].done(ok);
      await turn();
      expect(open.map(request => request.suppressed)).toEqual([true, true]);
    } finally { context.disable(); }
  });

  test("an exporter that throws ends the export as failed", () => {
    const results: ExportResult[] = [];
    new SendQueue(() => { throw new Error("broken"); }).export([span()], result => results.push(result));
    expect(results).toEqual([{ code: ExportResultCode.FAILED, error: expect.objectContaining({ message: "broken" }) }]);
  });
});
