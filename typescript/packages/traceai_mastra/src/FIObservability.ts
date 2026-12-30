import { Observability } from "@mastra/observability";
import { SpanType } from "@mastra/core/observability";
import {
  FIMastraSpanExporter,
  type FISpanExporterConfig,
} from "./FIMastraSpanExporter.js";


const DEFAULT_FI_BASE_URL = "https://api.futureagi.com";
const FI_TRACES_PATH = "/tracer/v1/traces";

export interface FIMastraExporterOptions {
  /** Service name (resource `service.name`). Defaults to `"mastra-app"`. */
  serviceName?: string;
  /** Future AGI API key. Defaults to `process.env.FI_API_KEY`. */
  apiKey?: string;
  /** Future AGI secret key. Defaults to `process.env.FI_SECRET_KEY`. */
  secretKey?: string;
  /**
   * Full traces endpoint URL. When set, overrides `baseUrl`.
   * Defaults to `${baseUrl}/tracer/v1/traces`.
   */
  endpoint?: string;
  /**
   * Base collector URL. The `/tracer/v1/traces` path is appended.
   * Defaults to `process.env.FI_TRACES_URL` (the trace collector when it is apart
   * from the platform API), then `process.env.FI_BASE_URL`, then
   * `https://api.futureagi.com`.
   */
  baseUrl?: string;
  /** Extra headers merged into the export request. */
  headers?: Record<string, string>;
  /**
   * Future AGI project name. This is the `project_name` resource attribute the
   * Future AGI collector keys on — WITHOUT it, traces are ingested but no project
   * is created and nothing shows in the dashboard. Defaults to `FI_PROJECT_NAME`
   * env, then (via {@link createFIObservability}) the `serviceName`.
   */
  projectName?: string;
  /**
   * Future AGI project type. `"observe"` for continuous tracing (default),
   * `"experiment"` for evaluation runs with project versions.
   */
  projectType?: "observe" | "experiment";
  /** Extra OTel resource attributes merged onto every span's resource. */
  resourceAttributes?: Record<string, string>;
  /** Export request timeout in ms. */
  timeout?: number;
  /** Spans per export batch. */
  batchSize?: number;
}

/** @internal Exported for unit testing; not part of the public package API. */
export function resolveResourceAttributes(
  options: FIMastraExporterOptions,
): Record<string, string> {
  const projectName = options.projectName ?? process.env.FI_PROJECT_NAME;
  return {
    // Future AGI keys the project on these resource attributes.
    ...(projectName ? { project_name: projectName } : {}),
    project_type: options.projectType ?? "observe",
    ...(options.resourceAttributes ?? {}),
  };
}

/** @internal Exported for unit testing; not part of the public package API. */
export function resolveEndpoint(options: FIMastraExporterOptions): string | undefined {
  // null and a blank text count as not given, in code and in the environment.
  if (options.endpoint?.trim()) return options.endpoint;
  if (options.baseUrl?.trim()) return options.baseUrl.replace(/\/+$/, "") + FI_TRACES_PATH;
  // Same rule as @traceai/fi-core: FI_TRACES_URL names a collector apart from the
  // platform API in FI_BASE_URL, as a base URL or as the full address.
  for (const variable of ["FI_TRACES_URL", "FI_BASE_URL"]) {
    const value = process.env[variable]?.trim();
    if (!value) continue;
    const url = tracesAddress(variable, value);
    // A mistake in the environment must not stop the application, or send the spans elsewhere.
    if (!url) console.warn(`[@traceai/mastra] No traces are exported: the address in ${variable} cannot be used. Set it to an http or https URL.`);
    return url;
  }
  return DEFAULT_FI_BASE_URL + FI_TRACES_PATH;
}

/**
 * The traces address for a value in the environment, or undefined when it is not an http(s) URL with a host.
 * FI_TRACES_URL may be the full address of a collector, `/v1/traces` or `/tracer/v1/traces`. A query stays.
 */
function tracesAddress(variable: string, value: string): string | undefined {
  try {
    const url = new URL(value);
    if (!["http:", "https:"].includes(url.protocol) || /^\w+:\/{3}/.test(value)) return undefined;
    const path = variable === "FI_TRACES_URL" ? url.pathname.replace(/(\/tracer)?\/v1\/traces\/*$/, "") : url.pathname;
    url.pathname = path.replace(/\/+$/, "") + FI_TRACES_PATH;
    url.hash = "";
    return url.href;
  } catch {
    return undefined;
  }
}

/** @internal Exported for unit testing; not part of the public package API. */
export function resolveAuth(options: FIMastraExporterOptions): {
  apiKey: string;
  secretKey: string;
} {
  const apiKey = options.apiKey ?? process.env.FI_API_KEY;
  const secretKey = options.secretKey ?? process.env.FI_SECRET_KEY;
  if (!apiKey || !secretKey) {
    throw new Error(
      "[@traceai/mastra] Missing Future AGI credentials. Set FI_API_KEY and " +
        "FI_SECRET_KEY environment variables, or pass { apiKey, secretKey } to " +
        "createFIMastraExporter()/createFIObservability().",
    );
  }
  return { apiKey, secretKey };
}

/**
 * Create a Mastra v1 observability exporter pre-configured for Future AGI.
 *
 */
export function createFIMastraExporter(
  options: FIMastraExporterOptions = {},
): FIMastraSpanExporter {
  const { apiKey, secretKey } = resolveAuth(options);
  const config: FISpanExporterConfig = {
    endpoint: resolveEndpoint(options),
    headers: {
      "x-api-key": apiKey,
      "x-secret-key": secretKey,
      ...(options.headers ?? {}),
    },
    serviceName: options.serviceName ?? "mastra-app",
    resourceAttributes: resolveResourceAttributes(options),
    ...(options.timeout !== undefined ? { timeout: options.timeout } : {}),
    ...(options.batchSize !== undefined ? { batchSize: options.batchSize } : {}),
  };
  return new FIMastraSpanExporter(config);
}

export interface FIObservabilityOptions extends FIMastraExporterOptions {
  /**
   * Mastra span types to drop before export. Defaults to `[SpanType.MODEL_CHUNK]`
   * — per-chunk streaming spans that are pure noise in an observability backend.
   * Pass `[]` to export everything.
   */
  excludeSpanTypes?: SpanType[];
}

/**
 * Create a ready-to-use Mastra v1 {@link Observability} instance wired to Future AGI.
 *
 * @example
 * ```ts
 * import { Mastra } from "@mastra/core";
 * import { createFIObservability } from "@traceai/mastra";
 *
 * export const mastra = new Mastra({
 *   agents: { ... },
 *   observability: createFIObservability({ serviceName: "my-app" }),
 * });
 * ```
 */
export function createFIObservability(
  options: FIObservabilityOptions = {},
): Observability & { flush(): Promise<void> } {
  const {
    serviceName = "mastra-app",
    excludeSpanTypes = [SpanType.MODEL_CHUNK],
    ...exporterOptions
  } = options;
  // The peer floor accepts this structural config but predates the optional
  // excludeSpanTypes field; newer runtimes apply it natively.
  const config = {
    serviceName,
    excludeSpanTypes,
    exporters: [
      createFIMastraExporter({
        ...exporterOptions,
        serviceName,
        // Explicit option wins, then the environment, then the service fallback.
        projectName: exporterOptions.projectName ?? process.env.FI_PROJECT_NAME ?? serviceName,
      }),
    ],
  };
  const observability = new Observability({ configs: { otel: config } });
  // Observability 1.0 has per-instance flush only. Expose that same native
  // lifecycle through the entrypoint required by newer core versions, without
  // replacing the implementation on runtimes that already provide it.
  if ("flush" in observability && typeof observability.flush === "function") {
    return observability as Observability & { flush(): Promise<void> };
  }
  return Object.assign(observability, {
    flush: async (): Promise<void> => {
      await observability.getDefaultInstance()?.flush();
    },
  });
}
