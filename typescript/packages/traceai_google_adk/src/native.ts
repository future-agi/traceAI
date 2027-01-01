import { Attributes, context, propagation, trace } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { ExportResult, W3CTraceContextPropagator } from "@opentelemetry/core";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { resourceFromAttributes } from "@opentelemetry/resources";
import { BatchSpanProcessor, ReadableSpan, SpanExporter } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { createSpanExporter, generateTraceConfig, REDACTED_VALUE, TraceConfig } from "@traceai/fi-core";
import { nativeContent } from "./native-content";
import { isPatched } from "./instrumentation";
import { nativeTracingEnabled, enableNativeTracing } from "./native-state";

export interface GoogleADKNativeOptions {
  /** Include native request/response JSON. Off by default. */
  captureContent?: boolean;
  /** Include conversation/session identifiers. Off by default. */
  captureSessionId?: boolean;
}

export interface GoogleADKConfigureOptions extends GoogleADKNativeOptions {
  projectName: string;
  /**
   * Full OTLP/HTTP traces URL, not a collector base URL: HTTPS, or HTTP on localhost.
   * Without it, the destination follows the environment as `register()` in
   * `@traceai/fi-core` does: `FI_TRACES_URL`, `FI_BASE_URL`, `FI_COLLECTOR_ENDPOINT`
   * (a full URL), then https://api.futureagi.com.
   */
  endpoint?: string;
  apiKey?: string;
  secretKey?: string;
}

const SCOPE = "gcp.vertex.agent";
// Explicit allowlist: newly introduced native content fields must not silently
// bypass the default privacy policy. Non-ADK instrumentation is left alone.
const METADATA = new Set([
  "gen_ai.operation.name", "gen_ai.agent.name", "gen_ai.system", "gen_ai.provider.name",
  "gen_ai.request.model", "gen_ai.request.top_p", "gen_ai.request.max_tokens",
  "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens",
  "gen_ai.response.finish_reasons", "gen_ai.tool.name", "gen_ai.tool.type",
  "adk.workflow.name", "adk.node.path", "adk.node.attempt", "adk.node.status",
  "adk.node.interrupt_count", "error.type", "http.response.status_code",
]);

function objectFromJson(value: unknown): Record<string, unknown> | undefined {
  if (typeof value !== "string") return undefined;
  try {
    const parsed: unknown = JSON.parse(value);
    return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)
      ? parsed as Record<string, unknown> : undefined;
  } catch { return undefined; }
}

function count(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;
}

function modalityTokens(details: unknown, modality: "AUDIO" | "IMAGE"): number | undefined {
  if (!Array.isArray(details)) return undefined;
  let total: number | undefined;
  for (const detail of details) {
    if (detail === null || typeof detail !== "object" || Array.isArray(detail)) continue;
    if (detail.modality !== modality) continue;
    const tokens = count(detail.tokenCount);
    if (tokens === undefined || !Number.isSafeInteger(tokens)) continue;
    const sum = (total ?? 0) + tokens;
    if (!Number.isSafeInteger(sum)) return undefined;
    total = sum;
  }
  return total;
}

/**
 * ADK 2.5+ replaced its request JSON with one JSON attribute per part of the
 * request. Join them unparsed: nativeContent() parses the result, and hides it
 * when any part is malformed. Tool definitions alone are not captured content.
 */
function messageRequest(source: Attributes): string | undefined {
  if (source["gen_ai.input.messages"] === undefined) return undefined;
  const fields = [
    ["messages", source["gen_ai.input.messages"]],
    ["system_instructions", source["gen_ai.system_instructions"]],
    ["tool_definitions", source["gen_ai.tool.definitions"]],
  ].filter(([, value]) => typeof value === "string" && value !== "[]");
  return `{${fields.map(([name, value]) => `"${name}":${value}`).join(",")}}`;
}

/** Translate only native ADK spans; never create or reparent spans. */
function translate(span: ReadableSpan, options: GoogleADKNativeOptions, config: TraceConfig): ReadableSpan {
  if (span.instrumentationScope.name !== SCOPE) return span;
  const source = span.attributes;
  const attributes: Attributes = {};
  for (const [key, value] of Object.entries(source)) {
    if (METADATA.has(key)) attributes[key] = value;
  }
  const operation = source["gen_ai.operation.name"];
  const kind = operation === "invoke_agent" || span.name.startsWith("agent_run [") ? "AGENT"
    : operation === "execute_tool" ? "TOOL"
    : source["gen_ai.request.model"] !== undefined || span.name === "call_llm" ? "LLM"
    : "CHAIN";
  attributes["fi.span.kind"] = kind;
  if (kind === "LLM") {
    // The native output count excludes thinking tokens. Prefer the original
    // usage metadata when present, even if content will be removed on export.
    const response = objectFromJson(source["gcp.vertex.agent.llm_response"]);
    const usage = response?.usageMetadata as Record<string, unknown> | undefined;
    const candidates = count(usage?.candidatesTokenCount);
    const thoughts = count(usage?.thoughtsTokenCount);
    const total = count(usage?.totalTokenCount);
    const cached = count(usage?.cachedContentTokenCount);
    // ADK 2.5+ has no response JSON. Its own counters already include tool
    // prompts and thinking tokens, and report these two subsets separately.
    if (response === undefined) {
      const reasoning = count(source["gen_ai.usage.reasoning.output_tokens"]);
      const cacheRead = count(source["gen_ai.usage.cache_read.input_tokens"]);
      if (reasoning !== undefined) attributes["gen_ai.usage.output_tokens.reasoning"] = reasoning;
      if (cacheRead !== undefined) attributes["gen_ai.usage.cache_read_tokens"] = cacheRead;
    }
    // Media has distinct pricing. Extract only reported modality counts before
    // content redaction; they are subsets of input/output, not additional tokens.
    const inputAudio = modalityTokens(usage?.promptTokensDetails, "AUDIO");
    const outputAudio = modalityTokens(usage?.candidatesTokensDetails, "AUDIO");
    const outputImage = modalityTokens(usage?.candidatesTokensDetails, "IMAGE");
    if (inputAudio !== undefined) attributes["gen_ai.usage.input_tokens.audio"] = inputAudio;
    if (outputAudio !== undefined) attributes["gen_ai.usage.output_tokens.audio"] = outputAudio;
    if (outputImage !== undefined) attributes["gen_ai.usage.output_tokens.image"] = outputImage;
    // Cached input is a subset of promptTokenCount, not additional input.
    if (cached !== undefined) attributes["gen_ai.usage.cache_read_tokens"] = cached;
    // Provider-side tool prompts are additional input; cache/modality details
    // and the native input attribute are summaries, not additional counts.
    if (usage?.promptTokenCount !== undefined || usage?.toolUsePromptTokenCount !== undefined) {
      const prompt = count(usage?.promptTokenCount);
      const toolPrompt = usage?.toolUsePromptTokenCount === undefined ? 0 : count(usage.toolUsePromptTokenCount);
      // Do not retain a prompt-only native summary as a complete input count
      // when a reported component is invalid, missing or overflows the sum.
      delete attributes["gen_ai.usage.input_tokens"];
      if (prompt !== undefined && toolPrompt !== undefined &&
          Number.isSafeInteger(prompt) && Number.isSafeInteger(toolPrompt) &&
          Number.isSafeInteger(prompt + toolPrompt)) {
        attributes["gen_ai.usage.input_tokens"] = prompt + toolPrompt;
      }
    }
    if (candidates !== undefined) attributes["gen_ai.usage.output_tokens"] = candidates + (thoughts ?? 0);
    if (thoughts !== undefined) attributes["gen_ai.usage.output_tokens.reasoning"] = thoughts;
    // Never invent a total when upstream omitted it (e.g. content disabled).
    if (total !== undefined) attributes["gen_ai.usage.total_tokens"] = total;
  }
  if (options.captureSessionId) {
    const session = source["gen_ai.conversation.id"] ?? source["gcp.vertex.agent.session_id"];
    if (session !== undefined) {
      attributes["session.id"] = session;
      attributes["gen_ai.conversation.id"] = session;
    }
  }
  if (options.captureContent) {
    const input = kind === "TOOL"
      ? source["gcp.vertex.agent.tool_call_args"] ?? source["gen_ai.tool.call.arguments"]
      : source["gcp.vertex.agent.llm_request"] ?? messageRequest(source);
    const output = kind === "TOOL"
      ? source["gcp.vertex.agent.tool_response"] ?? source["gen_ai.tool.call.result"]
      : source["gcp.vertex.agent.llm_response"] ?? source["gen_ai.output.messages"];
    const safeInput = nativeContent(input, true, config);
    const safeOutput = nativeContent(output, false, config);
    if (safeInput !== undefined) {
      attributes["input.value"] = safeInput;
      if (safeInput !== REDACTED_VALUE) attributes["input.mime_type"] = "application/json";
    }
    if (safeOutput !== undefined) {
      attributes["output.value"] = safeOutput;
      if (safeOutput !== REDACTED_VALUE) attributes["output.mime_type"] = "application/json";
    }
  }
  // A new readable view avoids mutating spans seen by other processors. Native
  // error messages/events/links may contain prompts, even without content attrs.
  // Copy the public ReadableSpan contract explicitly: SDK timing and dropped
  // counters are prototype getters, which object spread silently discards.
  return {
    name: span.name,
    kind: span.kind,
    spanContext: () => span.spanContext(),
    parentSpanContext: span.parentSpanContext,
    startTime: span.startTime,
    endTime: span.endTime,
    duration: span.duration,
    ended: span.ended,
    resource: span.resource,
    instrumentationScope: span.instrumentationScope,
    droppedAttributesCount: span.droppedAttributesCount,
    droppedEventsCount: span.droppedEventsCount,
    droppedLinksCount: span.droppedLinksCount,
    attributes,
    status: { code: span.status.code },
    events: span.events.filter(event => event.name === "exception").map(event => ({
      ...event,
      attributes: Object.fromEntries(Object.entries(event.attributes ?? {}).filter(
        ([key]) => key === "exception.type" || key === "exception.escaped",
      )),
    })),
    links: span.links.map(link => ({ ...link, attributes: {} })),
  };
}

/** Wrap the sole export path in an existing OTel SDK. Does not install a provider. */
export class GoogleADKSpanExporter implements SpanExporter {
  // Native error details are excluded even with content opt-in. Environment
  // controls can make capture stricter, never relax this native-route default.
  private readonly config = { ...generateTraceConfig(), hideErrorDetails: true };

  constructor(private readonly exporter: SpanExporter, private readonly options: GoogleADKNativeOptions = {}) {}

  export(spans: ReadableSpan[], callback: (result: ExportResult) => void): void {
    this.exporter.export(spans.map(span => translate(span, this.options, this.config)), callback);
  }

  shutdown(): Promise<void> { return this.exporter.shutdown(); }
  forceFlush(): Promise<void> { return this.exporter.forceFlush?.() ?? Promise.resolve(); }
}

/** An address passed in code: a mistake is reported to the caller at once. */
function explicitExporter(endpoint: string, headers: Record<string, string>): SpanExporter {
  const url = new URL(endpoint);
  if (url.protocol !== "https:" && !(url.protocol === "http:" && ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname))) {
    throw new Error("Use HTTPS for remote trace export (HTTP is allowed only on localhost)");
  }
  if (url.username || url.password) throw new Error("Exporter endpoint must not contain credentials");
  return new OTLPTraceExporter({ url: url.href, headers });
}

/** The traces address a variable names. Throws when the value is not an HTTP(S) URL with a host and without credentials. */
function environmentAddress(variable: string, value: string): URL {
  const url = new URL(value);
  if (!["https:", "http:"].includes(url.protocol) || /^\w+:\/{3}/.test(value)) throw new Error("It is not an http or https URL.");
  if (url.username || url.password) throw new Error("It must not contain a user name or password.");
  // The full address already; FI_TRACES_URL may also be one, `/v1/traces` or `/tracer/v1/traces`.
  if (variable === "FI_COLLECTOR_ENDPOINT") return url;
  const path = variable === "FI_TRACES_URL" ? url.pathname.replace(/(\/tracer)?\/v1\/traces\/*$/, "") : url.pathname;
  url.pathname = `${path.replace(/\/+$/, "")}/tracer/v1/traces`;
  url.hash = "";
  return url;
}

/**
 * An address from the environment follows fi-core's rule for keys: HTTPS, or HTTP to
 * localhost, a private host, or any host with FI_ALLOW_INSECURE_HTTP=1. A refused one
 * turns export off with a warning. It neither stops the application nor falls back to
 * another host.
 */
function environmentExporter(headers: Record<string, string>): SpanExporter | undefined {
  // The order of fi-core's `register()`. A blank variable counts as not set.
  const read = (name: string) => process.env[name]?.trim();
  const variable = ["FI_TRACES_URL", "FI_BASE_URL", "FI_COLLECTOR_ENDPOINT"].find(read) ?? "FI_BASE_URL";
  try {
    const url = environmentAddress(variable, read(variable) || "https://api.futureagi.com");
    // Creating fi-core's exporter does no I/O and throws when keys may not go to this address.
    void createSpanExporter({ endpoint: url.href, headers }).shutdown();
    return new OTLPTraceExporter({ url: url.href, headers });
  } catch (error) {
    // configure() has no allowInsecureHttp option, so fi-core's advice to pass it is left out.
    const reason = (error as Error).message.replace(/ or pass allowInsecureHttp: true| pass allowInsecureHttp: true, or/, "");
    console.warn(`[traceai:google-adk] No traces are exported: the address in ${variable} cannot be used. ${reason}`);
    return undefined;
  }
}

/** Configure native ADK tracing in a standalone Node process (traces only). */
export function configure(options: GoogleADKConfigureOptions): NodeTracerProvider {
  if (!options.projectName?.trim()) throw new Error("projectName is required");
  if (nativeTracingEnabled || isPatched()) {
    throw new Error("Google ADK tracing is already configured; do not combine native and legacy instrumentation");
  }
  const apiKey = options.apiKey ?? process.env.FI_API_KEY;
  const secretKey = options.secretKey ?? process.env.FI_SECRET_KEY;
  if (!apiKey || !secretKey) throw new Error("FI_API_KEY and FI_SECRET_KEY are required");
  const headers = { "x-api-key": apiKey, "x-secret-key": secretKey };
  // null and a blank text count as not given, for example from an unset variable.
  // JavaScript applications may pass a URL object.
  const endpoint = String(options.endpoint ?? "").trim();
  const exporter = endpoint
    ? explicitExporter(endpoint, headers)
    : environmentExporter(headers);
  const provider = new NodeTracerProvider({
    resource: resourceFromAttributes({
      "service.name": options.projectName,
      project_name: options.projectName,
      project_type: "observe",
    }),
    spanProcessors: exporter ? [new BatchSpanProcessor(new GoogleADKSpanExporter(exporter, options))] : [],
  });
  if (!trace.setGlobalTracerProvider(provider)) {
    void provider.shutdown();
    throw new Error("An OTel provider is already registered; wrap its exporter with GoogleADKSpanExporter instead");
  }
  const manager = new AsyncLocalStorageContextManager().enable();
  if (!context.setGlobalContextManager(manager)) manager.disable();
  propagation.setGlobalPropagator(new W3CTraceContextPropagator());
  enableNativeTracing();
  return provider;
}
