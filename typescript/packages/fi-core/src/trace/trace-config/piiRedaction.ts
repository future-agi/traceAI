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
const WORD = String.raw`[\p{L}\p{N}_]`;
const DECIMAL_DIGIT = new RegExp(DECIMAL, "u");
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

// Card digit groups are joined by a hyphen or a space: the ASCII space or one of
// the Unicode space separators (category Zs: no-break, figure, narrow no-break,
// ideographic and the other typographic spaces). A tab or a line break ends a
// digit run. Python keeps the same code points in pii_redaction.py.
const CARD_SPACE_CODE_POINTS = [
  0x0020, 0x00a0, 0x1680,
  ...Array.from({ length: 11 }, (_, i) => 0x2000 + i), // U+2000..U+200A
  0x202f, 0x205f, 0x3000,
];
const CARD_SEPARATOR = `[${String.fromCodePoint(...CARD_SPACE_CODE_POINTS)}\\-]`;
const CARD_SEPARATOR_RUN = new RegExp(`${CARD_SEPARATOR}+`, "u");
const CARD_GROUP_SEPARATOR = new RegExp(`${CARD_SEPARATOR}+(?=${DECIMAL})`, "gu");

// A candidate starts and ends at the edge of a digit group, as in Python: only
// another digit extends a group. Letters, underscores and JSON escapes (a
// backslash and n, t or r in serialized text) beside the digits do not stop a
// card from being found. Prefer a complete 17–19 digit grouped card before the
// generic candidate can end at the fourth group.
const FOUR_GROUPS = `${DECIMAL}{4}(?:${CARD_SEPARATOR}${DECIMAL}{4}){3}`;
const CARD_CANDIDATE = new RegExp(
  `(?<!${DECIMAL})(?:${FOUR_GROUPS}${CARD_SEPARATOR}${DECIMAL}{1,3}(?!${DECIMAL})` +
    `|(?:${DECIMAL}${CARD_SEPARATOR}*?){13,19}(?!${DECIMAL}))`,
  "gu",
);

// A maximal run of decimal digit groups joined by card group separators. A
// separate regex object from CARD_CANDIDATE: each keeps its own forward cursor.
const DIGIT_RUN = new RegExp(`${DECIMAL}+(?:${CARD_SEPARATOR}+${DECIMAL}+)*`, "gu");

// A plus-prefixed phone can overlap a dotted IP candidate. Match the whole
// phone before that pass, but don't change the order for bare numbers. The card
// pass runs before this one, so a card run next to a phone is one card token.
// Single separators are internal; punctuation or repeated spaces delimit it.
const INTERNATIONAL_PHONE = new RegExp(
  `(?:(?<!${WORD})|(?<=\\\\[ntr]))` +
    String.raw`\+[1-9](?:[ .-]?${DECIMAL}){6,14}(?!${WORD}|[ .-]${DECIMAL})`,
  "gu",
);

const CREDIT_CARD = "<CREDIT_CARD>";

function decimalValue(digit: string): number {
  const code = digit.codePointAt(0)!;
  if (code >= 48 && code <= 57) return code - 48;
  // Adjacent Unicode decimal digits are laid out in runs of ten, zero first.
  let start = code;
  while (start > 0 && DECIMAL_DIGIT.test(String.fromCodePoint(start - 1))) start--;
  return (code - start) % 10;
}

function isCardLike(candidate: string): boolean {
  const groups = candidate.split(CARD_SEPARATOR_RUN).filter(Boolean).map((group) => Array.from(group));
  const digits = groups.flat();
  if (digits.length < 13 || digits.length > 19) return false;
  if (groups.length > 1) {
    const fullGroups = groups.every(({ length }) => length >= 4 && length <= 6);
    const shortFinalGroup = groups.slice(0, -1).every(({ length }) => length === 4)
      && groups[groups.length - 1].length <= 4;
    if (!fullGroups && !shortFinalGroup) return false;
  }
  let total = 0;
  for (let i = digits.length - 1; i >= 0; i--) {
    let digit = decimalValue(digits[i]);
    if ((digits.length - 1 - i) % 2 === 1) {
      digit *= 2;
      if (digit > 9) digit -= 9;
    }
    total += digit;
  }
  return total % 10 === 0;
}

/**
 * Replace the whole joined digit run around each card number, as Python's
 * `_redact_credit_cards` does. A card is a run of whole digit groups that passes
 * `isCardLike`. After a rejected candidate, resume at its next group rather than
 * after the entire match: an earlier short number must not hide a later card.
 * An unbroken group is checked whole: digits glued to a card with no separator
 * make one longer number. The maximal run of digits joined by spaces or hyphens
 * (CARD_SEPARATOR) that holds the card is replaced by one token, so no digit of
 * the card and no neighbouring group of its run stays readable. Letters or
 * escapes beside the run are kept. Runs are visited forward only, once each.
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
    let length = 0;
    if (isCardLike(candidate)) length = candidate.length;
    if (length === 0) {
      // Try shorter whole-group prefixes before moving to the next start.
      const separators = Array.from(candidate.matchAll(CARD_GROUP_SEPARATOR));
      for (let i = separators.length - 1; i >= 0; i--) {
        const end = separators[i].index!;
        if (isCardLike(candidate.slice(0, end))) {
          length = end;
          break;
        }
      }
      if (length === 0 && separators.length) {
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
      parts.push(text.slice(copiedUntil, runStart), CREDIT_CARD);
      copiedUntil = runEnd;
      CARD_CANDIDATE.lastIndex = copiedUntil;
    }
  }
  if (parts.length === 0) return text;
  parts.push(text.slice(copiedUntil));
  return parts.join("");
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
    // Do not match an identifier's suffix; a serialized newline/tab still starts a phone.
    regex: new RegExp(
      `(?:(?<!${WORD})|(?<=\\\\[ntr]))` +
        String.raw`(?:\+?1[\s.\-]?)?\(?${DECIMAL}{3}\)?[\s.\-]?${DECIMAL}{3}[\s.\-]?${DECIMAL}{4}(?!${WORD})`,
      "gu",
    ),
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
  // before any email, phone, SSN or IP pass can take part of that run.
  let result = redactEmailAddresses(redactCreditCards(text));
  if (result.includes("+")) result = result.replace(INTERNATIONAL_PHONE, "<PHONE_NUMBER>");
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
