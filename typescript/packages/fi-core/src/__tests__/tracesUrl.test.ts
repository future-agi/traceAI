// FI_TRACES_URL sends span exports to a trace collector separate from the
// platform API in FI_BASE_URL. Synthetic local servers only.
import * as http from "http";
import { AddressInfo } from "net";
import { BasicTracerProvider, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { createSpanExporter, resolveTraceEndpoint } from "../otel";

const saved = { ...process.env };
beforeEach(() => {
  for (const key of Object.keys(process.env)) if (/^(FI_|OTEL_)/.test(key)) delete process.env[key];
  process.env.FI_API_KEY = "synthetic-key";
  process.env.FI_SECRET_KEY = "synthetic-secret";
});
afterEach(() => { process.env = { ...saved }; });

function server(): Promise<{ url: string; paths: string[]; close: () => Promise<void> }> {
  const paths: string[] = [];
  const s = http.createServer((req, res) => {
    paths.push(req.url ?? "");
    req.resume();
    req.on("end", () => { res.writeHead(200, { "content-type": "application/json" }); res.end("{}"); });
  });
  return new Promise((resolve) => s.listen(0, "127.0.0.1", () => {
    const { port } = s.address() as AddressInfo;
    resolve({ url: `http://127.0.0.1:${port}`, paths, close: () => new Promise((r) => s.close(() => r())) });
  }));
}

async function exportOneSpan(): Promise<void> {
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(createSpanExporter())] });
  provider.getTracer("traces-url").startSpan("export-check").end();
  await provider.forceFlush();
  await provider.shutdown();
}

test("exports go to FI_TRACES_URL, not FI_BASE_URL", async () => {
  const api = await server();
  const collector = await server();
  try {
    process.env.FI_BASE_URL = api.url;
    process.env.FI_TRACES_URL = `${collector.url}/`;
    await exportOneSpan();
    expect(collector.paths).toEqual(["/tracer/v1/traces"]);
    expect(api.paths).toEqual([]);
  } finally {
    await api.close();
    await collector.close();
  }
});

test.each([
  ["", "/tracer/v1/traces"],
  ["/behind/a/path/", "/behind/a/path/tracer/v1/traces"],
  ["/tracer/v1/traces", "/tracer/v1/traces"],
  ["/behind/a/path/tracer/v1/traces/", "/behind/a/path/tracer/v1/traces"],
  ["/v1/traces", "/tracer/v1/traces"],
  ["/otel/v1/traces/", "/otel/tracer/v1/traces"],
  ["/v1/traces?tenant=a/v1/traces", "/tracer/v1/traces?tenant=a/v1/traces"],
  ["?tenant=a", "/tracer/v1/traces?tenant=a"],
  ["/my-v1/traces", "/my-v1/traces/tracer/v1/traces"],
])("FI_TRACES_URL with the path %p posts to %p", async (suffix, expected) => {
  const collector = await server();
  try {
    process.env.FI_TRACES_URL = `${collector.url}${suffix}`;
    await exportOneSpan();
    expect(collector.paths).toEqual([expected]);
  } finally {
    await collector.close();
  }
});

test("a collector host named tracer stays, and so does the query of a full address in code", () => {
  process.env.FI_TRACES_URL = "http://tracer/v1/traces";
  expect(resolveTraceEndpoint()).toBe("http://tracer/tracer/v1/traces");
  expect(resolveTraceEndpoint("http://127.0.0.1:4318/tracer/v1/traces?tenant=a")).toBe("http://127.0.0.1:4318/tracer/v1/traces?tenant=a");
});

test.each([["FI_TRACES_URL", "https://"], ["FI_TRACES_URL", "localhost:4318"], ["FI_BASE_URL", "https://"]])(
  "an address in %s without an http(s) host (%s) gives a warning, and nothing is sent", async (variable, address) => {
    process.env[variable] = address;
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    try {
      const exporter = createSpanExporter();
      expect(warn.mock.calls).toEqual([[`[@traceai/fi-core] No traces are exported: the address in ${variable} cannot be used. Set it to an http or https URL.`]]);
      expect(await new Promise(done => exporter.export([], done))).toEqual({ code: 0 });
      await exporter.shutdown();
      warn.mockClear();
      await createSpanExporter({ endpoint: "http://127.0.0.1:4318" }).shutdown();
      expect(warn).not.toHaveBeenCalled();
    } finally {
      warn.mockRestore();
    }
  });

test("an error about FI_TRACES_URL names the variable and not its value", () => {
  process.env.FI_TRACES_URL = "made-up-value";
  expect(() => createSpanExporter()).toThrow("No traces are exported: the address in FI_TRACES_URL cannot be used. Set it to an http or https URL.");
});

test.each(["", " "])("a blank FI_BASE_URL (%p) counts as not set", async (blank) => {
  const collector = await server();
  try {
    process.env.FI_BASE_URL = blank;
    process.env.FI_COLLECTOR_ENDPOINT = `${collector.url}/full/address`;
    await exportOneSpan();
    expect(collector.paths).toEqual(["/full/address"]);
  } finally {
    await collector.close();
  }
  for (const other of [undefined, "", " "]) {
    if (other === undefined) delete process.env.FI_COLLECTOR_ENDPOINT; else process.env.FI_COLLECTOR_ENDPOINT = other;
    expect(resolveTraceEndpoint()).toBe("https://api.futureagi.com/tracer/v1/traces");
  }
});

test.each([undefined, "", "   "])("FI_TRACES_URL %p falls back to FI_BASE_URL", async (value) => {
  const api = await server();
  try {
    process.env.FI_BASE_URL = api.url;
    if (value !== undefined) process.env.FI_TRACES_URL = value;
    await exportOneSpan();
    expect(api.paths).toEqual(["/tracer/v1/traces"]);
  } finally {
    await api.close();
  }
});
