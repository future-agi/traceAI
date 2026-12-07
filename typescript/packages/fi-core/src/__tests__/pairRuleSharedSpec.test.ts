import { describe, expect, jest, test } from "@jest/globals";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { emitString, indexPrivacyHints, scrubValue as baseValue, exportText as scrubText, exportValue as scrubValue } from "../privacy-runtime";

// Run every shared case, preferring only the bundle's TypeScript expectation when present.
// Both the exact first export and the stability of the actual result are checked.
const bundle = JSON.parse(readFileSync(resolve(__dirname, "../../../../../spec/auto-instrumentation/privacy-fixtures.json"), "utf8"));

interface Case {
  name: string;
  covers: string[];
  input: { site: string; path: string; value: unknown; siblings?: Record<string, unknown>; known_secrets?: string[] };
  expected: unknown;
  expected_by_language?: { go?: unknown; typescript?: unknown };
  override_reason?: string;
}

function expected(fixture: Case): unknown {
  const byLanguage = fixture.expected_by_language;
  return byLanguage && "typescript" in byLanguage ? byLanguage.typescript : fixture.expected;
}

function run(fixture: Case, value: unknown): unknown {
  const { path, siblings, known_secrets, site } = fixture.input;
  const hints = indexPrivacyHints(Object.entries(siblings ?? {}));
  return scrubValue(value, known_secrets ?? [], path, 0, false, undefined, hints, site !== "free_text_urls");
}

function failures(select: (covers: string[]) => boolean): { count: number; failed: string[] } {
  const cases = (bundle.cases as Case[]).filter(fixture => select(fixture.covers));
  const failed: string[] = [];
  for (const fixture of cases) {
    let ok = false;
    try {
      const first = run(fixture, fixture.input.value);
      ok = JSON.stringify(first) === JSON.stringify(expected(fixture))
        && JSON.stringify(run(fixture, first)) === JSON.stringify(first);
    } catch { ok = false; }
    if (!ok) failed.push(fixture.name);
  }
  return { count: cases.length, failed };
}

const GROUPS: [string, (covers: string[]) => boolean][] = [
  ["1 pair rule: every credential pair is replaced to the true end of its value", c => c.includes("credential-pair-rule")],
  ["2 whole-URL values: the pair rule skips only the spans the catalog replaced", c => c.includes("whole-url-pair-rule") || c.includes("omission-spans")],
  ["3 URL catalog: fragment, second '?', path segment and prose URL pairs", c => c.some(tag => ["url-fragment-pairs", "url-path-pairs", "url-query-boundaries", "url-apostrophes", "url-prefixed-prose", "credential-like-host"].includes(tag))],
  ["4 vocabulary: the shared credential words at every site", c => c.some(tag => tag.startsWith("vocabulary:"))],
  ["5 JSON quoted names: string, scalar and prose values in every quote spelling", c => c.includes("json-quoted-name-ruling") || c.includes("quoted-name-spellings")],
  ["6 map keys: keys take the export text rules, collisions keep one key", c => c.includes("map-keys")],
  ["7 depth: a name of more than max_depth components exports the placeholder", c => c.includes("name-path-budget")],
  ["8 bounds: a name past its window or a name after too many '?' is undecided", c => c.includes("bounded-names")],
  ["10 gaps: only up to 8 plain spaces form a readable name-to-separator gap", c => c.includes("pair-name-gaps") || c.includes("encoded-gaps")],
  ["11 path segments: every '=' and %3D in a URL path segment is read", c => c.includes("url-path-every-pair")],
  ["12 name read-back: a name that ends at a percent escape is decoded once", c => c.includes("encoded-name-read-back") || c.includes("escaped-name-decode")],
  ["13 --name and single-dash flags: gaps, line breaks and encoded controls", c => c.some(tag => tag.startsWith("dashes-") || tag === "single-dash-flags")],
  ["14 quoted names with '=' or %3D are pairs", c => c.includes("quoted-name-equals")],
  ["15 data URIs: a continuation line needs trailing base64 padding", c => c.includes("data-uri-continuation")],
  ["16 escaped separators: a JSON-escaped '=' or ':' in prose is a pair separator", c => c.includes("escaped-json-separator")],
];

describe("shared privacy spec v4, per rule group", () => {
  test.each(GROUPS)("%s", (_name, select) => {
    const { count, failed } = failures(select);
    expect(count).toBeGreaterThan(0);
    expect(failed).toEqual([]);
  });

  test("every bundle case passes with its applicable expectation", () => {
    const { count, failed } = failures(() => true);
    expect(count).toBe(bundle.cases.length);
    expect(failed).toEqual([]);
  });

  // Idempotence on its own, for every bundle case: export(export(x)) == export(x), reported apart from the exact-expectation check.
  test("every bundle case is idempotent: a second export changes nothing", () => {
    const cases = bundle.cases as Case[];
    const unstable: string[] = [];
    for (const fixture of cases) {
      try {
        const first = run(fixture, fixture.input.value);
        if (JSON.stringify(run(fixture, first)) !== JSON.stringify(first)) unstable.push(fixture.name);
      } catch { unstable.push(fixture.name); }
    }
    expect(cases.length).toBeGreaterThan(0);
    expect(unstable).toEqual([]);
  });
});

// use the same generated inputs at both sites, including in the BASE-floor checks below.
describe("escaped JSON separators at export", () => {
  const bs = "\\", R = "<redacted>", escaped = bs + '"';
  const eq = bs + "u003d", EQ = bs + "u003D", co = bs + "u003a", CO = bs + "u003A";
  const prefix = "pair-rule-escaped-sep-";
  const rows = (bundle.cases as Case[]).filter(f => f.name.startsWith(prefix));
  const prose = (value: unknown) => scrubValue(value, [], "", 0, false, undefined, indexPrivacyHints([]), false);
  const json = (value: unknown) => scrubValue({ message: value }, [], "", 0, false, undefined, indexPrivacyHints([]), true);

  test("the texts hold the escaped separators as typed: one backslash, then u003d, u003D, u003a or u003A", () => {
    expect([eq, EQ, co, CO].map(text => [text.length, text.charCodeAt(0)])).toEqual([[6, 92], [6, 92], [6, 92], [6, 92]]);
    expect(rows.filter(f => f.name.endsWith("-prose"))).toHaveLength(15);
    expect(rows.filter(f => f.name.endsWith("-json"))).toHaveLength(15);
  });

  test.each(rows)("$name: exact first export and idempotence", f => {
    const first = run(f, f.input.value);
    expect(first).toEqual(expected(f));
    expect(run(f, first)).toEqual(first);
    if (f.name.startsWith(prefix + "control-")) expect(first).toEqual(f.input.value);
    else { expect(JSON.stringify(f.input.value)).toContain("TAIL"); expect(JSON.stringify(f.expected)).not.toContain("TAIL"); }
  });

  test.each(rows.filter(f => f.name.endsWith("-prose")))("$name: exact first export at the free-text entry", f => {
    // Compare the entire export, including the decoded separator spelling and its placeholder.
    expect(scrubText(f.input.value as string)).toBe(expected(f));
  });

  // BASE textOwners/scrubJSON re-encodes a changed, closed piece. The literal pair
  // on the next read also takes the outside tail. Pin that fixed point at first emit.
  const equals = "cfg " + escaped + "password=" + R, colon = "log " + escaped + "note token:" + R;
  const name = "log " + escaped + "password" + escaped + eq, tail = '" TAILV';
  const fragment = "x " + escaped + "pre " + escaped + " token" + bs + eq;
  const doc = '{"m":"cfg ' + bs.repeat(3) + '"password=' + R;
  const floors: [string, string, string][] = [
    ["quoted-equals", equals + tail, equals],
    ["quoted-equals-upper", equals + tail, equals],
    ["quoted-colon", colon + tail, colon],
    ["quoted-colon-upper", colon + tail, colon],
    ["quoted-name", name + "TAILV then more", name + R],
    ["fragment", fragment + escaped + "TAILV end", fragment + R],
    ["json-in-json", doc + escaped + ' TAILV"}', doc + '"}'],
  ];
  test("only the seven decoder rows override the shared expectation, at both sites", () => {
    const overrides = rows.filter(row => row.expected_by_language !== undefined || row.override_reason !== undefined);
    const names = floors.flatMap(([label]) => [prefix + label + "-prose", prefix + label + "-json"]);
    expect(overrides.map(row => row.name).sort()).toEqual(names.sort());
    for (const row of overrides) {
      expect(Object.keys(row.expected_by_language ?? {}).sort()).toEqual(["go", "typescript"]);
      expect(row.override_reason).toBe("piece decoders rewrite escaped separators to literal ones");
    }
  });

  test.each(floors)("%s: both sites hide at least the fixed BASE spans", (label, base, clean) => {
    for (const site of ["-prose", "-json"]) {
      const f = rows.find(row => row.name === prefix + label + site);
      if (!f?.expected_by_language || !("typescript" in f.expected_by_language)) throw new Error("missing TypeScript expectation: " + label + site);
      const framed = site === "-json";
      expect(baseValue(f.input.value, [], f.input.path, 0, false, undefined, indexPrivacyHints([]), framed)).toEqual(framed ? { message: base } : base);
      const want = framed ? { message: clean } : clean;
      expect(expected(f)).toEqual(want);
      expect(run(f, want)).toEqual(want);
      expect(run(f, f.input.value)).toEqual(want);
    }
  });

  // The decoder rows Go already exports at the fixed point (its emit reads the decoded piece's literal separator; so does TypeScript's).
  // TypeScript's first export is byte-equal to Go's: both read the expectation from the generated bundle, never a copied string.
  const decoderRows = ["quoted-equals", "quoted-equals-upper", "quoted-colon", "quoted-colon-upper", "json-in-json"]
    .flatMap(label => [prefix + label + "-prose", prefix + label + "-json"]);
  test.each(decoderRows)("%s: the first export is byte-equal to Go's, and a second export changes nothing", name => {
    const f = rows.find(row => row.name === name);
    const byLanguage = f?.expected_by_language;
    if (!f || !byLanguage || !("go" in byLanguage) || !("typescript" in byLanguage)) throw new Error("missing language expectations: " + name);
    const first = run(f, f.input.value);
    expect(JSON.stringify(first)).toBe(JSON.stringify(byLanguage.go));
    expect(JSON.stringify(first)).toBe(JSON.stringify(byLanguage.typescript));
    expect(JSON.stringify(run(f, first))).toBe(JSON.stringify(first));
  });

  // The export is BASE with spans replaced by the placeholder only: every character the export shows BASE shows, in the same order, and
  // every placeholder BASE wrote lies inside a span the export replaced (the parts between the export's placeholders hold none).
  const leaf = (value: unknown): string => typeof value === "string" ? value : (value as { message: string }).message;
  const refines = (base: string, out: string): boolean => {
    const parts = out.split(R).map(part => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    return new RegExp("^" + parts.join("[\\s\\S]*?") + "$").test(base);
  };
  test.each(rows)("$name: the export hides at least what BASE hides", f => {
    const { path, siblings, known_secrets, site } = f.input;
    const base = baseValue(f.input.value, known_secrets ?? [], path, 0, false, undefined, indexPrivacyHints(Object.entries(siblings ?? {})), site !== "free_text_urls");
    const out = run(f, f.input.value);
    expect(typeof leaf(base)).toBe("string");
    expect(typeof leaf(out)).toBe("string");
    expect(refines(leaf(base), leaf(out))).toBe(true);
    if (!f.name.startsWith(prefix + "control-")) expect(leaf(out)).not.toContain("TAIL");
  });

  // The sweep reads the base pass's output, so every span the base pass hid stays hidden: here the base pass hides token's quoted value
  // to the end, and the sweep adds the value after the escaped '='.
  test("the sweep keeps every span the base pass hid", () => {
    const input = "log password" + eq + ' TAILA token="x, user=TAILB q" more';
    for (const out of [prose(input), scrubText(input), (json(input) as { message: string }).message]) {
      expect(typeof out).toBe("string");
      expect(out).not.toContain("TAIL");
      expect(out).not.toContain("user=");
    }
  });

  // A cut JSON text with an escaped pair keeps no part of its value: the cut-JSON decision (unreadableJSON) reads the base rule alone,
  // so it still makes the whole value the placeholder at a value site.
  test("a cut JSON text with an escaped credential pair keeps no part of its value", () => {
    const input = '{"note": "cfg ' + escaped + " token" + eq + escaped + "TAILSECRET" + escaped + " end";
    expect(JSON.stringify(prose(input))).not.toContain("TAILSECRET");
    expect(JSON.stringify(json(input))).not.toContain("TAILSECRET");
    expect(scrubText(input)).not.toContain("TAILSECRET");
  });
});

describe("escaped spellings at export", () => {
  const raw = String.raw, bs = "\\", R = "<redacted>", fable = "FABLE/123";
  const url = raw`go https:\/\/h.invalid\/p?`, component = raw`0\u002e`;
  // Literal runtime inputs independent of the generated bundle. An absent expected string means unchanged.
  const rows: [string, string, string?, string?][] = [
    ["mixed-escape", raw`pre "F\u0041BLE\/123" post`, `pre "${R}" post`, fable],
    ["backslash-quoted", raw`pre \"FABLE\/123\" post`, raw`pre \"${R}\" post`, fable],
    ["unicode-escape", raw`xF\u0041BLE/123y`, `x${R}y`, fable],
    ["surrogate-pair", raw`xFABLE\uD83D\uDE80123y`, `x${R}y`, "FABLE\u{1f680}123"],
    ["quote-backslash", raw`xFABLE\"\\123y`, `x${R}y`, 'FABLE"' + bs + "123"],
    ["public-escape-beside-hit", raw`"a\/b" F\u0041BLE\/123`, raw`"a\/b" ${R}`, fable],
    ["unpaired-high-surrogate", raw`x\uD83D\u0046ABLE\/123y`, raw`x\uD83D${R}y`, fable],
    ["unpaired-low-surrogate", raw`x\uDE80F\u0041BLE\/123y`, raw`x\uDE80${R}y`, fable],
    ["invalid-escape", raw`x\qF\u0041BLE\/123y`, raw`x\q${R}y`, fable],
    ["truncated-escape", raw`x${bs}u12F\u0041BLE\/123y`, raw`x${bs}u12${R}y`, fable],
    ["userinfo", raw`go https:\/\/user:pass@host/ now`, raw`go https:\/\/${R}@host/ now`],
    ["userinfo-escaped-colon-at", raw`go HTTPS:\/\/al\u003Apw\u0040h.invalid\/p now`, raw`go HTTPS:\/\/${R}\u0040h.invalid\/p now`],
    ["query-value", url + raw`s\u0076=demo&model=ok#f`, url + raw`s\u0076=${R}&model=ok#f`],
    ["control-double-escaped", raw`a FABLE\\/123 b F\\u0041BLE/123 c`, undefined, fable],
    ["control-case", raw`fABLE\/123 and F\u0061BLE\/123`, undefined, fable],
    ["control-double-escaped-url", raw`go https:\\/\\/user:pass@host/ now`],
    ["control-userinfo-name-only", raw`go https:\/\/name@h.invalid\/p now`],
    ["control-plain-backslashes", raw`C:\temp\new folder\q.txt and https:\/\/example.invalid\/docs?page=2`, undefined, fable],
    ["control-budget-at-max", url + component.repeat(31) + "field=demo now"],
    ["budget-over-max", url + component.repeat(32) + "field=demo now", R],
  ];
  for (const [label, text, clean = text, secret] of rows) {
    const secrets = secret ? [secret] : [];
    test(`escaped-spelling-${label}-prose`, () => {
      const first = scrubText(text, secrets);
      expect(first).toBe(clean);
      expect(scrubText(first, secrets)).toBe(first);
    });
    test(`escaped-spelling-${label}-json`, () => {
      const first = scrubValue({ message: text }, secrets);
      expect(first).toEqual(label === "budget-over-max" ? R : { message: clean });
      expect(JSON.stringify(scrubValue(first, secrets))).toBe(JSON.stringify(first));
    });
  }
  const key = raw`F\u0041BLE\/123 note`;
  test("escaped-spelling-map-key", () => {
    const first = scrubValue({ [key]: "keep", model: "keep" }, [fable]);
    expect(first).toEqual({ [R + " note"]: "keep", model: "keep" });
    expect(JSON.stringify(scrubValue(first, [fable]))).toBe(JSON.stringify(first));
  });
  test("a renamed key collides before its value can survive", () => {
    const first = scrubValue({ [key]: 1, [R + " note"]: 2 }, [fable]);
    expect(first).toEqual({ [R + " note"]: R });
    expect(scrubValue(first, [fable])).toEqual(first);
  });
  test("logical document edits preserve a sibling's escapes, numeric lexeme and whitespace", () => {
    const doc = raw`{ "n": 1.20e3, "msg": "F\\u0041BLE\\/123", "s":"a\/b" }`;
    const first = scrubValue(doc, [fable]);
    expect(first).toBe(doc.replace(raw`F\\u0041BLE\\/123`, R));
    expect(scrubValue(first, [fable])).toBe(first);
  });
  test("an escaped userinfo and a secret own their union; the next URL is independent", () => {
    const start = raw`https:\/\/`, input = start + raw`user:p\u0061ss@host/path ` + start + "u:p@next";
    const first = scrubText(input, ["pass@host"]);
    expect(first).toBe(start + R + "/path " + start + R + "@next");
    expect(scrubText(first, ["pass@host"])).toBe(first);
  });
  test("decoded URL edits keep percent spellings, MIME hints, second-question prefixes and empty values", () => {
    const query = url + raw`s%76=demo&mime_type=audio%2Fpcm&content=AQIDBA%3D%3D&q=page${bs}u003fsv=x&sv=#keep`;
    const want = url + raw`s%76=${R}&mime_type=audio%2Fpcm&content=<omitted: 8 base64 chars>&q=page${bs}u003fsv=${R}&sv=#keep`;
    expect(emitString(query)).toBe(want);
    expect(emitString(want)).toBe(want);
  });
  test("omission markers bound URL edits and secret coverage", () => {
    const marker = "<omitted: media>", input = url + raw`s\u0076=${bs}u0078${marker}&page=2`;
    const first = scrubText(input, ["x<omitted: medi"]);
    expect(first).toBe(url + raw`s\u0076=${R}${marker}&page=2`);
    expect(scrubText(first, ["x<omitted: medi"])).toBe(first);
  });
  test("every short control escape can be part of one exact secret", () => {
    const first = scrubText(raw`before ABC\b\f\n\r\tXYZ after`, ["ABC\b\f\n\r\tXYZ"]);
    expect(first).toBe(`before ${R} after`);
  });
  test("overlapping secrets form one run and a touching occurrence stays distinct", () => {
    const input = raw`ab${bs}u0063defghijab${bs}u0063defgh`, secrets = ["abcdefgh", "cdefghij"];
    const first = scrubText(input, secrets);
    expect(first).toBe(R + R);
    expect(scrubText(first, secrets)).toBe(first);
  });
  test("a raw mask beside an escaped spelling matches the shared reference", () => {
    const input = raw`pre F${bs}u0041BLE/1234 post`, secrets = [fable, "BLE/1234"], want = raw`pre F${bs}u0041${R} post`;
    expect(scrubText(input, secrets)).toBe(want);
    expect(scrubValue({ [input]: input }, secrets)).toEqual({ [want]: want });
    expect(scrubValue({ [want]: want }, secrets)).toEqual({ [want]: want });
  });
  test("public decoded prose is not passed to the credential pair or shape rules", () => {
    const input = raw`log pa${bs}u0073sword=public and ${bs}u0073k-` + "a".repeat(24);
    expect(emitString(input)).toBe(input);
  });
  test("the recognition pass spends the enclosing value's remaining text budget", () => {
    const text = raw`FABLE\/123`, budget = { nodes: 100, text: text.length + "message".length, seen: new WeakSet<object>() };
    expect(scrubValue({ message: text }, [fable], "", 0, false, budget)).toBe(R);
  });
  test("a new placeholder beside a piece close hides the tail on the first emit", () => {
    const first = emitString(raw`log \"token=F\u0041BLE\/123" tail, model=ok`, "value", undefined, [fable]);
    expect(first).toBe(raw`log \"token=${R}, model=ok`);
    expect(emitString(first, "value", undefined, [fable])).toBe(first);
  });
  test("escapes are read at bounded forward positions in 10,000 malformed regions", () => {
    const region = raw`https:\q F${bs}u12 z `, text = region.repeat(10_000);
    const exec = RegExp.prototype.exec;
    let last = -1, probes = 0, backward = false;
    const spy = jest.spyOn(RegExp.prototype, "exec").mockImplementation(function (this: RegExp, input: string) {
      if (input === text && this.sticky && input[this.lastIndex] === "\\") {
        probes++; backward ||= this.lastIndex <= last; last = this.lastIndex;
      }
      return exec.call(this, input);
    });
    let clean: string;
    try { clean = emitString(text, "value", undefined, [fable]); } finally { spy.mockRestore(); }
    expect(clean).toBe(text);
    expect(probes).toBe(20_000);
    expect(backward).toBe(false);
  });
});

describe("URL and data URI tokens end at the reference whitespace", () => {
  // U+0085 and U+001C-U+001F are whitespace in the shared reference (JS \s leaves them out), so a data URI after one is read.
  test.each(["\u0085", "\u001c", "\u001f"])("a data URI after %j is omitted", space => {
    expect(scrubValue(`?${space}data:,payload`)).toBe(`?${space}<omitted: data URI>`);
    expect(scrubText(`?${space}data:,payload`)).toBe(`?${space}<omitted: data URI>`);
  });
});

describe("9 performance: the pair rule and the URL catalog stay linear", () => {
  // 1.6M characters of adversarial input each: many '?', '=' and long names, in prose and in whole URL values.
  const N = 1_600_000;
  const fill = (unit: string, prefix = "") => (prefix + unit.repeat(Math.ceil(N / unit.length))).slice(0, N);
  const question = "?" + "n".repeat(120) + "?".repeat(9) + "token" + "=" + "v".repeat(40) + ",";
  const BOUND_MS = 10_000;
  const inputs: [string, string, boolean, string][] = [
    ["'?' marks and long names in prose", fill(question, "log "), false, "v".repeat(40)],
    ["'?' marks and long names in a whole URL value", fill(question, "https://example.invalid/p?" + "a=b&".repeat(10) + "q="), true, "v".repeat(40)],
    ["many short pairs in prose", fill("a=b,token=" + "w".repeat(12) + ","), false, "w".repeat(12)],
    ["names past their window before '='", fill("x".repeat(200) + "=" + "w".repeat(12) + " "), false, "w".repeat(12)],
    ["--name and line breaks", fill("--token\n" + "w".repeat(12) + " "), false, "w".repeat(12)],
    ["path segment and fragment pairs in a whole URL value", fill(";a=1;password=" + "w".repeat(12), "https://example.invalid/p"), true, "w".repeat(12)],
  ];
  // A text whose passes rewrite it is read again by the owner scan; past limits.max_text_chars in total that fails closed
  // with the text budget error (the export boundary keeps no part of the value), as before this rule.
  test.each(inputs)("%s: finishes under the bound and keeps no credential value", (_kind, input, framed, value) => {
    const started = process.hrtime.bigint();
    let clean: unknown, error: unknown;
    try { clean = framed ? scrubValue(input) : scrubText(input); } catch (caught) { error = caught; }
    const elapsed = Number(process.hrtime.bigint() - started) / 1e6;
    if (error !== undefined) expect(String(error)).toMatch(/Privacy text budget/);
    else { expect(typeof clean).toBe("string"); expect(clean as string).not.toContain(value); }
    expect(elapsed).toBeLessThan(BOUND_MS);
  });
});
