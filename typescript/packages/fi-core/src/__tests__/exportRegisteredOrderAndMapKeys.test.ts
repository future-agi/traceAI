import { describe, expect, test } from "@jest/globals";
import { exportText, exportValue } from "../privacy-runtime";

describe("registered values with escaped spellings and colliding map keys", () => {
  test.each([
    [
      "escaped quote inside second registered value adjacent to first",
      "cfg K7Q2X9WMapi_key=SEC\\\"RET99 next",
      ["K7Q2X9WMapi_k", "ey=SEC\"RET99"],
      "cfg <redacted><redacted> next",
    ],
    [
      "escaped quote spanning a trailing pair in second registered value",
      "cfg K7Q2X9WMapi_key=SEC\\\"RET99 model=QRST99 next",
      ["K7Q2X9WMapi_k", "ey=SEC\"RET99 model=QRST99"],
      "cfg <redacted><redacted> next",
    ],
    [
      "escaped quote in second registered value starting inside first pair value",
      "cfg K7Q2X9WMapi_key=TAILV7, model=Q\\\"RST99",
      ["K7Q2X9WMapi_key", "V7, model=Q\"RST99"],
      "cfg <redacted>=TAIL<redacted>",
    ],
  ])("%s matches the reference export", (_label, input, secrets, expected) => {
    const out = exportText(input, secrets);
    expect(out).toBe(expected);
    expect(exportText(out, secrets)).toBe(out);
  });

  test("map keys that export to the same text merge and replace the value", () => {
    const input = {
      "K7Q2X9WMapi_key=v": "first",
      "Q7Q2X9WMmodel=v": "second",
    };
    const secrets = ["K7Q2X9WMapi_key", "Q7Q2X9WMmodel"];
    const out = exportValue(input, secrets);
    expect(out).toEqual({ "<redacted>=v": "<redacted>" });
    expect(exportValue(out, secrets)).toEqual(out);
  });
});
