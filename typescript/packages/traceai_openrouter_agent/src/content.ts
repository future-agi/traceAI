import { privacyFilter } from "@traceai/fi-core";

/** The most characters of a content field that are recorded. */
const LIMIT = 32_000;
/** So much of a longer text is read: a credential that lies on the limit is then whole, and is replaced as a whole. */
const WINDOW = LIMIT + 4_000;
/**
 * The hiding rules read about 4,000 JSON values for one span, arrays and objects counted twice, and withhold the fields
 * of a span with more. So each field has its share: at most three of them are on one span.
 */
export const VALUES = 1_200;
// Not "[truncated]": @traceai/fi-core reads that end as a loss before the tracer and withholds the whole span.
const CUT = "... (cut: too long)";

/** What is left for a field. `cut` says that something did not fit. */
interface Room { chars: number; values: number; cut?: boolean }

/** The start of a plain text, up to a space or line break where one is near. */
function startOfText(text: string, room: Room): string {
  const limit = Math.max(0, room.chars);
  if (text.length <= limit) return text;
  room.cut = true;
  const space = Math.max(text.lastIndexOf(" ", limit), text.lastIndexOf("\n", limit));
  return text.slice(0, space > limit - (WINDOW - LIMIT) ? space : limit) + CUT;
}

function startOfValue(value: unknown, room: Room): unknown {
  if (typeof value === "string") {
    // Quotes and line breaks take more room in JSON. The text can be JSON itself, such as the content of a file.
    const inner: Room = { chars: Math.floor(room.chars * value.length / JSON.stringify(value).length), values: room.values - 1 };
    const kept = start(value, inner);
    room.chars -= JSON.stringify(kept).length + 1;
    room.values = inner.values;
    room.cut ||= inner.cut;
    return kept;
  }
  if (typeof value !== "object" || value === null) {
    room.chars -= String(value).length + 1;
    room.values -= 1;
    return value;
  }
  room.chars -= 2;
  room.values -= 2;
  const full = () => (room.chars <= 0 || room.values <= 0) && (room.cut = true);
  if (Array.isArray(value)) {
    const items: unknown[] = [];
    for (const item of value) {
      if (full()) { items.push(CUT); break; }
      items.push(startOfValue(item, room));
    }
    return items;
  }
  const fields: Array<[string, unknown]> = [];
  for (const [key, field] of Object.entries(value)) {
    if (full()) { fields.push(["...", CUT]); break; }
    room.chars -= key.length + 3;
    fields.push([key, startOfValue(field, room)]);
  }
  return Object.fromEntries(fields);
}

/** The start of a text. JSON stays JSON, since @traceai/fi-core leaves out JSON that ends anywhere. */
function start(text: string, room: Room): string {
  if (/^\s*[[{]/.test(text)) {
    try {
      const inner = { ...room, cut: false };
      const value = startOfValue(JSON.parse(text), inner);
      Object.assign(room, inner, { cut: room.cut || inner.cut });
      return inner.cut ? JSON.stringify(value) : text;
    } catch { /* No JSON, or too deep: a plain text. */ }
  }
  return startOfText(text, room);
}

/** A value for the attribute `key`. The hiding rules read a long value before it is cut. */
export function content(key: string, value: unknown, values = VALUES): string {
  try {
    const text = typeof value === "string" ? value : JSON.stringify(value) ?? "null";
    if (text.length <= Math.min(LIMIT, values)) return text;
    const first = start(text, { chars: WINDOW, values });
    if (first === text && text.length <= LIMIT) return text;
    return start(String(privacyFilter().attributes({ [key]: first })[key] ?? ""), { chars: LIMIT, values });
  } catch {
    return "[unserializable]";
  }
}
