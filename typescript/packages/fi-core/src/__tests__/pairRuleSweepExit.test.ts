import { describe, expect, test } from "@jest/globals";
import { indexPrivacyHints, exportAttribute as scrubAttribute, exportText as scrubText, exportValue as scrubValue, scrubValue as captureValue, emitString } from "../privacy-runtime";
import { textRule } from "../privacy-text-rule";

textRule.on = true; // These tests read texts with the credential pair rule.

// The escaped-separator sweep runs once on each final exported string, after every other step (finalSweep). The texts are built from a
// backslash constant and plain text; no escape sequence for u003d is typed anywhere.
const bs = "\\", R = "<redacted>", eq = bs + "u003d";
const prose = (value: unknown, secrets: string[] = []) => scrubValue(value, secrets, "", 0, false, undefined, indexPrivacyHints([]), false);
const note = (value: unknown, secrets: string[] = []) => scrubValue(value, secrets, "note");

test("capture preserves text longer than the SDK length limit", () => {
  const text = "Order for Bartholomew Fitzgerald shipped. cfg password" + eq + "q".repeat(1200);
  expect(text).toHaveLength(1260);
  expect(captureValue(text)).toBe(text);
  expect(emitString(text).length).toBeLessThan(1000);
});

test("a trailing BASE separator still runs its path-budget decision at end of input", () => {
  const value = "Order for Bartholomew Fitzgerald shipped. token=" + "0.".repeat(70) + "x=";
  expect(captureValue(value)).toBe(R);
  expect(note(value)).toBe(R);
  expect(scrubText(value)).toBe(R);
});

test("nested map collisions happen only on the emitted keys", () => {
  const key = "z".repeat(140) + eq;
  const value = [{ [key + "first"]: 1, [key + "second"]: 2 }];
  expect(captureValue(value)).toEqual(value);
  expect(prose(value)).toEqual([{ [key + R]: R }]);
});

test("marker-start and marker-cut values only scan to their bound", () => {
  const text = ("token" + eq + "<omitted ").repeat(10_000);
  const noRead = () => { throw new Error("marker-start read"); };
  expect(emitString(text, "value", noRead)).toBe(text);
  const markerDoc = JSON.stringify([text]);
  expect(emitString(markerDoc, "value", noRead)).toBe(markerDoc);
  let reads = 0;
  const one = (size: number) => { if (size !== 1) throw new Error(`unbounded scan: ${size}`); reads++; };
  expect(emitString(text.replace(/<omitted/g, "X<omitted"), "value", one)).toBe(text.replace(/<omitted/g, R + "<omitted"));
  const doc = JSON.stringify(Array(10_000).fill("token" + eq + "X"));
  expect(emitString(doc, "value", one)).toBe(doc.replace(/X/g, R));
  expect(reads).toBe(20_000);
});

describe("the sweep reads the final string only", () => {
  // The backslash after EXAMPLE marks a word boundary only in the raw JSON. Match the key ID before sweeping leaf b.
  test("an AWS key id next to a backslash in a JSON string stays hidden", () => {
    const value = '{"a": "AKIAIOSFODNN7EXAMPLE' + bs + 'u00e9", "b": "log password' + bs + eq + 'TAILV"}';
    const out = note(value);
    expect(typeof out).toBe("string");
    expect(out).not.toContain("AKIAIOSFODNN7EXAMPLE");
    expect(out).not.toContain("TAILV");
    expect(note(out)).toBe(out);
  });

  // Matching the original spelling includes the punctuation between the two members.
  test("a registered secret across two members stays hidden", () => {
    const secrets = ['SEC12345", "y": "RET67890'];
    const value = '{"b": "log password' + bs + eq + 'X", "x": "SEC12345", "y": "RET67890"}';
    const out = note(value, secrets);
    expect(typeof out).toBe("string");
    expect(out).not.toContain("SEC12345");
    expect(out).not.toContain("RET67890");
    expect(note(out, secrets)).toBe(out);
  });
});

describe("a placeholder is no stop and a marker is never written", () => {
  test("a value that starts with a placeholder is replaced, the placeholder with it", () => {
    const input = "log password" + eq + R + " tail";
    expect(prose(input)).toBe("log password" + eq + R);
    expect(scrubText(input)).toBe("log password" + eq + R);
    expect(prose(prose(input))).toBe(prose(input));
  });

  test("a value shape that writes the placeholder first leaves no tail", () => {
    const input = "log password" + eq + " sk-" + "a".repeat(24) + " SECRETTAIL more";
    for (const out of [prose(input), scrubText(input), (scrubValue({ message: input }) as { message: string }).message]) {
      expect(out).toBe("log password" + eq + " " + R);
    }
  });

  test("a value that runs into an omission marker stops before it", () => {
    const out = prose("log password" + eq + " abc data:,payload tail") as string;
    expect(out).toContain("<omitted: data URI>");
    expect(out).not.toContain("abc");
    expect(out).not.toContain("payload");
    expect(prose(out)).toBe(out);
  });

  test("a value that starts at an omission marker writes nothing", () => {
    const out = prose("log password" + eq + " data:,payload tail") as string;
    expect(out).toContain("<omitted: data URI>");
    expect(out).not.toContain("payload");
    expect(prose(out)).toBe(out);
  });
});

// A piece decoder writes a decoded piece back with a literal separator, the placeholder and the piece's close quote (escaped or not), then
// copies the text after it. Another walk reads that literal separator and its value runs on past the close quote. The emit sweep reads
// it at the first export, as the Go export does, so the first export is already the fixed point.
describe("a decoded piece's literal separator is read at emit", () => {
  const q = bs + '"';
  const equals = "cfg " + q + "password=" + R, colon = "log " + q + "note token:" + R;
  const doc = '{"m":"cfg ' + bs.repeat(3) + '"password=' + R;
  test.each([
    ["escaped open quote, literal '=', plain close quote", equals + '" TAILV', equals],
    ["escaped open quote, literal ':', plain close quote", colon + '" TAILV', colon],
    ["JSON in JSON: the value stops at its JSON string close", doc + q + ' TAILV"}', doc + '"}'],
    ["no backslash in the text: the value stops before the next pair", 'log "token=' + R + '" tail, model=keep', 'log "token=' + R + ", model=keep"],
  ])("%s: first emit == second emit", (_label, base, want) => {
    const first = emitString(base);
    expect(first).toBe(want);
    expect(emitString(first)).toBe(first);
    expect(emitString(first, "attribute")).toBe(first);
  });

  test("through the export entries, from the raw text with the escaped separator", () => {
    const input = "cfg " + q + "password" + eq + '" TAILV';
    for (const out of [scrubText(input), prose(input), (scrubValue({ message: input }) as { message: string }).message]) {
      expect(out).toBe(equals);
      expect(scrubText(out)).toBe(out);
      expect(prose(out)).toBe(out);
    }
  });

  test("a non-credential name, an object key and a map key are left as they are", () => {
    const control = 'log "model=' + R + '" outside';
    expect(emitString(control)).toBe(control);
    // A map key reads only the escaped separators.
    const key = 'log "token=' + R + '" tail';
    expect(emitString(key, "key")).toBe(key);
    expect(emitString(key + q, "key")).toBe(key + q);
    // A JSON object key that holds the shape is never written; the member value after it is, up to its JSON string close.
    const head = '[{"big":1e999,"token=' + R + q + ' key":"token:' + R;
    const out = emitString(head + q + ' tail"}]');
    expect(out).toBe(head + '"}]');
    expect(emitString(out)).toBe(out);
  });

  test("many decoded pieces with long backslash runs stay linear", () => {
    const n = 20_000;
    const text = ("token=" + R + bs.repeat(64) + '" ').repeat(n);
    const started = process.hrtime.bigint();
    const out = emitString(text);
    expect(Number(process.hrtime.bigint() - started) / 1e6).toBeLessThan(10_000);
    expect(out).toBe(("token=" + R + " ").repeat(n - 1) + "token=" + R);
    expect(emitString(out)).toBe(out);
  });
});

describe("a JSON document is swept as a document", () => {
  test("a separator in an object key writes nothing, and the output keeps its keys", () => {
    const value = '{"a":"x","password' + bs + eq + 'K":1}';
    const out = prose(value) as string;
    const parsed = JSON.parse(out);
    expect(Object.keys(parsed)).toEqual(["a", "password" + eq + "K"]);
    expect(prose(out)).toBe(out);
  });

  test("a value stops at the close of its JSON string, so the document stays valid JSON", () => {
    const value = '{"m":"log password' + bs + eq + 'TAILV","n":"keep"}';
    for (const out of [prose(value) as string, scrubText(value), scrubAttribute(value)]) {
      expect(out).not.toContain("TAILV");
      expect(JSON.parse(out)).toEqual({ m: "log password" + eq + R, n: "keep" });
    }
  });

  test("a quoted root attribute stays one JSON string", () => {
    const value = '"log password' + bs + eq + 'TAILV"';
    const out = scrubAttribute(value);
    expect(out).not.toContain("TAILV");
    expect(typeof JSON.parse(out)).toBe("string");
  });
});

// A count of the sweep's own work (emitString's inspect seam: 1 per main loop step, plus the characters its backslash runs, JSON string
// close scans and marker searches pass), not a timing. Each text is k regions with backslash runs of length L. Four times the regions and
// four times the run length each grow linear work at most four times, plus an eighth for the regions at the two ends of the text. A run
// read again from each of its backslashes grows sixteen times with 4L; a scan read again from each pair grows sixteen times with 4k.
describe("the sweep's work is linear in its text", () => {
  const work = (text: string): [number, string] => {
    let count = 0;
    const out = emitString(text, "value", undefined, [], undefined, characters => { count += characters; });
    return [count, out];
  };
  const families: [string, (k: number, L: number) => string, (text: string, out: string) => void][] = [
    ["escaped separators with no name before them", (k, L) => ("; " + bs.repeat(L) + "u003d").repeat(k),
      (text, out) => expect(out).toBe(text)],
    ["backslash runs that end in no separator", (k, L) => (bs.repeat(L) + "u003x ").repeat(k),
      (text, out) => expect(out).toBe(text)],
    ["one pair per JSON string, a marker at the end", (k, L) => JSON.stringify([...Array(k).fill("token" + bs.repeat(L) + "u003dX"), "<omitted"]),
      (text, out) => { expect(out).not.toBe(text); expect(out).not.toContain("X"); }],
    ["many pairs in one JSON string, each cut by a marker", (k, L) => JSON.stringify([("token" + bs.repeat(L) + "u003dX<omitted ").repeat(k)]),
      (text, out) => { expect(out).not.toBe(text); expect(out).not.toContain("X"); }],
    ["decoded pieces with long backslash runs", (k, L) => ("token=" + R + bs.repeat(L) + '" ').repeat(k),
      (text, out) => { expect(out).not.toBe(text); expect(out).not.toContain(bs); }],
  ];
  test.each(families)("%s", (_label, build, check) => {
    const k = 64, L = 32;
    const [small, out] = work(build(k, L));
    check(build(k, L), out);
    // Every family reports at least one whole run per region, so the run reads are counted, not only the main loop steps.
    expect(small).toBeGreaterThan(k * L);
    const [regions, regionsOut] = work(build(4 * k, L));
    check(build(4 * k, L), regionsOut);
    const [runs, runsOut] = work(build(k, 4 * L));
    check(build(k, 4 * L), runsOut);
    expect(regions).toBeLessThanOrEqual(4 * small + small / 8);
    expect(runs).toBeLessThanOrEqual(4 * small + small / 8);
    // Each larger text is swept whole: a sweep that returned early would count about as much as on the small text.
    expect(regions).toBeGreaterThanOrEqual(2 * small);
    expect(runs).toBeGreaterThanOrEqual(2 * small);
  });
});
