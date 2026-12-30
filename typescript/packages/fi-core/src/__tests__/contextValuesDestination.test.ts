// A span of another library, started under a session, user, metadata and tags: what each exporter of the application receives.
import http from "node:http";
import type { AddressInfo } from "node:net";
import * as grpc from "@grpc/grpc-js";
import { type Attributes, context } from "@opentelemetry/api";
import { BatchSpanProcessor, ConsoleSpanExporter, InMemorySpanExporter, type ReadableSpan, SimpleSpanProcessor, type SpanExporter, type SpanProcessor } from "@opentelemetry/sdk-trace-base";
import {
  BatchSpanProcessor as FIBatchProcessor, createSpanExporter, FITracerProvider, FITracerProviderOptions, register, SimpleSpanProcessor as FISimpleProcessor, Transport, withExportPrivacy,
} from "../otel";
import { ContactFilteringSpanProcessor, SampleBucketSpanProcessor } from "../sampling";
import { ProjectType } from "../fi_types";
import { setMetadata, setSession, setTags, setUser } from "../trace/contextAttributes";
import { spanWithAttributes, TransformingSpanExporter } from "../spanTransform";

const VALUES = {
  "session.id": "session-7",
  "gen_ai.conversation.id": "session-7",
  "user.id": "user-7",
  metadata: '{"plan":"pro"}',
  "tag.tags": '["beta"]',
};
type Received = Record<string, Record<string, string>>;

const saved = { ...process.env };
const servers: http.Server[] = [];
const providers: FITracerProvider[] = [];
/** A collector that keeps the attributes of each span by its name. */
async function collector(): Promise<{ url: string; spans: Received }> {
  const spans: Received = {};
  const server = http.createServer((request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk) => chunks.push(chunk));
    request.on("end", () => {
      const body = JSON.parse(Buffer.concat(chunks).toString());
      for (const resource of body.resourceSpans) for (const scope of resource.scopeSpans) for (const span of scope.spans)
        spans[span.name] = Object.fromEntries((span.attributes ?? []).map((item: any) => [item.key, item.value.stringValue]));
      response.end("{}");
    });
  });
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return { url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, spans };
}

/** Runs the library under the context values. */
async function application(options: Partial<FITracerProviderOptions>, prepare?: (provider: FITracerProvider) => void): Promise<void> {
  const provider = register({ projectName: "app", projectType: ProjectType.OBSERVE, setGlobalTracerProvider: false, ...options });
  providers.push(provider);
  prepare?.(provider);
  const library = provider.getTracer("other-library");
  let active = setSession(context.active(), { sessionId: "session-7" });
  active = setTags(setMetadata(setUser(active, { userId: "user-7" }), { plan: "pro" }), ["beta"]);
  library.startSpan("plain", {}, active).end();
  library.startSpan("explicit", { attributes: { "tag.tags": "set-at-start" } }, active).setAttribute("user.id", "set-later").end();
  await provider.forceFlush();
}

let futureAgi: { url: string; spans: Received };
beforeEach(async () => {
  for (const key of Object.keys(process.env)) if (/^(FI_|OTEL_)/.test(key)) delete process.env[key];
  futureAgi = await collector();
  Object.assign(process.env, { FI_API_KEY: "synthetic-key", FI_SECRET_KEY: "synthetic-secret", FI_BASE_URL: futureAgi.url });
});
afterEach(async () => {
  await Promise.all(providers.splice(0).map((provider) => provider.shutdown()));
  await Promise.all(servers.splice(0).map((server) => new Promise((resolve) => server.close(resolve))));
  process.env = { ...saved };
});

const EXPLICIT = { "tag.tags": "set-at-start", "user.id": "set-later" };
const atFutureAgi = { plain: VALUES, explicit: { ...VALUES, ...EXPLICIT } };

test.each<[string, () => Partial<FITracerProviderOptions>]>([
  ["the default exporter", () => ({ batch: false })],
  ["the default exporter with batching", () => ({ batch: true })],
  ["a span transform", () => ({ spanTransform: (span) => spanWithAttributes(span, { ...span.attributes }) })],
  ["an own createSpanExporter()", () => ({ spanProcessors: [new SimpleSpanProcessor(createSpanExporter())] })],
  ["the processors that this package exports", () => ({ spanProcessors: [new FIBatchProcessor(createSpanExporter()), new FISimpleProcessor(new InMemorySpanExporter())] })],
  ["a second privacy boundary", () => ({ spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(createSpanExporter()))] })],
])("Future AGI gets the context values through %s", async (_name, options) => {
  await application(options());
  expect(futureAgi.spans).toEqual(atFutureAgi);
});

const HIDDEN = { "user.id": "hidden", metadata: undefined };
const hide = (attributes: Attributes): Attributes => ({ ...attributes, ...("user.id" in attributes ? HIDDEN : {}) });

test("a span transform decides about the context values", async () => {
  await application({ spanTransform: (span) => spanWithAttributes(span, hide(span.attributes)) });
  const { metadata: _hidden, ...rest } = { ...VALUES, "user.id": "hidden" };
  expect(futureAgi.spans).toEqual({ plain: rest, explicit: { ...rest, "tag.tags": "set-at-start" } });
});

test("a second privacy boundary cleans the context values", async () => {
  const user = setMetadata(setUser(context.active(), { userId: "user-7" }), { note: "mail bob@example.com" });
  const guarded = withExportPrivacy(createSpanExporter(), { traceConfig: { piiRedaction: true } });
  const provider = register({ projectName: "app", setGlobalTracerProvider: false, spanProcessors: [new SimpleSpanProcessor(guarded)] });
  providers.push(provider);
  provider.getTracer("other-library").startSpan("plain", {}, user).end();
  await provider.forceFlush();
  expect(futureAgi.spans.plain.metadata).toBe('{"note":"mail <EMAIL_ADDRESS>"}');
});

/** An exporter of the application that changes the batch before it goes on. */
const before = (change: (spans: ReadableSpan[]) => ReadableSpan[], next = createSpanExporter()): SpanExporter => ({
  export: (spans, done) => next.export(change(spans), done),
  shutdown: () => next.shutdown(),
});
const hideInPlace = (span: ReadableSpan) => { Object.assign(span.attributes, "user.id" in span.attributes ? HIDDEN : {}); };
class HidingProcessor extends SimpleSpanProcessor {
  onEnd(span: ReadableSpan): void { hideInPlace(span); super.onEnd(span); }
}
const marking = (hooks: Partial<SpanProcessor>): SpanProcessor => ({ onStart() {}, onEnd() {}, forceFlush: async () => {}, shutdown: async () => {}, ...hooks });

test.each<[string, () => SpanProcessor[]]>([
  ["an exporter that masks copies", () => [new SimpleSpanProcessor(before((spans) => spans.map((span) => spanWithAttributes(span, hide(span.attributes)))))]],
  ["an exporter that leaves out spans of one user", () => [new BatchSpanProcessor(before((spans) => spans.filter((span) => span.attributes["user.id"] !== "user-7")))]],
  ["an exporter behind our privacy boundary", () => [new SimpleSpanProcessor(withExportPrivacy(before((spans) => spans)))]],
  ["a replaced export()", () => {
    const exporter = createSpanExporter(), send = exporter.export.bind(exporter);
    return [new SimpleSpanProcessor(Object.assign(exporter, { export: ((spans, done) => send(spans.filter((span) => !("user.id" in span.attributes)), done)) as SpanExporter["export"] }))];
  }],
  ["a processor that masks at the end", () => [marking({ onEnd: hideInPlace }), new SimpleSpanProcessor(createSpanExporter())]],
  ["a processor that is listed later", () => [new BatchSpanProcessor(createSpanExporter()), marking({ onEnd: hideInPlace })]],
  ["an exporter to another tool that changes the shared span", () => {
    const other: SpanExporter = { export: (spans, done) => { spans.forEach(hideInPlace); done({ code: 0 }); }, shutdown: async () => {} };
    return [new SimpleSpanProcessor(other), new BatchSpanProcessor(createSpanExporter())];
  }],
  ["a transform for another tool", () => [
    new SimpleSpanProcessor(new TransformingSpanExporter(new InMemorySpanExporter(), (span) => { hideInPlace(span); return span; })),
    new SimpleSpanProcessor(createSpanExporter()),
  ]],
  ["a subclass of the SDK's processor",() => [new HidingProcessor(createSpanExporter())]],
  ["a replaced onEnd()", () => {
    const processor = new SimpleSpanProcessor(createSpanExporter()), end = processor.onEnd.bind(processor);
    return [Object.assign(processor, { onEnd: (span: ReadableSpan) => { if (!("user.id" in span.attributes)) end(span); } })];
  }],
])("spans keep to what the library made when application code comes first: %s", async (_name, processors) => {
  await application({ spanProcessors: processors() });
  const { plain, explicit } = futureAgi.spans;
  expect(plain).toEqual({});
  // What the library set itself is there for the application's code, as for any span.
  if (explicit) expect(explicit).toEqual({ "tag.tags": "set-at-start", "user.id": expect.stringMatching(/^(set-later|hidden)$/) });
});

test("an added processor decides whether the default exporter adds the values", async () => {
  // Not every version keeps the default exporter without the option.
  const run = async (added: SpanProcessor) => {
    const options = { batch: true, keepDefaultProcessor: true } as Partial<FITracerProviderOptions>;
    await application(options, (provider) => provider.addSpanProcessor(added));
    return futureAgi.spans.plain;
  };
  expect(await run(new SimpleSpanProcessor(new InMemorySpanExporter()))).toEqual(VALUES);
  expect(await run(marking({ onEnd: hideInPlace }))).toEqual({});
});

test("the processors of this package do not count as application code", async () => {
  await application({
    runtimeAttributes: true,
    spanProcessors: [new SampleBucketSpanProcessor(), new ContactFilteringSpanProcessor({ rate: 1, delegate: new FIBatchProcessor(createSpanExporter()) })],
  });
  expect(futureAgi.spans.plain).toMatchObject(VALUES);
});

test("Future AGI gets the context values over gRPC", async () => {
  const bodies: Buffer[] = [];
  const server = new grpc.Server();
  const bytes = (value: Buffer) => value;
  server.addService({ export: { path: "/opentelemetry.proto.collector.trace.v1.TraceService/Export", requestStream: false, responseStream: false,
    requestSerialize: bytes, requestDeserialize: bytes, responseSerialize: bytes, responseDeserialize: bytes } },
  { export: (call: { request: Buffer }, done: (error: null, answer: Buffer) => void) => { bodies.push(call.request); done(null, Buffer.alloc(0)); } } as any);
  const port = await new Promise<number>((resolve, reject) =>
    server.bindAsync("127.0.0.1:0", grpc.ServerCredentials.createInsecure(), (error, bound) => (error ? reject(error) : resolve(bound))));
  process.env.FI_GRPC_URL = `http://127.0.0.1:${port}`;
  try {
    await application({ transport: Transport.GRPC });
  } finally {
    server.forceShutdown();
  }
  const sent = Buffer.concat(bodies).toString("latin1");
  for (const value of ["session-7", "user-7", '{"plan":"pro"}', '["beta"]']) expect(sent).toContain(value);
});

test("other exporters of the application get the span as the library made it", async () => {
  const other = await collector();
  const memory = new InMemorySpanExporter();
  const guarded = new InMemorySpanExporter();
  const printed = jest.spyOn(console, "dir").mockImplementation(() => {});
  await application({
    spanProcessors: [createSpanExporter(), createSpanExporter({ endpoint: other.url }), memory, new ConsoleSpanExporter(), withExportPrivacy(guarded)]
      .map((exporter) => new SimpleSpanProcessor(exporter)),
  });
  expect(printed).toHaveBeenCalledWith(expect.objectContaining({ name: "plain", attributes: {} }), expect.anything());
  printed.mockRestore();
  const asMade = { plain: {}, explicit: EXPLICIT };
  for (const exporter of [memory, guarded])
    expect(Object.fromEntries(exporter.getFinishedSpans().map((span) => [span.name, { ...span.attributes }]))).toEqual(asMade);
  expect(other.spans).toEqual(asMade);
  expect(futureAgi.spans).toEqual(atFutureAgi);
});
