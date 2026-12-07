import { expect, it } from "@jest/globals";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { generateTraceConfig } from "../trace/trace-config";
import { isPiiExemptKey, mask } from "../trace/trace-config/maskingRules";
import { redactPiiInString } from "../trace/trace-config/piiRedaction";

// The same fixture drives python/tests/test_pii_redaction.py, so both SDKs give
// the same output for every row.
const cases: Array<{ name: string; key: string; input: string; expected: string }> = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../spec/pii-redaction/card-and-ids.json"), "utf8"),
);

it.each(cases)("matches the shared card and identifier policy: $name", ({ key, input, expected }) => {
  const config = generateTraceConfig({ piiRedaction: true });
  expect(mask({ config, key, value: input })).toBe(expected);
});

it.each(cases)("exempts by key, not by matcher: $name", ({ key, input, expected }) => {
  // The image cap decides a row whose value changes with PII redaction off.
  if (mask({ config: generateTraceConfig({ piiRedaction: false }), key, value: input }) !== input) return;
  if (isPiiExemptKey(key)) {
    // The same value under any other key is redacted: only the key is exempt.
    expect(expected).toBe(input);
    expect(redactPiiInString(input)).toContain("<CREDIT_CARD>");
  } else {
    // The content scan alone gives the fixture output for every scanned key.
    expect(redactPiiInString(input)).toBe(expected);
  }
});
