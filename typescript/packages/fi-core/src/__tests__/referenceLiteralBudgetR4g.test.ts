import { describe, expect, test } from "@jest/globals";
import { scrubValue } from "../privacy-runtime";
import { textRule } from "../privacy-text-rule";

textRule.on = true; // These tests read texts with the credential pair rule.

// A JSON string literal that holds a JSON text and is read as the string it encodes: the read of that JSON text is bounded by a node
// budget of its own, and the literal is charged to the value's budget as one string, as the reference charges it. So a sibling of the
// literal is read with the same budget whatever the order of the two, and a JSON text too large for a value of its own is read on the
// literal's escaped bytes, with no run of the secret readable.
const secret = "31415926";
const numbers = (length: number, from: number) => Array.from({ length }, (_, i) => from + i);
const holding = (length: number) => { const list = numbers(length, 1000); list[5] = 31415926; return list; };

describe("the read of a JSON text held by a JSON string literal has a node budget of its own", () => {
  const literal = JSON.stringify(JSON.stringify(holding(9000)));
  const sibling = numbers(9000, 0);
  test.each([["literal first", { a: literal, b: sibling }], ["sibling first", { b: sibling, a: literal }]])("%s", (_order, value) => {
    const out = scrubValue(value, [secret]) as { a: string; b: number[] };
    expect(out.a).not.toContain(secret);
    const inner = JSON.parse(JSON.parse(out.a));
    expect(inner).toHaveLength(9000);
    expect(inner[5]).toBe("<redacted>");
    expect(inner[6]).toBe(1006);
    expect(out.b).toEqual(sibling);
  });

  test("a JSON text past the node limit is read on the literal's escaped bytes", () => {
    const out = scrubValue(JSON.stringify(JSON.stringify(holding(17000))), [secret]) as string;
    expect(out).not.toContain(secret);
    const text = JSON.parse(out);
    expect(typeof text).toBe("string");
    expect(text.startsWith("[1000,1001,1002,1003,1004,<redacted>,1006,")).toBe(true);
  });

  test("a literal whose JSON text holds the secret only in a string reads as that JSON text with the string replaced", () => {
    const text = '{"a": "caf\\u00e9 sekret123", "b": 1}';
    const out = scrubValue(JSON.stringify(text), ["sekret123"]) as string;
    expect(out).not.toContain("sekret123");
    expect(JSON.parse(JSON.parse(out))).toEqual({ a: "café <redacted>", b: 1 });
  });

  test("forty literals in one text, each holding a JSON text of 500 numbers, are each read as the JSON text they hold", () => {
    const literal = JSON.stringify(JSON.stringify({ n: 31415926, a: Array(500).fill(7) }));
    const out = scrubValue(Array(40).fill("w " + literal).join(" "), [secret]) as string;
    expect(out).not.toContain(secret);
    const parts = out.split("w ").slice(1).map(part => part.trim());
    expect(parts).toHaveLength(40);
    for (const part of parts) expect(JSON.parse(JSON.parse(part))).toEqual({ n: "<redacted>", a: Array(500).fill(7) });
  });
});

// The runs of the known secrets that decide whether a JSON string's quote goes with its placeholder are read again when the array of
// secrets holds other secrets than when they were last read.
test("an array of secrets changed in place between two calls is read with the secrets it holds", () => {
  const text = 'k "a\\nBCDEFGHI PQRSTUVWXYZ" QRS1 end';
  const secrets = ["nBCDEFGHI", 'PQRSTUVWXYZ"', "zzzzzzzzzz"];
  // The outputs are not fixed here: each call reads the secrets the array holds at that call (the same output as a fresh copy of the
  // array), the two arrays read differently, and neither output shows four code points of a registered value, as written or with its
  // escapes read.
  const runsShown = (output: string, registered: readonly string[]) => registered.flatMap(value => {
    const points = Array.from(value), runs: string[] = [];
    const read = output.replace(/\\(["\\/])/g, "$1");
    for (let i = 0; i + 4 <= points.length; i++) { const run = points.slice(i, i + 4).join(""); if (output.includes(run) || read.includes(run)) runs.push(run); }
    return runs;
  });
  const before = scrubValue(text, [...secrets]);
  expect(scrubValue(text, secrets)).toBe(before);
  expect(runsShown(before, secrets)).toEqual([]);
  secrets[2] = 'XYZ" QRS1';
  // The changed array is read before any other array, so a read kept from its earlier secrets would be returned here.
  const mutated = scrubValue(text, secrets);
  const after = scrubValue(text, [...secrets]);
  expect(mutated).toBe(after);
  expect(after).not.toBe(before);
  expect(runsShown(after, secrets)).toEqual([]);
});

test("an array of secrets changed in place is rechecked for JSON documents with NaN or Infinity", () => {
  const doc = '{"score": NaN, "note": "SYNTHETIC_SECRET_VALUE_99"}';
  const secrets = ["OTHER_SECRET_VALUE_00"];
  expect(scrubValue(doc, secrets)).toBe(doc);
  secrets[0] = "SYNTHETIC_SECRET_VALUE_99";
  const mutated = scrubValue(doc, secrets);
  const fresh = scrubValue(doc, [...secrets]);
  expect(mutated).toBe(fresh);
  expect(mutated).toBe("<redacted>");
});
