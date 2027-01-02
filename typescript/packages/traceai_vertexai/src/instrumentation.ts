import {
  InstrumentationBase,
  InstrumentationNodeModuleDefinition,
} from "@opentelemetry/instrumentation";
import {
  Attributes, Span, SpanKind, SpanStatusCode, TracerProvider, context, diag, trace,
} from "@opentelemetry/api";
import { FITracer, TraceConfigOptions, getAttributesFromContext } from "@traceai/fi-core";
import { SemanticConventions as S, FISpanKind, MimeType } from "@traceai/fi-semantic-conventions";
import { VERSION } from "./version";

export interface VertexAIInstrumentationConfig {
  instrumentationConfig?: Record<string, unknown>;
  traceConfig?: TraceConfigOptions;
}

type SDKObject = Record<string, any>;
type Method = (...args: any[]) => any;
type Patch = { target: SDKObject; method: string; original: Method; wrapped: Method };
const owners = new WeakMap<object, VertexAIInstrumentation>();
const wrappedMethods = new WeakSet<Method>();
let patchedModules = 0;
const methods: Record<string, string[]> = {
  GenerativeModel: ["generateContent", "generateContentStream", "countTokens"],
  GenerativeModelPreview: ["generateContent", "generateContentStream", "countTokens"],
  ChatSession: ["sendMessage", "sendMessageStream"],
  ChatSessionPreview: ["sendMessage", "sendMessageStream"],
};

const spanNames: Record<string, string> = {
  generateContent: "Vertex AI Generate Content",
  generateContentStream: "Vertex AI Generate Content Stream",
  sendMessage: "Vertex AI Chat Send Message",
  sendMessageStream: "Vertex AI Chat Send Message Stream",
  countTokens: "Vertex AI Count Tokens",
};

/** Compatibility instrumentation for the legacy @google-cloud/vertexai 1.x SDK. */
export class VertexAIInstrumentation extends InstrumentationBase {
  private fiTracer!: FITracer;
  private traceConfig?: TraceConfigOptions;
  private patches = new Map<object, Patch[]>();
  private manualModules = new Set<SDKObject>();

  constructor(config: VertexAIInstrumentationConfig = {}) {
    super("@traceai/fi-instrumentation-vertexai", VERSION, config.instrumentationConfig || {});
    this.traceConfig = config.traceConfig;
    // InstrumentationBase calls enable() before subclass fields are initialized.
    this.refreshTracer();
  }

  private refreshTracer(): void {
    this.fiTracer = new FITracer({ tracer: this.tracer, traceConfig: this.traceConfig });
  }

  override setTracerProvider(provider: TracerProvider): void {
    super.setTracerProvider(provider);
    this.refreshTracer();
  }

  override enable(): void {
    super.enable();
    this.refreshTracer();
    // Missing while the base constructor runs.
    this.manualModules?.forEach(module => this.patch(module));
  }

  override disable(): void {
    super.disable();
    // OTel only knows about automatic hooks; explicitly restore manual patches too.
    for (const module of this.patches?.keys() || []) this.unpatch(module);
  }

  protected init() {
    return new InstrumentationNodeModuleDefinition(
      "@google-cloud/vertexai", [">=1.0.0 <2.0.0"],
      this.patch.bind(this), this.unpatch.bind(this),
    );
  }

  manuallyInstrument(vertexModule: any): void {
    if (vertexModule == null) return;
    this.manualModules.add(vertexModule);
    if (this.isEnabled()) this.patch(vertexModule);
  }

  private patch(module: SDKObject): SDKObject {
    if (owners.has(module)) return module;
    const patches: Patch[] = [];
    for (const [name, names] of Object.entries(methods)) {
      const target = module[name]?.prototype;
      if (!target) continue;
      for (const method of names) {
        const original = target[method];
        if (typeof original !== "function" || wrappedMethods.has(original)) continue;
        const instrumentation = this;
        const wrapped = function(this: SDKObject, ...args: any[]) {
          return instrumentation.invoke(original, this, args, method);
        };
        target[method] = wrapped;
        wrappedMethods.add(wrapped);
        patches.push({ target, method, original, wrapped });
      }
    }
    if (patches.length) {
      owners.set(module, this);
      this.patches.set(module, patches);
      patchedModules++;
    }
    return module;
  }

  private unpatch(module: object): void {
    if (owners.get(module) !== this) return;
    for (const patch of this.patches.get(module) || []) {
      // Do not remove another instrumentor's later wrapper.
      if (patch.target[patch.method] === patch.wrapped) patch.target[patch.method] = patch.original;
    }
    this.patches.delete(module);
    owners.delete(module);
    patchedModules--;
  }

  private async invoke(original: Method, instance: SDKObject, args: any[], method: string): Promise<any> {
    if (!this.isEnabled()) return original.apply(instance, args);
    const streaming = method.endsWith("Stream");
    const counting = method === "countTokens";
    let span: Span | undefined;
    try {
      const model = instance.model || (instance.resourcePath ?? instance.publisherModelEndpoint)?.split("/models/")[1] || "unknown";
      span = this.fiTracer.startSpan(spanNames[method], {
        kind: SpanKind.CLIENT,
        attributes: {
          ...getAttributesFromContext(context.active()),
          [S.FI_SPAN_KIND]: FISpanKind.LLM,
          [S.LLM_PROVIDER]: "google",
          [S.LLM_MODEL_NAME]: model,
          [S.GEN_AI_OPERATION_NAME]: counting ? "count_tokens" : "chat",
          ...(counting ? { "vertexai.operation": "count_tokens" } : {}),
          "vertexai.streaming": streaming,
          ...inputAttributes(instance, args[0], method),
        },
      });
    } catch {
      diag.warn("Vertex AI input telemetry failed");
    }
    const activeSpan = span;
    const executionContext = activeSpan ? trace.setSpan(context.active(), activeSpan) : context.active();
    let result: any;
    try {
      result = await context.with(executionContext, () => original.apply(instance, args));
    } catch (error) {
      if (activeSpan) fail(activeSpan, error);
      throw error;
    }
    if (activeSpan) {
      if (streaming && result?.response?.then) {
        // The SDK eagerly reads an independent tee into response, even if the caller
        // never iterates (or breaks early). Observe that existing promise, not the
        // caller's iterator: no extra buffering, reads, promises or history mutation.
        void result.response.then(
          (response: SDKObject) => finish(activeSpan, response, method),
          (error: unknown) => fail(activeSpan, error),
        );
      } else {
        finish(activeSpan, result?.response || result, method);
      }
    }
    return result;
  }
}

/** An error can quote the address of a file with a signature in its query. Only the login and the query are left out. */
const ADDRESS = /(\bhttps?:\/\/)(?:[^\s/?#"'<>@\\]*@)?([^\s?#"'<>\\]*)([?#](?:[^\s"'<>\\]|\\u[0-9a-f]{4}|\\\/)*)?/gi;
const withoutQueries = (text: string): string =>
  text.replace(ADDRESS, (_address, scheme: string, place: string, query?: string) => `${scheme}${place}${query ? "?<redacted>" : ""}`);

/** The reason of the failure. fi-core leaves it out with `hideErrorDetails`, which the hide settings turn on. */
function fail(span: Span, reason: unknown): void {
  try {
    const error = reason instanceof Error ? reason : new Error(String(reason));
    const message = withoutQueries(String(error.message));
    // Of the same class, which gives `error.type`. The application gets its own error.
    const recorded: Error = Object.create(Object.getPrototypeOf(error), {
      name: { value: error.name }, message: { value: message }, stack: { value: error.stack && withoutQueries(error.stack) },
    });
    span.recordException(recorded);
    span.setStatus({ code: SpanStatusCode.ERROR, message });
  } catch {
    diag.warn("Vertex AI error telemetry failed");
  } finally {
    try { span.end(); } catch { diag.warn("Vertex AI span completion failed"); }
  }
}

function finish(span: Span, response: SDKObject | undefined, method: string): void {
  try {
    if (response) span.setAttributes(outputAttributes(response, method));
    span.setStatus({ code: SpanStatusCode.OK });
  } catch {
    diag.warn("Vertex AI output telemetry failed");
  } finally {
    try { span.end(); } catch { diag.warn("Vertex AI span completion failed"); }
  }
}

/**
 * Up to this size the messages are recorded whole and the raw request or answer is recorded too. Above it the
 * messages are bounded: with more text in every field the span would arrive without any. An escaped character takes
 * much more of the work that fi-core does for one span.
 */
const WHOLE_CAPTURE = 122_000;
const ESCAPED = 10;
function fits(text: string): boolean {
  let size = text.length;
  for (let at = text.indexOf("\\"); at >= 0 && size <= WHOLE_CAPTURE; at = text.indexOf("\\", at + 2)) size += ESCAPED;
  return size <= WHOLE_CAPTURE;
}

function inputAttributes(instance: SDKObject, request: any, method: string): Attributes {
  const chat = method.startsWith("sendMessage");
  const history = chat && Array.isArray(instance.historyInternal) ? instance.historyInternal : [];
  const contents = chat
    ? [...history.slice(-32), { role: "user", parts: typeof request === "string" ? [{ text: request }] : request }]
    : typeof request === "string" ? [{ role: "user", parts: [{ text: request }] }] : request?.contents || [];
  const attributes: Attributes = {};
  if (history.length > 31) attributes["vertexai.capture.truncated"] = true;
  // countTokens sends the explicit request verbatim; model generation defaults
  // are not part of the counted payload, even when the model has them configured.
  const counting = method === "countTokens";
  const instruction = counting ? request?.systemInstruction : (request?.systemInstruction ?? instance.systemInstruction);
  const tools = counting ? request?.tools : (request?.tools ?? instance.tools);
  captureMessages(attributes, S.LLM_INPUT_MESSAGES, limit => {
    const messages = contents.slice(-limit).map((content: SDKObject) => message(content, limit));
    if (instruction) messages.unshift(message(typeof instruction === "string" ? { role: "system", parts: [{ text: instruction }] } : { ...instruction, role: "system" }, limit));
    // Keep all content-bearing values inside message.content so FI's granular
    // text/messages privacy controls also hide tool arguments and declarations.
    if (Array.isArray(tools)) messages.unshift({ role: "system", content: tools.slice(0, limit).map(safeTool) });
    const prefix = (instruction ? 1 : 0) + (Array.isArray(tools) ? 1 : 0);
    if (messages.length > limit) messages.splice(prefix, messages.length - limit);
    return messages;
  }, true);
  const input = plainInput(request);
  if (input !== undefined) attributes[S.INPUT_VALUE] = input;
  if (input !== undefined && !counting) attributes[S.INPUT_MIME_TYPE] = MimeType.JSON;
  if (input !== undefined && method.startsWith("generateContent") && fits(input)) attributes[S.RAW_INPUT] = input;
  if (!counting) {
    const config = request?.generationConfig ?? instance.generationConfig;
    for (const [name, key] of Object.entries({ temperature: "gen_ai.request.temperature", topP: "gen_ai.request.top_p", topK: "gen_ai.request.top_k", maxOutputTokens: "gen_ai.request.max_tokens" })) {
      if (typeof config?.[name] === "number" && Number.isFinite(config[name])) attributes[key] = config[name];
    }
  }
  return attributes;
}

const OMITTED_MEDIA = "<omitted: media>"; // the text fi-core puts in place of media

// Members with names of the application's own below them: arguments and results of functions, schemas, labels.
const APPLICATION_DATA = new Set(["functionCall", "response", "tools", "generationConfig", "labels"]);

/** The request as the application passed it, without media, file addresses and retrieval resource names. */
function plainInput(request: any): string | undefined {
  try {
    const plain = withoutMedia(request);
    if (Array.isArray(request?.tools)) plain.tools = request.tools.map(safeTool);
    return JSON.stringify(plain);
  } catch {
    return undefined; // Not JSON data: the messages still describe the call.
  }
}

/** A copy in which inlineData and fileData of a part hold only their type. */
function withoutMedia(value: any): any {
  if (typeof value?.toJSON === "function") value = value.toJSON();
  if (Array.isArray(value)) return value.map(withoutMedia);
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries<any>(value).map(([name, member]) => {
    if (APPLICATION_DATA.has(name)) return [name, member];
    if (name === "inlineData" && member) {
      // The texts that fi-core writes for a picture and for other base64 data.
      const picture = /^image\//i.test(member.mimeType) || typeof member.data !== "string";
      return [name, { mimeType: member.mimeType, data: picture ? "[image-redacted]" : `<omitted: ${member.data.length} base64 chars>` }];
    }
    if (name === "fileData" && member) return [name, { mimeType: member.mimeType, fileUri: OMITTED_MEDIA }];
    return [name, withoutMedia(member)];
  }));
}

/** Capture supported tool kinds, never retrieval resource names or unknown payloads. */
function safeTool(tool: SDKObject): SDKObject {
  if (!tool || typeof tool !== "object") return { type: "unknown" };
  if (Array.isArray(tool.functionDeclarations)) return { functionDeclarations: tool.functionDeclarations };
  if (tool.googleSearchRetrieval && typeof tool.googleSearchRetrieval === "object") {
    const config = tool.googleSearchRetrieval;
    return { googleSearchRetrieval: typeof config.disableAttribution === "boolean"
      ? { disableAttribution: config.disableAttribution } : {} };
  }
  if (tool.retrieval && typeof tool.retrieval === "object") {
    const config = tool.retrieval;
    const type = config.vertexAiSearch ? "vertexAiSearch" : config.vertexRagStore ? "vertexRagStore" : "retrieval";
    return { retrieval: { type, ...(typeof config.disableAttribution === "boolean"
      ? { disableAttribution: config.disableAttribution } : {}) } };
  }
  return { type: "unknown" };
}

function message(content: SDKObject, limit: number): SDKObject {
  const parts = Array.isArray(content?.parts) ? content.parts.slice(0, limit) : [];
  return {
    role: ["user", "model", "system", "function"].includes(content?.role) ? content.role : "user",
    content: parts.map((part: SDKObject | string) => {
      if (typeof part === "string") return { type: "text", text: part };
      if (typeof part?.text === "string") return { type: "text", text: part.text };
      if (part?.functionCall) return { type: "tool_call", name: part.functionCall.name, arguments: part.functionCall.args };
      if (part?.functionResponse) return { type: "tool_result", name: part.functionResponse.name, response: part.functionResponse.response };
      // Never copy inlineData.data, fileUri, arbitrary response fields or media.
      return { type: "media" };
    }),
  };
}

/** A message that holds only text has the text itself as its content. */
function withPlainText({ role, content }: SDKObject): SDKObject {
  const text = content.length > 0 && content.every((part: SDKObject) => part.type === "text" && typeof part.text === "string");
  return { role, content: text ? content.map((part: SDKObject) => part.text).join("") : content };
}

/** Records the messages whole when they are not too long, and otherwise a bounded part of them, with a mark. */
function captureMessages(attributes: Attributes, key: string, read: (limit: number) => SDKObject[], newestFirst = false): void {
  let whole: SDKObject[] | undefined;
  try {
    whole = read(Infinity);
    const text = JSON.stringify(whole.map(withPlainText));
    if (fits(text)) { attributes[key] = text; return; }
  } catch { /* Not JSON data: the bounded form leaves such values out. */ }
  const bounded = read(32);
  if (bounded.length !== whole?.length || bounded.some((item, i) => item.content.length !== whole![i].content.length)) attributes["vertexai.capture.truncated"] = true;
  capture(attributes, key, bounded, newestFirst);
}

function outputAttributes(response: SDKObject, method: string): Attributes {
  const attributes: Attributes = {};
  if (method === "countTokens") {
    if (typeof response.totalTokens === "number") attributes["vertexai.total_tokens"] = response.totalTokens;
    attributes[S.OUTPUT_VALUE] = JSON.stringify(response);
    return attributes;
  }
  if (Array.isArray(response.candidates)) {
    const parts = response.candidates[0]?.content?.parts;
    const text = Array.isArray(parts) ? parts.map((part: SDKObject) => part?.text).filter((part: unknown) => typeof part === "string").join("") : "";
    if (text) attributes[S.OUTPUT_VALUE] = text;
    captureMessages(attributes, S.LLM_OUTPUT_MESSAGES, limit => response.candidates.slice(0, limit).map((candidate: SDKObject) => message(candidate.content, limit)));
    const reasons = response.candidates.slice(0, 32).map((candidate: SDKObject) => candidate.finishReason).filter((reason: unknown) => typeof reason === "string").map((reason: string) => reason.slice(0, 128));
    if (reasons.length) attributes[S.GEN_AI_RESPONSE_FINISH_REASONS] = JSON.stringify(reasons);
  }
  try {
    const raw = JSON.stringify(withoutMedia(response));
    // A stream was a list of its chunks in earlier versions. The SDK has joined them, so the list has one entry.
    if (fits(raw)) attributes[S.RAW_OUTPUT] = method.endsWith("Stream") ? `[${raw}]` : raw;
  } catch { /* Not JSON data: the messages still describe the answer. */ }
  const usage = response.usageMetadata;
  for (const [name, key] of Object.entries({ promptTokenCount: S.LLM_TOKEN_COUNT_PROMPT, candidatesTokenCount: S.LLM_TOKEN_COUNT_COMPLETION, totalTokenCount: S.LLM_TOKEN_COUNT_TOTAL, cachedContentTokenCount: S.LLM_TOKEN_COUNT_PROMPT_DETAILS_CACHE_READ, thoughtsTokenCount: S.LLM_TOKEN_COUNT_COMPLETION_DETAILS_REASONING })) {
    if (typeof usage?.[name] === "number" && Number.isFinite(usage[name]) && usage[name] >= 0) attributes[key] = usage[name];
  }
  return attributes;
}

/** The first `length` characters, without half an emoji at the end: JSON with that is not valid text everywhere. */
const start = (text: string, length: number): string => text.slice(0, length).replace(/[\uD800-\uDBFF]$/, "");

/** Bound content before serialization; do not retain chunks or serialize whole SDK objects. */
function capture(attributes: Attributes, key: string, messages: SDKObject[], newestFirst = false): void {
  let budget = 24_000;
  let truncated = false;
  const bound = (item: any, depth = 0): any => {
    if (budget <= 0 || depth > 10) { truncated = true; return "[truncated]"; }
    budget -= 16;
    if (typeof item === "string") {
      const limit = Math.min(4096, Math.max(0, budget));
      truncated ||= item.length > limit;
      const text = start(item, limit);
      budget -= text.length;
      return text;
    }
    if (item === null || typeof item === "boolean" || typeof item === "number") return item;
    if (Array.isArray(item)) {
      truncated ||= item.length > 32;
      const result = [];
      for (const entry of item.slice(0, 32)) {
        if (budget <= 0) { truncated = true; break; }
        result.push(bound(entry, depth + 1));
      }
      return result;
    }
    if (item && typeof item === "object") {
      const result: Record<string, unknown> = Object.create(null);
      const keys = Object.keys(item);
      truncated ||= keys.length > 32;
      for (const name of keys.slice(0, 32)) {
        if (budget <= 0) { truncated = true; break; }
        const boundedName = start(name, 128);
        truncated ||= name.length > boundedName.length;
        budget -= boundedName.length;
        result[boundedName] = bound(item[name], depth + 1);
      }
      return result;
    }
    return undefined;
  };
  const captured: SDKObject[] = [];
  // Spend the input budget on the current turn, then recent history. Restore
  // chronological order afterwards; output candidates retain provider order.
  for (const message of newestFirst ? [...messages].reverse() : messages) {
    if (budget < 128) { truncated = true; break; }
    budget -= 64; // Reserve the role/content envelope; never truncate it.
    const content: SDKObject[] = [];
    for (const part of message.content) {
      if (budget < 64) { truncated = true; break; }
      budget -= 64; // Reserve the part envelope, including its fixed type.
      const capturedPart: SDKObject = {};
      // These keys come from message(), not arbitrary SDK objects. Only payloads
      // use the recursive limiter, so exhaustion cannot turn messages/parts into strings.
      for (const [name, value] of Object.entries(part)) {
        capturedPart[name] = name === "type" ? value : bound(value);
      }
      content.push(capturedPart);
    }
    captured.push({ role: message.role, content });
  }
  attributes[key] = JSON.stringify((newestFirst ? captured.reverse() : captured).map(withPlainText));
  if (truncated) attributes["vertexai.capture.truncated"] = true;
}

export function isPatched(): boolean { return patchedModules > 0; }

/** @deprecated Test compatibility only. Disable the owning instance to restore patches. */
export function _resetPatchedStateForTesting(): void { /* No global ownership reset. */ }
