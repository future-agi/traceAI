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

// Match Python's Unicode word boundaries and prefer a complete 17–19 digit
// grouped card before the generic candidate can end at the fourth group.
const FOUR_GROUPS = `${DECIMAL}{4}(?:[ -]${DECIMAL}{4}){3}`;
const CARD_CANDIDATE = new RegExp(
  `(?<!${WORD})(?:${FOUR_GROUPS}[ -]${DECIMAL}{1,3}(?!${WORD})` +
    `|(?:${DECIMAL}[ -]*?){13,19}(?:(?<=${WORD})(?!${WORD})|(?<!${WORD})(?=${WORD})))`,
  "gu",
);

// A plus-prefixed phone can overlap a card or dotted IP candidate. Match the
// whole phone before those passes, but don't change the order for bare numbers.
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
  const groups = candidate.split(/[ -]+/).filter(Boolean).map((group) => Array.from(group));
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

// After a rejected candidate, resume at its next group rather than after the
// entire match. An earlier short number must not hide a later card.
function redactCreditCards(text: string): string {
  CARD_CANDIDATE.lastIndex = 0;
  const parts: string[] = [];
  let copiedUntil = 0;
  for (let match = CARD_CANDIDATE.exec(text); match; match = CARD_CANDIDATE.exec(text)) {
    const candidate = match[0];
    let length = 0;
    if (isCardLike(candidate)) length = candidate.length;
    if (length === 0) {
      // Try shorter whole-group prefixes before moving to the next start.
      const separators = Array.from(candidate.matchAll(/[ -]+(?=\p{Nd})/gu));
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
      parts.push(text.slice(copiedUntil, match.index), CREDIT_CARD);
      copiedUntil = match.index + length;
      CARD_CANDIDATE.lastIndex = copiedUntil;
    }
  }
  if (parts.length === 0) return text;
  parts.push(text.slice(copiedUntil));
  return parts.join("");
}

// ---------------------------------------------------------------------------
// Remaining PII patterns — email is handled first, then this order is preserved.
// ---------------------------------------------------------------------------
const PII_PATTERNS: Array<{ regex: RegExp; replacement: string }> = [
  {
    regex: /\b\d{3}[-.\s]\d{2}[-.\s]\d{4}\b/g,
    replacement: "<SSN>",
  },
  {
    regex: CARD_CANDIDATE,
    replacement: CREDIT_CARD,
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
  let result = redactEmailAddresses(text);
  if (result.includes("+")) result = result.replace(INTERNATIONAL_PHONE, "<PHONE_NUMBER>");
  for (const { regex, replacement } of PII_PATTERNS) {
    regex.lastIndex = 0;
    result = regex === CARD_CANDIDATE
      ? redactCreditCards(result)
      : result.replace(regex, replacement);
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
