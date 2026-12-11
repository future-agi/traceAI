import { expect, it } from "@jest/globals";
import { redactPiiInString } from "../trace/trace-config/piiRedaction";

// The content scan of earlier releases of this SDK, kept here unchanged as a
// reference: its admission check, its email scan and its patterns, in the same
// order. The current scan must never redact less: every character the earlier
// scan replaced lies inside a placeholder token of the current output.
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

const TOKEN = /<(?:CREDIT_CARD|EMAIL_ADDRESS|SSN|API_KEY|IP_ADDRESS|PHONE_NUMBER)>/;

/**
 * Whether `output`, the current scan of `input`, keeps none of the characters
 * marked in `replaced` as plain text. The input holds no angle bracket, so the
 * output is plain input text with placeholder tokens between, each token
 * standing for at least one input character. A token does not say which
 * characters it stands for, so the plain text pieces are placed in the input in
 * order, each at its leftmost place that holds no marked character and leaves
 * room for the tokens; the leftmost places leave the most room for the rest.
 */
function keepsNoneOf(input: string, output: string, replaced: boolean[]): boolean {
  const marked = [0];
  for (let i = 0; i < input.length; i++) marked.push(marked[i] + (replaced[i] ? 1 : 0));
  const clean = (start: number, length: number): boolean => marked[start + length] === marked[start];

  const pieces = output.split(TOKEN);
  const last = pieces.length - 1;
  if (last === 0) return output === input && clean(0, input.length);
  if (!input.startsWith(pieces[0]) || !clean(0, pieces[0].length)) return false;
  let end = pieces[0].length;
  for (let j = 1; j < last; j++) {
    let at = input.indexOf(pieces[j], end + 1);
    while (at !== -1 && !clean(at, pieces[j].length)) at = input.indexOf(pieces[j], at + 1);
    if (at === -1) return false;
    end = at + pieces[j].length;
  }
  const tail = input.length - pieces[last].length;
  return tail >= end + 1 && input.endsWith(pieces[last]) && clean(tail, pieces[last].length);
}

// Characters built from their code points.
const FULLWIDTH_ONE = String.fromCodePoint(0xff11);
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

it("the earlier scan as kept here gives its known output", () => {
  const key = ["sk", "live", "ABCDEFGHIJKLMNOPQRSTuvwx"].join("-"); // synthetic
  const cases: Array<[string, string]> = [
    ["Contact john@example.com for info", "Contact <EMAIL_ADDRESS> for info"],
    ["SSN: 123-45-6789", "SSN: <SSN>"],
    ["Card: 4111 1111 1111 1111", "Card: <CREDIT_CARD>"],
    ["Call +1 555-123-4567", "Call <PHONE_NUMBER>"],
    ["Server at 192.168.1.100 is down", "Server at <IP_ADDRESS> is down"],
    ["Key: " + key, "Key: <API_KEY>"],
    ["card 411111111111111" + FULLWIDTH_ONE + " today", "card <CREDIT_CARD>" + FULLWIDTH_ONE + " today"],
    ["ref_4111111111111111x", "ref_4111111111111111x"],
  ];
  for (const [input, expected] of cases) {
    expect(earlierRedact(input)).toBe(expected);
    expect(earlierScan(input).output).toBe(expected);
  }
});

it.each([
  ["card 411111111111111" + FULLWIDTH_ONE + " today", "card <CREDIT_CARD> today"],
  ["card 4111 1111 1111 111" + FULLWIDTH_ONE + " today", "card <CREDIT_CARD> today"],
])("a card whose last digit is of another script is one card: %j", (input, expected) => {
  expect(redactPiiInString(input)).toBe(expected);
  expect(keepsNoneOf(input, redactPiiInString(input), earlierScan(input).replaced)).toBe(true);
});

it("never redacts less than the earlier scan on a seeded corpus", () => {
  const corpus = [
    "card 411111111111111" + FULLWIDTH_ONE + " today",
    "card 4111 1111 1111 111" + FULLWIDTH_ONE + " today",
    ...seededCorpus(4000),
  ];
  const leaks: Array<{ input: string; output: string; earlier: string }> = [];
  let earlierHits = 0;
  for (const input of corpus) {
    // Every placeholder in an output is one the scan wrote.
    expect(/[<>]/.test(input)).toBe(false);
    const earlier = earlierScan(input);
    // The marking scan replaces exactly what the earlier scan did.
    expect(earlier.output).toBe(earlierRedact(input));
    if (earlier.replaced.includes(true)) earlierHits++;
    const output = redactPiiInString(input);
    if (!keepsNoneOf(input, output, earlier.replaced)) {
      leaks.push({ input, output, earlier: earlier.output });
    }
  }
  expect(leaks.slice(0, 20)).toEqual([]);
  // The corpus exercises the earlier patterns, not just ordinary text.
  expect(earlierHits).toBeGreaterThan(corpus.length / 4);
});
