/**
 * PII Redaction — lightweight scanning for common PII patterns.
 *
 * Replaces detected PII with <ENTITY_TYPE> tokens (e.g., <EMAIL_ADDRESS>).
 * Zero external dependencies.
 */

// ---------------------------------------------------------------------------
// Conservative admission, not a second copy of the redaction grammars. Every
// SSN/card/IP/phone match contains a decimal digit; every key has this fixed prefix.
// Email's at-sign is checked separately below. False positives only trigger the
// retained scans; fixed-size alternatives keep this admission pass linear.
// ---------------------------------------------------------------------------
const DECIMAL = String.raw`\p{Nd}`;
const QUICK_CHECK = new RegExp(`${DECIMAL}|(?:sk|pk)[-_](?:live|test|prod)[-_]`, "u");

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

// The card pass replaces each card run with this token, before the email pass.
const CREDIT_CARD = "<CREDIT_CARD>";
const CREDIT_CARD_LAST = CREDIT_CARD.length - 1;

/**
 * Match the legacy email grammar without retrying an unbounded regex at each
 * word boundary. At-signs delimit both local and domain character runs: each
 * code unit participates in at most one backward local scan and one forward
 * domain scan. Boundary checks are constant work, and output slices are disjoint.
 *
 * The card pass runs first, so card digits in an address are already the card
 * token. The token is read as the digits it replaced, as in Python: in a local
 * part it starts or continues a local run, and in a domain it continues the
 * domain run and is never part of a top-level domain, so the whole address
 * around it is redacted. It is compared once, a bounded comparison, so the scan
 * stays linear.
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
      if (
        code === 62 &&
        pos - CREDIT_CARD_LAST >= copiedUntil &&
        text.startsWith(CREDIT_CARD, pos - CREDIT_CARD_LAST)
      ) {
        // Step back over the whole card token; its first code unit starts a run.
        pos -= CREDIT_CARD_LAST;
        start = pos;
        continue;
      }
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
      if (code === 60 && text.startsWith(CREDIT_CARD, pos)) {
        // A card token reads as the digits it replaced.
        dot = -1;
        letters = 0;
        pos += CREDIT_CARD_LAST;
        continue;
      }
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

// Card digit groups are joined by a hyphen, a tab or a space: the ASCII space or
// one of the Unicode space separators (category Zs: no-break, figure, narrow
// no-break, ideographic and the other typographic spaces). A line break ends a
// digit run. Python keeps the same code points in pii_redaction.py.
const CARD_SPACE_CODE_POINTS = [
  0x0009, 0x0020, 0x00a0, 0x1680,
  ...Array.from({ length: 11 }, (_, i) => 0x2000 + i), // U+2000..U+200A
  0x202f, 0x205f, 0x3000,
];
const CARD_SEPARATOR = `[${String.fromCodePoint(...CARD_SPACE_CODE_POINTS)}\\-]`;
const CARD_SEPARATOR_RUN = new RegExp(`${CARD_SEPARATOR}+`, "u");
const CARD_GROUP_SEPARATOR = new RegExp(`${CARD_SEPARATOR}+(?=${DECIMAL})`, "gu");

// A card number starts and ends at the edge of a digit group that is not part
// of a longer ASCII identifier: never right after or right before an ASCII
// letter, digit or underscore, and a group that does not start with an ASCII
// digit never right after another decimal digit (the end mirrors this). A JSON
// escape (a backslash and n, t or r in serialized text) before the digits also
// starts a card. Python never starts or ends a card next to any decimal digit,
// ASCII or not, because its card check reads Unicode digits and its word
// boundary is Unicode; here the edge between an ASCII digit and a non-ASCII
// digit can start or end a card, as JavaScript's \b does.
const CARD_START = String.raw`(?:(?<![A-Za-z0-9_])(?:(?=[0-9])|(?<!\p{Nd}))|(?<=\\[ntr]))`;
const CARD_END = String.raw`(?![A-Za-z0-9_])(?:(?<=[0-9])|(?!\p{Nd}))`;

// Candidates, not confirmed cards. Prefer a complete 17–19 digit grouped card
// before the generic candidate can end at the fourth group.
const FOUR_GROUPS = `${DECIMAL}{4}(?:${CARD_SEPARATOR}${DECIMAL}{4}){3}`;
const CARD_CANDIDATE = new RegExp(
  `${CARD_START}(?:${FOUR_GROUPS}${CARD_SEPARATOR}${DECIMAL}{1,3}${CARD_END}` +
    `|(?:${DECIMAL}${CARD_SEPARATOR}*?){13,19}${CARD_END})`,
  "gu",
);

// A maximal run of decimal digit groups joined by card group separators, with
// the same edges as a card. A separate regex object from CARD_CANDIDATE: each
// keeps its own forward cursor.
const DIGIT_RUN = new RegExp(`${CARD_START}${DECIMAL}+(?:${CARD_SEPARATOR}+${DECIMAL}+)*${CARD_END}`, "gu");

// The characters the SSN, IPv4 and phone passes can read between the digits of
// one number: whitespace (every character that either JavaScript's or Python's
// \s matches), a dot, a hyphen and brackets. A plus sign can only start a
// number. Every one is a single UTF-16 code unit. Python keeps the same code
// points in pii_redaction.py.
const NUMBER_SPACE_CODE_POINTS = [
  0x0009, 0x000a, 0x000b, 0x000c, 0x000d, 0x001c, 0x001d, 0x001e, 0x001f, 0x0020,
  0x0085, 0x00a0, 0x1680,
  ...Array.from({ length: 11 }, (_, i) => 0x2000 + i), // U+2000..U+200A
  0x2028, 0x2029, 0x202f, 0x205f, 0x3000, 0xfeff,
];
const NUMBER_JOINER_CODES = new Set([...NUMBER_SPACE_CODE_POINTS, 0x2e, 0x2d, 0x28, 0x29]);
const PLUS = 0x2b;
const DECIMAL_AT = new RegExp(DECIMAL, "uy");

// The parts of the API-key pattern below, for the card pass to recognise a key
// body that ends in digits (see cardTokenStart). Python keeps the same rule.
const API_KEY_PREFIX = /^(?:sk|pk)[-_](?:live|test|prod)[-_]$/;
const API_KEY_PREFIX_LENGTH = 8;
const API_KEY_MIN_BODY = 20;

// The telephone pattern of the phone pass below, from its optional '+1' and '('
// to its last digit.
const PHONE = /(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}\b/g;
// The same pattern at a fixed index, for the card pass to tell whether a '(' or
// '+' right before a card token starts a telephone number (see cardTokenStart).
// Python keeps the same rule with its own phone pattern.
const PHONE_AT = new RegExp(PHONE.source, "y");
const OPEN_BRACKET = 0x28;

function isAsciiDigit(code: number): boolean {
  return code >= 48 && code <= 57;
}

function isAsciiAlnum(code: number): boolean {
  return isAsciiLetter(code) || isAsciiDigit(code);
}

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
 * Whether the API-key pass matches a key whose body ends at `end`, as Python's
 * `_api_key_ends_at`. The key body is ASCII letters and digits, and the word
 * boundary after it is JavaScript's ASCII one (a non-ASCII digit after the body
 * is not a word character, so a key can end there). Reads go back no further
 * than `floor`, where the previous card token ends.
 */
function apiKeyEndsAt(text: string, floor: number, end: number): boolean {
  let bodyStart = end;
  while (bodyStart > floor && isAsciiAlnum(text.charCodeAt(bodyStart - 1))) bodyStart--;
  const prefixStart = bodyStart - API_KEY_PREFIX_LENGTH;
  return (
    end - bodyStart >= API_KEY_MIN_BODY &&
    prefixStart >= floor &&
    API_KEY_PREFIX.test(text.slice(prefixStart, bodyStart)) &&
    (prefixStart === 0 || !isAsciiWord(text.charCodeAt(prefixStart - 1))) &&
    (end === text.length || !isAsciiWord(text.charCodeAt(end)))
  );
}

/**
 * Where the card token of a run starts, as Python's `_card_token_start`;
 * `floor` is where the previous token ends. When a number joined to the run's
 * first group by a dot, a bracket, a line break or a group separator may come
 * before it (an SSN, IPv4 address or phone such as 123.45.6789 next to the
 * card), a later pass could read that number across the run's edge. The token
 * then also covers every number character before the run, from its first digit
 * on, so no digit of either stays readable.
 *
 * The one exception is an API key whose body ends in the ASCII digits that start
 * the token: the API-key pass ends a key where its word boundary holds, so the
 * key end is checked right after those ASCII digits, and the token then starts
 * at the next decimal digit after the key. The API-key pass still matches the
 * whole key. A key body never holds the card itself (a key body that is one
 * digit group has 20 or more digits, more than a card), so the card stays
 * covered.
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
  let asciiEnd = start;
  while (asciiEnd < text.length && isAsciiDigit(text.charCodeAt(asciiEnd))) asciiEnd++;
  if (apiKeyEndsAt(text, floor, asciiEnd)) {
    // The card comes after the key, so a digit follows within the text; only
    // single-unit joiners and plus signs come before it.
    start = asciiEnd;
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
 * A card candidate is a card when it holds 13 to 19 decimal digits, as it has
 * always been in this SDK: no checksum or grouping check here.
 */
function isCardLike(candidate: string): boolean {
  const digits = Array.from(candidate.split(CARD_SEPARATOR_RUN).join("")).length;
  return digits >= 13 && digits <= 19;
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
 * `isCardLike`. Every candidate here holds 13 to 19 decimal digits, so it always
 * passes: the shorter whole-group prefixes in `cardLength` and the move to the
 * next group start below are never needed in this SDK. They keep the scan in the
 * same shape as Python's, where a candidate can fail its checks and an earlier
 * short number must not hide a later card. An unbroken group of ASCII digits is
 * checked whole: ASCII digits glued to a card with no separator make one longer
 * number, and digits glued to an ASCII identifier are not a card. Where ASCII and
 * other decimal digits meet inside one group, a card can start or end at that
 * edge, as JavaScript's word boundary allows, and the digits of the other script
 * beyond it are not part of the token. The
 * maximal run of digits joined by spaces, tabs or hyphens (CARD_SEPARATOR) that
 * holds the card is replaced by one token, so no digit of the card and no
 * neighbouring group of its run stays readable. When another number touches
 * either end of the run (across a dot, bracket or line break, or a group glued
 * to a word), the token also covers that number's digits, and the '(' or '+'
 * that starts a telephone number right before the token (see `cardTokenStart`).
 * Letters or escapes beside the token are kept. The search moves forward only,
 * runs are visited once each, and every code unit next to a token is read a
 * bounded number of times.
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
    // The whole candidate here (see isCardLike); Python's twin can reject one.
    const length = cardLength(candidate);
    if (length === 0) {
      // Not taken in this SDK. In Python's twin: move to the next group start,
      // not past the whole candidate.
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

// The card pattern of earlier releases of this SDK, unchanged: 13 to 19 ASCII
// digits joined by spaces or hyphens, between ASCII word boundaries, each match
// a card. It runs over the text the card pass leaves, so every number that
// pattern takes is a card here too, whatever the card pass decides. It reads
// only digits, spaces and hyphens, none of which is in a placeholder token, so
// it never reaches into a token the card pass wrote.
const EARLIER_CARD = /\b(?:\d[ \-]*?){13,19}\b/g;

function redactEarlierCards(text: string): string {
  EARLIER_CARD.lastIndex = 0;
  return text.replace(EARLIER_CARD, CREDIT_CARD);
}

// ---------------------------------------------------------------------------
// Remaining PII patterns — cards and email are handled first, then this order
// is preserved.
// ---------------------------------------------------------------------------
const PII_PATTERNS: Array<{ regex: RegExp; replacement: string }> = [
  {
    regex: /\b\d{3}[-.\s]\d{2}[-.\s]\d{4}\b/g,
    replacement: "<SSN>",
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
    regex: PHONE,
    replacement: "<PHONE_NUMBER>",
  },
];

/**
 * Scan `text` for PII patterns and replace each match with its entity token.
 */
export function redactPiiInString(text: string): string {
  if (!text || (!text.includes("@") && !QUICK_CHECK.test(text))) {
    return text;
  }
  // Cards first: the whole joined digit run around a card becomes one token
  // before any email, phone, SSN or IP pass can take part of that run. The
  // earlier card pattern then runs over what is left. The email pass reads a
  // card token as the text it replaced.
  let result = redactEmailAddresses(redactEarlierCards(redactCreditCards(text)));
  for (const { regex, replacement } of PII_PATTERNS) {
    regex.lastIndex = 0;
    result = result.replace(regex, replacement);
  }
  return result;
}

/**
 * Apply PII redaction to `value`.
 *
 * Handles:
 * - `string` — scanned directly.
 * - `string[]` — each element scanned.
 * - Anything else — returned as-is.
 */
export function redactPiiInValue<T>(value: T): T {
  if (typeof value === "string") {
    return redactPiiInString(value) as T;
  }
  if (Array.isArray(value)) {
    return value.map((item) =>
      typeof item === "string" ? redactPiiInString(item) : item,
    ) as T;
  }
  return value;
}
