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

const HIDDEN = "[REDACTED]";
const WORD = /[^\s"'`,;<>()[\]{}=:&?@/\\|]+/g;
const MARKER_WORD = /^(?:REDACTED(?:_[A-Z]+)*|redacted)$/;
/** `text` with every word replaced that `whole` does not show, or shows less often. */
function wordsOfBoth(text: string, whole: string): string {
  if (text === whole) return text;
  const lines = text.split("\n"), others = whole.split("\n");
  // Line by line, so that a number or a short word counts only where it stands.
  if (lines.length > 1 && lines.length === others.length)
    return lines.map((line, i) => wordsOfBoth(line, others[i])).join("\n");
  // A rule that hides several lines moves the rest: the same lines at both ends stay.
  let start = 0, end = 0;
  const most = Math.min(lines.length, others.length);
  while (start < most && lines[start] === others[start]) start++;
  while (end < most - start && lines.at(-1 - end) === others.at(-1 - end)) end++;
  const shown = new Map<string, number>(), hidden = new Set<string>();
  for (const [word] of others.slice(start, others.length - end).join("\n").matchAll(WORD))
    shown.set(word, (shown.get(word) ?? 0) + 1);
  const middle = lines.slice(start, lines.length - end).join("\n");
  for (const [word] of middle.matchAll(WORD)) {
    const left = (shown.get(word) ?? 0) - 1;
    shown.set(word, left);
    if (left < 0 && !MARKER_WORD.test(word)) hidden.add(word);
  }
  return [
    ...lines.slice(0, start),
    ...(lines.length - end > start
      ? [middle.replace(WORD, (word) => (hidden.has(word) ? HIDDEN : word))]
      : []),
    ...lines.slice(lines.length - end),
  ].join("\n");
}
const json = (text: string): { value: unknown } | undefined => {
  if (!/^\s*[[{"]/.test(text)) return undefined;
  try { return { value: JSON.parse(text) }; } catch { return undefined; }
};
/** What both results show. JSON is read value by value, so that it stays valid. */
function shownByBoth(value: unknown, whole: unknown, exact: (text: string) => string): unknown {
  if (typeof value === "string" && typeof whole === "string") {
    if (value === whole) return exact(value);
    const parsed = json(value), other = parsed && json(whole);
    if (!parsed) return wordsOfBoth(value, exact(whole));
    return other ? JSON.stringify(shownByBoth(parsed.value, other.value, exact)) : HIDDEN;
  }
  if (Array.isArray(value) && Array.isArray(whole))
    return value.map((item, i) => (i < whole.length ? shownByBoth(item, whole[i], exact) : HIDDEN));
  if (value && whole && typeof value === "object" && typeof whole === "object" && !Array.isArray(value) && !Array.isArray(whole)) {
    const others = new Map(Object.entries(whole).map(([key, item]) => [exact(key), item]));
    return Object.fromEntries(Object.entries(value).map(([key, item]) =>
      others.has(key) ? [key, shownByBoth(item, others.get(key), exact)] : [HIDDEN, HIDDEN]));
  }
  return value === whole ? value : HIDDEN;
}

/** Resolve policy once, just like FITracer. Never shorten a value before the
 * complete credential, media, PII and embedding inspection has succeeded.
 * This is preparation, not an alternative to FITracer admission/export. */
export function createContentSanitizer(
  credentials: readonly string[] = [],
  options: TraceConfigOptions = {},
): (text: string, limit?: number) => string {
  const keys = [...credentials], policy = generateTraceConfig(options);
  const privacy = privacyFilter(policy, keys);
  const key = "fi.agent.content";
  // The exact-value pass before this consumed the complete registry snapshot.
  // Apply the remaining FI policies without repeatedly charging every absent
  // credential against every quoted prose token. The actual FITracer still
  // performs its normal admission/discovery/export with the full registry.
  const remaining = (text: string): unknown => {
    const discovered = discoverSecrets([text]);
    for (const secret of discovered) registerSecret(secret);
    return privacy.attributes({ [key]: text }, discovered)[key];
  };
  return (text: string, limit = 20_000): string => {
    if (text.length > LIMITS.ingress || bytes(text) > LIMITS.ingress)
      return "[REDACTED_SIZE_LIMIT]";
    try {
      seedSecrets(process.env, keys);
      const secrets = [...new Set([...keys, ...getRegisteredSecrets()])].sort((a, b) => b.length - a.length);
      const without = redact(text, secrets, contextKey);
      // Known values leave the text first, so that no rule cuts one in two. A known value can also be
      // a word that a rule looks for, such as a field name. So all rules also read the whole text, and
      // only what both results show is kept. An escaped text can hold a value in another spelling.
      const whole = text.includes("\\") || secrets.some((secret) => secret && text.includes(secret))
        ? redact(text, [], contextKey) : without;
      let clean = remaining(without);
      if (whole !== without) {
        const exact = (part: string) => secrets.reduce((rest, secret) =>
          secret && rest.includes(secret)
            ? rest.split(HIDDEN).map((piece) => piece.split(secret).join(HIDDEN)).join(HIDDEN)
            : rest, part);
        clean = shownByBoth(clean, remaining(whole), exact);
      }
      if (typeof clean !== "string") return HIDDEN;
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
