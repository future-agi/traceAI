import { describe, expect, test } from "@jest/globals";
import { indexPrivacyHints, scrubValue } from "../privacy-runtime";

// A top-level JSON document whose registered values overlap across a member boundary, and a map whose key is (or holds) a registered
// value. Each row is one scrubValue call with the path, depth and framing the reference was read with; the reference output is written
// out beside it. The output shows no four-code-point run of a registered value that no reading of the reference output shows.

function unquotePlus(text: string): string {
  return text.replace(/\+/g, " ").replace(/(?:%[0-9A-Fa-f]{2})+/g, match => new TextDecoder("utf-8").decode(Uint8Array.from(match.slice(1).split("%").map(hex => parseInt(hex, 16)))));
}
/** Every reading of an output, to 32 layers: the text, each JSON text (its member names and strings) and JSON string literal in it
 * decoded, its escapes read, and its percent forms decoded, again and again. Placeholders are kept apart as a NUL. */
function views(out: string): string[] {
  const seen = new Set<string>();
  let layer = [out];
  for (let depth = 0; depth < 32 && layer.length && seen.size < 20000; depth++) {
    const next: string[] = [];
    for (const view of layer) {
      if (seen.has(view)) continue;
      seen.add(view);
      const trimmed = view.trim();
      if (/^[[{"]/.test(trimmed)) {
        try {
          const walk = (node: unknown): void => {
            if (typeof node === "string") next.push(node);
            else if (node && typeof node === "object") for (const [key, child] of Object.entries(node)) { next.push(key); walk(child); }
          };
          walk(JSON.parse(trimmed));
        } catch { /* not JSON */ }
      }
      for (const match of view.matchAll(/"(?:[^"\\\n]|\\.)*"/g)) { try { const s = JSON.parse(match[0]); if (typeof s === "string") next.push(s); } catch { /* not a literal */ } }
      if (view.includes("\\")) next.push(view.replace(/\\(u[0-9a-fA-F]{4}|["\\/bfnrt])/g, (_, g: string) => g[0] === "u" ? String.fromCharCode(parseInt(g.slice(1), 16)) : ({ b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" } as Record<string, string>)[g] ?? g));
      if (/%[0-9A-Fa-f]{2}/.test(view)) next.push(unquotePlus(view));
    }
    layer = next;
  }
  return [...seen].map(view => view.split("<redacted>").join("\0"));
}
/** The runs of four code points of the given secrets that some reading of the output shows. */
function shownRuns(out: string, secrets: readonly string[]): string[] {
  const runs = new Set<string>();
  for (const secret of secrets) { const points = Array.from(secret); for (let i = 0; i + 4 <= points.length; i++) runs.add(points.slice(i, i + 4).join("")); }
  const shown = new Set<string>();
  for (const view of views(out)) for (const run of runs) if (view.includes(run)) shown.add(run);
  return [...shown].sort();
}

const none = indexPrivacyHints([]);
/** An output or a reference output as text: a string as it is, any other value as its JSON text. */
const asText = (value: unknown): string => typeof value === "string" ? value : JSON.stringify(value);

const compact = "{\"a\":\"PLNTaaaa1111\",\"b\":\"PLNTbbbb2222\"}";
const compactValues = ["aaaa1111\",\"b\":\"PL", "1111\",\"b\":\"PLNTbbbb"];
const spaced = "{\"a\": \"PLNTaaaa1111\", \"b\": \"PLNTbbbb2222\"}";
const spacedValues = ["aaaa1111\", \"b\": \"PL", "1111\", \"b\": \"PLNTbbbb"];
const changed = "{\"password\": \"x1\", \"a\": \"PLNTaaaa1111\", \"b\": \"PLNTbbbb2222\"}";

// [label, input, registered values, framed, reference output] (path "", depth 0). The plain-key rows are controls: the registered
// value is not in them, so they check only that the read keeps the document as the reference does and does not throw.
const DOCUMENTS: [string, unknown, string[], boolean, unknown][] = [
  ["a compact document, two values across a member boundary (framed)", compact, compactValues, true, "{\"a\":\"PLNT<redacted>2222\"}"],
  ["a compact document, two values across a member boundary (prose)", compact, compactValues, false, "{\"a\":\"PLNT<redacted>2222\"}"],
  ["a spaced document, two values across a member boundary", spaced, spacedValues, true, "{\"a\": \"PLNT<redacted>2222\"}"],
  ["an array, two values across an element boundary", "[\"PLNTcccc3333\",\"PLNTdddd4444\"]", ["cccc3333\",\"PLNT", "3333\",\"PLNTdddd"], true, "[\"PLNT<redacted>4444\"]"],
  ["a document with a password member, values spelled compact", changed, compactValues, true, "{\"password\":\"<redacted>\",\"a\":\"PLNT<redacted>2222\"}"],
  ["a document with a password member, values spelled spaced", changed, spacedValues, true, "{\"password\":\"<redacted>\",\"a\":\"PLNTaaaa1111\",\"b\":\"PLNTbbbb2222\"}"],
  ["a whole leaf value and a value that crosses into the next member", compact, ["PLNTaaaa1111", "aaaa1111\",\"b\":\"PLNTbb"], true, "{\"a\":\"<redacted>\",\"b\":\"PLNTbbbb2222\"}"],
  ["two values that do not overlap", compact, ["aaaa1111\",\"b", "bbbb2222\"}"], true, "{\"a\":\"PLNT<redacted>\":\"PLNT<redacted>"],
];

const named = "PLNTqzvwxb98765", plain = "loremipsumdolor";
const one = [named], two = ["PLNTqzvwxb9", "qzvwxb98765"];

// [label, input, registered values, framed, reference output] (path "", depth 0). The plain-key rows are controls: the registered
// value is not in them, so they check only that the read keeps the document as the reference does and does not throw.
const KEYS: [string, unknown, string[], boolean, unknown][] = [
  ["a map key that is the registered value", { [named]: "plain text" }, one, true, { "<redacted>": "plain text" }],
  ["a plain map key of the same length", { [plain]: "plain text" }, one, true, { [plain]: "plain text" }],
  ["a member name that is the registered value, as JSON text", "{\"PLNTqzvwxb98765\":\"plain text\"}", one, true, "{\"<redacted>\":\"plain text\"}"],
  ["a plain member name of the same length, as JSON text", "{\"loremipsumdolor\":\"plain text\"}", one, true, "{\"loremipsumdolor\":\"plain text\"}"],
  ["a map key that holds two overlapping registered values", { [named]: "plain text" }, two, true, { "<redacted>": "plain text" }],
  ["a plain map key, two overlapping registered values", { [plain]: "plain text" }, two, true, { [plain]: "plain text" }],
  ["a map key with a backslash and a t before the registered value", { ["abcd\\t" + named]: "plain text" }, one, true, { "abcd\\t<redacted>": "plain text" }],
  ["a plain map key with a backslash and a t", { ["abcd\\t" + plain]: "plain text" }, one, true, { ["abcd\\t" + plain]: "plain text" }],
  ["a member name with a backslash and a t before the registered value, as JSON text", "{\"abcd\\\\tPLNTqzvwxb98765\":\"plain text\"}", one, true, "{\"abcd\\\\t<redacted>\":\"plain text\"}"],
  ["a plain member name with a backslash and a t, as JSON text", "{\"abcd\\\\tloremipsumdolor\":\"plain text\"}", one, true, "{\"abcd\\\\tloremipsumdolor\":\"plain text\"}"],
];

describe("a whole JSON document with registered values across a member boundary", () => {
  test.each(DOCUMENTS)("%s: no run of a registered value beyond the reference output", (_label, input, registered, framed, reference) => {
    const out = scrubValue(input, registered, "", 0, false, undefined, none, framed);
    const allowed = new Set(shownRuns(asText(reference), registered));
    expect(shownRuns(asText(out), registered).filter(run => !allowed.has(run))).toEqual([]);
  });
});

describe("a map key or member name that is or holds a registered value", () => {
  test.each(KEYS)("%s: no run of a registered value beyond the reference output", (_label, input, registered, framed, reference) => {
    const out = scrubValue(input, registered, "", 0, false, undefined, none, framed);
    const allowed = new Set(shownRuns(asText(reference), registered));
    expect(shownRuns(asText(out), registered).filter(run => !allowed.has(run))).toEqual([]);
  });
});
