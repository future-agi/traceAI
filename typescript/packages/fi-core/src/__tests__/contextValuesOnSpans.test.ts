// Session, user, metadata and tags of the active context: on the spans that FITracer starts, as attributes that every
// processor and exporter of the application sees and can change, and nowhere else.
import http from "node:http";
import type { AddressInfo } from "node:net";
import { context } from "@opentelemetry/api";
import { BatchSpanProcessor, InMemorySpanExporter, type ReadableSpan, SimpleSpanProcessor, type SpanProcessor } from "@opentelemetry/sdk-trace-base";
import { createSpanExporter, FITracerProvider, FITracerProviderOptions, register, withExportPrivacy } from "../otel";
import { setMetadata, setSession, setTags, setUser } from "../trace/contextAttributes";
import { FITracer } from "../trace/trace-config/FITracer";
import { spanWithAttributes } from "../spanTransform";

const VALUES = { "session.id": "session-7", "user.id": "user-7", metadata: '{"plan":"pro"}', "tag.tags": '["beta"]' };
const LIBRARY = { "db.system": "pg" };

const saved = { ...process.env };
const servers: http.Server[] = [];
const providers: FITracerProvider[] = [];
const restore: (() => void)[] = [];

/** A collector: the attributes of each span by its name, and everything that arrived as text. */
async function collector() {
  const seen = { url: "", text: "", spans: {} as Record<string, Record<string, string>> };
  const server = http.createServer((request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk) => chunks.push(chunk));
    request.on("end", () => {
      const text = Buffer.concat(chunks).toString();
      seen.text += text;
      for (const resource of JSON.parse(text).resourceSpans) for (const scope of resource.scopeSpans) for (const span of scope.spans)
        seen.spans[span.name] = Object.fromEntries((span.attributes ?? []).map((item: any) => [item.key, item.value.stringValue]));
      response.end("{}");
    });
  });
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  seen.url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  return seen;
}

/** One span of another library and one of FITracer, both under the context values. */
async function application(options: Partial<FITracerProviderOptions>, prepare?: (provider: FITracerProvider) => void): Promise<void> {
  const provider = register({ projectName: "app", setGlobalTracerProvider: false, ...options });
  providers.push(provider);
  prepare?.(provider);
  let active = setSession(context.active(), { sessionId: "session-7" });
  active = setTags(setMetadata(setUser(active, { userId: "user-7" }), { plan: "pro" }), ["beta"]);
  provider.getTracer("other-library").startSpan("library", { attributes: LIBRARY }, active).end();
  new FITracer({ tracer: provider.getTracer("app") }).startSpan("own", {}, active).end();
  await provider.forceFlush();
}

let futureAgi: Awaited<ReturnType<typeof collector>>;
beforeEach(async () => {
  for (const key of Object.keys(process.env)) if (/^(FI_|OTEL_)/.test(key)) delete process.env[key];
  futureAgi = await collector();
  Object.assign(process.env, { FI_API_KEY: "synthetic-key", FI_SECRET_KEY: "synthetic-secret", FI_BASE_URL: futureAgi.url });
});
afterEach(async () => {
  restore.splice(0).forEach((undo) => undo());
  await Promise.all(providers.splice(0).map((provider) => provider.shutdown()));
  await Promise.all(servers.splice(0).map((server) => new Promise((resolve) => server.close(resolve))));
  process.env = { ...saved };
});

test.each<[string, () => Partial<FITracerProviderOptions>]>([
  ["the default exporter", () => ({ batch: false })],
  ["the default exporter with batching", () => ({ batch: true })],
  ["a span transform", () => ({ spanTransform: (span) => spanWithAttributes(span, { ...span.attributes }) })],
  ["an own createSpanExporter()", () => ({ spanProcessors: [new SimpleSpanProcessor(createSpanExporter())] })],
])("the values are on FITracer spans only, sent to Future AGI by %s", async (_name, options) => {
  await application(options());
  expect(futureAgi.spans).toEqual({ library: LIBRARY, own: VALUES });
});

test("the values are on FITracer spans only, for the application's other exporters", async () => {
  const other = await collector(), memory = new InMemorySpanExporter();
  await application({ spanProcessors: [createSpanExporter(), createSpanExporter({ endpoint: other.url }), memory].map((exporter) => new SimpleSpanProcessor(exporter)) });
  expect(other.spans).toEqual({ library: LIBRARY, own: VALUES });
  expect(Object.fromEntries(memory.getFinishedSpans().map((span) => [span.name, { ...span.attributes }]))).toEqual(other.spans);
});

/** What the application does with each span: other session and user, no metadata and tags. */
const hidden = (attributes: ReadableSpan["attributes"]) => {
  const { metadata: _metadata, "tag.tags": _tags, ...rest } = attributes;
  return { ...rest, ...("session.id" in rest ? { "session.id": "hidden" } : {}), ...("user.id" in rest ? { "user.id": "hidden" } : {}) };
};
const hide = (span: ReadableSpan): void => {
  const next = hidden(span.attributes);
  for (const key of Object.keys(span.attributes)) if (!(key in next)) delete span.attributes[key];
  Object.assign(span.attributes, next);
};
/** Replaces `target[name]` with a function that hides the values first, until the test ends. */
function hideBefore(target: any, name: string, spansOf: (self: any, args: any[]) => ReadableSpan[]): void {
  const own = Object.getOwnPropertyDescriptor(target, name), original = target[name];
  restore.push(() => (own ? Object.defineProperty(target, name, own) : delete target[name]));
  target[name] = function (...args: any[]) { spansOf(this, args).forEach(hide); return original.apply(this, args); };
}
const processor = (hooks: Partial<SpanProcessor>): SpanProcessor => ({ onStart() {}, onEnd() {}, forceFlush: async () => {}, shutdown: async () => {}, ...hooks });
const list = (...spanProcessors: SpanProcessor[]) => application({ spanProcessors });
const first = (_self: unknown, [span]: ReadableSpan[]) => [span];
const batch = (_self: unknown, [spans]: ReadableSpan[][]) => spans;

test.each<[string, () => Promise<void>]>([
  ["its own exporter that sends copies", () => {
    const next = createSpanExporter();
    return list(new SimpleSpanProcessor({ export: (spans, done) => next.export(spans.map((span) => spanWithAttributes(span, hidden(span.attributes))), done), shutdown: () => next.shutdown() }));
  }],
  ["its own exporter behind the privacy boundary", () => {
    const next = createSpanExporter();
    return list(new SimpleSpanProcessor(withExportPrivacy({ export: (spans, done) => next.export(spans.map((span) => spanWithAttributes(span, hidden(span.attributes))), done), shutdown: () => next.shutdown() })));
  }],
  ["a span transform", () => application({ spanTransform: (span) => spanWithAttributes(span, hidden(span.attributes)) })],
  ["its own processor", () => list(processor({ onEnd: hide }), new SimpleSpanProcessor(createSpanExporter()))],
  ["its own processor behind a batch", () => list(new BatchSpanProcessor(createSpanExporter()), processor({ onEnd: hide }))],
  ["a proxy around the standard processor", () => list(new Proxy(new SimpleSpanProcessor(createSpanExporter()), {
    get: (target: any, key) => (key === "onEnd" ? (span: ReadableSpan) => { hide(span); target.onEnd(span); } : typeof target[key] === "function" ? target[key].bind(target) : target[key]),
  }))],
  ["a replaced onEnd() of the standard processor", () => { hideBefore(SimpleSpanProcessor.prototype, "onEnd", first); return application({}); }],
  ["a replaced export() of the exporter's class", () => { hideBefore(Object.getPrototypeOf(createSpanExporter()), "export", batch); return application({}); }],
  ["a replaced onEnd() of the provider", () => application({}, (provider: any) => hideBefore(provider._activeSpanProcessor, "onEnd", first))],
  ["a processor put into the provider's list", () => application({}, (provider: any) => provider._activeSpanProcessor._spanProcessors.unshift(processor({ onEnd: hide })))],
  ["a replaced end() of the span class", () => application({}, (provider) => hideBefore(Object.getPrototypeOf(provider.getTracer("app").startSpan("first")), "end", (self) => [self]))],
])("Future AGI receives only what the application left when it hides the values with %s", async (_name, run) => {
  await run();
  expect(futureAgi.spans).toEqual({ library: LIBRARY, own: { "session.id": "hidden", "user.id": "hidden" } });
  for (const value of ["session-7", "user-7", "plan", "beta"]) expect(futureAgi.text).not.toContain(value);
});
