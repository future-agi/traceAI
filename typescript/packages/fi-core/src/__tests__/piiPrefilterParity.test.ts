import { expect, it } from "@jest/globals";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { generateTraceConfig } from "../trace/trace-config";
import { mask } from "../trace/trace-config/maskingRules";
import { redactPiiInString } from "../trace/trace-config/piiRedaction";
import { piecesKeptAgainstPrior } from "./helpers/priorPiiRedaction";

// Built at runtime so the source holds no literal in a provider key format.
const stripeTestShaped = (rest: string): string => ["sk", "test", rest].join("_");

const NO_BREAK_SPACE = String.fromCodePoint(0xa0);

// The snapshot below holds the expected output for the existing PII examples.
// Card rule: the whole run of digits joined by spaces, tabs or hyphens that holds
// a card number is one <CREDIT_CARD> token. The shared fixture rows are checked
// against their explicit expectations instead of a snapshot.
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

// Card runs are one token each: "0000 0000 0000 0000 0000" and
// "4111 1111 1111 1111 999" are "<CREDIT_CARD>", with no trailing group left. 13
// to 19 decimal digits joined by spaces or hyphens are a card here; with tabs or
// digits of other scripts they are one when they pass the Luhn checksum. Digits glued to an ASCII letter or underscore are not
// a card ("ref_<13-19 zeros>x" stays). A number joined to a card run by a dot,
// bracket or line break is covered by the card token. The SSN pass runs before
// the card step. The SSN, IPv4 and phone rules read ASCII digits.
it("gives the exact output for fixed numeric strings", () => {
  const cases: Array<[string, string]> = [
    ["555123456", "555123456"],
    ["٥٥٥١٢٣٤٥٦٧", "٥٥٥١٢٣٤٥٦٧"],
    ["５５５１２３４５６７", "５５５１２３４５６７"],
    ["𝟓𝟓𝟓𝟏𝟐𝟑𝟒𝟓𝟔𝟕", "𝟓𝟓𝟓𝟏𝟐𝟑𝟒𝟓𝟔𝟕"],
    ["(555)" + NO_BREAK_SPACE + "123.4567", "<PHONE_NUMBER>"],
    ["\\n5551234567", "\\n<PHONE_NUMBER>"],
    ["\\t5551234567", "\\t<PHONE_NUMBER>"],
    ["ñ5551234567", "ñ<PHONE_NUMBER>"],
    ["5551234567𝟠", "<PHONE_NUMBER>𝟠"],
    ["00000000000000000000 0000 0000 0000 0", "<CREDIT_CARD>"],
    ["0000 0000 0000 0000 0000", "<CREDIT_CARD>"],
    ["0000   -0000 0000-0", "<CREDIT_CARD>"],
    ["0000\t0000 0000 0", "<CREDIT_CARD>"],
    ["4111 1111 1111 1111 999", "<CREDIT_CARD>"],
    ["123-45-6789 0000 0000 0000 0", "<SSN> <CREDIT_CARD>"],
    ["123.12.12.12.3456789", "<IP_ADDRESS>.3456789"],
    ["5551234567@example.test", "<EMAIL_ADDRESS>"],
  ];
  for (const [input, expected] of cases) {
    expect([input, redactPiiInString(input)]).toEqual([input, expected]);
  }
});

const SCRIPTS = [0x30, 0x660, 0xff10, 0x1d7ce];

function seededValue(length: number, sample: number, next: (bound: number) => number): string {
  let value = "";
  for (let i = 0; i < length; i++) {
    if (i > 0 && (sample === 4 ? i % 4 === 0 : sample > 4 && next(4) === 0)) {
      value += sample === 4 ? " " : [" ", "-", ".", " - ", "\t", ")", NO_BREAK_SPACE][next(7)];
    }
    const script = sample < 4 ? sample : sample < 7 ? 0 : next(SCRIPTS.length);
    value += String.fromCodePoint(SCRIPTS[script] + (sample < 5 ? 0 : next(10)));
  }
  if (sample % 3 === 1) value = `before [${value}] after`;
  if (sample % 3 === 2) value = `ref_${value}x`;
  return value;
}

it("gives the exact output for strings of zeros in four scripts", () => {
  const unused = (): number => {
    throw new Error("strings of zeros draw no random numbers");
  };
  for (let length = 1; length <= 40; length++) {
    const card = length >= 13 && length <= 19;
    // Sample 0: ASCII zeros. 13 to 19 are a card; the last ten of any other
    // number are a phone number.
    const ascii = seededValue(length, 0, unused);
    expect([ascii, redactPiiInString(ascii)]).toEqual([
      ascii, card ? "<CREDIT_CARD>" : length < 10 ? ascii : "0".repeat(length - 10) + "<PHONE_NUMBER>",
    ]);
    // Sample 1: Arabic-Indic zeros in text.
    const arabic = seededValue(length, 1, unused);
    expect([arabic, redactPiiInString(arabic)]).toEqual([arabic, card ? "before [<CREDIT_CARD>] after" : arabic]);
    // Sample 2: full-width zeros glued to an identifier: never a card.
    const glued = seededValue(length, 2, unused);
    expect([glued, redactPiiInString(glued)]).toEqual([glued, glued]);
    // Sample 3: mathematical bold zeros.
    const bold = seededValue(length, 3, unused);
    expect([bold, redactPiiInString(bold)]).toEqual([bold, card ? "<CREDIT_CARD>" : bold]);
    // Sample 4: ASCII zeros in groups of four: from 13 digits on, one card run.
    const grouped = seededValue(length, 4, unused);
    expect([grouped, redactPiiInString(grouped)]).toEqual([
      grouped, length >= 13 ? "before [<CREDIT_CARD>] after" : grouped,
    ]);
  }
});

it("keeps no long numeric piece the prior scan replaced, on seeded numeric strings", () => {
  let state = 0x806cdf;
  const next = (bound: number) => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return Math.floor((state / 0x100000000) * bound);
  };
  for (let length = 1; length <= 40; length++) {
    for (let sample = 5; sample < 10; sample++) {
      const value = seededValue(length, sample, next);
      expect([value, piecesKeptAgainstPrior(value, redactPiiInString(value))]).toEqual([value, []]);
    }
  }
});
