import { expect, it } from "@jest/globals";
import { redactPiiInString } from "../trace/trace-config/piiRedaction";
import { isLongNumericPiece, occurrences, priorScan, replacedPieces } from "./helpers/priorPiiRedaction";

// The content scan of the earlier release of this SDK, kept here unchanged as a
// reference: its admission check, its email scan and its patterns, in the same
// order. A fixed table gives the exact output of both scans for each input. A
// second table gives the exact output of the current scan and of the prior scan
// (helpers/priorPiiRedaction.ts), the one this SDK used before its card step
// took whole digit runs. A seeded corpus checks that no long numeric piece the
// prior scan replaced occurs more often in the current output than in the prior
// scan's output, and that a piece the earlier scan replaced is held to the same
// rule except where the prior scan keeps it too.
const EARLIER_QUICK_CHECK = /[0-9]|(?:sk|pk)[-_](?:live|test|prod)[-_]/;

function isAsciiLetter(code: number): boolean {
  return (code >= 65 && code <= 90) || (code >= 97 && code <= 122);
}

function isAsciiWord(code: number): boolean {
  return isAsciiLetter(code) || (code >= 48 && code <= 57) || code === 95;
}

function isEmailLocal(code: number): boolean {
  return isAsciiWord(code) || code === 46 || code === 37 || code === 43 || code === 45;
}

function isEmailDomain(code: number): boolean {
  return isAsciiLetter(code) || (code >= 48 && code <= 57) || code === 46 || code === 45;
}

/** The earlier email scan, returning the ranges it replaced instead of the text. */
function earlierEmailRanges(text: string): Array<[number, number]> {
  const ranges: Array<[number, number]> = [];
  let copiedUntil = 0;
  let searchFrom = 0;
  for (;;) {
    const at = text.indexOf("@", searchFrom);
    if (at === -1) break;
    searchFrom = at + 1;

    let start = -1;
    for (let pos = at - 1; pos >= copiedUntil; pos--) {
      const code = text.charCodeAt(pos);
      if (!isEmailLocal(code)) break;
      if (isAsciiWord(code) !== isAsciiWord(text.charCodeAt(pos - 1))) {
        start = pos;
      }
    }
    if (start === -1) continue;

    let end = -1;
    let dot = -1;
    let letters = 0;
    for (let pos = at + 1; pos < text.length; pos++) {
      const code = text.charCodeAt(pos);
      if (!isEmailDomain(code)) break;
      if (code === 46) {
        dot = pos;
        letters = 0;
      } else if (isAsciiLetter(code) && dot > at + 1) {
        letters++;
        if (letters >= 2 && !isAsciiWord(text.charCodeAt(pos + 1))) {
          end = pos + 1;
        }
      } else {
        dot = -1;
        letters = 0;
      }
    }
    if (end === -1) continue;

    ranges.push([start, end]);
    copiedUntil = end;
    searchFrom = end;
  }
  return ranges;
}

const EARLIER_PATTERNS: Array<{ regex: RegExp; replacement: string }> = [
  {
    regex: /\b\d{3}[-.\s]\d{2}[-.\s]\d{4}\b/g,
    replacement: "<SSN>",
  },
  {
    regex: /\b(?:\d[ \-]*?){13,19}\b/g,
    replacement: "<CREDIT_CARD>",
  },
  {
    regex: /\b(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}\b/g,
    replacement: "<API_KEY>",
  },
  {
    regex:
      /\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b/g,
    replacement: "<IP_ADDRESS>",
  },
  {
    regex: /(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}\b/g,
    replacement: "<PHONE_NUMBER>",
  },
];

/** The earlier scan as plain string replacements, as it shipped. */
function earlierRedact(text: string): string {
  if (!text || (!text.includes("@") && !EARLIER_QUICK_CHECK.test(text))) {
    return text;
  }
  let result = "";
  let copied = 0;
  for (const [start, end] of earlierEmailRanges(text)) {
    result += text.slice(copied, start) + "<EMAIL_ADDRESS>";
    copied = end;
  }
  result += text.slice(copied);
  for (const { regex, replacement } of EARLIER_PATTERNS) {
    regex.lastIndex = 0;
    result = result.replace(regex, replacement);
  }
  return result;
}

/**
 * The earlier scan, also marking each input code unit it replaced. Every pass
 * reads the previous pass's output, so each code unit of the working text keeps
 * the input index it came from, or -1 inside a placeholder token.
 */
function earlierScan(input: string): { output: string; replaced: boolean[] } {
  const replaced = new Array<boolean>(input.length).fill(false);
  if (!input || (!input.includes("@") && !EARLIER_QUICK_CHECK.test(input))) {
    return { output: input, replaced };
  }
  let text = input;
  let source = Array.from({ length: input.length }, (_, index) => index);
  const replaceRanges = (ranges: Array<[number, number]>, token: string): void => {
    let nextText = "";
    const nextSource: number[] = [];
    let copied = 0;
    for (const [start, end] of ranges) {
      nextText += text.slice(copied, start) + token;
      for (let i = copied; i < start; i++) nextSource.push(source[i]);
      for (let i = start; i < end; i++) {
        if (source[i] >= 0) replaced[source[i]] = true;
      }
      for (let i = 0; i < token.length; i++) nextSource.push(-1);
      copied = end;
    }
    nextText += text.slice(copied);
    for (let i = copied; i < text.length; i++) nextSource.push(source[i]);
    text = nextText;
    source = nextSource;
  };
  replaceRanges(earlierEmailRanges(text), "<EMAIL_ADDRESS>");
  for (const { regex, replacement } of EARLIER_PATTERNS) {
    const ranges = Array.from(
      text.matchAll(regex),
      (match): [number, number] => [match.index!, match.index! + match[0].length],
    );
    replaceRanges(ranges, replacement);
  }
  return { output: text, replaced };
}

// Characters built from their code points.
const FULLWIDTH_ONE = String.fromCodePoint(0xff11);
const FULLWIDTH_FOUR = String.fromCodePoint(0xff14);
const ARABIC_INDIC_ONE = String.fromCodePoint(0x661);
const MATH_BOLD_ONE = String.fromCodePoint(0x1d7cf);
const MATH_BOLD_FOUR = String.fromCodePoint(0x1d7d2);
const NO_BREAK_SPACE = String.fromCodePoint(0xa0);
const THIN_SPACE = String.fromCodePoint(0x2009);
// ASCII, Arabic-Indic, Devanagari, full-width and mathematical bold digit zeros.
const DIGIT_ZEROS = [0x30, 0x30, 0x30, 0x660, 0x966, 0xff10, 0x1d7ce];

function seededCorpus(count: number): string[] {
  let state = 0x5eed1;
  const next = (bound: number): number => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return Math.floor((state / 0x100000000) * bound);
  };
  const pick = <T>(items: readonly T[]): T => items[next(items.length)];

  const digits = (length: number, mixed: boolean): string => {
    const zero = pick(DIGIT_ZEROS);
    let value = "";
    for (let i = 0; i < length; i++) value += String.fromCodePoint((mixed ? pick(DIGIT_ZEROS) : zero) + next(10));
    return value;
  };
  const asciiDigits = (length: number): string => {
    let value = "";
    for (let i = 0; i < length; i++) value += String.fromCharCode(0x30 + next(10));
    return value;
  };
  const grouped = (): string => {
    const total = 12 + next(9);
    const separator = pick([" ", "-", "\t", NO_BREAK_SPACE, THIN_SPACE, " - ", ""]);
    const groups: string[] = [];
    for (let size = 0; size < total; ) {
      const group = Math.min(1 + next(5), total - size);
      groups.push(next(4) === 0 ? digits(group, true) : asciiDigits(group));
      size += group;
    }
    return groups.join(separator);
  };
  // A synthetic value in the API key shape, built here so the source holds none.
  const key = (): string => {
    const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
    let body = "";
    const letters = next(3) === 0 ? 0 : 4 + next(20);
    for (let i = 0; i < letters; i++) body += alphabet[next(alphabet.length)];
    body += asciiDigits(next(3) === 0 ? 20 + next(4) : next(8));
    return [pick(["sk", "pk"]), pick(["live", "test", "prod"]), body].join(pick(["-", "_"]));
  };
  const pieces: Array<() => string> = [
    () => digits(1 + next(20), next(3) === 0),
    grouped,
    grouped,
    () => pick(["4111 1111 1111 1111", "4111111111111111", "4111-1111-1111-1111", "3782 822463 10005"]),
    // A card whose last digit is of another script.
    () => "411111111111111" + String.fromCodePoint(pick(DIGIT_ZEROS) + 1),
    () => "4111 1111 1111 111" + String.fromCodePoint(pick(DIGIT_ZEROS) + 1),
    () => asciiDigits(12 + next(9)) + digits(1 + next(3), true),
    () => pick(["555-123-4567", "(212) 555-0199", "+1 555 123 4567", "5551234567", "212.555.0199"]),
    () => pick(["123-45-6789", "123.45.6789", "123 45 6789"]),
    () => pick(["192.168.1.100", "10.0.0.1", "172.16.0.1"]),
    () => pick(["jane", "a.b+c", "user_1", asciiDigits(4 + next(14))]) + "@" + pick(["example.com", "mail.example.org", "x.co"]),
    key,
    () => pick(["card", "ref_", "id", "x", "pay", "Phone", "acct", "ok", "caf" + String.fromCodePoint(0xe9)]),
  ];
  // Joins between pieces: nothing, spaces of several kinds, a tab, hyphens, a
  // dot, a line break, JSON escapes (a backslash and a letter), punctuation and
  // ASCII word characters.
  const joins = [
    "", " ", " ", "\t", NO_BREAK_SPACE, THIN_SPACE, "-", " - ", ".", "\n",
    "\\n", "\\t", "\\r", ", ", ": ", "(", ")", "+", "_", "x", "@",
  ];

  const corpus: string[] = [];
  for (let n = 0; n < count; n++) {
    let value = pick(["", "", " ", "\\n", "(", "+"]);
    const parts = 1 + next(6);
    for (let i = 0; i < parts; i++) value += (i > 0 ? pick(joins) : "") + pick(pieces)();
    if (next(4) === 0) value += pick(joins);
    // A quarter of the values in their serialized JSON form.
    if (next(4) === 0) value = JSON.stringify(value).slice(1, -1);
    corpus.push(value);
  }
  return corpus;
}

/** The ASCII `digits` written as Arabic-Indic digits. */
function arabicIndic(digits: string): string {
  return Array.from(digits, (digit) => String.fromCodePoint(0x660 + Number(digit))).join("");
}

// Synthetic values in credential shapes, built here so the source holds none.
const SYNTHETIC_KEY = ["sk", "live", "ABCDEFGHIJKLMNOPQRSTuvwx"].join("-");
const LEGACY_KEY = "sk" + "-" + "abcdefghijklmnopqrst";
const CLOUD_KEY = "AKIA" + "ABCDEFGHIJKLMNOP";
const CHAT_TOKEN = "xox" + "b-" + "abcdefghij";
const CHAT_TOKEN_DIGITS = "xox" + "b-" + "1234567890";
const ROUTER_KEY = "sk-or" + "-v1-" + "abcdefghijklmnop";
const BEARER = "Bear" + "er " + "abcdefghijklmnop";
const LONG_BODY_KEY = "sk" + "_live_" + "a".repeat(257);

interface Fixture {
  name: string;
  input: string;
  /** The exact output of the current scan. */
  headExpected: string;
  /** The exact output of the earlier scan kept above. */
  earlierExpected: string;
  /** Why the two outputs differ; given only when they do. */
  reason?: string;
}

const FIXTURES: Fixture[] = [
  {
    name: "an email directly followed by an SSN",
    input: "alice@example.com.123-45-6789",
    headExpected: "<EMAIL_ADDRESS>.<SSN>",
    earlierExpected: "<EMAIL_ADDRESS>.<SSN>",
  },
  {
    name: "a card whose last digit is full-width",
    input: "card 411111111111111" + FULLWIDTH_ONE + " today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card <CREDIT_CARD>" + FULLWIDTH_ONE + " today",
    reason: "the earlier card pattern reads ASCII digits only, so it leaves the last digit beside the token",
  },
  {
    name: "a 4-4-4-4 grouped card whose last digit is full-width",
    input: "card 4111 1111 1111 111" + FULLWIDTH_ONE + " today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card <CREDIT_CARD>" + FULLWIDTH_ONE + " today",
    reason: "the earlier card pattern reads ASCII digits only, so it leaves the last digit beside the token",
  },
  {
    name: "a card whose first digit is full-width",
    input: "card " + FULLWIDTH_FOUR + "111111111111111 today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card " + FULLWIDTH_FOUR + "<CREDIT_CARD> today",
    reason: "the earlier card pattern reads ASCII digits only, so it leaves the first digit beside the token",
  },
  {
    name: "a card with a full-width digit inside",
    input: "card 41111111" + FULLWIDTH_ONE + "1111111 today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card 41111111" + FULLWIDTH_ONE + "1111111 today",
    reason: "the full-width digit splits the ASCII digits into runs of 8 and 7, too short for any earlier pattern",
  },
  {
    name: "a card whose last digit is Arabic-Indic",
    input: "card 411111111111111" + ARABIC_INDIC_ONE + " today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card <CREDIT_CARD>" + ARABIC_INDIC_ONE + " today",
    reason: "the earlier card pattern reads ASCII digits only, so it leaves the last digit beside the token",
  },
  {
    name: "a card written in Arabic-Indic digits",
    input: "card " + arabicIndic("4111111111111111") + " today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card " + arabicIndic("4111111111111111") + " today",
    reason: "the earlier admission check needs an ASCII digit, so the earlier scan returns the text as it is",
  },
  {
    name: "a card whose first digit is mathematical bold",
    input: "card " + MATH_BOLD_FOUR + "111111111111111 today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card " + MATH_BOLD_FOUR + "<CREDIT_CARD> today",
    reason: "the earlier card pattern reads ASCII digits only, so it leaves the first digit beside the token",
  },
  {
    name: "a card whose last digit is mathematical bold",
    input: "card 411111111111111" + MATH_BOLD_ONE + " today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card <CREDIT_CARD>" + MATH_BOLD_ONE + " today",
    reason: "the earlier card pattern reads ASCII digits only, so it leaves the last digit beside the token",
  },
  {
    name: "a card grouped with tabs",
    input: "card 4111\t1111\t1111\t1111 today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card 4111\t1111\t1111\t1111 today",
    reason: "the earlier card pattern joins groups with spaces and hyphens only, and no earlier phone fits 4-digit groups",
  },
  {
    name: "a card grouped with no-break spaces",
    input: "card " + ["4111", "1111", "1111", "1111"].join(NO_BREAK_SPACE) + " today",
    headExpected: "card <CREDIT_CARD> today",
    earlierExpected: "card " + ["4111", "1111", "1111", "1111"].join(NO_BREAK_SPACE) + " today",
    reason: "the earlier card pattern joins groups with spaces and hyphens only, and no earlier phone fits 4-digit groups",
  },
  {
    name: "a card after a JSON escape written as text",
    input: "note\\n4111111111111111 today",
    headExpected: "note\\n<CREDIT_CARD> today",
    earlierExpected: "note\\n41111<PHONE_NUMBER> today",
    reason: "the earlier card pattern needs a word boundary before the digits, and its phone pattern takes only the last 11 digits",
  },
  {
    name: "a card and a phone joined by a space",
    input: "pay 4111111111111111 555-123-4567",
    headExpected: "pay <CREDIT_CARD>",
    earlierExpected: "pay <CREDIT_CARD> <PHONE_NUMBER>",
    reason: "the current card token covers the whole digit run joined to the card by spaces and hyphens, phone included",
  },
  {
    name: "a card and a phone separated by a comma",
    input: "pay 4111111111111111, 555-123-4567",
    headExpected: "pay <CREDIT_CARD>, <PHONE_NUMBER>",
    earlierExpected: "pay <CREDIT_CARD>, <PHONE_NUMBER>",
  },
  {
    name: "a 4-4-4-4 grouped card",
    input: "Card: 4111 1111 1111 1111",
    headExpected: "Card: <CREDIT_CARD>",
    earlierExpected: "Card: <CREDIT_CARD>",
  },
  {
    name: "an SSN",
    input: "SSN: 123-45-6789",
    headExpected: "SSN: <SSN>",
    earlierExpected: "SSN: <SSN>",
  },
  {
    name: "an IPv4 address",
    input: "Server at 192.168.1.100 is down",
    headExpected: "Server at <IP_ADDRESS> is down",
    earlierExpected: "Server at <IP_ADDRESS> is down",
  },
  {
    name: "a phone number",
    input: "Call +1 555-123-4567",
    headExpected: "Call <PHONE_NUMBER>",
    earlierExpected: "Call <PHONE_NUMBER>",
  },
  {
    name: "an email with digits",
    input: "mail bob42@example.com now",
    headExpected: "mail <EMAIL_ADDRESS> now",
    earlierExpected: "mail <EMAIL_ADDRESS> now",
  },
  {
    name: "an email",
    input: "Contact john@example.com for info",
    headExpected: "Contact <EMAIL_ADDRESS> for info",
    earlierExpected: "Contact <EMAIL_ADDRESS> for info",
  },
  {
    name: "an API key",
    input: "Key: " + SYNTHETIC_KEY,
    headExpected: "Key: <API_KEY>",
    earlierExpected: "Key: <API_KEY>",
  },
  {
    name: "card digits inside an ASCII identifier",
    input: "ref_4111111111111111x",
    headExpected: "ref_4111111111111111x",
    earlierExpected: "ref_4111111111111111x",
  },
  {
    name: "a plain sentence",
    input: "The meeting is on Monday.",
    headExpected: "The meeting is on Monday.",
    earlierExpected: "The meeting is on Monday.",
  },
];

for (const row of FIXTURES) {
  it(`gives the exact output of both scans for ${row.name}`, () => {
    expect(redactPiiInString(row.input)).toBe(row.headExpected);
    expect(earlierRedact(row.input)).toBe(row.earlierExpected);
    expect(earlierScan(row.input).output).toBe(row.earlierExpected);
    // A reason is given exactly when the two outputs differ.
    expect(row.reason !== undefined).toBe(row.headExpected !== row.earlierExpected);
  });
}

interface PriorFixture {
  name: string;
  input: string;
  /** The exact output of the current scan. */
  headExpected: string;
  /** The exact output of the prior scan. */
  priorExpected: string;
  /** Why the two outputs differ; given only when they do. */
  reason?: string;
}

// Rows whose two outputs are equal pin inputs where the current scan hides at
// least what the prior scan hides.
const PRIOR_FIXTURES: PriorFixture[] = [
  {
    name: "an address whose top-level domain starts a cloud key",
    input: "user@example." + CLOUD_KEY,
    headExpected: "<EMAIL_ADDRESS>",
    priorExpected: "<EMAIL_ADDRESS>",
  },
  {
    name: "an address whose top-level domain starts a chat token",
    input: "user@example." + CHAT_TOKEN_DIGITS,
    headExpected: "<EMAIL_ADDRESS>-<PHONE_NUMBER>",
    priorExpected: "<EMAIL_ADDRESS>-<PHONE_NUMBER>",
  },
  {
    name: "a chat token body running into an SSN",
    input: CHAT_TOKEN + "-123 45 6789",
    headExpected: "<API_KEY> 45 6789",
    priorExpected: "<API_KEY> 45 6789",
  },
  {
    name: "a bearer token running into a phone",
    input: BEARER + "-555 123 4567",
    headExpected: "Bearer <API_KEY> 123 4567",
    priorExpected: "Bearer <API_KEY> 123 4567",
  },
  {
    name: "a router key running into an IPv4 address",
    input: ROUTER_KEY + "-10.0.0.1",
    headExpected: "<API_KEY>.0.0.1",
    priorExpected: "<API_KEY>.0.0.1",
  },
  {
    name: "a key body over the length bound",
    input: "key " + LONG_BODY_KEY,
    headExpected: "key " + LONG_BODY_KEY,
    priorExpected: "key " + LONG_BODY_KEY,
  },
  {
    name: "a spaced SSN before an at-sign and a key",
    input: "ssn 123 45 6789@" + LEGACY_KEY,
    headExpected: "ssn <SSN>@<API_KEY>",
    priorExpected: "ssn <SSN>@<API_KEY>",
  },
  {
    name: "a spaced phone before an at-sign and a key",
    input: "call 555 123 4567@" + LEGACY_KEY,
    headExpected: "call <PHONE_NUMBER>@<API_KEY>",
    priorExpected: "call <PHONE_NUMBER>@<API_KEY>",
  },
  {
    name: "an address ending in a key, then another address",
    input: "a@b." + LEGACY_KEY + "@d.com",
    headExpected: "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
    priorExpected: "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
  },
  {
    name: "an address ending in a chat token, then another address",
    input: "a@b." + CHAT_TOKEN + "@d.com",
    headExpected: "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
    priorExpected: "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
  },
  {
    name: "a chat token after an at-sign, then an address",
    input: "a@" + CHAT_TOKEN + "@d.com",
    headExpected: "a@<EMAIL_ADDRESS>",
    priorExpected: "a@<EMAIL_ADDRESS>",
  },
  {
    name: "card token text between two addresses",
    input: "a@b.com<CREDIT_CARD>x.co@d.com",
    headExpected: "<EMAIL_ADDRESS><CREDIT_CARD><EMAIL_ADDRESS>",
    priorExpected: "<EMAIL_ADDRESS><CREDIT_CARD><EMAIL_ADDRESS>",
  },
  {
    name: "a phone after dotted numbers glued to a word",
    input: "INV123.456.1800 555 0199",
    headExpected: "INV123.456.<PHONE_NUMBER>",
    priorExpected: "INV123.456.<PHONE_NUMBER>",
  },
  {
    name: "a number that fails the card checksum",
    input: "request 4111111111111112 failed",
    headExpected: "request 4111111111111112 failed",
    priorExpected: "request 4111111111111112 failed",
  },
  {
    name: "a card followed by more digit groups",
    input: "pay 4111 1111 1111 1111 1111 1111 now",
    headExpected: "pay <CREDIT_CARD> now",
    priorExpected: "pay <CREDIT_CARD> 1111 1111 now",
    reason: "the card token covers the whole digit run that holds the card; the prior card rule left the trailing groups",
  },
  {
    name: "a card after a short number",
    input: "pay 12 4111 1111 1111 1111 now",
    headExpected: "pay <CREDIT_CARD> now",
    priorExpected: "pay 12 <CREDIT_CARD> now",
    reason: "the card token covers the whole digit run that holds the card; the prior card rule left the short number",
  },
  {
    name: "a card and a phone joined by a space",
    input: "4111 1111 1111 1111 212-555-0199",
    headExpected: "<CREDIT_CARD>",
    priorExpected: "<CREDIT_CARD> <PHONE_NUMBER>",
    reason: "the card token covers the whole digit run joined to the card, phone included",
  },
  {
    name: "a card grouped with tabs",
    input: "card 4111\t1111\t1111\t1111 today",
    headExpected: "card <CREDIT_CARD> today",
    priorExpected: "card 4111\t1111\t1111\t1111 today",
    reason: "the prior card rule joins groups with spaces and hyphens only",
  },
  {
    name: "a card written in Arabic-Indic digits",
    input: "card " + arabicIndic("4111111111111111") + " today",
    headExpected: "card <CREDIT_CARD> today",
    priorExpected: "card " + arabicIndic("4111111111111111") + " today",
    reason: "the prior admission check needs an ASCII digit, so the prior scan returns the text as it is",
  },
];

for (const row of PRIOR_FIXTURES) {
  it(`gives the exact output of the current and the prior scan for ${row.name}`, () => {
    expect(redactPiiInString(row.input)).toBe(row.headExpected);
    const prior = priorScan(row.input);
    expect(prior.output).toBe(row.priorExpected);
    // A reason is given exactly when the two outputs differ.
    expect(row.reason !== undefined).toBe(row.headExpected !== row.priorExpected);
    // Nothing the prior scan replaced is readable in the output.
    const kept = replacedPieces(row.input, prior.replaced).filter(
      (piece) => occurrences(row.headExpected, piece) > occurrences(row.priorExpected, piece),
    );
    expect(kept).toEqual([]);
  });
}

it("keeps no long numeric piece the prior or earlier scan replaced, on a seeded corpus", () => {
  // A piece can also stand elsewhere in the input where neither scan replaces
  // it, so a piece counts as kept only when the current output holds more
  // occurrences of it than a reference scan's own output does. A piece the
  // earlier scan replaced may stay only where the prior scan keeps it too.
  const leaks: Array<{ input: string; output: string; piece: string }> = [];
  for (const input of seededCorpus(4000)) {
    const output = redactPiiInString(input);
    const earlier = earlierScan(input);
    const prior = priorScan(input);
    for (const piece of replacedPieces(input, prior.replaced)) {
      if (isLongNumericPiece(piece) && occurrences(output, piece) > occurrences(prior.output, piece)) {
        leaks.push({ input, output, piece });
      }
    }
    for (const piece of replacedPieces(input, earlier.replaced)) {
      if (
        isLongNumericPiece(piece) &&
        occurrences(output, piece) > Math.max(occurrences(earlier.output, piece), occurrences(prior.output, piece))
      ) {
        leaks.push({ input, output, piece });
      }
    }
  }
  expect(leaks.slice(0, 20)).toEqual([]);
});
