import { beforeAll, describe, expect, it } from "@jest/globals";
import { capBase64Images } from "../trace/trace-config/imageCap";
import { REDACTED_VALUE } from "../trace/trace-config/constants";
import { bestCpuMs, calibrateReferencePassMs } from "./imageCapPerfHelper";

const MB = 1024 * 1024;

function repeatTo(unit: string, size: number): string {
  return unit.repeat(Math.ceil(size / unit.length));
}

// Each shape's CPU budget is expressed as a multiple of a calibrated 1 MB
// single-pass scan on this runner, keeping the test deterministic across fast
// and slow CI hosts while still failing on an extra linear pass or quadratic
// regression.
const SHAPES: Array<[string, number, () => string]> = [
  ["many data URL headers", 5.5, () => repeatTo("data:image/png;base64,", MB - 64)],
  ["a data URL header with a long parameter run", 5.0, () => `data:image/${repeatTo(";a", MB - 64)}`],
  ["base64 text with a bad character at the end", 0.6, () => `${repeatTo("QUJD", MB - 64)}!`],
  ["deeply nested unparseable JSON", 2.0, () => repeatTo("[", MB)],
  ["a long JSON array of short strings", 4.0, () => `[${repeatTo('"a",', MB - 64)}"a"]`],
  ["many escaped slashes after a header", 4.5, () => `data:image\\/png;base64,${repeatTo("\\/", MB - 64)}`],
];

describe("the base64 image cap is linear in the value size", () => {
  let referencePassMs = 0;

  beforeAll(() => {
    referencePassMs = calibrateReferencePassMs();
  });

  it.each(SHAPES)("%s, 1 MB", (_name, maxRatio, build) => {
    const input = build();
    let result: unknown;
    const elapsed = bestCpuMs(() => {
      result = capBase64Images(input, 1000);
    });
    expect(typeof result).toBe("string");
    expect(elapsed / referencePassMs).toBeLessThan(maxRatio);
  });

  it("a 1 MB data URL is replaced whole", () => {
    expect(capBase64Images(`data:image/png;base64,${repeatTo("QUJD", MB - 64)}`, 1000)).toBe(REDACTED_VALUE);
  });
});
