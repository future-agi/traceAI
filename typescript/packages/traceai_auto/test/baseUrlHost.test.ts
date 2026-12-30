import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { resolveConfig } from "../src/config";

// The Future AGI keys go to the resolved base URL. When that URL comes from a file or profile rather than the
// application's own code or environment, init() names its host once, and nothing else about the URL.
function runInit(env: Record<string, string>): Promise<string> {
  return new Promise(done => {
    const child = spawn(process.execPath, ["--import", "tsx", join(__dirname, "apps", "base-host.ts")], {
      cwd: join(__dirname, ".."), timeout: 60000,
      env: { PATH: process.env.PATH, HOME: process.env.HOME, FI_API_KEY: "synthetic-fi-key", FI_SECRET_KEY: "synthetic-fi-secret", FI_PROJECT_NAME: "base-host", ...env },
    });
    let stderr = ""; child.stderr.on("data", c => { stderr += c; }); child.on("close", () => done(stderr));
  });
}
const FILE_URL = "https://user:pw@collector.test.invalid:8443/private/path?token=value-in-the-query#fragment";

describe("the resolved base URL", () => {
  let dir: string, file: string;
  beforeEach(() => { dir = mkdtempSync(join(tmpdir(), "base-host-")); file = join(dir, "futureagi.toml"); });
  afterEach(() => rmSync(dir, { recursive: true, force: true }));

  test("its source is reported", () => {
    writeFileSync(file, `base_url = "${FILE_URL}"\n`);
    expect((resolveConfig({ configFile: file }, {}) as any).baseUrlSource).toBe("config file");
    expect((resolveConfig({ configFile: file, baseUrl: "https://code.test.invalid" }, {}) as any).baseUrlSource).toBe("code");
    expect((resolveConfig({ configFile: file }, { FI_BASE_URL: "https://env.test.invalid" }) as any).baseUrlSource).toBe("environment");
    expect((resolveConfig({ configFile: join(dir, "missing.toml") }, {}) as any).baseUrlSource).toBe("default");
  });
  test("FI_TRACES_URL names the trace collector before FI_BASE_URL, a file or a profile", () => {
    writeFileSync(file, 'base_url = "https://file.test.invalid"\n');
    const env = { FI_TRACES_URL: " https://traces.test.invalid:4318 ", FI_BASE_URL: "https://api.test.invalid" };
    const resolved = (options: object, values: Record<string, string>) => { const { baseUrl, baseUrlSource } = resolveConfig(options, values); return [baseUrl, baseUrlSource]; };
    const collector = "https://traces.test.invalid:4318/tracer/v1/traces";
    expect(resolved({ configFile: file }, env)).toEqual([collector, "environment"]);
    expect(resolved({ configFile: file }, { FI_TRACES_URL: env.FI_TRACES_URL })).toEqual([collector, "environment"]);
    for (const [suffix, expected] of [["/behind/a/path/", "/behind/a/path/tracer/v1/traces"], ["/tracer/v1/traces", "/tracer/v1/traces"], ["/behind/a/path/tracer/v1/traces/", "/behind/a/path/tracer/v1/traces"],
      ["/v1/traces", "/tracer/v1/traces"], ["/otel/v1/traces/?tenant=a", "/otel/tracer/v1/traces?tenant=a"]]) {
      expect(resolved({ configFile: file }, { FI_TRACES_URL: `https://traces.test.invalid${suffix}` })).toEqual([`https://traces.test.invalid${expected}`, "environment"]);
    }
    expect(resolved({ configFile: file, baseUrl: "https://code.test.invalid" }, env)).toEqual(["https://code.test.invalid", "code"]);
    expect(resolved({ configFile: file }, { ...env, FI_TRACES_URL: " " })).toEqual(["https://api.test.invalid", "environment"]);
  });
  test("null and a blank address count as not given", () => {
    writeFileSync(file, 'base_url = "https://file.test.invalid"\n');
    const resolved = (options: object, values: Record<string, string>) => { const { baseUrl, baseUrlSource } = resolveConfig(options, values); return [baseUrl, baseUrlSource]; };
    for (const baseUrl of [null, undefined, "", " "]) {
      expect(resolved({ configFile: file, baseUrl }, { FI_BASE_URL: "", FI_TRACES_URL: " " })).toEqual(["https://file.test.invalid", "config file"]);
      expect(resolved({ configFile: join(dir, "missing.toml"), baseUrl }, { FI_BASE_URL: " " })).toEqual(["https://api.futureagi.com", "default"]);
    }
  });
  test.each([["FI_TRACES_URL", "collector"], ["FI_TRACES_URL", "localhost:4318"], ["FI_TRACES_URL", "https://"],
    ["FI_TRACES_URL", "https:///v1/traces"], ["FI_BASE_URL", "collector"], ["FI_BASE_URL", "https://"],["FI_TRACES_URL", "http://collector.example.com"]])(
    "an address in %s that cannot be used (%s) gives a warning that names the variable", async (variable, address) => {
      const stderr = await runInit({ [variable]: address, FI_TEST_CONFIG_FILE: join(dir, "missing.toml") });
      expect(stderr.split("\n").filter(line => line.includes(`No traces are exported: the address in ${variable} cannot be used.`))).toHaveLength(1);
      expect(stderr).toContain("the application will continue.");
      expect(stderr).not.toContain("collector.example.com");
    });
  test("from a config file, init() logs the host once and no other part of the URL", async () => {
    writeFileSync(file, `base_url = "${FILE_URL}"\n`);
    const stderr = await runInit({ FI_TEST_CONFIG_FILE: file });
    const lines = stderr.split("\n").filter(line => line.includes("collector.test.invalid"));
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain("collector.test.invalid:8443");
    expect(lines[0]).toContain("config file");
    for (const part of ["user", "pw", "private", "path", "token", "value-in-the-query", "fragment", "synthetic-fi"]) expect(lines[0]).not.toContain(part);
  });
  test("from the application's own code or environment, init() does not add a line", async () => {
    expect(await runInit({ FI_TEST_BASE_URL: "https://code.test.invalid" })).not.toContain("code.test.invalid");
    expect(await runInit({ FI_BASE_URL: "https://env.test.invalid", FI_TEST_CONFIG_FILE: join(dir, "missing.toml") })).not.toContain("env.test.invalid");
  });
  test("a base URL without a scheme logs the host the exporter dials", async () => {
    // The HTTP exporter cannot read a scheme-less base URL and uses the default route, so that is the host named.
    writeFileSync(file, 'base_url = "scheme-less.test.invalid:8443"\n');
    const stderr = await runInit({ FI_TEST_CONFIG_FILE: file });
    const lines = stderr.split("\n").filter(line => line.includes("Sending traces to"));
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain("api.futureagi.com");
    expect(lines[0]).not.toContain("scheme-less.test.invalid");
    // With FI_TRACES_URL the environment chose the collector, not the file, so there is nothing to announce.
    const withEnv = await runInit({ FI_TEST_CONFIG_FILE: file, FI_TRACES_URL: "https://traces.test.invalid:9443" });
    expect(withEnv).not.toContain("Sending traces to");
  });
});
