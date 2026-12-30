// A span of another library, started under a session, user, metadata and tags: what each exporter of the application receives.
import http from "node:http";
import type { AddressInfo } from "node:net";
import * as grpc from "@grpc/grpc-js";
import { context } from "@opentelemetry/api";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { createSpanExporter, FITracerProvider, FITracerProviderOptions, register, Transport, withExportPrivacy } from "../otel";
import { ProjectType } from "../fi_types";
import { setMetadata, setSession, setTags, setUser } from "../trace/contextAttributes";
import { spanWithAttributes } from "../spanTransform";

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
async function application(options: Partial<FITracerProviderOptions>): Promise<void> {
  const provider = register({ projectName: "app", projectType: ProjectType.OBSERVE, setGlobalTracerProvider: false, ...options });
  providers.push(provider);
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
  ["a second privacy boundary", () => ({ spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(createSpanExporter()))] })],
])("Future AGI gets the context values through %s", async (_name, options) => {
  await application(options());
  expect(futureAgi.spans).toEqual(atFutureAgi);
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
  await application({
    spanProcessors: [createSpanExporter(), createSpanExporter({ endpoint: other.url }), memory, withExportPrivacy(guarded)]
      .map((exporter) => new SimpleSpanProcessor(exporter)),
  });
  const asMade = { plain: {}, explicit: EXPLICIT };
  for (const exporter of [memory, guarded])
    expect(Object.fromEntries(exporter.getFinishedSpans().map((span) => [span.name, { ...span.attributes }]))).toEqual(asMade);
  expect(other.spans).toEqual(asMade);
  expect(futureAgi.spans).toEqual(atFutureAgi);
});
