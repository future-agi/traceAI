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
const SECRET_QUICK_CHECK = /(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}|sk-[A-Za-z0-9]{20}|gh[pousr]_[A-Za-z0-9]{20}|github_pat_[A-Za-z0-9_]{20}|xox[abprs]-[A-Za-z0-9-]{10}|AIza[0-9A-Za-z_-]{35}|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,4096}\.|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----/;
const QUICK_CHECK = /[0-9]|(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}|sk-[A-Za-z0-9]{20}|gh[pousr]_[A-Za-z0-9]{20}|github_pat_[A-Za-z0-9_]{20}|xox[abprs]-[A-Za-z0-9-]{10}|AIza[0-9A-Za-z_-]{35}|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,4096}\.|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----/;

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
const SECRET_PATTERNS: Array<{ regex: RegExp; replacement: string }> = [
  {
    regex:
      /-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\s\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----|(?:(?<!\w)|(?<=\\[ntr]))(?:(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,256}|sk-or-v\d+-[A-Za-z0-9_-]{16,256}|sk-(?:proj|svcacct|ant)-[A-Za-z0-9_-]{20,256}|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{20,256}|sk-[A-Za-z0-9]{20,256}|gh[pousr]_[A-Za-z0-9]{36,256}|github_pat_[A-Za-z0-9_]{20,256}|xox[abprs]-[A-Za-z0-9-]{10,256}|AIza[0-9A-Za-z_-]{35}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048})(?:\b|$|(?=[\\'"\s,}\].)]))/g,
    replacement: "<API_KEY>",
  },
  {
    regex:
      /(?:(?<!\w)|(?<=\\[ntr]))[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16,2048}(?:\b|$|(?=[\\'"\s,}\].)]))/g,
    replacement: "Bearer <API_KEY>",
  },
];

// Credentials/API keys run BEFORE SSN/credit-card/IP/phone so multi-segment
// tokens with numeric runs (e.g. Slack xoxb-...) redact cleanly as <API_KEY>.
const PII_PATTERNS: Array<{ regex: RegExp; replacement: string }> = [
  ...SECRET_PATTERNS,
  {
    regex: /(?:(?<!\w)|(?<=\\[ntr]))\d{3}[-.\s]\d{2}[-.\s]\d{4}\b/g,
    replacement: "<SSN>",
  },
  {
    regex:
      /(?:(?<!\w)|(?<=\\[ntr]))\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}\b|(?:(?<!\w)|(?<=\\[ntr]))(?:\d[ \-]*?){13,19}\b/g,
    replacement: "<CREDIT_CARD>",
  },
  {
    regex:
      /(?:(?<!\w)|(?<=\\[ntr]))(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b/g,
    replacement: "<IP_ADDRESS>",
  },
  {
    regex:
      /(?:(?<!\w)|(?<=\\[ntr]))(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}\b/g,
    replacement: "<PHONE_NUMBER>",
  },
];

// Correlation identifier keys exempt from PII-only redaction (matches Python
// pii_redaction.key_carries_free_text). Credential/secret redaction still applies.
const PII_STRUCTURED_PREFIXES = [
  "session.id",
  "user.id",
  "gen_ai.conversation.id",
  "conversation.id",
] as const;

export function keyCarriesFreeText(key: string): boolean {
  return !PII_STRUCTURED_PREFIXES.some(
    (prefix) => key === prefix || key.startsWith(`${prefix}.`),
  );
}

function luhnOk(digits: string): boolean {
  let total = 0;
  for (let i = 0; i < digits.length; i++) {
    let digit = digits.charCodeAt(digits.length - 1 - i) - 48;
    if (i % 2 === 1) {
      digit *= 2;
      if (digit > 9) digit -= 9;
    }
    total += digit;
  }
  return total % 10 === 0;
}

function redactCreditCards(text: string, regex: RegExp): string {
  regex.lastIndex = 0;
  const parts: string[] = [];
  let copiedUntil = 0;
  let m: RegExpExecArray | null;
  while ((m = regex.exec(text)) !== null) {
    const match = m[0];
    const start = m.index;
    const end = start + match.length;
    const digits = match.replace(/[^0-9]/g, "");
    if (digits.length >= 13 && digits.length <= 19 && luhnOk(digits)) {
      parts.push(text.slice(copiedUntil, start), "<CREDIT_CARD>");
      copiedUntil = end;
      continue;
    }
    const fourByFour = /^(\d{4}(?:[ \-]\d{4}){3})([ \-]\d{1,3})$/.exec(match);
    if (fourByFour && luhnOk(fourByFour[1].replace(/[^0-9]/g, ""))) {
      parts.push(text.slice(copiedUntil, start), "<CREDIT_CARD>", fourByFour[2]);
      copiedUntil = end;
      continue;
    }
    // Advance to the next digit group inside this failed match so a preceding short digit run
    // (e.g. "2026-12-09 4111111111111111" or "12 4111 1111 1111 1111") never masks a following card.
    let nextStart = end;
    for (let i = 1; i < match.length; i++) {
      if (match[i] >= "0" && match[i] <= "9" && (match[i - 1] === " " || match[i - 1] === "-")) {
        nextStart = start + i;
        break;
      }
    }
    regex.lastIndex = nextStart > start ? nextStart : start + 1;
  }
  if (copiedUntil === 0) return text;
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
export function redactPiiInString(text: string): string {
  if (!text || (!text.includes("@") && !QUICK_CHECK.test(text))) {
    return text;
  }
  let result = redactEmailAddresses(text);
  for (const { regex, replacement } of PII_PATTERNS) {
    regex.lastIndex = 0;
    if (replacement === "<CREDIT_CARD>") {
      result = redactCreditCards(result, regex);
    } else {
      result = result.replace(regex, replacement);
    }
  }
  return result;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object") return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

/**
 * Apply PII redaction to `value` recursively.
 */
export function redactPiiInValue<T>(value: T, seen?: Set<object>): T {
  if (typeof value === "string") {
    return redactPiiInString(value) as T;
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
