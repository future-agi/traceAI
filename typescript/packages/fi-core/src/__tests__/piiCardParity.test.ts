import { expect, it } from "@jest/globals";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { generateTraceConfig } from "../trace/trace-config";
import { mask } from "../trace/trace-config/maskingRules";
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

it.each(cases)("the content scan alone gives the fixture output: $name", ({ key, input, expected }) => {
  // The image cap decides a row whose value changes with PII redaction off.
  if (mask({ config: generateTraceConfig({ piiRedaction: false }), key, value: input }) !== input) return;
  expect(redactPiiInString(input)).toBe(expected);
});

it.each([
  ["session.id", "4111111111111111", "<CREDIT_CARD>"],
  ["user.id", "jane@example.com", "<EMAIL_ADDRESS>"],
  ["gen_ai.conversation.id", "call 212-555-0199", "call <PHONE_NUMBER>"],
  ["metadata.session_id", "jane@example.com", "<EMAIL_ADDRESS>"],
])("scans correlation ID values like any other value: %s", (key, value, expected) => {
  expect(mask({ config: generateTraceConfig({ piiRedaction: true }), key, value })).toBe(expected);
});

// This SDK has always taken every 13 to 19 digit candidate as a card number,
// with no checksum or grouping check.
it.each([
  ["request 4111111111111112 failed", "request <CREDIT_CARD> failed"],
  ["ref 4111 1111 1111 1112 end", "ref <CREDIT_CARD> end"],
  ["1730572800000", "<CREDIT_CARD>"],
  ["acct 124111111111111111 ok", "acct <CREDIT_CARD> ok"],
])("takes every 13 to 19 digit candidate as a card: %s", (text, expected) => {
  expect(redactPiiInString(text)).toBe(expected);
});

// A phone number may start right after a letter or a digit, as it always has here.
it.each([
  ["25551234567", "2<PHONE_NUMBER>"],
  ["Phone5551234567", "Phone<PHONE_NUMBER>"],
])("keeps the phone rule: %s", (text, expected) => {
  expect(redactPiiInString(text)).toBe(expected);
});

// The same cases as python/tests/test_pii_redaction.py.
it.each([
  [["4111", "1111", "1111", "1111"]],
  [["3782", "822463", "10005"]],
  [["2", "4111", "1111", "1111", "1111", "9"]],
])("a tab joins card digit groups like a space: %j", (groups) => {
  expect(redactPiiInString("pay " + groups.join("\t") + " now")).toBe("pay <CREDIT_CARD> now");
  expect(redactPiiInString("pay " + groups.join(" ") + " now")).toBe("pay <CREDIT_CARD> now");
});

// The same cases as python/tests/test_pii_redaction.py.
it.each([
  ["ref_", "x"],
  ["id", "_v2"],
])("card digits inside a longer identifier stay intact: %s…%s", (before, after) => {
  const text = before + "4111111111111111" + after;
  expect(redactPiiInString(text)).toBe(text);
});

// The same cases as python/tests/test_pii_redaction.py.
it.each([
  "123.45.6789 4111111111111111",
  "212.555.0199 4111 1111 1111 1111",
  "10.0.0.1 4111 1111 1111 1111",
  "123.45.6789 12 4111 1111 1111 1111",
  "4111 1111 1111 1111 123.45.6789",
  "4111111111111111 212.555.0199",
  "4111111111111111 10.0.0.1",
  "4111 1111 1111 1111 12 10.0.0.1",
  "4111 1111 1111 1111 172.16.0.1",
  "4111 1111 1111 1111 3.0.0.1",
  "4111 1111 1111 1111 101.45.6789",
  "4111 1111 1111 1111 3.1.123.45-6789",
  "1.2.123.45.6789 4111 1111 1111 1111",
  "4111111111111111 3.5 4111111111111111",
  "4111111111111111 123 45.6789 4111 1111 1111 1111",
  "123\n45\n6789 4111111111111111",
  "１２３.４５.６７８９ 4111111111111111",
  "4111111111111111 １０.０.０.１",
])("a number joined to a card run is covered by the card token: %j", (text) => {
  // A dotted or line-broken SSN, phone or IPv4 address touching a card run could
  // be read by a later rule across the run's edge. The card token covers it too,
  // so no digit of the card or of the number stays readable.
  expect(redactPiiInString("see " + text + " now")).toBe("see <CREDIT_CARD> now");
});

// The same cases as python/tests/test_pii_redaction.py.
it.each([
  // Only number characters join: a letter, comma or colon ends the cover.
  ["4111111111111111, 3.5", "<CREDIT_CARD>, 3.5"],
  ["4111111111111111 x 3.5", "<CREDIT_CARD> x 3.5"],
  ["10:30 4111111111111111", "10:<CREDIT_CARD>"],
  // A phone's leading bracket or plus sign is covered with it.
  ["(212) 555 0199 4111111111111111", "<CREDIT_CARD>"],
  ["+1 555 123 4567 4111 1111 1111 1111", "<CREDIT_CARD>"],
  ["+1 (212) 555-0199 4111111111111111", "<CREDIT_CARD>"],
  ["+15551234567 4111111111111111", "<CREDIT_CARD>"],
  // A bracket or plus sign that starts no phone number stays.
  ["(4111111111111111)", "(<CREDIT_CARD>)"],
  ["+4111111111111111", "+<CREDIT_CARD>"],
  ["(555) 4111111111111111", "(<CREDIT_CARD>"],
  // Digits glued to a word are covered; the word is kept.
  ["ph555-123-4567 4111111111111111", "ph<CREDIT_CARD>"],
  ["id_555 123 4567 4111111111111111", "id_<CREDIT_CARD>"],
  ["4111 1111 1111 1111 12ab", "<CREDIT_CARD>ab"],
])("the number cover stops at text: %j", (text, expected) => {
  expect(redactPiiInString(text)).toBe(expected);
});

it("covers a long number chain beside a card in one pass", () => {
  const chain = "1234.".repeat(2000);
  expect(redactPiiInString("see " + chain + "5 4111111111111111 now")).toBe("see <CREDIT_CARD> now");
  expect(redactPiiInString("see 4111111111111111 5." + chain + "6 now")).toBe("see <CREDIT_CARD> now");
});

it.each([0x85, 0x1c, 0xfeff, 0x2028])("whitespace of either SDK joins a number to a card run: %d", (space) => {
  // U+0085 and U+001C are whitespace to Python only, U+FEFF to JavaScript only.
  const text = "123" + String.fromCharCode(space) + "45.6789 4111 1111 1111 1111";
  expect(redactPiiInString(text)).toBe("<CREDIT_CARD>");
});

// The same cases as python/tests/test_pii_redaction.py.
it.each([
  ["user4111111111111111@example.com", "<EMAIL_ADDRESS>"],
  ["4111 1111 1111 1111@x.com", "<EMAIL_ADDRESS>"],
  ["4111111111111111@example.com", "<EMAIL_ADDRESS>"],
  ["a.4111-1111-1111-1111@x.co", "<EMAIL_ADDRESS>"],
  ["john.4111111111111111@example.com", "<EMAIL_ADDRESS>"],
  ["contact 4111 1111 1111 1111@example.com", "contact <EMAIL_ADDRESS>"],
  ["ref_4111111111111111@mail.example.org today", "<EMAIL_ADDRESS> today"],
  // A card in a domain label: the token reads as the digits it replaced.
  ["a@4111111111111111.example.com", "<EMAIL_ADDRESS>"],
  ["mail a@b.4111-1111-1111-1111.example.org now", "mail <EMAIL_ADDRESS> now"],
])("a card in an email address redacts the whole address: %s", (text, expected) => {
  expect(redactPiiInString(text)).toBe(expected);
});

it("leaves card digits in an API key body to the API key rule", () => {
  const key = ["sk", "live", "4111111111111111abcdefghijklmnopqrst"].join("-"); // synthetic
  expect(redactPiiInString("key " + key)).toBe("key <API_KEY>");
});

// The same cases as python/tests/test_pii_redaction.py.
const API_KEY_BODIES = ["abcdefghijklmnopqrs1", "12345678901234567890"];
const JOINERS = ["\n", ".", " ", "-", "\t"];
it.each(API_KEY_BODIES.flatMap((body) => JOINERS.map((joiner) => [body, joiner])))(
  "the card token does not take the digits that end an API key: %j %j",
  (body, joiner) => {
    // The key body ends in digits right before a card run. The card token starts
    // after the key, so the API-key rule still replaces the whole key.
    const key = ["sk", "live", body].join("-"); // synthetic
    const text = "key " + key + joiner + "4111111111111111";
    expect(redactPiiInString(text)).toBe("key <API_KEY>" + joiner + "<CREDIT_CARD>");
  },
);

// JavaScript's word boundary holds between an ASCII digit and a non-ASCII digit,
// so the API-key rule matches a key that ends there. Python's does not; its
// twin in python/tests/test_pii_redaction.py expects its own output.
it.each(API_KEY_BODIES.flatMap((body) => JOINERS.map((joiner) => [body, joiner])))(
  "the card token starts after an API key that ends before a non-ASCII digit: %j %j",
  (body, joiner) => {
    const key = ["sk", "live", body].join("-"); // synthetic
    const text = "key " + key + String.fromCharCode(0x663) + joiner + "4111111111111111"; // ARABIC-INDIC DIGIT THREE
    // The whole key is replaced; the non-ASCII digit joins the card token.
    expect(redactPiiInString(text)).toBe("key <API_KEY><CREDIT_CARD>");
  },
);
