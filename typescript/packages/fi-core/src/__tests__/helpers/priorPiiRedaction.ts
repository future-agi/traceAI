/**
 * The content scan this SDK used before its card step took whole digit runs,
 * kept here unchanged as a test reference: its admission check, its email scan
 * and its patterns, in the same order (credentials first, then SSN, the card
 * rule, IPv4 and phone, after the email scan). `priorScan` also marks each input
 * code unit it replaced, so a test can check that the current scan keeps no
 * piece this scan replaced.
 */

const PRIOR_QUICK_CHECK = /[0-9]|(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}|sk-[A-Za-z0-9]{20}|gh[pousr]_[A-Za-z0-9]{20}|github_pat_[A-Za-z0-9_]{20}|xox[abprs]-[A-Za-z0-9-]{10}|AIza[0-9A-Za-z_-]{35}|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,4096}\.|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----/;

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

/** The prior email scan, returning the ranges it replaced instead of the text. */
function priorEmailRanges(text: string): Array<[number, number]> {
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

function regexRanges(regex: RegExp): (text: string) => Array<[number, number]> {
  return (text) =>
    Array.from(text.matchAll(regex), (match): [number, number] => [match.index!, match.index! + match[0].length]);
}

function priorLuhnOk(digits: string): boolean {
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

const PRIOR_CARD =
  /(?:(?<!\w)|(?<=\\[ntr]))\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}\b|(?:(?<!\w)|(?<=\\[ntr]))(?:\d[ \-]*?){13,19}\b/g;

/** The prior card rule, returning the ranges it replaced instead of the text. */
function priorCardRanges(text: string): Array<[number, number]> {
  const ranges: Array<[number, number]> = [];
  PRIOR_CARD.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = PRIOR_CARD.exec(text)) !== null) {
    const match = m[0];
    const start = m.index;
    const end = start + match.length;
    const digits = match.replace(/[^0-9]/g, "");
    if (digits.length >= 13 && digits.length <= 19 && priorLuhnOk(digits)) {
      ranges.push([start, end]);
      continue;
    }
    const fourByFour = /^(\d{4}(?:[ \-]\d{4}){3})([ \-]\d{1,3})$/.exec(match);
    if (fourByFour && priorLuhnOk(fourByFour[1].replace(/[^0-9]/g, ""))) {
      ranges.push([start, start + fourByFour[1].length]);
      continue;
    }
    let nextStart = end;
    for (let i = 1; i < match.length; i++) {
      if (match[i] >= "0" && match[i] <= "9" && (match[i - 1] === " " || match[i - 1] === "-")) {
        nextStart = start + i;
        break;
      }
    }
    PRIOR_CARD.lastIndex = nextStart > start ? nextStart : start + 1;
  }
  return ranges;
}

const PRIOR_PASSES: Array<{ ranges: (text: string) => Array<[number, number]>; token: string }> = [
  {
    ranges: regexRanges(
      /-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\s\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----|(?:(?<!\w)|(?<=\\[ntr]))(?:(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,256}|sk-or-v\d+-[A-Za-z0-9_-]{16,256}|sk-(?:proj|svcacct|ant)-[A-Za-z0-9_-]{20,256}|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{20,256}|sk-[A-Za-z0-9]{20,256}|gh[pousr]_[A-Za-z0-9]{36,256}|github_pat_[A-Za-z0-9_]{20,256}|xox[abprs]-[A-Za-z0-9-]{10,256}|AIza[0-9A-Za-z_-]{35}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048})(?:\b|$|(?=[\\'"\s,}\].)]))/g,
    ),
    token: "<API_KEY>",
  },
  {
    ranges: regexRanges(
      /(?:(?<!\w)|(?<=\\[ntr]))[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16,2048}(?:\b|$|(?=[\\'"\s,}\].)]))/g,
    ),
    token: "Bearer <API_KEY>",
  },
  { ranges: regexRanges(/(?:(?<!\w)|(?<=\\[ntr]))\d{3}[-.\s]\d{2}[-.\s]\d{4}\b/g), token: "<SSN>" },
  { ranges: priorCardRanges, token: "<CREDIT_CARD>" },
  {
    ranges: regexRanges(
      /(?:(?<!\w)|(?<=\\[ntr]))(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b/g,
    ),
    token: "<IP_ADDRESS>",
  },
  {
    ranges: regexRanges(/(?:(?<!\w)|(?<=\\[ntr]))(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}\b/g),
    token: "<PHONE_NUMBER>",
  },
];

/**
 * The prior scan, also marking each input code unit it replaced. Every pass
 * reads the previous pass's output, so each code unit of the working text keeps
 * the input index it came from, or -1 inside a placeholder token.
 */
export function priorScan(input: string): { output: string; replaced: boolean[] } {
  const replaced = new Array<boolean>(input.length).fill(false);
  if (!input || (!input.includes("@") && !PRIOR_QUICK_CHECK.test(input))) {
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
  replaceRanges(priorEmailRanges(text), "<EMAIL_ADDRESS>");
  for (const { ranges, token } of PRIOR_PASSES) replaceRanges(ranges(text), token);
  return { output: text, replaced };
}

/** Each maximal run of input code units that `replaced` marks, as text. */
export function replacedPieces(input: string, replaced: boolean[]): string[] {
  const pieces: string[] = [];
  let start = -1;
  for (let i = 0; i <= input.length; i++) {
    if (i < input.length && replaced[i]) {
      if (start === -1) start = i;
    } else if (start !== -1) {
      pieces.push(input.slice(start, i));
      start = -1;
    }
  }
  return pieces;
}

const DECIMAL_DIGIT = new RegExp(String.raw`\p{Nd}`, "gu");

/** Whether `piece` is at least 6 characters long and holds at least 4 decimal digits. */
export function isLongNumericPiece(piece: string): boolean {
  return Array.from(piece).length >= 6 && (piece.match(DECIMAL_DIGIT) ?? []).length >= 4;
}

/** Non-overlapping occurrences of `piece` in `text`, scanning left to right. */
export function occurrences(text: string, piece: string): number {
  let count = 0;
  for (let at = text.indexOf(piece); at !== -1; at = text.indexOf(piece, at + piece.length)) {
    count++;
  }
  return count;
}

/** The pieces the prior scan replaced that `output` holds more often than the prior scan's own output. */
export function piecesKeptAgainstPrior(input: string, output: string): string[] {
  const prior = priorScan(input);
  return replacedPieces(input, prior.replaced).filter(
    (piece) => isLongNumericPiece(piece) && occurrences(output, piece) > occurrences(prior.output, piece),
  );
}
