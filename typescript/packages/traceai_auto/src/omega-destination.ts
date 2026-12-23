/**
 * Opt-in Omega OTLP/HTTP JSON trace destination preset for `@traceai/auto`.
 *
 * Security invariants:
 * - Accepts only `https://` URLs or literal loopback `http://` URLs (`127.0.0.1`, `localhost`, `[::1]`).
 *   Non-loopback plaintext `http://`, embedded credentials, queries, fragments, and non-HTTP schemes are refused.
 * - Requires a non-empty single-line authentication token (`Authorization: Bearer <token>` by default,
 *   or an explicitly configured single-token header such as `x-bridge-trace-token`).
 * - NEVER forwards Future AGI credentials (`x-api-key` / `x-secret-key`) to Omega.
 * - Disables HTTP redirects and bounds each POST body to `maxBodyBytes` (default 1 MiB, splitting batches cleanly).
 */
import * as http from "node:http";
import * as https from "node:https";
import { ExportResultCode, type ExportResult } from "@opentelemetry/core";
import type { ReadableSpan, SpanExporter } from "@opentelemetry/sdk-trace-base";

export const DEFAULT_OMEGA_MAX_BODY_BYTES = 1_048_576;
export const DEFAULT_OMEGA_TIMEOUT_MS = 5_000;
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);
const HEADER_NAME_PATTERN = /^[a-z0-9-]+$/i;
const FORBIDDEN_TOKEN_HEADERS = new Set([
  "x-api-key",
  "x-secret-key",
  "host",
  "content-length",
  "content-type",
  "transfer-encoding",
  "connection",
  "proxy-authorization"
]);

export interface OmegaDestinationConfig {
  readonly endpoint: string;
  readonly token: string;
  readonly tokenHeader: string;
  readonly timeoutMs?: number;
  readonly maxBodyBytes?: number;
}

export type OmegaDestinationValidation =
  | { readonly ok: true; readonly config: OmegaDestinationConfig }
  | { readonly ok: false; readonly code: string; readonly message: string };

export function validateOmegaDestinationConfig(input: {
  readonly endpoint?: string;
  readonly token?: string;
  readonly tokenHeader?: string;
  readonly timeoutMs?: number;
  readonly maxBodyBytes?: number;
}): OmegaDestinationValidation {
  const rawEndpoint = typeof input.endpoint === "string" ? input.endpoint.trim() : "";
  if (!rawEndpoint) {
    return {
      ok: false,
      code: "OMEGA_ENDPOINT_REQUIRED",
      message: "OMEGA_OTLP_ENDPOINT (or omegaEndpoint) is required when destination is \"omega\"; tracing is disabled."
    };
  }
  let parsed: URL;
  try {
    parsed = new URL(rawEndpoint);
  } catch {
    return {
      ok: false,
      code: "OMEGA_ENDPOINT_INVALID",
      message: "Invalid Omega OTLP endpoint URL; expected https://... or a loopback http://... URL."
    };
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return {
      ok: false,
      code: "OMEGA_ENDPOINT_SCHEME",
      message: "Omega OTLP endpoint must use https:// (or http:// on loopback only)."
    };
  }
  if (parsed.username || parsed.password) {
    return {
      ok: false,
      code: "OMEGA_ENDPOINT_CREDENTIALS",
      message: "Omega OTLP endpoint must not embed credentials in the URL; supply omegaToken / OMEGA_OTLP_TOKEN instead."
    };
  }
  if (parsed.search || parsed.hash) {
    return {
      ok: false,
      code: "OMEGA_ENDPOINT_QUERY",
      message: "Omega OTLP endpoint must not include query parameters or fragments."
    };
  }
  const hostname = parsed.hostname.toLowerCase();
  if (parsed.protocol === "http:" && !LOOPBACK_HOSTS.has(hostname)) {
    return {
      ok: false,
      code: "OMEGA_INSECURE_HTTP",
      message: "Omega OTLP endpoint refuses plaintext http:// on non-loopback hosts; use https:// or localhost/127.0.0.1/[::1]."
    };
  }
  if (!parsed.pathname || parsed.pathname === "/") {
    parsed.pathname = "/v1/traces";
  }

  const rawToken = typeof input.token === "string" ? input.token.trim() : "";
  if (!rawToken || /[\r\n\0]/.test(rawToken)) {
    return {
      ok: false,
      code: "OMEGA_TOKEN_REQUIRED",
      message: "A non-empty single-line OMEGA_OTLP_TOKEN (or omegaToken) is required when destination is \"omega\"; tracing is disabled."
    };
  }

  const rawHeader = typeof input.tokenHeader === "string" && input.tokenHeader.trim()
    ? input.tokenHeader.trim().toLowerCase()
    : "authorization";
  if (!HEADER_NAME_PATTERN.test(rawHeader) || FORBIDDEN_TOKEN_HEADERS.has(rawHeader)) {
    return {
      ok: false,
      code: "OMEGA_TOKEN_HEADER_INVALID",
      message: "Omega OTLP token header name is invalid or forbidden."
    };
  }

  return {
    ok: true,
    config: {
      endpoint: parsed.toString(),
      token: rawToken,
      tokenHeader: rawHeader,
      ...(input.timeoutMs !== undefined ? { timeoutMs: input.timeoutMs } : {}),
      ...(input.maxBodyBytes !== undefined ? { maxBodyBytes: input.maxBodyBytes } : {})
    }
  };
}

export function omegaAuthHeaders(config: Pick<OmegaDestinationConfig, "token" | "tokenHeader">): Record<string, string> {
  const headerName = config.tokenHeader.toLowerCase();
  const headerValue = headerName === "authorization" ? `Bearer ${config.token}` : config.token;
  return { [headerName]: headerValue };
}

function hrTimeToUnixNano(hrTime: readonly [number, number]): string {
  const seconds = BigInt(Math.trunc(hrTime[0]));
  const nanos = BigInt(Math.trunc(hrTime[1]));
  return (seconds * 1_000_000_000n + nanos).toString();
}

function encodeAnyValue(value: unknown): Record<string, unknown> | undefined {
  if (typeof value === "string") return { stringValue: value };
  if (typeof value === "boolean") return { boolValue: value };
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return undefined;
    return Number.isInteger(value) ? { intValue: String(value) } : { doubleValue: value };
  }
  if (Array.isArray(value)) {
    const values = value.map(encodeAnyValue).filter((entry): entry is Record<string, unknown> => entry !== undefined);
    return { arrayValue: { values } };
  }
  return undefined;
}

function encodeAttributes(attributes: Record<string, unknown> | undefined): Array<{ key: string; value: Record<string, unknown> }> {
  if (!attributes) return [];
  const out: Array<{ key: string; value: Record<string, unknown> }> = [];
  for (const [key, raw] of Object.entries(attributes)) {
    if (raw === undefined) continue;
    const encoded = encodeAnyValue(raw);
    if (encoded !== undefined) out.push({ key, value: encoded });
  }
  return out;
}

function encodeSpan(span: ReadableSpan): Record<string, unknown> {
  const ctx = span.spanContext();
  const parentSpanId =
    (span as { parentSpanContext?: { spanId?: string } }).parentSpanContext?.spanId ??
    (span as { parentSpanId?: string }).parentSpanId;
  const serialized: Record<string, unknown> = {
    traceId: ctx.traceId,
    spanId: ctx.spanId,
    name: span.name,
    kind: (typeof span.kind === "number" ? span.kind : 0) + 1,
    startTimeUnixNano: hrTimeToUnixNano(span.startTime),
    endTimeUnixNano: hrTimeToUnixNano(span.endTime),
    attributes: encodeAttributes(span.attributes as Record<string, unknown>),
    droppedAttributesCount: span.droppedAttributesCount ?? 0,
    events: (span.events ?? []).map(event => ({
      timeUnixNano: hrTimeToUnixNano(event.time),
      name: event.name,
      attributes: encodeAttributes(event.attributes as Record<string, unknown>),
      droppedAttributesCount: event.droppedAttributesCount ?? 0
    })),
    droppedEventsCount: span.droppedEventsCount ?? 0,
    links: (span.links ?? []).map(link => ({
      traceId: link.context.traceId,
      spanId: link.context.spanId,
      attributes: encodeAttributes(link.attributes as Record<string, unknown>),
      droppedAttributesCount: link.droppedAttributesCount ?? 0
    })),
    droppedLinksCount: span.droppedLinksCount ?? 0,
    status: {
      code: span.status?.code ?? 0,
      ...(span.status?.message ? { message: span.status.message } : {})
    }
  };
  if (parentSpanId) {
    serialized.parentSpanId = parentSpanId;
  }
  return serialized;
}

export function serializeOtlpJsonSpans(spans: readonly ReadableSpan[]): string {
  const byResource = new Map<string, { resource: Record<string, unknown>; scopes: Map<string, { scope: Record<string, unknown>; spans: Record<string, unknown>[] }> }>();
  for (const span of spans) {
    const resourceAttrs = encodeAttributes((span.resource?.attributes ?? {}) as Record<string, unknown>);
    const resourceKey = JSON.stringify(resourceAttrs);
    let resourceBucket = byResource.get(resourceKey);
    if (!resourceBucket) {
      resourceBucket = { resource: { attributes: resourceAttrs }, scopes: new Map() };
      byResource.set(resourceKey, resourceBucket);
    }
    const rawScope =
      (span as { instrumentationScope?: { name?: string; version?: string } }).instrumentationScope ??
      (span as { instrumentationLibrary?: { name?: string; version?: string } }).instrumentationLibrary;
    const scopeObj: Record<string, unknown> = {
      name: rawScope?.name ?? "@traceai/auto",
      ...(rawScope?.version ? { version: rawScope.version } : {})
    };
    const scopeKey = `${scopeObj.name}\0${scopeObj.version ?? ""}`;
    let scopeBucket = resourceBucket.scopes.get(scopeKey);
    if (!scopeBucket) {
      scopeBucket = { scope: scopeObj, spans: [] };
      resourceBucket.scopes.set(scopeKey, scopeBucket);
    }
    scopeBucket.spans.push(encodeSpan(span));
  }
  const resourceSpans = [...byResource.values()].map(entry => ({
    resource: entry.resource,
    scopeSpans: [...entry.scopes.values()]
  }));
  return JSON.stringify({ resourceSpans });
}

function splitBatchesForLimit(spans: readonly ReadableSpan[], maxBodyBytes: number): Buffer[] {
  if (spans.length === 0) return [];
  const full = Buffer.from(serializeOtlpJsonSpans(spans), "utf8");
  if (full.byteLength <= maxBodyBytes) return [full];
  if (spans.length === 1) {
    // Drop a single span that exceeds the receiver's body limit rather than failing the application.
    return [];
  }
  const mid = Math.floor(spans.length / 2);
  return [
    ...splitBatchesForLimit(spans.slice(0, mid), maxBodyBytes),
    ...splitBatchesForLimit(spans.slice(mid), maxBodyBytes)
  ];
}

function postOtlpJson(url: URL, headers: Record<string, string>, payload: Buffer, timeoutMs: number): Promise<void> {
  return new Promise((resolve, reject) => {
    const transport = url.protocol === "https:" ? https : http;
    const req = transport.request(
      url,
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "content-length": String(payload.byteLength),
          ...headers
        },
        timeout: timeoutMs
      },
      res => {
        res.resume();
        res.on("end", () => {
          const status = res.statusCode ?? 0;
          if (status >= 200 && status < 300) {
            resolve();
          } else {
            reject(new Error(`Omega OTLP export rejected with HTTP ${status}`));
          }
        });
      }
    );
    req.on("timeout", () => {
      req.destroy(new Error("Omega OTLP export timed out"));
    });
    req.on("error", err => reject(err));
    req.end(payload);
  });
}

export function createOmegaOtlpSpanExporter(input: OmegaDestinationConfig): SpanExporter {
  const validated = validateOmegaDestinationConfig(input);
  if (!validated.ok) {
    throw new Error(validated.message);
  }
  const url = new URL(validated.config.endpoint);
  const headers = omegaAuthHeaders(validated.config);
  const timeoutMs = validated.config.timeoutMs ?? DEFAULT_OMEGA_TIMEOUT_MS;
  const maxBodyBytes = validated.config.maxBodyBytes ?? DEFAULT_OMEGA_MAX_BODY_BYTES;
  let closed = false;

  return {
    export(spans: ReadableSpan[], resultCallback: (result: ExportResult) => void): void {
      if (closed || spans.length === 0) {
        resultCallback({ code: ExportResultCode.SUCCESS });
        return;
      }
      const payloads = splitBatchesForLimit(spans, maxBodyBytes);
      if (payloads.length === 0) {
        resultCallback({ code: ExportResultCode.SUCCESS });
        return;
      }
      (async () => {
        for (const payload of payloads) {
          await postOtlpJson(url, headers, payload, timeoutMs);
        }
      })()
        .then(() => resultCallback({ code: ExportResultCode.SUCCESS }))
        .catch(error => resultCallback({
          code: ExportResultCode.FAILED,
          error: error instanceof Error ? error : new Error("Omega OTLP export failed")
        }));
    },
    async shutdown(): Promise<void> {
      closed = true;
    },
    async forceFlush(): Promise<void> {
      // Stateless per-export HTTP requests; nothing buffered here.
    }
  };
}
