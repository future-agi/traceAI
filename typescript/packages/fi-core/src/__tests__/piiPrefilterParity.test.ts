import { expect, it } from "@jest/globals";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { generateTraceConfig } from "../trace/trace-config";
import { mask } from "../trace/trace-config/maskingRules";
import { redactPiiInString } from "../trace/trace-config/piiRedaction";

// Built at runtime so the source holds no literal in a provider key format.
const stripeTestShaped = (rest: string): string => ["sk", "test", rest].join("_");

// The snapshots below hold the expected output of every pass. Card rule: the
// whole run of digits joined by spaces, tabs or hyphens that holds a card number is
// one <CREDIT_CARD> token. The shared fixture rows are checked against their
// explicit expectations instead of a snapshot.
const sharedCases: Array<{ name: string; key: string; input: string; expected: string }> = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../../spec/pii-redaction/card-and-ids.json"), "utf8"),
);

it("gives the shared fixture output for the card and identifier policy", () => {
  const on = generateTraceConfig({ piiRedaction: true });
  const off = generateTraceConfig({ piiRedaction: false });
  for (const { name, key, input, expected } of sharedCases) {
    expect([name, mask({ config: on, key, value: input })]).toEqual([name, expected]);
    // The content scan, quick check included, gives the same output for every row
    // the image cap leaves unchanged.
    if (mask({ config: off, key, value: input }) === input) {
      expect([name, redactPiiInString(input)]).toEqual([name, expected]);
    }
  }
});

it("preserves the baseline output for existing PII examples", () => {
  const phones = ["5551234567", "15551234567", "+15551234567", "(555)1234567", "1(555)1234567", "+1(555)1234567"];
  const inputs = [
    "Contact john@example.com for info", "From alice@test.org to bob@test.org",
    "SSN: 123-45-6789", "SSN: 123.45.6789", "SSN: 123 45 6789",
    "Card: 4111 1111 1111 1111", "Card: 4111-1111-1111-1111",
    "Call 555-123-4567 now", "Call +1 555-123-4567", "Call (555) 123-4567",
    "Server at 192.168.1.100 is down", `Key: ${["sk", "live", "ABCDEFGHIJKLMNOPQRSTuvwx"].join("-")}`, // synthetic
    `Key: ${["pk", "test", "ABCDEFGHIJKLMNOPQRSTuvwx"].join("_")}`, "Hello, this is a normal sentence.", // synthetic
    "Email john@acme.com, SSN 123-45-6789, IP 10.0.0.1", "a@b.com", "c@d.com", "e@f.com",
    "Email: test@example.com", "test@a.com", "no pii here", "192.168.1.1",
    "", "ordinary text", "0", "42", "123456", "123456789", "5551234567x", "5551234567_",
    "version 12.34.56", "count 1234", "test@example.test", "123-45-6789", "4111 1111 1111 1111",
    `${stripeTestShaped("ABCDEFGHIJKLMNOPQRSTUVWX")}`, ["pk", "live", "ABCDEFGHIJKLMNOPQRSTUVWX"].join("-"), "555-123-4567", // synthetic
    `123-45-6789@example.test | 123-45-6789 | 4111 1111 1111 1111 | 192.168.1.1 | ${stripeTestShaped("ABCDEFGHIJKLMNOPQRSTUVWX")} | 5551234567`,
    ...phones.flatMap((phone) => [phone, `call ${phone} now`, phone]),
  ];
  expect(inputs.map(redactPiiInString)).toMatchSnapshot();
  // Compare the growing numeric nonmatches without storing hundreds of KB of
  // repeated prefixes in a snapshot. Keep the complete output in the assertion.
  for (const repeats of [16, 1024, 8192]) {
    const prefix = "123456789 | ".repeat(repeats);
    expect(redactPiiInString(prefix + "5551234567 | ordinary")).toBe(prefix + "<PHONE_NUMBER> | ordinary");
    expect(redactPiiInString(prefix + "5551234567x")).toBe(prefix + "5551234567x");
  }
});

// Card runs in the seeded strings are one token each: "0000 0000 0000 0000 0000"
// and "4111 1111 1111 1111 999" are "<CREDIT_CARD>", with no trailing group left.
// Any 13 to 19 digits joined by spaces, tabs or hyphens are a card here. Digits
// glued to an ASCII letter or underscore are not a card ("ref_<13-19 zeros>x"
// stays). A number joined to a card run by a dot, bracket or line break is
// covered by the card token. The SSN, IPv4 and phone rules read ASCII digits.
it("preserves the baseline output for seeded numeric strings", () => {
  let state = 0x806cdf;
  const next = (bound: number) => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return Math.floor((state / 0x100000000) * bound);
  };
  const inputs = [
    "555123456", "٥٥٥١٢٣٤٥٦٧", "５５５１２３４５６７", "𝟓𝟓𝟓𝟏𝟐𝟑𝟒𝟓𝟔𝟕",
    "(555) 123.4567", "\\n5551234567", "\\t5551234567", "ñ5551234567", "5551234567𝟠",
    "00000000000000000000 0000 0000 0000 0", "0000 0000 0000 0000 0000",
    "0000   -0000 0000-0", "0000\t0000 0000 0", "4111 1111 1111 1111 999",
    "123-45-6789 0000 0000 0000 0", "123.12.12.12.3456789", "5551234567@example.test",
  ];
  const scripts = [0x30, 0x660, 0xff10, 0x1d7ce];
  for (let length = 1; length <= 40; length++) {
    for (let sample = 0; sample < 10; sample++) {
      let value = "";
      for (let i = 0; i < length; i++) {
        if (i > 0 && (sample === 4 ? i % 4 === 0 : sample > 4 && next(4) === 0)) {
          value += sample === 4 ? " " : [" ", "-", ".", " - ", "\t", ")", " "][next(7)];
        }
        const script = sample < 4 ? sample : sample < 7 ? 0 : next(scripts.length);
        value += String.fromCodePoint(scripts[script] + (sample < 5 ? 0 : next(10)));
      }
      if (sample % 3 === 1) value = `before [${value}] after`;
      if (sample % 3 === 2) value = `ref_${value}x`;
      inputs.push(value);
    }
  }
  expect(inputs.map(redactPiiInString)).toMatchSnapshot();
});
