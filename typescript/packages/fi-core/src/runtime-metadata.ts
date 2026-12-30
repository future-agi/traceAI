import type { Attributes } from "@opentelemetry/api";
import type { SpanExporter, SpanProcessor } from "@opentelemetry/sdk-trace-base";

// Priority reserves a slot, not an exemption from export privacy. Only values
// matching the SDK's bounded metadata shapes may receive admission evidence.
const uuid = (v: unknown) => typeof v === "string" && v.length === 36 && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(v);
const slug = (v: unknown) => typeof v === "string" && v.length <= 64 && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(v);
const label = (v: unknown) => typeof v === "string" && /^[a-z0-9][a-z0-9-]{0,39}$/.test(v);
const count = (v: unknown) => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
const version = (v: unknown) => count(v) && v !== 0;
const digest = (v: unknown) => typeof v === "string" && v.length === 71 && /^sha256:[0-9a-f]{64}$/.test(v);
const flag = (v: unknown) => typeof v === "boolean";
const list = (check: (v: unknown) => boolean) => (v: unknown) => Array.isArray(v) && v.length <= 32 && v.every(check);
const ref = (v: unknown) => {
  if (typeof v !== "string" || v.length > 82) return false;
  const [name, n, ...extra] = v.split("@v");
  return !extra.length && slug(name) && !!n && /^[1-9][0-9]*$/.test(n) && Number.isSafeInteger(Number(n));
};
const schema = new Map<string, (v: unknown) => boolean>([
  ...["fi.skill", "fi.context"].flatMap(prefix => Object.entries({
    id: uuid, version_id: uuid, name: slug, digest, version, requested_version: version, requested_label: label,
  }).map(([key, check]): [string, (v: unknown) => boolean] => [`${prefix}.${key}`, check])),
  ["fi.skill.files", count], ["fi.skill.bytes", count], ["fi.skill.via_context.version_id", uuid],
  ["fi.skill.load.via", v => ["sdk.read_file", "sdk.read_all", "context.read", "deepagents.read", "explicit", "lock", "host.claude-code", "host.codex"].some(s => v === s)],
  ["fi.skill.load.evidence", v => v === "delivered" || v === "agent_read" || v === "declared"], ["fi.skill.load.cached", flag], ["fi.skill.load.root_file", flag],
  ["fi.skills.version_ids", list(uuid)], ["fi.skills.ids", list(uuid)], ["fi.skills.refs", list(ref)],
  ["fi.skills.count", count], ["fi.skills.truncated", flag], ["fi.context.binding_id", uuid], ["fi.context.session_id", uuid],
  ["fi.context.linked_skill_version_ids", list(uuid)], ["gen_ai.agent.name", slug], ["gen_ai.agent.id", uuid],
]);
export const isRuntimeKey = (key: string) => schema.has(key);
/** Input is the already-sanitized FI admission map, never a host-supplied object. */
export const validRuntimeValue = (key: string, value: unknown) => schema.get(key)?.(value) === true;

// Module-private to fi-core's package (no public subpath). The ESM build refers
// to the CJS instance so an ESM exporter can check an FI-authored CJS value,
// and vice versa. Never publish evidence on span attributes or process globals.
export const admittedRuntime = new WeakMap<object, Map<string, unknown>>();

// The state of context-values.ts, here because it needs the same single instance.
export const contextValues = new WeakMap<object, { values: Attributes; mayCarry: (exporter: object) => boolean }>();
export interface ExporterRoute {
  /** The class's own `export`: a replaced one is code of the application. */
  send: SpanExporter["export"];
  /** Where the exporter passes its spans, else `futureAgi` says whether it sends them to Future AGI itself. */
  next?: SpanExporter;
  futureAgi?: boolean;
  /** Whether it hands the span to a function of the application. */
  transforms: boolean;
}
export const exporterRoutes = new WeakMap<object, ExporterRoute>();
export const processorRoutes = new WeakMap<object, { next?: SpanProcessor | SpanExporter }>();

// Constructor identity only. Membership grants no receipt or span provenance.
export const runtimeProcessorInstances = new WeakSet<object>();
// A provider binds its own export policy to a runtime processor it receives;
// the stricter setting wins, so an explicitly configured processor never loosens.
export const ADOPT_PROVIDER_POLICY = Symbol("traceai.fi.runtime-processor.adopt-provider-policy");

// Opt-in is per provider: only a provider with runtimeAttributes: true, or one
// given the runtime processor explicitly, has a processor that marks its spans
// while enabled. An unmarked span keeps dev behaviour exactly (no observation,
// no identity-precedence change, no runtime projection priority).
export const runtimeSpans = new WeakSet<object>();

// A standalone FITracer start, observed synchronously by the provider's
// registry during that start. Replaces a parent-context marker so the
// sampler and processors see the caller's own Context object.
let standaloneStarts = 0;
export function startingStandalone<T>(start: () => T): T {
  standaloneStarts++;
  try { return start(); } finally { standaloneStarts--; }
}
export const inStandaloneStart = () => standaloneStarts > 0;

let fiTracerStarts = 0;
export function startingFITracer<T>(start: () => T): T {
  fiTracerStarts++;
  try { return start(); } finally { fiTracerStarts--; }
}
export const inFITracerStart = () => fiTracerStarts > 0;
