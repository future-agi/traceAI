import { describe, expect, jest, test } from "@jest/globals";
import { privacyFilter } from "../export-privacy";
import { emitString, exportAttribute, exportText, exportValue, fixedSecrets, scrubProviderResponse, scrubValue, type PrivacyBudget } from "../privacy-runtime";
import { getRegisteredSecrets, registerSecret } from "../secrets";

// The same work for a long list of registered values as for a short one, and the same result as looking for each value on its own: a
// list the export boundary did not admit (fixedSecrets) is still read that way.

function random(seed: number): (n: number) => number {
  return n => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return Math.floor((((t ^ (t >>> 14)) >>> 0) / 4294967296) * n);
  };
}
type Next = (n: number) => number;
const pick = <T>(next: Next, from: readonly T[]): T => from[next(from.length)];
const word = (next: Next, size: number, letters = "abcdefghijklmnopqrstuvwxyz0123456789"): string =>
  Array.from({ length: size }, () => letters[next(letters.length)]).join("");

const spellings: ((value: string) => string)[] = [
  value => value,
  value => JSON.stringify(value).slice(1, -1),
  value => JSON.stringify(value).slice(1, -1).replace(/\//g, "\\/"),
  value => value.split("").map(c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0")).join(""),
  value => JSON.stringify(JSON.stringify(value)).slice(1, -1),
  value => encodeURIComponent(value),
  value => value.replace(/&/g, "&amp;").replace(/"/g, "&quot;"),
  value => value.slice(0, -1),
  value => value.slice(1),
];

function values(next: Next, size: number): { near: string[]; list: string[] } {
  const a = word(next, 12), b = word(next, 9), long = word(next, 300);
  const near = [a, a + b, b + a, a.slice(2), long, long.slice(0, 40), "ab".repeat(6), "a".repeat(9), "a".repeat(14), 'q"u\\o/' + b, "%41+" + b,
    "\u00e9\u6f22\u00df" + b, "\u{1f600}\u{1f600}\u{1f600}\u{1f600}" + b, "password=" + b, "<redacted" + b, "pre<redacted>" + b, "short"];
  const others = pick(next, [
    () => word(next, 8 + next(30)),
    () => "eyJhbGciOiJIUzI1NiJ9." + word(next, 20),
    () => word(next, 9) + "-and-the-same-end",
    () => "a".repeat(8 + next(60)) + word(next, 2),
  ]);
  const list = near.slice(0, size);
  while (list.length < size) list.push(others());
  for (let i = list.length - 1; i > 0; i--) { const j = next(i + 1); [list[i], list[j]] = [list[j], list[i]]; }
  return { near: [...near, ...list.slice(0, 4)], list };
}

function text(next: Next, near: readonly string[]): string {
  const parts = Array.from({ length: next(7) }, () => {
    const value = pick(next, near), spelled = pick(next, spellings)(value);
    return pick(next, [
      spelled, spelled, spelled + pick(next, near), word(next, next(20)), "<redacted>", "\\", "\n", "token=" + spelled, `"api_key": "${spelled}"`,
      `https://user:${spelled}@h.example/p?a=1&token=${spelled}&b=2`, JSON.stringify({ a: value, [value]: [value, 12345.5] }), `{"a": "${spelled}`,
    ]);
  });
  const joined = parts.join(pick(next, ["", "", " ", ",", "\\"]));
  return pick(next, [joined, joined, joined, JSON.stringify(joined), JSON.stringify({ v: joined, n: 1234567890123 }), joined.slice(next(9)), word(next, 900, "ab") + joined]);
}

function outcome(read: (budget: PrivacyBudget) => unknown, budget: PrivacyBudget): string {
  let result: unknown;
  try { result = read(budget); } catch (error) { result = String(error); }
  return JSON.stringify([result, budget.nodes, budget.text]);
}

describe("many registered values", () => {
  test.each([15, 16, 17, 64, 65, 300])("%i values: every export gives what looking for each value gives", size => {
    const next = random(size);
    for (let round = 0; round < (size > 100 ? 8 : 20); round++) {
      const { near, list } = values(next, size), fixed = fixedSecrets(Object.freeze([...list]));
      for (let i = 0; i < 12; i++) {
        const value = text(next, near), nodes = i % 4 ? 16384 : next(3000), limit = i % 5 ? 4194304 : 2 * value.length + 3;
        const read = pick(next, [
          (secrets: readonly string[]) => () => exportText(value, secrets),
          (secrets: readonly string[]) => () => exportAttribute(value, secrets),
          (secrets: readonly string[]) => () => exportValue({ [value]: value, list: [value] }, secrets),
          (secrets: readonly string[]) => (budget: PrivacyBudget) => emitString(value, "value", undefined, secrets, budget),
          (secrets: readonly string[]) => (budget: PrivacyBudget) => scrubValue({ m: [value, { t: value }] }, secrets, "", 0, false, budget),
          (secrets: readonly string[]) => () => scrubProviderResponse({ choices: [{ index: 0, message: { role: "assistant", content: value } }] }, secrets),
        ]);
        const budget = () => ({ nodes, text: limit, seen: new WeakSet() });
        expect({ size, round, value, result: outcome(read(fixed), budget()) }).toEqual({ size, round, value, result: outcome(read(list), budget()) });
      }
    }
  }, 120_000);

  test("the limit on the work for one text is met at the same text", () => {
    const list = Array.from({ length: 300 }, (_, i) => "registered-value-" + i), fixed = fixedSecrets(Object.freeze([...list]));
    const refused = new Set<boolean>();
    const counts = [44, 52, 53, 54, 55, 56, 210, 216, 217, 218, 219, 220, 230];
    for (const held of ["", " registered-value-7", " registered-value-0 registered-value-299"]) for (const markers of counts) {
      const value = "a <redacted>".repeat(markers) + held + " b";
      for (const read of [exportText, exportAttribute]) for (const written of [value, JSON.stringify([value])]) {
        const [one, each] = [fixed, list].map(secrets => outcome(() => read(written, secrets), { nodes: 0, text: 0, seen: new WeakSet() }));
        expect({ markers, held, result: one }).toEqual({ markers, held, result: each });
        refused.add(one.includes("budget"));
      }
    }
    // Both sides of the limit were read.
    expect(refused.size).toBe(2);
  });

  test("a list that is not frozen, or holds anything but strings, is read again for each text", () => {
    const open = Array.from({ length: 20 }, (_, i) => "open-value-" + i);
    expect(fixedSecrets(open)).toBe(open);
    expect(exportText("see open-value-3 and later-value", open)).toBe("see <redacted> and later-value");
    open[3] = "later-value";
    expect(exportText("see open-value-3 and later-value", open)).toBe("see open-value-3 and <redacted>");
    const mixed = Object.freeze([...open, 12345678 as unknown as string]);
    expect(fixedSecrets(mixed)).toBe(mixed);
    expect(exportText("see later-value", open)).toBe("see <redacted>");
  });

  test("the work for one span does not grow with the number of registered values", () => {
    const span = (attributes: Record<string, string>): any => ({
      _spanContext: { traceId: "1".repeat(32), spanId: "2".repeat(16), traceFlags: 1 }, name: "chat", kind: 2, startTime: [1, 0], endTime: [2, 0], _duration: [1, 0],
      attributes, status: { code: 1 }, resource: { attributes: {} }, instrumentationScope: { name: "test" }, events: [], links: [],
    });
    const line = 'Read "the file" C:\\temp\\new at 7% and https://docs.example.com/a?page=2&sort=asc then answer.\n';
    const attributes = Object.fromEntries(Array.from({ length: 12 }, (_, i) => ["app.text." + i, i % 2 ? JSON.stringify({ role: "user", content: line + i }) : line + i]));
    const filter = privacyFilter();
    // Searches of a text for one value, and sorts of a long list, while the span is exported.
    const work = () => {
      const known = new Set(getRegisteredSecrets());
      let searches = 0, sorts = 0;
      const indexOf = String.prototype.indexOf, sort = Array.prototype.sort;
      const search = jest.spyOn(String.prototype, "indexOf").mockImplementation(function (this: string, value: string, from?: number) {
        if (known.has(value)) searches++;
        return indexOf.call(this, value, from);
      });
      const order = jest.spyOn(Array.prototype, "sort").mockImplementation(function (this: unknown[], compare?: (a: any, b: any) => number) {
        if (this.length >= 20) sorts++;
        return sort.call(this, compare);
      });
      try { return { attributes: filter.span(span(attributes)).attributes, searches, sorts }; } finally { search.mockRestore(); order.mockRestore(); }
    };
    const count = () => { const { attributes: exported } = work(); const again = work(); return { exported, again, searches: again.searches, sorts: again.sorts }; };
    for (let i = 0; i < 20; i++) registerSecret("registered-value-" + i);
    const few = count();
    for (let i = 0; i < 1100; i++) registerSecret("registered-value-" + i);
    expect(getRegisteredSecrets().length).toBe(1024);
    const many = count();
    expect(many.exported).toEqual(few.exported);
    expect(many.searches).toBe(few.searches);
    expect(many.searches).toBeLessThan(24);
    expect(many.sorts).toBe(few.sorts);
    expect(many.sorts).toBeLessThan(12);
    // A value registered after the list was read counts for the next span, and one a span brings counts for that span.
    registerSecret("registered-later-on");
    const last = filter.span(span({ "app.text": "a registered-later-on b", "app.url": "https://h.example/?access_token=brought-by-the-span", "app.echo": "it was brought-by-the-span" }));
    expect(last.attributes["app.text"]).toBe("a <redacted> b");
    expect(last.attributes["app.echo"]).toBe("it was <redacted>");
  });
});
