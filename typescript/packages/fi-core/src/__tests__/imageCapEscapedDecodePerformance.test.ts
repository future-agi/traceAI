import { beforeAll, describe, expect, it } from "@jest/globals";
import { capBase64Images } from "../trace/trace-config/imageCap";
import { REDACTED_VALUE as MARK } from "../trace/trace-config/constants";
import { bestCpuMs, calibrateReferencePassMs } from "./imageCapPerfHelper";

const MB = 1024 * 1024;
const SLASH = String.fromCharCode(92);
const fill = (unit: string) => unit.repeat(Math.floor((MB - 64) / unit.length));

// Budgets are calibrated against a 1 MB single-pass escape scan on the current
// runner (rather than a fixed wall/CPU millisecond constant) so results stay
// identical across runs while still failing on an extra pass or quadratic work.
const SHAPES: Array<[string, number, () => [string, string]]> = [
  ["dense simple escapes", 4.0, () => ["data:image" + SLASH + "/png;base64," + fill(SLASH + "/"), "[image-redacted]"]],
  ["dense Unicode escapes", 4.5, () => ["data:image" + SLASH + "u002Fpng;base64," + fill(SLASH + "u002f"), "[image-redacted]"]],
  ["mixed raw, Unicode, slash and CR/LF units", 8.0, () => ["data:image/png;base64," + fill(SLASH + "u0041B" + SLASH + "/" + SLASH + "r" + SLASH + "n") + "A", MARK]],
  ["ordinary escaped text", 2.4, () => {
    const raw = "ordinary " + fill(SLASH + "t" + SLASH + "u0078" + SLASH + "/") + " end";
    return [raw, raw];
  }],
  ["one escape before a long raw run", 5.5, () => ["data:image" + SLASH + "/png;base64," + "A".repeat(MB - 64), "[image-redacted]"]],
  ["declared JSON payload with dense escapes", 5.5, () => {
    const payload = fill(SLASH + "u0041");
    const raw = '{ "data":"' + payload + '","media_type":"image/png","note":"keep" }';
    return [raw, raw.replace(payload, MARK)];
  }],
];

describe("escaped decode allocation performance", () => {
  let referencePassMs = 0;

  beforeAll(() => {
    referencePassMs = calibrateReferencePassMs();
  });

  it.each(SHAPES)("%s, 1 MB", (_label, maxRatio, build) => {
    const [raw, expected] = build();
    let result: unknown;
    const elapsed = bestCpuMs(() => {
      result = capBase64Images(raw, 1000);
    });
    // A passthrough, whole-input shortcut or partial payload cannot satisfy these
    // output controls merely by beating the timer. Ordinary text must be retained.
    expect(result).toBe(expected);
    expect(elapsed / referencePassMs).toBeLessThan(maxRatio);
  });
});
