import * as grpc from "@grpc/grpc-js";
import { diag, DiagLogLevel } from "@opentelemetry/api";
import { isLiteralPrivateHost, isPrivateHostName } from "../fi-endpoint";
import { decideFiRequest, FiKeyRefusal, type FiRequest } from "../fi-request-policy";

/**
 * Private hosts on a plain channel (http://, or gRPC without TLS), judged on the host as written (lower case, IPv6 brackets
 * stripped), with no DNS lookup:
 *   a Future AGI host            refused first, whatever the settings say
 *   literal loopback             allowed, no setting, no warning
 *   a private host               allowed by default, with the one warning; refused under FI_ALLOW_INSECURE_HTTP=0
 *   any other host               refused unless FI_ALLOW_INSECURE_HTTP=1 or allowInsecureHttp: true
 * allowInsecureHttp: true outranks FI_ALLOW_INSECURE_HTTP=0. Any value of the variable other than exactly "1" or "0" is the default.
 */
const KEYS = { "x-api-key": "synthetic-fi-key-0001", "x-secret-key": "synthetic-fi-secret-0001" };
const NAMES = ["OTEL_EXPORTER_OTLP_INSECURE", "OTEL_EXPORTER_OTLP_TRACES_INSECURE", "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS", "FI_API_KEY", "FI_SECRET_KEY",
  "FI_ALLOW_INSECURE_HTTP", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy", "GRPC_PROXY", "grpc_proxy", "no_grpc_proxy"];
let saved: Record<string, string | undefined> = {};
beforeEach(() => { saved = {}; for (const n of NAMES) { saved[n] = process.env[n]; delete process.env[n]; } });
afterEach(() => { for (const n of NAMES) { if (saved[n] === undefined) delete process.env[n]; else process.env[n] = saved[n]; } });

const PRIVATE_NAMES = [
  "10.0.0.1", "10.255.255.255", "172.16.0.1", "172.31.255.255", "192.168.0.1", "192.168.255.254",
  "fd00::1", "[fd00::1]", "fc00::", "[FD12:3456::1]", "fd00::10.0.0.1",
  "collector", "COLLECTOR", "otel-collector", "a".repeat(63),
  "otel.monitoring.svc.cluster.local", "X.SVC.CLUSTER.LOCAL", "collector.internal", "host.docker.internal", "nas.home.arpa",
  "otel.monitoring.svc", "OTEL.MONITORING.SVC",
];
const NOT_PRIVATE_NAMES = [
  // gRPC resolver scheme names (dns:host, xds:name) are never a private single-label host.
  "dns", "xds", "unix", "unix-abstract", "google-c2p", "ipv4", "ipv6", "vsock",
  // other literal addresses
  "11.0.0.1", "172.15.255.255", "172.32.0.1", "192.169.0.1", "8.8.8.8", "203.0.113.7", "0.0.0.0", "::", "[::]", "fe00::1",
  // link-local and cloud metadata, CGNAT
  "169.254.169.254", "169.254.0.1", "fe80::1", "[fe80::1]", "100.64.0.1", "100.127.255.255",
  // IPv4-mapped IPv6
  "::ffff:10.0.0.1", "[::ffff:10.0.0.1]", "::ffff:a00:1",
  // trailing dot
  "collector.", "10.0.0.1.", "otel.monitoring.svc.", "x.svc.cluster.local.",
  // numeric spellings and shorthand
  "2130706433", "0x7f000001", "0x", "0X7F000001", "127.1", "10.1", "10.0.1", "0x7f.0.0.1", "10.0.0.01", "010.0.0.1", "0177.0.0.1",
  // names that are not private
  "printer.local", "collector.example", "fi.internal.example", "collector.internal.example", "otel.svc", "a.b.c.svc", "svc.cluster.local",
  "home.arpa", ".internal", "a..internal", "a".repeat(64), "-collector", "collector-", "under_score", "collect%6fr", "",
];

describe("isPrivateHostName reads the host as written, with no lookup", () => {
  test.each(PRIVATE_NAMES)("%s is a private host", host => expect(isPrivateHostName(host)).toBe(true));
  test.each(NOT_PRIVATE_NAMES)("%p is not a private host", host => expect(isPrivateHostName(host)).toBe(false));
  test("loopback and Future AGI hosts are decided before this, by their own rules", () => {
    expect(isPrivateHostName("api.futureagi.com")).toBe(false);
    expect(isPrivateHostName("127.0.0.1")).toBe(false);
  });
});

describe("isLiteralPrivateHost: the written host is private and the dialled host is the same host", () => {
  test.each([
    ["http://10.0.0.1:4318/v1/traces", "http"], ["http://COLLECTOR:4318", "http"], ["http://[fd00:0:0:0:0:0:0:1]:4318", "http"], ["http://[FD00::1]:4318", "http"],
    ["collector:4317", "grpc"], ["http://otel.monitoring.svc:4317", "grpc"], ["grpc://[fd00::1]:4317", "grpc"],
  ] as const)("%s (%s)", (target, transport) => expect(isLiteralPrivateHost(target, transport)).toBe(true));
  test.each([
    ["http://10.1:4318", "http"], ["http://collector.:4318", "http"], ["http://10.0.0.1.:4318", "http"], ["http://2130706433:4318", "http"],
    ["http://0x7f000001:4318", "http"], ["http://collect%6fr:4318", "http"], ["http://[::ffff:10.0.0.1]:4318", "http"], ["http:///collector", "http"],
    ["collector.:4317", "grpc"], ["10.1:4317", "grpc"],
  ] as const)("%s (%s) is not", (target, transport) => expect(isLiteralPrivateHost(target, transport)).toBe(false));
});

type DecisionExtras = Omit<Partial<FiRequest>, "target" | "transport" | "headers">;
const decide = (target: string, transport: "http" | "grpc" = "http", extra: DecisionExtras = {}) => decideFiRequest({ target, transport, headers: { ...KEYS }, ...extra });
function refusal(run: () => unknown): FiKeyRefusal | undefined {
  // A fresh copy of the module has its own class: the name decides.
  try { run(); } catch (error) { if ((error as Error)?.name === "FiKeyRefusal") return error as FiKeyRefusal; throw error; }
  return undefined;
}
const insecure = () => grpc.credentials.createInsecure();

const PRIVATE_HTTP = ["http://10.0.0.1:4318", "http://172.20.1.2:4318/v1/traces", "http://192.168.1.10:4318", "http://[fd00::1]:4318", "http://[FD12:3456::1]:4318",
  "http://collector:4318", "http://COLLECTOR:4318", "http://otel.monitoring.svc.cluster.local:4318", "http://X.SVC.CLUSTER.LOCAL:4318",
  "http://collector.internal:4318", "http://host.docker.internal:4318", "http://nas.home.arpa:4318", "http://otel.monitoring.svc:4318"];
const REFUSED_HTTP = ["http://collector.example:4318", "http://203.0.113.7:4318", "http://0.0.0.0:4318", "http://[::]:4318",
  "http://169.254.169.254:80", "http://[fe80::1]:4318", "http://100.64.0.1:4318", "http://printer.local:4318", "http://[::ffff:10.0.0.1]:4318",
  "http://collector.:4318", "http://10.0.0.1.:4318", "http://otel.svc:4318", "http://a.b.c.svc:4318", "http://127.1:4318", "http://10.1:4318",
  "http://0x7f.0.0.1:4318", "http://2130706433:4318", "http://0x7f000001:4318"];

describe("a private host is allowed on a plain channel by default", () => {
  test.each(PRIVATE_HTTP)("HTTP %s", target => {
    const decision = decide(target);
    expect(decision).toMatchObject({ keys: true, tls: false, plaintextOptIn: true, plaintextDirect: true });
  });
  test.each([
    ["an http:// target", "http://collector:4317", {}, {}],
    ["insecure credentials", "collector:4317", { credentials: insecure() }, {}],
    ["OTEL_EXPORTER_OTLP_INSECURE=true", "otel.monitoring.svc:4317", {}, { OTEL_EXPORTER_OTLP_INSECURE: "true" }],
    ["OTEL_EXPORTER_OTLP_TRACES_INSECURE=true", "10.0.0.5:4317", {}, { OTEL_EXPORTER_OTLP_TRACES_INSECURE: "true" }],
    ["an IPv6 http:// target", "http://[fd00::1]:4317", {}, {}],
  ])("gRPC with %s", (_name, target, extra, env) => {
    Object.assign(process.env, env);
    expect(decide(target, "grpc", extra)).toMatchObject({ keys: true, tls: false, plaintextOptIn: true });
  });
  test("a bare private gRPC target still gets TLS: nothing asks for plaintext", () => {
    expect(decide("collector:4317", "grpc")).toMatchObject({ tls: true, credentialsKind: "tls", plaintextOptIn: false });
  });
  test("loopback is allowed without counting as the allowance", () => {
    for (const target of ["http://127.0.0.1:4318", "http://localhost:4318", "http://[::1]:4318"]) expect(decide(target)).toMatchObject({ tls: false, plaintextOptIn: false });
  });
});

describe("every other host is refused by default", () => {
  test.each(REFUSED_HTTP)("HTTP %s", target => {
    const error = refusal(() => decide(target));
    expect(error?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
    expect(error?.message).toMatch(/FI_ALLOW_INSECURE_HTTP=1/);
    expect(error?.message).toMatch(/pass allowInsecureHttp: true/);
    expect(error?.message).toMatch(/FI_ALLOW_INSECURE_HTTP=0 allows loopback only/);
    expect(error?.message).toMatch(/10\.0\.0\.0\/8, 172\.16\.0\.0\/12, 192\.168\.0\.0\/16 or fc00::\/7/);
    expect(error?.message).not.toMatch(/synthetic|collector\.example|203\.0|169\.254|printer|svc:|4318/);
  });
  test.each([["http://collector.:4317"], ["http://printer.local:4317"], ["http://100.64.0.1:4317"], ["http://otel.svc:4317"]])("gRPC %s", target => {
    expect(refusal(() => decide(target, "grpc"))?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
    expect(refusal(() => decide(target.replace("http://", ""), "grpc", { credentials: insecure() }))?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
  });
});

describe("a Future AGI host is checked first", () => {
  test.each([undefined, "0", "1", "true"])("FI_ALLOW_INSECURE_HTTP=%p: http:// Future AGI hosts are refused, with the option too", setting => {
    if (setting !== undefined) process.env.FI_ALLOW_INSECURE_HTTP = setting;
    for (const target of ["http://api.futureagi.com", "http://API.FUTUREAGI.COM:8080", "http://api.futureagi.com."]) {
      expect(refusal(() => decide(target))?.code).toBe("FI_PLAINTEXT_FI_HOST");
      expect(refusal(() => decide(target, "http", { allowInsecureHttp: true }))?.code).toBe("FI_PLAINTEXT_FI_HOST");
    }
    expect(refusal(() => decide("http://grpc.futureagi.com:4317", "grpc", { allowInsecureHttp: true }))?.code).toBe("FI_PLAINTEXT_FI_HOST");
  });
  test("a private-looking name that is a Future AGI host is still a Future AGI host", () => {
    expect(isPrivateHostName("futureagi.com")).toBe(false);
    expect(refusal(() => decide("http://futureagi.com:4318"))?.code).toBe("FI_PLAINTEXT_FI_HOST");
  });
});

describe("the switches", () => {
  test('FI_ALLOW_INSECURE_HTTP exactly "1" allows any host that is not Future AGI', () => {
    process.env.FI_ALLOW_INSECURE_HTTP = "1";
    for (const target of [...REFUSED_HTTP, ...PRIVATE_HTTP]) expect(decide(target)).toMatchObject({ tls: false, plaintextOptIn: true });
  });
  test('FI_ALLOW_INSECURE_HTTP exactly "0" is strict: loopback only', () => {
    process.env.FI_ALLOW_INSECURE_HTTP = "0";
    for (const target of [...PRIVATE_HTTP, "http://collector.example:4318"]) {
      const error = refusal(() => decide(target));
      expect(error?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
      expect(error?.message).toMatch(/FI_ALLOW_INSECURE_HTTP=0 allows loopback only/);
      expect(error?.message).toMatch(/pass allowInsecureHttp: true/);
      expect(error?.message).not.toMatch(/synthetic|collector\.|collector:|docker|10\.0\.0\.1|4318/);
    }
    expect(refusal(() => decide("http://collector:4317", "grpc"))?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
    expect(refusal(() => decide("10.0.0.5:4317", "grpc", { credentials: insecure() }))?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
    for (const target of ["http://127.0.0.1:4318", "http://localhost:4318", "http://[::1]:4318"]) expect(decide(target)).toMatchObject({ tls: false, plaintextOptIn: false });
    expect(decide("localhost:4317", "grpc")).toMatchObject({ tls: false });
  });
  test('allowInsecureHttp: true outranks FI_ALLOW_INSECURE_HTTP "0"', () => {
    process.env.FI_ALLOW_INSECURE_HTTP = "0";
    for (const target of ["http://collector:4318", "http://10.0.0.1:4318", "http://collector.example:4318"]) expect(decide(target, "http", { allowInsecureHttp: true })).toMatchObject({ tls: false, plaintextOptIn: true });
    expect(decide("http://collector:4317", "grpc", { allowInsecureHttp: true })).toMatchObject({ tls: false, plaintextOptIn: true });
  });
  test.each(["true", " 1", "1 ", "", "yes", " 0", "0 ", "00", "false"])("FI_ALLOW_INSECURE_HTTP=%p behaves like unset", setting => {
    process.env.FI_ALLOW_INSECURE_HTTP = setting;
    expect(decide("http://collector:4318")).toMatchObject({ tls: false, plaintextOptIn: true });
    const error = refusal(() => decide("http://collector.example:4318"));
    expect(error?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
    expect(error?.message).toBe(new FiKeyRefusal("FI_PLAINTEXT_NOT_ALLOWED").message);
  });
  test("an option value other than true is no opt-in", () => {
    for (const option of ["yes", 1, "true"]) {
      expect(refusal(() => decide("http://collector.example:4318", "http", { allowInsecureHttp: option }))?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
      expect(decide("http://collector:4318", "http", { allowInsecureHttp: option })).toMatchObject({ plaintextOptIn: true });
    }
  });
  test("the strict text keeps the code", () => {
    const strict = new FiKeyRefusal("FI_PLAINTEXT_NOT_ALLOWED", "strict"), plain = new FiKeyRefusal("FI_PLAINTEXT_NOT_ALLOWED");
    expect(strict.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
    expect(strict.message).not.toBe(plain.message);
    expect(new FiKeyRefusal("FI_HOST_MISMATCH", "strict").message).toBe(new FiKeyRefusal("FI_HOST_MISMATCH").message);
  });
});

describe("every other guard applies to a private host as before", () => {
  class ProxyAgent {}
  class EnvHttpProxyAgent {}
  class Agent {}
  test("a caller's proxy dispatcher is refused", () => {
    expect(refusal(() => decide("http://collector:4318", "http", { dispatcher: new ProxyAgent() }))?.code).toBe("FI_PLAINTEXT_PROXIED");
    expect(refusal(() => decide("http://10.0.0.1:4318", "http", { dispatcher: new EnvHttpProxyAgent() }))?.code).toBe("FI_PLAINTEXT_PROXIED");
  });
  test("a direct dispatcher is refused when the proxy environment would route the host, and allowed when it would not", () => {
    expect(decide("http://collector:4318", "http", { dispatcher: new Agent() })).toMatchObject({ plaintextOptIn: true });
    process.env.HTTP_PROXY = "http://proxy.internal.example:3128";
    expect(refusal(() => decide("http://collector:4318", "http", { dispatcher: new Agent() }))?.code).toBe("FI_PLAINTEXT_PROXIED");
  });
  test("a disputed or empty authority is refused", () => {
    expect(refusal(() => decide("http://collector\\@evil.example:4318"))?.code).toBe("FI_HOST_MISMATCH");
    expect(refusal(() => decide("http://collector%5C@evil.example:4318"))?.code).toBe("FI_HOST_MISMATCH");
    expect(refusal(() => decide("http://evil.example:4318/x@collector"))?.code).toBe("FI_HOST_MISMATCH");
    expect(refusal(() => decide("http:///collector/x"))?.code).toBe("FI_EMPTY_AUTHORITY");
  });
  test("a request without keys is not judged", () => {
    expect(decideFiRequest({ target: "http://collector.example:4318", transport: "http" })).toMatchObject({ keys: false, plaintextOptIn: false });
  });
});

/** Warnings while `run` executes, in a fresh copy of the decider (the warning is once per process). */
function warningsOf(run: (m: typeof import("../fi-request-policy")) => void): { diag: string[]; emitted: string[] } {
  const logged: string[] = [], emitted: string[] = [];
  const emit = jest.spyOn(process, "emitWarning").mockImplementation(((message: string | Error) => { emitted.push(String(message)); }) as any);
  try {
    jest.isolateModules(() => {
      const api = require("@opentelemetry/api");
      api.diag.setLogger({ error: () => {}, warn: (m: string) => logged.push(m), info: () => {}, debug: () => {}, verbose: () => {} }, { logLevel: DiagLogLevel.WARN, suppressOverrideMessage: true });
      run(require("../fi-request-policy"));
    });
  } finally { emit.mockRestore(); diag.disable(); }
  return { diag: logged, emitted };
}
const MARKERS = /synthetic|user|pw-|token|query|tracer\/v1|\/v1\/traces/;

describe("one warning per process, naming the origin and why it was allowed", () => {
  test("a private host allowed by default", () => {
    const { diag: logged, emitted } = warningsOf(m => {
      const send = (target: string, transport: "http" | "grpc" = "http") => m.decideFiRequest({ target, transport, headers: { ...KEYS } });
      send("http://collector:4318/tracer/v1/traces?token=query-synthetic");
      send("http://10.0.0.1:4318");
      send("http://otel.monitoring.svc:4317", "grpc");
      expect(() => send("http://collector.example:4318")).toThrow();
    });
    expect(logged).toHaveLength(1);
    expect(emitted).toEqual(logged);
    expect(logged[0]).toContain("http://collector:4318");
    expect(logged[0]).toMatch(/plaintext/);
    expect(logged[0]).toContain("a private host, allowed by default; set FI_ALLOW_INSECURE_HTTP=0 to refuse");
    expect(logged[0]).not.toMatch(MARKERS);
  });
  test("a host allowed by the opt-in", () => {
    process.env.FI_ALLOW_INSECURE_HTTP = "1";
    const { diag: logged } = warningsOf(m => {
      m.decideFiRequest({ target: "http://collector.example:4318/v1/traces", transport: "http", headers: { ...KEYS } });
      m.decideFiRequest({ target: "http://collector:4318", transport: "http", headers: { ...KEYS } });
    });
    expect(logged).toHaveLength(1);
    expect(logged[0]).toContain("http://collector.example:4318");
    expect(logged[0]).toContain("allowed by FI_ALLOW_INSECURE_HTTP / the option");
    expect(logged[0]).not.toMatch(MARKERS);
  });
  test("the option, over FI_ALLOW_INSECURE_HTTP=0, gives the opt-in reason", () => {
    process.env.FI_ALLOW_INSECURE_HTTP = "0";
    const { diag: logged } = warningsOf(m => { m.decideFiRequest({ target: "http://collector:4318", transport: "http", headers: { ...KEYS }, allowInsecureHttp: true }); });
    expect(logged).toHaveLength(1);
    expect(logged[0]).toContain("allowed by FI_ALLOW_INSECURE_HTTP / the option");
  });
  test("gRPC names its own scheme and brackets an IPv6 host", () => {
    const { diag: logged } = warningsOf(m => { m.decideFiRequest({ target: "http://[fd00::1]:4317", transport: "grpc", headers: { ...KEYS } }); });
    expect(logged).toHaveLength(1);
    expect(logged[0]).toContain("grpc://[fd00::1]:4317");
  });
  test("loopback, TLS and refusals log no warning", () => {
    const { diag: logged } = warningsOf(m => {
      m.decideFiRequest({ target: "http://127.0.0.1:4318", transport: "http", headers: { ...KEYS } });
      m.decideFiRequest({ target: "https://collector:4318", transport: "http", headers: { ...KEYS } });
      expect(() => m.decideFiRequest({ target: "http://collector.example:4318", transport: "http", headers: { ...KEYS } })).toThrow();
    });
    expect(logged).toHaveLength(0);
  });
  test("userinfo is refused before any warning, and no key reaches a warning or an error", () => {
    process.env.FI_API_KEY = "env-key-synthetic-0002"; process.env.FI_SECRET_KEY = "env-secret-synthetic-0002";
    const { diag: logged } = warningsOf(m => {
      const error = refusal(() => m.decideFiRequest({ target: "http://user:pw-synthetic@collector:4318", transport: "http", headers: { ...KEYS } }));
      expect(error?.message ?? "").not.toMatch(MARKERS);
      process.env.FI_ALLOW_INSECURE_HTTP = "0";
      expect(String(refusal(() => m.decideFiRequest({ target: "http://collector:4318", transport: "http", headers: { ...KEYS } }))?.message)).not.toMatch(MARKERS);
    });
    expect(logged.join("\n")).not.toMatch(MARKERS);
  });
});

describe("IPv6, spellings and https", () => {
  test("bracketed IPv6 loopback parses for gRPC and is allowed, strict mode too", () => {
    for (const setting of [undefined, "0"]) {
      if (setting === undefined) delete process.env.FI_ALLOW_INSECURE_HTTP; else process.env.FI_ALLOW_INSECURE_HTTP = setting;
      expect(decide("http://[::1]:4317", "grpc")).toMatchObject({ tls: false, plaintextOptIn: false });
      expect(decide("[::1]:4317", "grpc", { credentials: insecure() })).toMatchObject({ tls: false, plaintextOptIn: false });
    }
  });
  test("link-local IPv6 is refused for gRPC by default", () => {
    expect(refusal(() => decide("http://[fe80::1]:4317", "grpc"))?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
  });
  test.each(["http://010.0.0.1:4318", "http://0x0a.0.0.1:4318", "http://10.1:4318", "http://[::ffff:10.0.0.1]:4318"])(
    "%s fails closed, says only a canonical address counts, and echoes nothing", base => {
      const error = refusal(() => decide(`${base}/v1/traces?token=synthetic-query-secret`));
      expect(error?.code).toBe("FI_PLAINTEXT_NOT_ALLOWED");
      expect(error?.message).toMatch(/canonical address/);
      expect(error?.message).toMatch(/another spelling of an address is refused/);
      expect(error?.message).not.toMatch(/synthetic|token=|010\.|0x0a/);
    });
  test.each([undefined, "0", "1"])("FI_ALLOW_INSECURE_HTTP=%p leaves https endpoints unchanged", setting => {
    if (setting !== undefined) process.env.FI_ALLOW_INSECURE_HTTP = setting;
    expect(decide("https://collector.example:4318")).toMatchObject({ keys: true, tls: true });
    expect(decide("https://collector.example:4317", "grpc")).toMatchObject({ keys: true, tls: true });
  });
});
