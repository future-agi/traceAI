// Which gRPC target the environment selects. DNS answers "not found" and is recorded, so nothing leaves the machine.
import * as dns from "dns";
import * as grpc from "@grpc/grpc-js";
import { createSpanExporter, GRPCSpanExporter, register, Transport } from "../otel";

const saved = { ...process.env };
let asked: string[];
let warnings: string[];
beforeEach(() => {
  for (const key of Object.keys(process.env)) if (/^(FI_|OTEL_)|_proxy$/i.test(key)) delete process.env[key];
  process.env.FI_API_KEY = "synthetic-key";
  process.env.FI_SECRET_KEY = "synthetic-secret";
  asked = []; warnings = [];
  const refuse = async (host: string) => { asked.push(host); throw Object.assign(new Error("not found"), { code: "ENOTFOUND" }); };
  jest.spyOn(dns.promises, "lookup").mockImplementation(refuse as any);
  jest.spyOn(dns.promises, "resolveTxt").mockImplementation(refuse as any);
  jest.spyOn(console, "warn").mockImplementation((...text) => { warnings.push(text.join(" ")); });
});
afterEach(() => { jest.restoreAllMocks(); process.env = { ...saved }; });

/** Runs an application that uses gRPC, and says whether its forceFlush() resolved. */
async function application(options: Record<string, unknown> = {}): Promise<boolean> {
  const provider = register({ projectName: "app", transport: Transport.GRPC, batch: true, setGlobalTracerProvider: false, timeoutMillis: 1500, ...options } as any);
  provider.getTracer("app").startSpan("work").end();
  const flushed = await provider.forceFlush().then(() => true, () => false);
  await provider.shutdown().catch(() => undefined);
  return flushed;
}

async function withCollector(run: (address: string) => Promise<unknown>): Promise<grpc.Metadata[]> {
  const calls: grpc.Metadata[] = [];
  const server = new grpc.Server();
  const bytes = (value: Buffer) => value;
  server.addService({ export: { path: "/opentelemetry.proto.collector.trace.v1.TraceService/Export", requestStream: false, responseStream: false,
    requestSerialize: bytes, requestDeserialize: bytes, responseSerialize: bytes, responseDeserialize: bytes } } as any,
  { export: (call: any, done: any) => { calls.push(call.metadata); done(null, Buffer.alloc(0)); } });
  const port = await new Promise<number>((resolve, reject) => server.bindAsync("127.0.0.1:0", grpc.ServerCredentials.createInsecure(), (error, bound) => (error ? reject(error) : resolve(bound))));
  try { await run(`http://127.0.0.1:${port}`); } finally { server.forceShutdown(); }
  return calls;
}

test.each([
  ["FI_BASE_URL", "https://platform-a.test.invalid", "platform-a.test.invalid"],
  ["FI_TRACES_URL", "https://user:password@traces-b.test.invalid:4318/path", "traces-b.test.invalid"],
  ["FI_BASE_URL", "http://localhost:8000", "localhost"],
  ["FI_BASE_URL", "platform-c.test.invalid", "platform-c.test.invalid"],
  ["FI_COLLECTOR_ENDPOINT", "https://collector-d.test.invalid/v1/traces", "collector-d.test.invalid"],
  ["FI_BASE_URL", "https://", "an address that cannot be read"],
])("%s=%s without a gRPC address: nothing is sent, with one warning", async (name, value, host) => {
  process.env[name] = value;
  expect(await application()).toBe(true);
  expect(await application()).toBe(true);
  expect(asked).toEqual([]);
  expect(warnings).toHaveLength(1);
  expect(warnings[0]).toContain(`names another host (${host}) and FI_GRPC_URL is not set.`);
  expect(warnings[0]).toContain("use HTTP export, which works without it.");
  expect(warnings[0]).not.toMatch(/password|synthetic/);
});

test("the exporter classes follow the same rule", async () => {
  process.env.FI_BASE_URL = "https://platform-e.test.invalid";
  for (const exporter of [createSpanExporter({ transport: Transport.GRPC }), new GRPCSpanExporter({})]) {
    expect(await new Promise(resolve => exporter.export([], resolve))).toEqual({ code: 0 });
    await exporter.forceFlush?.();
    await exporter.shutdown();
  }
  expect(asked).toEqual([]);
  expect(warnings).toHaveLength(1);
});

test("a blank FI_BASE_URL does not hide another host in FI_COLLECTOR_ENDPOINT", async () => {
  Object.assign(process.env, { FI_BASE_URL: "", FI_COLLECTOR_ENDPOINT: "https://collector-g.test.invalid/v1/traces" });
  expect(await application()).toBe(true);
  expect(asked).toEqual([]);
  expect(warnings).toHaveLength(1);
});

test("a blank or null endpoint counts as not given", async () => {
  for (const endpoint of ["", " ", null]) await application({ endpoint });
  expect([...new Set(asked)]).toEqual(["grpc.futureagi.com"]);
  expect(warnings).toEqual([]);
});

test.each([{}, { FI_BASE_URL: "" }, { FI_GRPC_URL: "" }, { FI_GRPC_COLLECTOR_ENDPOINT: " ", FI_GRPC_URL: " " }, { FI_BASE_URL: "https://api.futureagi.com" }, { FI_BASE_URL: "https://API.futureagi.com./", FI_TRACES_URL: " " }])(
  "with no other host named (%j) the target stays the Future AGI gRPC endpoint", async env => {
    Object.assign(process.env, env);
    await application();
    expect([...new Set(asked)]).toEqual(["grpc.futureagi.com"]);
    expect(warnings).toEqual([]);
  });

test.each(["FI_GRPC_URL", "FI_GRPC_COLLECTOR_ENDPOINT", "endpoint"])("an address in %s is used beside another host", async how => {
  process.env.FI_BASE_URL = "https://platform-f.test.invalid";
  const calls = await withCollector(async address => {
    if (how !== "endpoint") process.env[how] = address;
    expect(await application(how === "endpoint" ? { endpoint: address } : {})).toBe(true);
  });
  expect(calls).toHaveLength(1);
  expect(calls[0].get("x-api-key")).toEqual(how === "endpoint" ? [] : ["synthetic-key"]);
  expect(asked).toEqual([]);
  expect(warnings).toEqual([]);
});
