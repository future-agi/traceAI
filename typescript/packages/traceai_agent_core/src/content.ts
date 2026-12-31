import { discoverSecrets, indexPrivacyHints, normalizePrivacyName } from "@traceai/fi-core/privacy";
import { generateTraceConfig, privacyFilter, seedSecrets, getRegisteredSecrets, registerSecret, type TraceConfigOptions } from "@traceai/fi-core";
import { redact } from "./privacy.js";
import { LIMITS } from "./schema.js";

/** Private, bounded originals for spans that have not finalized yet. No original
 * is attached to an OTel span: finalization runs complete-value privacy with the
 * current registry, then truncates, then goes through FITracer admission/export.
 * A tracer-wide bound prevents many concurrently open turns retaining unbounded
 * source content: beyond it, a value is replaced as a whole, never sent unchecked.
 * It has room for 512 open steps with 20,000 characters of input and of output
 * each, in any script. Consumed/discarded entries release their original immediately. */
export function createContentBuffer(credentials: readonly string[] = [], maxBytes = 64 * LIMITS.ingress): {
  capture(value: string | undefined): number | undefined;
  take(id: number | undefined): string | undefined;
  clear(): void;
} {
  const pending = new Map<number, string>();
  let next = 0, size = 0;
  return {
    capture(value: string | undefined): number | undefined {
      if (typeof value !== "string") return undefined;
      const length = value.length > LIMITS.ingress ? Infinity : Buffer.byteLength(value);
      if (length > LIMITS.ingress || size + length > maxBytes) return -1;
      // Keep capture-time discovery too: an environment credential may be removed
      // before finalization, but must remain protected by the shared registry.
      try { seedSecrets(process.env, credentials); } catch { return -2; }
      const id = next++;
      pending.set(id, value);
      size += length;
      return id;
    },
    take(id: number | undefined): string | undefined {
      if (id === -1) return "[REDACTED_SIZE_LIMIT]";
      if (id === -2) return "[REDACTED_PRIVACY_FAILURE]";
      if (id === undefined) return undefined;
      const value = pending.get(id);
      if (value !== undefined) {
        size -= Buffer.byteLength(value);
        pending.delete(id);
      }
      return value;
    },
    clear(): void { pending.clear(); size = 0; },
  };
}

const TRUNCATED = "[TRUNCATED]";
const bytes = (text: string): number => Buffer.byteLength(text);
// Keep fi-core recognition at the tracer boundary, not in lightweight hook code.
const contextKey = (key: string): boolean => ["type", "object"].includes(normalizePrivacyName(key)) ||
  indexPrivacyHints([[key, undefined]]).size > 0;

/** Resolve policy once, just like FITracer. Never shorten a value before the
 * complete credential, media, PII and embedding inspection has succeeded.
 * This is preparation, not an alternative to FITracer admission/export. */
export function createContentSanitizer(
  credentials: readonly string[] = [],
  options: TraceConfigOptions = {},
): (text: string, limit?: number) => string {
  const keys = [...credentials], policy = generateTraceConfig(options);
  const privacy = privacyFilter(policy, keys);
  return (text: string, limit = 20_000): string => {
    if (text.length > LIMITS.ingress || bytes(text) > LIMITS.ingress)
      return "[REDACTED_SIZE_LIMIT]";
    try {
      seedSecrets(process.env, keys);
      const key = "fi.agent.content";
      const secrets = [...new Set([...keys, ...getRegisteredSecrets()])].sort((a, b) => b.length - a.length);
      text = redact(text, secrets, contextKey);
      // Exact-value matching just consumed the complete registry snapshot above.
      // Apply the remaining FI policies without repeatedly charging every absent
      // credential against every quoted prose token. The actual FITracer still
      // performs its normal admission/discovery/export with the full registry.
      const discovered = discoverSecrets([text]);
      for (const secret of discovered) registerSecret(secret);
      const clean = privacy.attributes({ [key]: text }, discovered)[key];
      if (typeof clean !== "string") return "[REDACTED]";
      return truncateContent(clean, limit);
    } catch {
      // Budget/discovery errors may never fall back to raw or partially read data.
      return "[REDACTED_PRIVACY_FAILURE]";
    }
  };
}

/** Internal: the input MUST already have passed complete-value privacy.
 * Retain valid JSON at every encoded layer for downstream FI privacy checks.
 * The limit counts characters (string length), not bytes: Hindi, Chinese or
 * Japanese text needs three bytes each and keeps as much as English text. */
export function truncateContent(text: string, limit = 20_000): string {
  if (!Number.isSafeInteger(limit) || limit < 64)
    throw new RangeError("Content limit must be at least 64 characters");
  if (text.length <= limit) return text;
  let parsed: unknown;
  try { parsed = JSON.parse(text); } catch {
    // Never cut between the two halves of a surrogate pair, such as an emoji.
    return text.slice(0, text.codePointAt(limit - 1)! > 0xffff ? limit - 1 : limit);
  }
  return shorten(parsed, limit) ?? JSON.stringify(TRUNCATED);
}

// Cost after escaping inside each enclosing JSON string, excluding its quotes.
function cost(text: string, layers: number): number {
  for (let i = 0; i < layers; i++) text = JSON.stringify(text).slice(1, -1);
  return text.length;
}
function shorten(value: unknown, budget: number, layers = 0, depth = 0): string | undefined {
  const full = JSON.stringify(value);
  if (cost(full, layers) <= budget) return full;
  const marker = JSON.stringify(TRUNCATED);
  if (depth > 16) return cost(marker, layers) <= budget ? marker : undefined;
  if (typeof value === "string") {
    let parsed: unknown;
    try { parsed = JSON.parse(value); } catch {
      const remaining = budget - cost(marker, layers);
      if (remaining < 0) return undefined;
      // The longest prefix that fits, never ending inside a surrogate pair. The cost
      // grows with the length, so halving finds it without measuring every character.
      const prefix = (at: number): string =>
        value.slice(0, at > 0 && value.codePointAt(at - 1)! > 0xffff ? at - 1 : at);
      let low = 0, high = Math.min(value.length, remaining);
      while (low < high) {
        const middle = Math.ceil((low + high) / 2);
        if (cost(JSON.stringify(prefix(middle)).slice(1, -1), layers) <= remaining) low = middle;
        else high = middle - 1;
      }
      return JSON.stringify(prefix(low) + TRUNCATED);
    }
    const inner = shorten(parsed, budget - cost('""', layers), layers + 1, depth + 1);
    return inner === undefined ? undefined : JSON.stringify(inner);
  }
  if (value === null || typeof value !== "object") return undefined;
  const array = Array.isArray(value);
  let markerKey = "_truncated";
  while (Object.hasOwn(value, markerKey)) markerKey += "_";
  const tail = array ? '{"_truncated":true}' : `${JSON.stringify(markerKey)}:true`;
  let remaining = budget - cost((array ? "[]" : "{}") + tail, layers);
  if (remaining < 0) return undefined;
  const parts: string[] = [];
  for (const [key, child] of Object.entries(value)) {
    const prefix = array ? "" : `${JSON.stringify(key)}:`;
    const overhead = cost(prefix + ",", layers);
    if (overhead > remaining) continue;
    const encoded = shorten(child, remaining - overhead, layers, depth + 1);
    if (encoded === undefined) {
      if (array) break; // Never shift array indices by skipping an item.
      continue;
    }
    parts.push(prefix + encoded);
    remaining -= overhead + cost(encoded, layers);
  }
  parts.push(tail);
  return (array ? "[" : "{") + parts.join(",") + (array ? "]" : "}");
}
