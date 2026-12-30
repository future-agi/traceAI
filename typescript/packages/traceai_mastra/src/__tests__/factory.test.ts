import {
  resolveAuth,
  resolveEndpoint,
  resolveResourceAttributes,
  createFIMastraExporter,
  createFIObservability,
} from "../FIObservability";
import { FIMastraSpanExporter } from "../FIMastraSpanExporter";

const ENV_KEYS = ["FI_API_KEY", "FI_SECRET_KEY", "FI_BASE_URL", "FI_TRACES_URL", "FI_PROJECT_NAME"];
const saved: Record<string, string | undefined> = {};

beforeEach(() => {
  for (const k of ENV_KEYS) {
    saved[k] = process.env[k];
    delete process.env[k];
  }
});

afterEach(() => {
  for (const k of ENV_KEYS) {
    if (saved[k] === undefined) delete process.env[k];
    else process.env[k] = saved[k];
  }
});

describe("resolveAuth", () => {
  it("throws when credentials are missing", () => {
    expect(() => resolveAuth({})).toThrow(/Missing Future AGI credentials/);
  });

  it("reads credentials from options", () => {
    expect(resolveAuth({ apiKey: "a", secretKey: "b" })).toEqual({
      apiKey: "a",
      secretKey: "b",
    });
  });

  it("reads credentials from the environment", () => {
    process.env.FI_API_KEY = "ea";
    process.env.FI_SECRET_KEY = "es";
    expect(resolveAuth({})).toEqual({ apiKey: "ea", secretKey: "es" });
  });
});

describe("resolveEndpoint", () => {
  it("appends the traces path to baseUrl", () => {
    expect(resolveEndpoint({ baseUrl: "https://x.com" })).toBe(
      "https://x.com/tracer/v1/traces",
    );
  });

  it("strips a trailing slash from baseUrl", () => {
    expect(resolveEndpoint({ baseUrl: "https://x.com/" })).toBe(
      "https://x.com/tracer/v1/traces",
    );
  });

  it("uses an explicit endpoint verbatim", () => {
    expect(resolveEndpoint({ endpoint: "https://x.com/custom" })).toBe(
      "https://x.com/custom",
    );
  });

  it("falls back to FI_BASE_URL", () => {
    process.env.FI_BASE_URL = "https://env.example.com";
    expect(resolveEndpoint({})).toBe(
      "https://env.example.com/tracer/v1/traces",
    );
  });

  it("takes FI_TRACES_URL before FI_BASE_URL, and baseUrl before both", () => {
    process.env.FI_BASE_URL = "https://env.example.com";
    for (const [value, expected] of [
      ["https://traces.example.com", "https://traces.example.com/tracer/v1/traces"],
      ["https://x.com/behind/a/path/", "https://x.com/behind/a/path/tracer/v1/traces"],
      ["https://x.com/tracer/v1/traces", "https://x.com/tracer/v1/traces"],
      ["https://x.com/v1/traces", "https://x.com/tracer/v1/traces"],
      ["http://tracer/v1/traces", "http://tracer/tracer/v1/traces"],
      ["https://x.com/otel/v1/traces/?tenant=a", "https://x.com/otel/tracer/v1/traces?tenant=a"],
      [" ","https://env.example.com/tracer/v1/traces"],
    ]) {
      process.env.FI_TRACES_URL = value;
      expect(resolveEndpoint({})).toBe(expected);
    }
    process.env.FI_TRACES_URL = "https://traces.example.com";
    expect(resolveEndpoint({ baseUrl: "https://code.example.com" })).toBe(
      "https://code.example.com/tracer/v1/traces",
    );
  });

  it.each([null, undefined, "", " "])("counts %p as not given, in code and in the environment", value => {
    const given = value as string;
    if (value != null) process.env.FI_TRACES_URL = process.env.FI_BASE_URL = value;
    expect(resolveEndpoint({ endpoint: given, baseUrl: given })).toBe("https://api.futureagi.com/tracer/v1/traces");
    process.env.FI_TRACES_URL = "https://traces.example.com";
    expect(resolveEndpoint({ endpoint: given, baseUrl: given })).toBe("https://traces.example.com/tracer/v1/traces");
  });

  it.each([["FI_TRACES_URL", "collector"], ["FI_TRACES_URL", "localhost:4318"], ["FI_TRACES_URL", "https://"],
    ["FI_TRACES_URL", "https:///v1/traces"], ["FI_BASE_URL", "collector"], ["FI_BASE_URL", "https://"]])(
    "warns and exports nothing when the address in %s cannot be used (%s)", async (variable, address) => {
      process.env[variable] = address;
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      try {
        const exporter = createFIMastraExporter({ apiKey: "a", secretKey: "b" });
        expect(warn.mock.calls).toEqual([[expect.stringContaining(`No traces are exported: the address in ${variable} cannot be used.`)]]);
        await exporter.flush();
        await exporter.shutdown();
      } finally {
        warn.mockRestore();
      }
    });

  it("defaults to api.futureagi.com (not app.futureagi.com)", () => {
    expect(resolveEndpoint({})).toBe(
      "https://api.futureagi.com/tracer/v1/traces",
    );
  });
});

describe("resolveResourceAttributes", () => {
  it("sets project_name and defaults project_type to observe", () => {
    expect(resolveResourceAttributes({ projectName: "p" })).toEqual({
      project_name: "p",
      project_type: "observe",
    });
  });

  it("omits project_name when none is available", () => {
    expect(resolveResourceAttributes({})).toEqual({ project_type: "observe" });
  });

  it("honors projectType experiment", () => {
    expect(
      resolveResourceAttributes({ projectName: "p", projectType: "experiment" }),
    ).toMatchObject({ project_type: "experiment" });
  });

  it("reads FI_PROJECT_NAME from the environment", () => {
    process.env.FI_PROJECT_NAME = "env-project";
    expect(resolveResourceAttributes({})).toMatchObject({
      project_name: "env-project",
    });
  });

  it("merges custom resourceAttributes", () => {
    expect(
      resolveResourceAttributes({
        projectName: "p",
        resourceAttributes: { foo: "bar" },
      }),
    ).toMatchObject({ foo: "bar" });
  });
});

describe("createFIMastraExporter", () => {
  it("throws without credentials", () => {
    expect(() => createFIMastraExporter({})).toThrow(
      /Missing Future AGI credentials/,
    );
  });

  it("returns an FIMastraSpanExporter named 'future-agi'", async () => {
    const exporter = createFIMastraExporter({ apiKey: "a", secretKey: "b" });
    expect(exporter).toBeInstanceOf(FIMastraSpanExporter);
    expect(exporter.name).toBe("future-agi");
    await exporter.shutdown();
  });
});

describe("createFIObservability", () => {
  it("returns an Observability instance", async () => {
    const observability = createFIObservability({
      apiKey: "a",
      secretKey: "b",
      serviceName: "svc",
    });
    expect(observability).toBeDefined();
    expect(typeof observability.shutdown).toBe("function");
    expect(typeof observability.flush).toBe("function");
    await observability.flush();
    await observability.shutdown();
  });

  it("throws without credentials", () => {
    expect(() => createFIObservability({ serviceName: "svc" })).toThrow(
      /Missing Future AGI credentials/,
    );
  });
});
