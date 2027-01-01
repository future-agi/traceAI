import { createServer, type IncomingHttpHeaders, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { destinationProblemForConfig, maskConfig, resolveConfig } from "../src/config";
import {
  createOmegaOtlpSpanExporter,
  omegaAuthHeaders,
  validateOmegaDestinationConfig
} from "../src/omega-destination";

const STATE_KEY = Symbol.for("traceai.auto.agent.v1");

interface CapturedRequest {
  readonly url: string;
  readonly headers: IncomingHttpHeaders;
  readonly body: any;
}

describe("Omega OTLP destination preset", () => {
  let server: Server;
  let baseUrl: string;
  let captured: CapturedRequest[];

  beforeAll(async () => {
    server = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", chunk => chunks.push(chunk));
      req.on("end", () => {
        const raw = Buffer.concat(chunks).toString("utf8");
        captured.push({
          url: req.url ?? "",
          headers: req.headers,
          body: raw ? JSON.parse(raw) : null
        });
        res.writeHead(200, { "content-type": "application/json" });
        res.end("{}");
      });
    });
    await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
    baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  });

  afterAll(async () => {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
  });

  beforeEach(() => {
    captured = [];
  });

  afterEach(async () => {
    jest.resetModules();
    delete (globalThis as any)[STATE_KEY];
  });

  test("validates loopback/TLS endpoints, token requirements, and header allowlists", () => {
    expect(validateOmegaDestinationConfig({ endpoint: "http://127.0.0.1:4318", token: "tok-1" })).toEqual({
      ok: true,
      config: { endpoint: "http://127.0.0.1:4318/v1/traces", token: "tok-1", tokenHeader: "authorization" }
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://localhost:4318/custom/v1/traces", token: "tok-1" })).toEqual({
      ok: true,
      config: { endpoint: "http://localhost:4318/custom/v1/traces", token: "tok-1", tokenHeader: "authorization" }
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://[::1]:4318", token: "tok-1" })).toEqual({
      ok: true,
      config: { endpoint: "http://[::1]:4318/v1/traces", token: "tok-1", tokenHeader: "authorization" }
    });
    expect(validateOmegaDestinationConfig({ endpoint: "https://omega.example.com", token: "tok-1", tokenHeader: "X-Bridge-Trace-Token" })).toEqual({
      ok: true,
      config: { endpoint: "https://omega.example.com/v1/traces", token: "tok-1", tokenHeader: "x-bridge-trace-token" }
    });

    // Non-loopback plaintext HTTP is refused fail-closed.
    expect(validateOmegaDestinationConfig({ endpoint: "http://omega.example.com/v1/traces", token: "tok-1" })).toMatchObject({
      ok: false,
      code: "OMEGA_INSECURE_HTTP"
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://10.0.0.5:4318/v1/traces", token: "tok-1" })).toMatchObject({
      ok: false,
      code: "OMEGA_INSECURE_HTTP"
    });
    // Embedded URL credentials, queries, fragments, missing token, and FI headers are refused.
    expect(validateOmegaDestinationConfig({ endpoint: "https://user:pass@omega.example.com/v1/traces", token: "tok-1" })).toMatchObject({
      ok: false,
      code: "OMEGA_ENDPOINT_CREDENTIALS"
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://127.0.0.1:4318/v1/traces?x=1", token: "tok-1" })).toMatchObject({
      ok: false,
      code: "OMEGA_ENDPOINT_QUERY"
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://127.0.0.1:4318", token: "" })).toMatchObject({
      ok: false,
      code: "OMEGA_TOKEN_REQUIRED"
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://127.0.0.1:4318", token: "line1\nline2" })).toMatchObject({
      ok: false,
      code: "OMEGA_TOKEN_REQUIRED"
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://127.0.0.1:4318", token: "tok-1", tokenHeader: "x-api-key" })).toMatchObject({
      ok: false,
      code: "OMEGA_TOKEN_HEADER_INVALID"
    });
    expect(validateOmegaDestinationConfig({ endpoint: "http://127.0.0.1:4318", token: "tok-1", tokenHeader: "x-secret-key" })).toMatchObject({
      ok: false,
      code: "OMEGA_TOKEN_HEADER_INVALID"
    });
    expect(omegaAuthHeaders({ token: "tok-1", tokenHeader: "authorization" })).toEqual({ authorization: "Bearer tok-1" });
    expect(omegaAuthHeaders({ token: "tok-1", tokenHeader: "x-bridge-trace-token" })).toEqual({ "x-bridge-trace-token": "tok-1" });
  });

  test("resolves precedence (code > env > futureagi.toml) and masks omegaToken in config/report", () => {
    const dir = mkdtempSync(join(tmpdir(), "traceai-omega-cfg-"));
    const cfgPath = join(dir, "futureagi.toml");
    try {
      writeFileSync(
        cfgPath,
        'destination = "omega"\nomega_endpoint = "http://127.0.0.1:4318"\nomega_token = "file-omega-secret"\nomega_token_header = "x-bridge-trace-token"\n'
      );
      const fromFile = resolveConfig({ configFile: cfgPath }, {});
      expect(fromFile).toMatchObject({
        destination: "omega",
        omegaEndpoint: "http://127.0.0.1:4318",
        omegaToken: "file-omega-secret",
        omegaTokenHeader: "x-bridge-trace-token"
      });
      const masked = maskConfig(fromFile);
      expect(masked.omegaToken).toBe("***");
      expect(JSON.stringify(masked)).not.toContain("file-omega-secret");

      const fromEnv = resolveConfig(
        { configFile: cfgPath },
        {
          TRACEAI_DESTINATION: "omega",
          OMEGA_OTLP_ENDPOINT: "https://omega.env.example",
          OMEGA_OTLP_TOKEN: "env-omega-secret"
        }
      );
      expect(fromEnv).toMatchObject({
        destination: "omega",
        omegaEndpoint: "https://omega.env.example",
        omegaToken: "env-omega-secret"
      });

      const fromCode = resolveConfig(
        {
          configFile: cfgPath,
          destination: "omega",
          omegaEndpoint: "http://127.0.0.1:9999",
          omegaToken: "code-omega-secret"
        },
        { OMEGA_OTLP_TOKEN: "env-omega-secret" }
      );
      expect(fromCode).toMatchObject({
        destination: "omega",
        omegaEndpoint: "http://127.0.0.1:9999",
        omegaToken: "code-omega-secret"
      });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test("delivers real OTLP/JSON spans to Omega loopback receiver without FI keys, masks secrets, and never leaks FI credentials", async () => {
    const prevApiKey = process.env.FI_API_KEY;
    const prevSecretKey = process.env.FI_SECRET_KEY;
    process.env.FI_API_KEY = "fi-api-key-must-never-leave";
    process.env.FI_SECRET_KEY = "fi-secret-key-must-never-leave";
    try {
      const auto = await import("../src/index");
      const provider = auto.init({
        destination: "omega",
        omegaEndpoint: baseUrl,
        omegaToken: "omega-bridge-capability-token-secret",
        omegaTokenHeader: "x-bridge-trace-token",
        projectName: "omega-e2e-project",
        wireCapture: false,
        disabledInstrumentations: ["wire"]
      });
      expect(provider).toBeDefined();

      const rep = auto.report();
      expect(rep.active).toBe(true);
      expect(rep.config.destination).toBe("omega");
      expect(rep.config.omegaToken).toBe("***");
      expect(JSON.stringify(rep)).not.toContain("omega-bridge-capability-token-secret");

      const tracer = provider!.getTracer("omega-destination-test", "1.0.0");
      const span = tracer.startSpan("omega.ingest.probe", {
        attributes: {
          "gen_ai.operation.name": "chat",
          "input.value": "Contains secret omega-bridge-capability-token-secret and fi-api-key-must-never-leave"
        }
      });
      const expectedSpanId = span.spanContext().spanId;
      const expectedTraceId = span.spanContext().traceId;
      span.end();

      await auto.forceFlush();
      await auto.shutdown();

      expect(captured).toHaveLength(1);
      const req = captured[0]!;
      expect(req.url).toBe("/v1/traces");
      expect(req.headers["content-type"]).toBe("application/json");
      expect(req.headers["x-bridge-trace-token"]).toBe("omega-bridge-capability-token-secret");
      // Future AGI keys must NEVER be forwarded to Omega even when set in process.env.
      expect(req.headers["x-api-key"]).toBeUndefined();
      expect(req.headers["x-secret-key"]).toBeUndefined();
      expect(req.headers["authorization"]).toBeUndefined();

      const spans = (req.body.resourceSpans ?? [])
        .flatMap((rs: any) => rs.scopeSpans ?? [])
        .flatMap((ss: any) => ss.spans ?? []);
      expect(spans).toHaveLength(1);
      expect(spans[0].spanId).toBe(expectedSpanId);
      expect(spans[0].traceId).toBe(expectedTraceId);
      expect(spans[0].name).toBe("omega.ingest.probe");
      // Export privacy boundary redacts both the Omega token and ambient FI keys from span payloads.
      const serialized = JSON.stringify(req.body);
      expect(serialized).not.toContain("omega-bridge-capability-token-secret");
      expect(serialized).not.toContain("fi-api-key-must-never-leave");
    } finally {
      if (prevApiKey === undefined) delete process.env.FI_API_KEY;
      else process.env.FI_API_KEY = prevApiKey;
      if (prevSecretKey === undefined) delete process.env.FI_SECRET_KEY;
      else process.env.FI_SECRET_KEY = prevSecretKey;
    }
  });

  test.each([
    ["TRACEAI_DESTINATION", { TRACEAI_DESTINATION: "staging" }, ""], ["FI_DESTINATION", { FI_DESTINATION: "eu" }, ""],
    ["the config file", {}, 'destination = "eu"\n'],
  ])("an unknown destination in %s gives one warning and the normal export", async (_name, variables, toml) => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    const dir = mkdtempSync(join(tmpdir(), "traceai-destination-"));
    const env = { ...process.env };
    writeFileSync(join(dir, "futureagi.toml"), toml);
    Object.assign(process.env, { FI_API_KEY: "fi-api-present", FI_SECRET_KEY: "fi-secret-present", FI_BASE_URL: baseUrl, FI_CONFIG_FILE: join(dir, "futureagi.toml"), ...variables });
    try {
      const auto = await import("../src/index");
      const provider = auto.init({ wireCapture: false, disabledInstrumentations: ["wire"] });
      provider!.getTracer("destination-test").startSpan("probe").end();
      await auto.forceFlush();
      expect(auto.report().config.destination).toBe("futureagi");
      await auto.shutdown();
      expect(captured).toHaveLength(1);
      expect(captured[0]!.url).toBe("/tracer/v1/traces");
      const lines = warn.mock.calls.map(String);
      expect(lines.filter(line => line.includes("destination"))).toEqual([expect.stringContaining("Traces go to Future AGI")]);
    } finally {
      warn.mockRestore();
      for (const key of Object.keys(process.env)) if (!(key in env)) delete process.env[key];
      Object.assign(process.env, env);
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test.each([
    ["OMEGA_OTLP_ENDPOINT", {}, { TRACEAI_DESTINATION: "omgea", OMEGA_OTLP_ENDPOINT: "https://omega.example" }],
    ["OMEGA_OTLP_TRACES_ENDPOINT", {}, { FI_DESTINATION: "omgea", OMEGA_OTLP_TRACES_ENDPOINT: "https://omega.example" }],
    ["omegaEndpoint in code", { omegaEndpoint: "https://omega.example" }, { FI_DESTINATION: "omgea" }],
    ["the destination itself in code", { destination: "omgea" as any }, {}],
  ])("an unknown destination together with %s sends nothing to Future AGI", (_name, options, env) => {
    const config = resolveConfig(options, { FI_API_KEY: "fi-api-present", FI_SECRET_KEY: "fi-secret-present", ...env });
    expect(destinationProblemForConfig(config)).toMatch(/^Unsupported destination/);
  });

  test("fails open without activating or falling back to Future AGI when Omega endpoint is insecure or token is missing", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    const prevApiKey = process.env.FI_API_KEY;
    const prevSecretKey = process.env.FI_SECRET_KEY;
    process.env.FI_API_KEY = "fi-api-present";
    process.env.FI_SECRET_KEY = "fi-secret-present";
    try {
      const auto = await import("../src/index");
      const provider = auto.init({
        destination: "omega",
        omegaEndpoint: "http://remote.example.com/v1/traces",
        omegaToken: "omega-secret-value-never-logged"
      });
      expect(provider).toBeUndefined();
      expect(auto.report().active).toBe(false);
      expect(captured).toHaveLength(0);
      expect(JSON.stringify(warn.mock.calls)).not.toContain("omega-secret-value-never-logged");
    } finally {
      warn.mockRestore();
      if (prevApiKey === undefined) delete process.env.FI_API_KEY;
      else process.env.FI_API_KEY = prevApiKey;
      if (prevSecretKey === undefined) delete process.env.FI_SECRET_KEY;
      else process.env.FI_SECRET_KEY = prevSecretKey;
    }
  });

  test("createOmegaOtlpSpanExporter refuses invalid configs directly", () => {
    expect(() =>
      createOmegaOtlpSpanExporter({
        endpoint: "http://non-loopback.example.com",
        token: "tok-1",
        tokenHeader: "authorization"
      })
    ).toThrow(/loopback/i);
  });
});
