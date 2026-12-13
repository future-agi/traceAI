import { expect, test } from "@jest/globals";
import { emitBudget, emitValue, exportValue, scrubValue } from "../privacy-runtime";

// Final emit reads a span's attribute map on one view of what projection left (emitAttributes: emitValue on emitBudget). The
// escaped-spelling pass is charged only for the logical strings that hold a backslash and that it reads; a JSON document that
// projection accepted is not charged again as a whole, nor per value. The allowances below stand for what projection left for the
// span: a span cannot carry a 12000-value document through discovery's inspection ledger, so the tests supply them.

const pub = String.raw`FABLE\/124`; // an escaped public value: one logical string with a backslash, no registered secret
const nodeHeavy = JSON.stringify({ pad: Array<number>(12000).fill(0), message: pub });
const textHeavy = JSON.stringify({ note: "ordinary words ".repeat(20000), message: pub });

test("two large escaped JSON attributes that projection accepts both export unchanged from one final emit allowance", () => {
  // Projection accepts each document as it stands.
  expect(scrubValue(nodeHeavy, [], "first")).toBe(nodeHeavy);
  expect(scrubValue(textHeavy, [], "second")).toBe(textHeavy);
  // Fewer nodes than the first document has values, and text for the long document alone, not for both.
  const budget = emitBudget(textHeavy.length, 1000), text = budget.text;
  const unchanged = new Set<string>();
  const attrs = { first: nodeHeavy, second: textHeavy };
  expect(emitValue(attrs, unchanged, [], budget)).toEqual(attrs);
  expect([...unchanged].sort()).toEqual(["first", "second"]);
  // Only the two escaped strings were read and charged.
  expect(text - budget.text).toBe(2 * pub.length);
  expect(budget.nodes).toBe(1000);
}, 30000);

test("projection and final emit on one catalog budget keep both documents", () => {
  const attrs = { first: nodeHeavy, second: textHeavy };
  expect(exportValue(attrs)).toEqual(attrs);
}, 30000);

test("an escaped string the allowance cannot read redacts only the attribute that holds it", () => {
  const longEscaped = JSON.stringify({ note: "ordinary words ".repeat(2000) + pub });
  expect(scrubValue(longEscaped, [], "second")).toBe(longEscaped);
  const unchanged = new Set<string>();
  const out = emitValue({ first: nodeHeavy, second: longEscaped, third: "kept" }, unchanged, [], emitBudget(1000, 0));
  expect(out).toEqual({ first: nodeHeavy, second: "<redacted>", third: "kept" });
  expect([...unchanged].sort()).toEqual(["first", "third"]);
}, 30000);
