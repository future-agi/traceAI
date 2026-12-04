import { expect, it } from "@jest/globals";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { generateTraceConfig } from "../trace/trace-config";
import { mask } from "../trace/trace-config/maskingRules";

const cases: Array<{ name: string; key: string; input: string; expected: string }> = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../spec/pii-redaction/card-and-ids.json"), "utf8"),
);

it.each(cases)("matches the shared card and identifier policy: $name", ({ key, input, expected }) => {
  const config = generateTraceConfig({ piiRedaction: true });
  expect(mask({ config, key, value: input })).toBe(expected);
});
