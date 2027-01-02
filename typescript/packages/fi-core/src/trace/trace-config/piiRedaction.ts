/**
 * PII Redaction — lightweight scanning for common PII patterns.
 *
 * Replaces detected PII with <ENTITY_TYPE> tokens (e.g., <EMAIL_ADDRESS>).
 * Zero external dependencies.
 */

// ---------------------------------------------------------------------------
// Conservative admission, not a second copy of the redaction grammars. Every
// SSN/card/IP/phone match contains an ASCII digit; every key has this fixed prefix.
// Email's at-sign is checked separately below. False positives only trigger the
// retained scans; fixed-size alternatives keep this admission pass linear.
// ---------------------------------------------------------------------------
const SECRET_QUICK_CHECK = /(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}|sk-[A-Za-z0-9]{20}|gh[pousr]_[A-Za-z0-9]{20}|github_pat_[A-Za-z0-9_]{20}|xox[abprs]-[A-Za-z0-9-]{10}|AIza[0-9A-Za-z_-]{35}|(?:gsk_|xai-|r8_|tgp_v1_|pa-|hf_|fw_|csk-|pplx-)[A-Za-z0-9_-]{22}|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,4096}\.|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----/;
const QUICK_CHECK = /[0-9]|(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}|sk-[A-Za-z0-9]{20}|gh[pousr]_[A-Za-z0-9]{20}|github_pat_[A-Za-z0-9_]{20}|xox[abprs]-[A-Za-z0-9-]{10}|AIza[0-9A-Za-z_-]{35}|(?:gsk_|xai-|r8_|tgp_v1_|pa-|hf_|fw_|csk-|pplx-)[A-Za-z0-9_-]{22}|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,4096}\.|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----/;
// The card step reads card digits of every script, so a decimal digit of any
// script also admits the text.
const ASCII_DIGIT_QUICK_CHECK = /[0-9]/;
const DECIMAL = String.raw`\p{Nd}`;
const DECIMAL_QUICK_CHECK = new RegExp(DECIMAL, "u");
const SECRET_REPLACEMENTS = new Set(["<API_KEY>", "Bearer <API_KEY>", "<PRIVATE_KEY>", "<JWT>"]);
/** What the key patterns and the credential catalog write where a key stood. */
export const KEY_MARK = /(?:Bearer )?<API_KEY>|"?<redacted>"?/g;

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

/**
 * Match the legacy email grammar without retrying an unbounded regex at each
 * word boundary. At-signs delimit both local and domain character runs: each
 * code unit participates in at most one backward local scan and one forward
 * domain scan. Boundary checks are constant work, and output slices are disjoint.
 */
function redactEmailAddresses(text: string): string {
  const parts: string[] = [];
  let copiedUntil = 0;
  let searchFrom = 0;
  for (;;) {
    const at = text.indexOf("@", searchFrom);
    if (at === -1) break;
    searchFrom = at + 1;

    // Earliest original ASCII word boundary in this local run. The preceding
    // code unit may belong to a prior match; do not use the replacement token's
    // boundary or allow a new match to consume any of the prior match itself.
    let start = -1;
    for (let pos = at - 1; pos >= copiedUntil; pos--) {
      const code = text.charCodeAt(pos);
      if (!isEmailLocal(code)) break;
      if (isAsciiWord(code) !== isAsciiWord(text.charCodeAt(pos - 1))) {
        start = pos;
      }
    }
    if (start === -1) continue;

    // The greedy domain chooses the rightmost dot admitting a two-or-more ASCII
    // letter suffix and a word boundary. Remember every acceptable end while
    // traversing the domain once, including an earlier end if a later TLD fails.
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

    parts.push(text.slice(copiedUntil, start), "<EMAIL_ADDRESS>");
    copiedUntil = end;
    // A scanned but unmatched domain suffix can be the next email's local part.
    searchFrom = end;
  }
  if (copiedUntil === 0) return text;
  parts.push(text.slice(copiedUntil));
  return parts.join("");
}

// ---------------------------------------------------------------------------
// Remaining PII patterns — email is handled first, then this order is preserved.
// ---------------------------------------------------------------------------
// Model provider keys: Groq, xAI, Replicate, Together, Voyage, Hugging Face, Fireworks,
// Cerebras and Perplexity. The prefixes are short and also start ordinary names, links and
// file paths, so each key needs its full length, no further key character after it, and a
// mix of characters that words do not have. Python keeps the same rules in pii_redaction.py.
const KEY_CHAR = "[A-Za-z0-9_-]";
const MIXED_KEY =
  `(?=${KEY_CHAR}{0,79}[A-Z])(?=${KEY_CHAR}{0,79}[a-z])` +
  `(?=${KEY_CHAR}{0,77}[A-Za-z][0-9][A-Za-z])`;
const MODEL_PROVIDER_KEY = [
  `gsk_${MIXED_KEY}[A-Za-z0-9]{52}`,
  `xai-${MIXED_KEY}${KEY_CHAR}{80}`,
  `r8_${MIXED_KEY}${KEY_CHAR}{37}`,
  `tgp_v1_${MIXED_KEY}${KEY_CHAR}{43}`,
  // The "pa" of a link such as lancaster-pa-... is never the start of a key.
  `(?<![/.\\-])pa-${MIXED_KEY}${KEY_CHAR}{43}`,
  // AutoModelForSequenceClassification also has 34 letters; a key has neighbouring capitals.
  "hf_(?=[A-Za-z0-9]{0,32}[A-Z]{2})(?=[A-Za-z0-9]{0,33}[a-z])[A-Za-z0-9]{34}",
  "fw_(?=[A-Za-z]{0,23}[0-9])(?=[A-Z0-9]{0,23}[a-z])" +
    "(?=[A-Za-z0-9]{0,22}(?:[A-Z]{2}|[0-9][a-z]))(?=[a-z0-9]{0,23}[A-Z])(?:[A-Za-z0-9]{24}|[A-Za-z0-9]{22})",
  "(?:csk-|pplx-)(?=[A-Z0-9]{0,59}[a-z])(?=[A-Za-z]{0,59}[0-9])[A-Za-z0-9]{48,60}",
].join("|");
const KEY_START = String.raw`(?:(?<!\w)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))`;

const SECRET_PATTERNS: Array<{ regex: RegExp; replacement: string }> = [
  {
    regex:
      /-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\s\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----|(?:(?<!\w)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))(?:(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,256}|sk-or-v\d+-[A-Za-z0-9_-]{16,256}|sk-(?:proj|svcacct|ant)-[A-Za-z0-9_-]{20,256}|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{20,256}|sk-[A-Za-z0-9]{20,256}|gh[pousr]_[A-Za-z0-9]{36,256}|github_pat_[A-Za-z0-9_]{20,256}|xox[abprs]-[A-Za-z0-9-]{10,256}|AIza[0-9A-Za-z_-]{35}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048})(?:\b|$|(?=[\\'"\s,}\].)]))/g,
    replacement: "<API_KEY>",
  },
  {
    regex: new RegExp(`${KEY_START}(?:${MODEL_PROVIDER_KEY})(?!${KEY_CHAR})`, "g"),
    replacement: "<API_KEY>",
  },
  {
    regex:
      /(?:(?<!\w)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16,2048}(?:\b|$|(?=[\\'"\s,}\].)]))/g,
    replacement: "Bearer <API_KEY>",
  },
];

// Credentials/API keys run BEFORE SSN/credit-card/IP/phone so multi-segment
// tokens with numeric runs (e.g. Slack xoxb-...) redact cleanly as <API_KEY>.
const PII_PATTERNS: Array<{ regex: RegExp; replacement: string }> = [
  ...SECRET_PATTERNS,
  {
    regex: /(?:(?<!\w)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))\d{3}[-.\s]\d{2}[-.\s]\d{4}\b/g,
    replacement: "<SSN>",
  },
  {
    regex: /\b(?:\d[ \-]*?){13,19}\b/g,
    replacement: "<CREDIT_CARD>",
  },
  {
    regex:
      /(?:(?<!\w)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b/g,
    replacement: "<IP_ADDRESS>",
  },
  {
    // The first form has no left edge: it also covers the last ten digits of a
    // number written with its country code and no plus sign, such as a chat user id.
    regex:
      /(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}\b|(?:(?<!\w)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))\+[1-9](?:(?:[ \t\-.]\(?|\)[ \t\-.]?|\()?\d){7,14}\b/g,
    replacement: "<PHONE_NUMBER>",
  },
];

// The scan runs for every attribute key. Python leaves session, user and conversation
// identifiers out of it (pii_redaction.key_carries_free_text).

// ---------------------------------------------------------------------------
// The card step: the run pass (redactCreditCards) replaces the whole digit run
// around each number that passes the card checksum. The card pattern in
// PII_PATTERNS then replaces every other number that is long enough for a card,
// whatever its checksum: a mistyped card and an account number are private too.
// Python replaces checksum-valid numbers only.
//
// Card digit groups are joined by a hyphen, a tab or a space: the ASCII space or
// one of the Unicode space separators (category Zs: no-break, figure, narrow
// no-break, ideographic and the other typographic spaces). A line break ends a
// digit run. Python keeps the same code points in pii_redaction.py.
// ---------------------------------------------------------------------------
const CARD_SPACE_CODE_POINTS = [
  0x0009, 0x0020, 0x00a0, 0x1680,
  ...Array.from({ length: 11 }, (_, i) => 0x2000 + i), // U+2000..U+200A
  0x202f, 0x205f, 0x3000,
];
// The run pass replaces each card run with this token.
const CREDIT_CARD = "<CREDIT_CARD>";
const CARD_SEPARATOR = `[${String.fromCodePoint(...CARD_SPACE_CODE_POINTS)}\\-]`;
const CARD_SEPARATOR_RUN = new RegExp(`${CARD_SEPARATOR}+`, "u");
const CARD_GROUP_SEPARATOR = new RegExp(`${CARD_SEPARATOR}+(?=${DECIMAL})`, "gu");

// A card number starts and ends at the edge of a digit group that is not part
// of a longer ASCII identifier: never right after or right before an ASCII
// letter or underscore, and never right after or right before another decimal
// digit, ASCII or not, as in Python. A run of decimal digits is therefore never
// split between an ASCII and a non-ASCII digit: the card check always reads the
// whole run. A JSON escape (a backslash and n, t or r in serialized text) before
// the digits also starts a card.
const CARD_START = String.raw`(?:(?<![A-Za-z0-9_])(?<!\p{Nd})(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))`;
const CARD_END = String.raw`(?![A-Za-z0-9_])(?!\p{Nd})`;

// Card candidates of the run pass, not confirmed cards. Prefer a complete 17–19
// digit grouped card before the generic candidate can end at the fourth group.
const FOUR_GROUPS = `${DECIMAL}{4}(?:${CARD_SEPARATOR}${DECIMAL}{4}){3}`;
const CARD_CANDIDATE = new RegExp(
  `${CARD_START}(?:${FOUR_GROUPS}${CARD_SEPARATOR}${DECIMAL}{1,3}${CARD_END}` +
    `|(?:${DECIMAL}${CARD_SEPARATOR}*?){13,19}${CARD_END})`,
  "gu",
);

// A maximal run of decimal digit groups joined by card group separators. Its
// edges match the ASCII-only word boundary of the card pattern in PII_PATTERNS so
// every run covers any match of it beside a non-ASCII digit; CARD_CANDIDATE
// keeps the stricter \p{Nd} edges. A separate regex object from CARD_CANDIDATE:
// each keeps its own forward cursor.
const RUN_START = String.raw`(?:(?<![A-Za-z0-9_])(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))`;
const RUN_END = String.raw`(?![A-Za-z0-9_])`;
const DIGIT_RUN = new RegExp(`${RUN_START}${DECIMAL}+(?:${CARD_SEPARATOR}+${DECIMAL}+)*${RUN_END}`, "gu");

// The characters the IPv4 and phone passes after the card step can read between
// the digits of one number: whitespace (every character that either
// JavaScript's or Python's \s matches), a dot, a hyphen and brackets. A plus
// sign can only start a number. Every one is a single UTF-16 code unit. Python
// keeps the same code points in pii_redaction.py.
const NUMBER_SPACE_CODE_POINTS = [
  0x0009, 0x000a, 0x000b, 0x000c, 0x000d, 0x001c, 0x001d, 0x001e, 0x001f, 0x0020,
  0x0085, 0x00a0, 0x1680,
  ...Array.from({ length: 11 }, (_, i) => 0x2000 + i), // U+2000..U+200A
  0x2028, 0x2029, 0x202f, 0x205f, 0x3000, 0xfeff,
];
const NUMBER_JOINER_CODES = new Set([...NUMBER_SPACE_CODE_POINTS, 0x2e, 0x2d, 0x28, 0x29]);
const PLUS = 0x2b;
const OPEN_BRACKET = 0x28;
const DECIMAL_AT = new RegExp(DECIMAL, "uy");
const DECIMAL_CODE_POINT = new RegExp(`^${DECIMAL}$`, "u");

// A telephone number, from its optional '+1' and '(' to its last digit, with no
// left edge, at a fixed index: the run pass uses it to tell whether a '(' or '+'
// right before a card token starts a telephone number (see cardTokenStart).
// Python keeps the same rule.
const PHONE_AT = /(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}\b/y;

/** Whether a decimal digit starts at `index`, a code point start. */
function isDecimalAt(text: string, index: number): boolean {
  DECIMAL_AT.lastIndex = index;
  return DECIMAL_AT.test(text);
}

/** Whether a later pass can read the code point at `index` as part of a number. */
function isNumberCharAt(text: string, index: number): boolean {
  const code = text.charCodeAt(index);
  return NUMBER_JOINER_CODES.has(code) || code === PLUS || isDecimalAt(text, index);
}

function codePointLength(text: string, index: number): number {
  return text.codePointAt(index)! > 0xffff ? 2 : 1;
}

// Where the code point that ends at `index` starts.
function codePointStartBefore(text: string, index: number): number {
  if (index >= 2) {
    const low = text.charCodeAt(index - 1);
    const high = text.charCodeAt(index - 2);
    if (low >= 0xdc00 && low <= 0xdfff && high >= 0xd800 && high <= 0xdbff) return index - 2;
  }
  return index - 1;
}

/**
 * Whether a digit before `index` can share a number with the digit at it, as
 * Python's `_joined_before`: a digit one or two code points back, from `floor`
 * on, with only number joiners between. The run's own groups never qualify, so
 * such a digit is outside the run: it sits across a dot, bracket or line break,
 * or it is in a group the run's edge rule left out (one glued to an ASCII letter
 * or underscore). A number with three or more joiner characters between it and
 * the run, for example across " - ", is not joined and stays outside the token.
 */
function joinedBefore(text: string, floor: number, index: number): boolean {
  for (let width = 0; width < 2; width++) {
    if (index - 1 < floor || !NUMBER_JOINER_CODES.has(text.charCodeAt(index - 1))) return false;
    index--;
    if (index > floor) {
      const previous = codePointStartBefore(text, index);
      if (previous >= floor && isDecimalAt(text, previous)) return true;
    }
  }
  return false;
}

/**
 * Whether a digit at or after `index` can share a number with the digit before
 * it, as Python's `_joined_after`.
 */
function joinedAfter(text: string, index: number): boolean {
  for (let width = 0; width < 2; width++) {
    if (index >= text.length || !NUMBER_JOINER_CODES.has(text.charCodeAt(index))) return false;
    index++;
    if (index < text.length && isDecimalAt(text, index)) return true;
  }
  return false;
}

/**
 * Where the card token of a run starts, as Python's `_card_token_start`;
 * `floor` is where the previous token ends. When a number joined to the run's
 * first group by a dot, a bracket, a line break or a group separator may come
 * before it (an IPv4 address or phone such as 212.555.0199 next to the card), a
 * later pass could read that number across the run's edge. The token then also
 * covers every number character before the run, from its first digit on, so no
 * digit of either stays readable. Credentials and SSNs are replaced before the
 * card step, so their tokens are never number characters.
 *
 * Last, a '(' or '+' right before the token's first digit is covered too when a
 * telephone number starts at it, so the bracket or plus sign the phone pass
 * would have replaced with the number is not left beside the token.
 */
function cardTokenStart(text: string, floor: number, runStart: number): number {
  let start = runStart;
  if (joinedBefore(text, floor, runStart)) {
    while (start > floor) {
      const previous = codePointStartBefore(text, start);
      if (previous < floor || !isNumberCharAt(text, previous)) break;
      start = previous;
    }
    // Joiners and plus signs are single code units.
    while (!isDecimalAt(text, start)) start++;
  }
  if (start - 1 >= floor) {
    const before = text.charCodeAt(start - 1);
    if (before === OPEN_BRACKET || before === PLUS) {
      PHONE_AT.lastIndex = start - 1;
      if (PHONE_AT.test(text)) start--;
    }
  }
  return start;
}

/** Where the card token of a run ends; mirrors `cardTokenStart`, as Python's `_card_token_end`. */
function cardTokenEnd(text: string, runEnd: number): number {
  if (!joinedAfter(text, runEnd)) return runEnd;
  let end = runEnd;
  let lastDigitEnd = runEnd;
  while (end < text.length && isNumberCharAt(text, end)) {
    const width = codePointLength(text, end);
    if (isDecimalAt(text, end)) lastDigitEnd = end + width;
    end += width;
  }
  return lastDigitEnd;
}

/**
 * The value of the decimal digit at `codePoint`. Unicode encodes each set of
 * decimal digits as ten consecutive code points from zero to nine, and a few
 * sets follow each other directly (the fifty mathematical digits), so the value
 * is the distance from the start of the consecutive run of decimal digits,
 * modulo ten. No such run is longer than fifty code points; the walk back stops
 * after a hundred.
 */
function decimalValue(codePoint: number): number {
  if (codePoint >= 48 && codePoint <= 57) return codePoint - 48;
  let zero = codePoint;
  while (codePoint - zero < 100 && zero > 0 && DECIMAL_CODE_POINT.test(String.fromCodePoint(zero - 1))) zero--;
  return (codePoint - zero) % 10;
}

/**
 * Require 13-19 decimal digits, plausible grouping and a valid Luhn checksum, as
 * Python's `_is_card_like`: one unbroken group, groups of 4-6 digits (Amex 4-6-5,
 * Diners 4-6-4), or four-digit groups with a short final group. Groups are
 * joined by any card group separator, and digits of other scripts count by
 * their value.
 */
function isCardLike(candidate: string): boolean {
  const groups = candidate.split(CARD_SEPARATOR_RUN).filter((group) => group.length > 0);
  const digits = Array.from(groups.join(""));
  if (digits.length < 13 || digits.length > 19) return false;
  if (groups.length > 1) {
    const sizes = groups.map((group) => Array.from(group).length);
    const last = sizes[sizes.length - 1];
    const fullGroups = sizes.every((size) => size >= 4 && size <= 6);
    const shortFinalGroup = sizes.slice(0, -1).every((size) => size === 4) && last >= 1 && last <= 4;
    if (!fullGroups && !shortFinalGroup) return false;
  }
  let total = 0;
  for (let i = 0; i < digits.length; i++) {
    let digit = decimalValue(digits[digits.length - 1 - i].codePointAt(0)!);
    if (i % 2 === 1) {
      digit *= 2;
      if (digit > 9) digit -= 9;
    }
    total += digit;
  }
  return total % 10 === 0;
}

/**
 * Length of the card that starts `candidate`, or 0 when there is none, as
 * Python's `_card_length`: the whole candidate when it passes `isCardLike`,
 * else its longest whole-group prefix that does.
 */
function cardLength(candidate: string): number {
  if (isCardLike(candidate)) return candidate.length;
  const separators = Array.from(candidate.matchAll(CARD_GROUP_SEPARATOR));
  for (let i = separators.length - 1; i >= 0; i--) {
    const end = separators[i].index!;
    if (isCardLike(candidate.slice(0, end))) return end;
  }
  return 0;
}

/**
 * Replace the whole joined digit run around each card number, as Python's
 * `_redact_credit_cards` does. A card is a run of whole digit groups that passes
 * `isCardLike`. A rejected candidate is followed by its shorter whole-group
 * prefixes, then by the candidate at its next digit-group start, so an earlier
 * short number never hides a later card. An unbroken group is checked whole:
 * digits glued to a card with no separator make one longer number, and digits
 * glued to an ASCII identifier are not a card. The maximal run of digits joined
 * by spaces, tabs or hyphens (CARD_SEPARATOR) that holds the card is replaced by
 * one token, so no digit of the card and no neighbouring group of its run stays
 * readable. When another number touches either end of the run (across a dot,
 * bracket or line break, or a group glued to a word), the token also covers that
 * number's digits, and the '(' or '+' that starts a telephone number right
 * before the token (see `cardTokenStart`). Letters, escapes and the tokens of
 * earlier passes beside the token are kept. The search moves forward only, runs
 * are visited once each, and every code unit next to a token is read a bounded
 * number of times.
 */
function redactCreditCards(text: string): string {
  CARD_CANDIDATE.lastIndex = 0;
  DIGIT_RUN.lastIndex = 0;
  const parts: string[] = [];
  let copiedUntil = 0;
  let runStart = 0;
  let runEnd = 0;
  for (let match = CARD_CANDIDATE.exec(text); match; match = CARD_CANDIDATE.exec(text)) {
    const candidate = match[0];
    // The candidate, then its shorter whole-group prefixes.
    const length = cardLength(candidate);
    if (length === 0) {
      // Move to the next group start, not past the whole candidate.
      const separators = Array.from(candidate.matchAll(CARD_GROUP_SEPARATOR));
      if (separators.length) {
        CARD_CANDIDATE.lastIndex = match.index + separators[0].index! + separators[0][0].length;
      }
    }
    if (length > 0) {
      // Every card lies inside exactly one run; find it.
      while (runEnd <= match.index) {
        const run = DIGIT_RUN.exec(text);
        if (run === null) {
          // Unreachable: keep at least the card itself.
          runStart = match.index;
          runEnd = match.index + length;
        } else {
          runStart = run.index;
          runEnd = run.index + run[0].length;
        }
      }
      const tokenStart = cardTokenStart(text, copiedUntil, runStart);
      const tokenEnd = cardTokenEnd(text, runEnd);
      parts.push(text.slice(copiedUntil, tokenStart), CREDIT_CARD);
      copiedUntil = tokenEnd;
      CARD_CANDIDATE.lastIndex = copiedUntil;
    }
  }
  if (parts.length === 0) return text;
  parts.push(text.slice(copiedUntil));
  return parts.join("");
}

/**
 * Scan `text` for credential/token patterns only and replace each match.
 */
export function redactSecretsInString(text: string): string {
  if (!text || !SECRET_QUICK_CHECK.test(text)) {
    return text;
  }
  let result = text;
  for (const { regex, replacement } of SECRET_PATTERNS) {
    regex.lastIndex = 0;
    result = result.replace(regex, replacement);
  }
  return result;
}

/**
 * Apply credential/token redaction to `value` recursively.
 */
export function redactSecretsInValue<T>(value: T, seen?: Set<object>): T {
  if (typeof value === "string") {
    return redactSecretsInString(value) as T;
  }
  if (Array.isArray(value)) {
    const visited = seen ?? new Set<object>();
    if (visited.has(value)) return value;
    visited.add(value);
    try {
      return value.map((item) => redactSecretsInValue(item, visited)) as T;
    } finally {
      visited.delete(value);
    }
  }
  if (isPlainObject(value)) {
    const visited = seen ?? new Set<object>();
    if (visited.has(value)) return value;
    visited.add(value);
    try {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(value)) {
        out[redactSecretsInString(k)] = redactSecretsInValue(v, visited);
      }
      return out as T;
    } finally {
      visited.delete(value);
    }
  }
  return value;
}

/**
 * Scan `text` for PII patterns and replace each match with its entity token.
 */
/**
 * Fast O(N) admission check for credit-card runs (13+ decimal digits joined by
 * spaces, tabs, or hyphens). Any non-ASCII code unit conservatively returns
 * true so Unicode decimal digits and typographic spaces always reach the full
 * Unicode card scanner without false negatives.
 */
function hasPotentialCardRun(text: string): boolean {
  let digits = 0;
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (code >= 0x80) {
      return true;
    }
    if (code >= 48 && code <= 57) {
      digits++;
      if (digits >= 13) {
        return true;
      }
    } else if (code !== 32 && code !== 9 && code !== 45) {
      digits = 0;
    }
  }
  return false;
}

export function redactPiiInString(text: string): string {
  if (!text) {
    return text;
  }
  const hasAt = text.includes("@");
  if (!hasAt && !QUICK_CHECK.test(text) && !DECIMAL_QUICK_CHECK.test(text)) {
    return text;
  }
  let result = hasAt ? redactEmailAddresses(text) : text;
  const hasSecret = SECRET_QUICK_CHECK.test(result);
  const hasAsciiDigit = ASCII_DIGIT_QUICK_CHECK.test(result);
  if (!hasSecret && !hasAsciiDigit && !DECIMAL_QUICK_CHECK.test(result)) {
    return result;
  }
  const hasCardRun = hasPotentialCardRun(result);
  const hasDot = hasAsciiDigit && result.includes(".");
  for (const { regex, replacement } of PII_PATTERNS) {
    if (SECRET_REPLACEMENTS.has(replacement)) {
      if (!hasSecret) continue;
    } else if (replacement === "<CREDIT_CARD>") {
      if (!hasCardRun) continue;
      result = redactCreditCards(result);
    } else if (replacement === "<IP_ADDRESS>") {
      if (!hasDot) continue;
    } else if (!hasAsciiDigit) {
      continue;
    }
    regex.lastIndex = 0;
    result = result.replace(regex, replacement);
  }
  return result;
}

/**
 * The part of {@link redactPiiInValue} that can run before the credential catalog reads a text: every
 * pattern except the keys, whose text stays whole. {@link redactKeysInString} writes the key markers
 * after the catalog, so a marker never stands where the catalog looks for an address or a known secret.
 */
export function redactPersonalInValue<T>(value: T): T {
  return mapStrings(value, (text) => keepJson(text, redactPersonalInString(text)));
}

/** Every string of `value`, the names of plain objects included, read by `read`; an object met again inside itself is kept as it is. */
export function mapStrings<T>(value: T, read: (text: string) => string, seen = new Set<object>()): T {
  if (typeof value === "string") return read(value) as T;
  const list = Array.isArray(value);
  if ((!list && !isPlainObject(value)) || seen.has(value as object)) return value;
  seen.add(value as object);
  try {
    if (list) return value.map((item) => mapStrings(item, read, seen)) as T;
    return Object.fromEntries(Object.entries(value as object).map(([k, v]) => [read(k), mapStrings(v, read, seen)])) as T;
  } finally {
    seen.delete(value as object);
  }
}

function redactPersonalInString(text: string): string {
  if (!SECRET_QUICK_CHECK.test(text)) return redactPiiInString(text);
  const clean = text.includes("@") ? redactEmailAddresses(text) : text;
  const keys = SECRET_PATTERNS
    .flatMap(({ regex }) => [...clean.matchAll(regex)].map((match) => [match.index!, match.index! + match[0].length]))
    .sort((a, b) => a[0] - b[0]);
  let result = "";
  let position = 0;
  for (const [start, end] of keys) {
    if (start > position) result += redactPiiInString(clean.slice(position, start));
    if (end > position) {
      result += clean.slice(Math.max(start, position), end);
      position = end;
    }
  }
  return result + redactPiiInString(clean.slice(position));
}

/** The key markers of a text that the credential catalog has read. */
export function redactKeysInString(config: { piiRedaction?: boolean; secretRedaction?: boolean }, text: string): string {
  return config.piiRedaction || (config.secretRedaction ?? true) ? redactSecretsInString(text) : text;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object") return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function isJson(text: string): boolean {
  try { JSON.parse(text); return true; } catch { return false; }
}

const JSON_TOKEN = /"|\\(?:u[\da-fA-F]{0,4}|[^u])|<[A-Z_]+>/g;
const JSON_ESCAPE = /^\\(?:["\\/bfnrt]|u[\da-fA-F]{4})$/;
// An emoji is two halves, each an escape or a character. Group 1 is what stays: both halves, or any other escape.
const JSON_HALF = /(\\[^u]|(?:\\u[dD][89abAB][\da-fA-F]{2}|[\uD800-\uDBFF])(?:\\u[dD][c-fC-F][\da-fA-F]{2}|[\uDC00-\uDFFF]))|\\u[dD][89a-fA-F][\da-fA-F]{2}|[\uD800-\uDFFF]/g;
const NUMBER_CHARACTERS = "0123456789.eE+-";

// The export step reads valid JSON value by value and refuses the span when there are more of them than this, a list or an
// object with more members, or more levels. JSON inside a text counts too.
const JSON_VALUES = 16_000, JSON_MEMBERS = 4_000, JSON_LEVELS = 28;
function isReadable(root: unknown): boolean {
  let values = 0;
  const visit = (value: unknown, level: number): boolean => {
    if (++values > JSON_VALUES || level > JSON_LEVELS) return false;
    if (typeof value === "string" && /^\s*[\[{]/.test(value)) {
      let inner: unknown;
      try { inner = JSON.parse(value); } catch { return true; }
      return visit(inner, level + 1);
    }
    if (value === null || typeof value !== "object") return true;
    const members = Object.values(value);
    return members.length <= JSON_MEMBERS && members.every((member) => visit(member, level + 1));
  };
  return visit(root, 0);
}

/**
 * `result` is `text` after the rules, and JSON stays JSON. The rules read JSON like any other text: they put a bare
 * token in place of a number, and take the `n` of a line break `\n` for the first letter of an email address. The number
 * then becomes a string, `"<PHONE_NUMBER>"`, and the rest of the escape a space. Half of an emoji whose other half is
 * gone goes too: UTF-8 cannot write it. What the rules replaced stays replaced. Python writes the same in pii_redaction.py.
 * JSON that is too large for the export step to read stays as the rules wrote it: that is a text, and the span arrives.
 */
function keepJson(text: string, result: string): string {
  if (result === text || !/^\s*[\[{]/.test(text) || isJson(result) || !isJson(text)) return result;
  const parts: string[] = [];
  let copiedUntil = 0;
  let inString = false;
  for (const { 0: token, index } of result.matchAll(JSON_TOKEN)) {
    let start = index!;
    let end = start + token.length;
    if (token === '"') inString = !inString;
    if (token === '"' || start < copiedUntil) continue;
    if (token.startsWith("\\")) {
      if (JSON_ESCAPE.test(token)) continue;
      parts.push(result.slice(copiedUntil, start), token.endsWith("<") ? " <" : " ");
    } else {
      if (inString) continue;
      while (start > copiedUntil && NUMBER_CHARACTERS.includes(result[start - 1])) start--;
      const rest = /[-+.\deE]*(?:<[A-Z_]+>[-+.\deE]*)*/y;
      rest.lastIndex = end;
      end += rest.exec(result)![0].length;
      parts.push(result.slice(copiedUntil, start), JSON.stringify(result.slice(start, end)));
    }
    copiedUntil = end;
  }
  parts.push(result.slice(copiedUntil));
  const clean = parts.join("").replace(JSON_HALF, (_half, whole: string = "") => whole);
  try { return isReadable(JSON.parse(clean)) ? clean : result; } catch { return result; }
}

/**
 * Apply PII redaction to `value` recursively.
 */
export function redactPiiInValue<T>(value: T, seen?: Set<object>): T {
  if (typeof value === "string") {
    return keepJson(value, redactPiiInString(value)) as T;
  }
  if (Array.isArray(value)) {
    const visited = seen ?? new Set<object>();
    if (visited.has(value)) return value;
    visited.add(value);
    try {
      return value.map((item) => redactPiiInValue(item, visited)) as T;
    } finally {
      visited.delete(value);
    }
  }
  if (isPlainObject(value)) {
    const visited = seen ?? new Set<object>();
    if (visited.has(value)) return value;
    visited.add(value);
    try {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(value)) {
        out[redactPiiInString(k)] = redactPiiInValue(v, visited);
      }
      return out as T;
    } finally {
      visited.delete(value);
    }
  }
  return value;
}
