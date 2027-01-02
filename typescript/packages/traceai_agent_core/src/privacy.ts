import {
  CATEGORIES,
  LIMITS,
  STRUCTURE_POLICY,
  validateFact,
  type CanonicalFact,
  type Policy,
  type Usage,
} from "./schema.js";
/** Credential aliases share one policy at object, JSON and free-text boundaries. */
export function isSensitiveField(key: string): boolean {
  const normalized = key
    .replace(/\\u([a-f0-9]{4})/gi, (_match, hex: string) =>
      String.fromCharCode(parseInt(hex, 16)),
    )
    .replace(/[^a-z0-9]/gi, "");
  if (
    /^(?:inputtokens|outputtokens|totaltokens|tokencount|tokenizer|publickey|nonsecretkey)$/i.test(
      normalized,
    )
  )
    return false;
  return /secret|token|password|passwd|apikey|privatekey|accesskey|credential|authorization|cookie|signingkey|passphrase|^pwd$/i.test(
    normalized,
  );
}
export const isSensitiveKey = isSensitiveField;
/** The value written for a credential member inside JSON. It is fi-core's own placeholder, which the
 * fi-core secret registry never learns (nor a bracketed marker such as `[REDACTED]`). Free text keeps
 * `[REDACTED]`. */
export const JSON_MEMBER_PLACEHOLDER = "<redacted>";
export const redactValue = (value: unknown, depth = 0): unknown => {
  const out = redactStructured(value, depth);
  // The credential-flag pass reads only the finished top-level text: run inside the recursion, it
  // would hand rewritten fragments to the outer rules.
  return depth === 0 && typeof out === "string" ? redactCredentialFlags(out) : out;
};
/** Defense in depth for content-on-by-default. Structure-only omits content entirely. */
export function redact(
  text: string,
  secrets: readonly string[] = [],
  contextKey: (key: string) => boolean = () => false,
): string {
  return redactCredentialFlags(redactStructured(text, 0, secrets, contextKey) as string);
}
const variableNames = new Map<string, boolean>();
function isCredentialVariable(name: string): boolean {
  let credential = variableNames.get(name);
  if (credential === undefined) {
    credential =
      !/^(?:old)?pwd$|public_?key$/i.test(name) &&
      (isSensitiveKey(name) || /_(?:key|pass|pwd|auth|signature)$/i.test(name));
    variableNames.set(name, credential);
  }
  return credential;
}
let known: { values: string; spellings: string[] } = { values: "", spellings: [] };
/** The values as they stand in plain text and inside up to three layers of JSON, longest first. */
function spellings(values: readonly string[]): readonly string[] {
  const joined = values.join("\0");
  if (joined !== known.values) {
    const all = new Set<string>();
    for (let value of values)
      for (let layer = 0; layer < 4; layer++) {
        all.add(value);
        value = JSON.stringify(value).slice(1, -1);
      }
    known = { values: joined, spellings: [...all].sort((a, b) => b.length - a.length) };
  }
  return known.spellings;
}
const HIDDEN_VALUE = "xHIDDENVALUEx";
/** `redact` for plugins whose spans do not pass the tracer of this package. It also hides the given
 * credentials and the values of environment variables with a credential name. A plain word stands in
 * for them while the rules run: after `NAME=[REDACTED]` they could not tell where the value ends. */
export function redactEnvironment(
  text: string,
  credentials: readonly (string | undefined)[] = [],
  env: NodeJS.ProcessEnv = process.env,
): string {
  const values = credentials.filter((value): value is string => !!value);
  for (const [name, value] of Object.entries(env))
    // A number can stand in JSON without quotes, where a word would break it.
    if (value && value.length >= 8 && !/^\d+$/.test(value) && isCredentialVariable(name))
      values.push(value);
  for (const value of spellings(values))
    if (text.includes(value)) text = text.split(value).join(HIDDEN_VALUE);
  return redact(text).split(HIDDEN_VALUE).join("[REDACTED]");
}
/** Callers supply longest-first credentials. Keep inserted markers out of later
 * matches. This runs on complete text and again on decoded JSON leaves, before
 * assignments/PII can change a credential that overlaps their syntax. */
function exactSecrets(text: string, secrets: readonly string[]): string {
  for (const secret of secrets) {
    if (!secret || !text.includes(secret)) continue;
    text = text.split("[REDACTED]").map(part => part.split(secret).join("[REDACTED]")).join("[REDACTED]");
  }
  return text;
}
/** A match inside a JSON string is not framing, even if it contains brackets.
 * Inspect a successfully parsed container at its original offsets, before any
 * embedded rewrite can split a credential. Matches overlapping delimiters (or
 * entering/leaving an embedded container) own that whole text instead. */
function crossesJsonFraming(text: string, start: number, end: number, secrets: readonly string[]): boolean {
  if (!secrets.some(secret => secret && text.includes(secret))) return false;
  const strings: [number, number][] = [];
  let open = -1, escaped = false;
  for (let i = start; i < end; i++) {
    if (open < 0) { if (text[i] === '"') open = i + 1; }
    else if (escaped) escaped = false;
    else if (text[i] === "\\") escaped = true;
    else if (text[i] === '"') { strings.push([open, i]); open = -1; }
  }
  for (const secret of secrets) {
    if (!secret) continue;
    let at = text.indexOf(secret, Math.max(0, start - secret.length + 1));
    while (at >= 0 && at < end) {
      // Binary search the string token starting at or before this occurrence.
      let lo = 0, hi = strings.length;
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (strings[mid][0] <= at) lo = mid + 1; else hi = mid;
      }
      const token = strings[lo - 1];
      if (!token || at + secret.length > token[1]) return true;
      at = text.indexOf(secret, at + 1);
    }
  }
  return false;
}
/** Name/value pairs carry the credential name as a value, not a key: container environment
 * entries, stack parameters, tags and parameter-store entries. */
const PAIR_NAME_FIELDS = new Set(["name", "Name", "key", "Key", "ParameterKey", "OutputKey"]);
const PAIR_VALUE_FIELDS = new Set(["value", "Value", "ParameterValue", "ResolvedValue", "OutputValue"]);
/** One word of a token-count, limit or tokenizer name (maxtokens, tokencount, tokenizer). */
const TOKEN_USAGE_WORD =
  /^(?:(?:input|output|prompt|completion|total|cached|cacheread|cachewrite|cachecreation|reasoning|max|num)tokens|tokencount|tokenusage|tokenizer)$/;
/** Words that, followed by `tokens`, name a token count or limit (max_tokens, input_tokens). */
const TOKEN_USAGE_LEAD = new Set(["input", "output", "prompt", "completion", "total", "cached", "reasoning", "max", "num"]);
/** The words of a name: split at separators and at camelCase boundaries, lowercased. */
function nameWords(name: string): string[] {
  return name
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(Boolean);
}
/** A pair name is a credential name when it still is one once its token-usage words are taken out, matched
 * as whole words of the name: `max_tokens` and `gen_ai.usage.input_tokens` are not credential names, while
 * `TOKENIZER_API_KEY`, `secret_max_tokens` and `MAX_TOKEN_SECRET` still are. */
function credentialPairName(name: string): boolean {
  if (!isSensitiveField(name)) return false;
  const words = nameWords(name);
  const rest: string[] = [];
  for (let i = 0; i < words.length; i++) {
    const word = words[i], next = words[i + 1];
    if (TOKEN_USAGE_WORD.test(word)) continue;
    if ((TOKEN_USAGE_LEAD.has(word) && next === "tokens") || (word === "token" && (next === "count" || next === "usage"))) {
      i++;
      continue;
    }
    if (word === "cache" && (next === "read" || next === "write" || next === "creation") && words[i + 2] === "tokens") {
      i += 2;
      continue;
    }
    rest.push(word);
  }
  return isSensitiveField(rest.join("_"));
}
/** Check normalized keys before serialization, including nested JSON-encoded strings. */
export function redactStructured(
  value: unknown,
  depth = 0,
  secrets: readonly string[] = [],
  contextKey: (key: string) => boolean = () => false,
): unknown {
  if (depth > 16) return "[REDACTED_DEPTH_LIMIT]";
  if (Array.isArray(value))
    return value.map((item) => redactStructured(item, depth + 1, secrets, contextKey));
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value);
    // A credential may itself be a key or media/embedding discriminator. Removing
    // it must not erase the context that protects its siblings in later FI passes.
    if (
      secrets.length &&
      entries.some(
        ([key, item]) =>
          exactSecrets(key, secrets) !== key ||
          (contextKey(key) &&
            (Array.isArray(item) ? item : [item]).some(
              (v) => typeof v === "string" && exactSecrets(v, secrets) !== v,
            )),
      )
    )
      return "[REDACTED]";
    // Fail closed: any credential-named pair field redacts every pair value field.
    const pair = entries.some(
      ([key, item]) =>
        PAIR_NAME_FIELDS.has(key) &&
        typeof item === "string" &&
        credentialPairName(item),
    );
    return Object.fromEntries(
      entries.map(([key, item]) => [
        exactSecrets(key, secrets),
        isSensitiveField(key) || (pair && PAIR_VALUE_FIELDS.has(key))
          ? JSON_MEMBER_PLACEHOLDER
          : redactStructured(item, depth + 1, secrets, contextKey),
      ]),
    );
  }
  if (typeof value === "string") {
    // Inspect complete strings before any display truncation. Refuse oversized
    // content rather than treating a truncated JSON prefix as ordinary text.
    if (
      value.length > LIMITS.ingress ||
      Buffer.byteLength(value) > LIMITS.ingress
    )
      return "[REDACTED_SIZE_LIMIT]";
    if (/^\s*[\[{"]/.test(value)) {
      let parsed: unknown;
      try {
        parsed = JSON.parse(value);
      } catch {
        return redactText(value, depth, secrets, contextKey);
      }
      if (crossesJsonFraming(value, 0, value.length, secrets)) return "[REDACTED]";
      return JSON.stringify(redactStructured(parsed, depth + 1, secrets, contextKey));
    }
    return redactText(value, depth, secrets, contextKey);
  }
  return value;
}
/** Redact complete quoted values at their JSON escape depth. An escaped quote
 * inside a secret cannot be mistaken for the enclosing string delimiter. */
/** End offset of a YAML block scalar whose indicator starts at `valueStart`. */
function blockScalarEnd(
  text: string,
  keyAt: number,
  valueStart: number,
  block: RegExpExecArray,
): number {
  const escaped = block[1].startsWith("\\"),
    sep = escaped ? "\\n" : "\n";
  const previous = text.lastIndexOf(sep, keyAt);
  const lineStart = previous < 0 ? 0 : previous + sep.length;
  const indent = (line: string) => /^[ \t]*/.exec(line)![0].length;
  const keyIndent = indent(text.slice(lineStart, keyAt + 1));
  let end = valueStart + block[0].length - block[1].length,
    position = valueStart + block[0].length;
  while (position <= text.length) {
    const next = text.indexOf(sep, position),
      lineEnd = next < 0 ? text.length : next;
    const line = text
      .slice(position, lineEnd)
      .replace(escaped ? /\\r$/ : /\r$/, "");
    if (line.trim()) {
      if (indent(line) <= keyIndent) break;
      // Leave the complete raw/escaped line separator outside the scalar.
      end = position + line.length;
    }
    if (next < 0) break;
    position = next + sep.length;
  }
  return end;
}
function redactAssignments(text: string): string {
  // Backslashes belong to quote delimiters or complete Unicode escapes, not
  // an overlapping greedy key class that can backtrack over an entire payload.
  const assignment =
    /(^|[^a-z0-9_.\\-])((?:\\*["'])?((?:[a-z_]|\\u[a-f0-9]{4})(?:[a-z0-9_.-]|\\u[a-f0-9]{4})*)(?:\\*["'])?\s*[:=]\s*)(\\*["'])?/gi;
  // Value checks are sticky and run at the value offset in the full text, so no
  // per-match copy of the remaining text is needed.
  const markerAt = /\[REDACTED(?:_[A-Z]+)*\](?=$|[\s,;])/y,
    authAt = /(?:Basic|Bearer|Digest|Token)\s+[^\s,;"']+/iy,
    // A block scalar indicator comment is capped at 200 characters, so this check
    // stays linear: the comment cannot be rescanned for every key inside it.
    blockAt = /[|>][0-9+-]{0,3}[ \t]*(?:#[^\r\n\\]{0,200})?(\r?\n|(?:\\+r)?\\+n)/y,
    longCommentAt = /[|>][0-9+-]{0,3}[ \t]*#[^\r\n\\]{201}/y,
    structuredAt = /[{\[]/y,
    firstLineAt = /[^\r\n]*?(\r?\n)/y,
    plainAt = /[^\s,;"'}\]]*/y;
  const at = (pattern: RegExp, position: number): RegExpExecArray | null => {
    pattern.lastIndex = position;
    return pattern.exec(text);
  };
  let result = "",
    offset = 0,
    match: RegExpExecArray | null,
    lastSeparator: number | undefined;
  // Offset of the last key separator in the text (a colon or equals sign, raw, as a
  // JSON unicode escape or percent-encoded), found once so each marker check is O(1).
  const separatorAfter = (position: number): boolean => {
    if (lastSeparator === undefined) {
      let last = Math.max(text.lastIndexOf(":"), text.lastIndexOf("="));
      for (const escaped of text.matchAll(/\\u003[ad]|%3[ad]/gi))
        last = Math.max(last, escaped.index ?? -1);
      lastSeparator = last;
    }
    return lastSeparator >= position;
  };
  while ((match = assignment.exec(text))) {
    if (!isSensitiveField(match[3])) {
      // Give back whitespace after the separator so the next key keeps its
      // prefix (e.g. `service:\n  password: x`).
      assignment.lastIndex =
        match.index + match[1].length + match[2].trimEnd().length;
      continue;
    }
    let end = text.length;
    const delimiter = match[4];
    if (delimiter) {
      const quote = delimiter.slice(-1),
        depth = delimiter.length - 1;
      let slashes = 0;
      for (let i = assignment.lastIndex; i < text.length; i++) {
        const char = text[i];
        if (char === quote && slashes % (2 * (depth + 1)) === depth) {
          end = i + 1;
          break;
        }
        slashes = char === "\\" ? slashes + 1 : 0;
      }
    } else {
      const start = assignment.lastIndex;
      // A complete marker from an earlier pass (or from credential replacement) is
      // an already-redacted value, not an unparseable structured one. It must end at
      // a value boundary, so `[REDACTED]tail` is still treated as ambiguous.
      // The tail after it is kept only when no key separator follows anywhere in the
      // text: a key the scan cannot see there would otherwise be exported, and the
      // previous behaviour (omit the tail) hid it. Escaped line breaks hide lines,
      // so the check covers the rest of the text, not the rest of the line.
      const found = at(markerAt, start);
      const marker =
        found && !separatorAfter(start + found[0].length) ? found : null;
      const auth = at(authAt, start);
      // YAML block scalar (`key: |`, `key: >-`, ...): the secret is on the following
      // more-indented lines, raw or inside JSON-escaped text (`\n`).
      const block = at(blockAt, start);
      if (block) end = blockScalarEnd(text, match.index, start, block);
      else if (at(longCommentAt, start)) {
        // An indicator comment longer than the cap is not parsed further: finding its
        // end would rescan it for every key it contains. Fail closed and omit the
        // rest of the text, which covers everything the scalar could hold.
        end = text.length;
      } else if (!marker && at(structuredAt, start)) {
        // Unparseable structured credential values are ambiguous: omit the tail.
        end = text.length;
      } else if (/:\s*$/.test(match[2])) {
        // YAML plain scalars include the entire first line, even at EOF or
        // without a folded continuation. Shell '=' assignments remain separate.
        const firstLine = at(firstLineAt, start);
        end = firstLine
          ? blockScalarEnd(text, match.index, start, firstLine)
          : text.length;
      } else if (auth) end = start + auth[0].length;
      else if (marker) end = start + marker[0].length;
      else end = start + (at(plainAt, start)?.[0].length ?? 0);
    }
    // A quoted value keeps its delimiter at the escape depth it was found at, so a
    // credential inside a JSON-encoded string leaves that string valid.
    // A JSON member gets the JSON member placeholder, as the structured path writes; other
    // quoted forms keep `[REDACTED]`. It is a member when the key ends with a `"` at the value's
    // escape depth followed by `:`, wherever its opening quote is (`"session token":`, or
    // `\t\"token\":` in escaped text, where the key match starts after the opening quote).
    // Checked from the end in one pass: no backreference, so linear in the key.
    let member = false;
    if (delimiter) {
      const key = match[2];
      let i = key.length - 1;
      while (i >= 0 && /\s/.test(key[i])) i--;
      if (key[i] === ":") {
        i--;
        while (i >= 0 && /\s/.test(key[i])) i--;
        if (key[i] === '"') {
          let slashes = 0;
          for (i--; i >= 0 && key[i] === "\\"; i--) slashes++;
          // Same escape rule as the value scan above: a key ending in an escaped
          // backslash (`"token\\":`) still closes at the value's depth.
          member = slashes % (2 * delimiter.length) === delimiter.length - 1;
        }
      }
    }
    const placeholder = member ? JSON_MEMBER_PLACEHOLDER : "[REDACTED]";
    const quoted = !delimiter
      ? ""
      : delimiter.length === 1
        ? '"' + placeholder + '"'
        : delimiter + placeholder + delimiter;
    result +=
      text.slice(offset, match.index) +
      match[1] +
      (delimiter ? match[2] + quoted : "[REDACTED]");
    offset = end;
    assignment.lastIndex = end;
  }
  return result + text.slice(offset);
}
function redactEmbeddedJson(
  text: string,
  depth: number,
  secrets: readonly string[],
  contextKey: (key: string) => boolean,
): string {
  if (text.length > LIMITS.ingress || Buffer.byteLength(text) > LIMITS.ingress)
    return "[REDACTED_SIZE_LIMIT]";
  let start = -1,
    offset = 0,
    quoted = false,
    escaped = false,
    result = "";
  const stack: string[] = [];
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    if (start < 0) {
      if (char !== "{" && char !== "[") continue;
      start = i;
    }
    if (quoted) {
      if (escaped) escaped = false;
      else if (char === "\\") escaped = true;
      else if (char === '"') quoted = false;
      continue;
    }
    if (char === '"') {
      quoted = true;
      continue;
    }
    if (char === "{" || char === "[") {
      stack.push(char);
      if (stack.length > 32) return "[REDACTED_DEPTH_LIMIT]";
    } else if (char === "}" || char === "]") {
      if (stack.pop() !== (char === "}" ? "{" : "[")) {
        stack.length = 0;
        start = -1;
        continue;
      }
      if (!stack.length) {
        try {
          const parsed = JSON.parse(text.slice(start, i + 1));
          // A complete JSON-looking island wholly inside a prose credential is
          // part of that credential, not surrounding framing. Leave it intact
          // until exactSecrets removes the complete match below.
          const covered = secrets.some((secret) => {
            if (!secret) return false;
            const at = text.lastIndexOf(secret, start);
            return at >= 0 && at + secret.length >= i + 1;
          });
          if (covered) {
            start = -1;
            continue;
          }
          if (crossesJsonFraming(text, start, i + 1, secrets)) return "[REDACTED]";
          const clean = redactStructured(parsed, depth + 1, secrets, contextKey);
          const sanitized = JSON.stringify(clean);
          // Do not rewrite harmless JSON-looking code or change prompt correlation.
          result += text.slice(offset, start) + (sanitized === JSON.stringify(parsed)
            ? text.slice(start, i + 1) : sanitized);
          offset = i + 1;
        } catch {
          // Code and other non-JSON fragments still receive free-text redaction.
        }
        start = -1;
      }
    }
  }
  return result + text.slice(offset);
}
/** Replace what /\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/gi matches, in linear
 * time. The regex retries every word boundary in a long run of local-part
 * characters; here each "@" is examined once. Its local part is the run of
 * local-part characters before it (not reaching into the previous match),
 * starting at the first word boundary in that run. */
function redactEmails(text: string): string {
  const domainAt = /[A-Z0-9.-]+\.[A-Z]{2,}\b/iy,
    localChar = /[A-Z0-9._%+-]/i,
    wordChar = /\w/;
  let result = "",
    offset = 0,
    at = text.indexOf("@");
  while (at >= 0) {
    let runStart = at;
    while (runStart > offset && localChar.test(text.charAt(runStart - 1)))
      runStart--;
    let start = -1;
    for (let i = runStart; i < at && start < 0; i++)
      if (
        wordChar.test(text.charAt(i)) !==
        (i > 0 && wordChar.test(text.charAt(i - 1)))
      )
        start = i;
    domainAt.lastIndex = at + 1;
    if (start >= 0 && domainAt.exec(text)) {
      result += text.slice(offset, start) + "[REDACTED_EMAIL]";
      offset = domainAt.lastIndex;
      // The match end can itself be the next "@".
      at = text.indexOf("@", offset);
    } else at = text.indexOf("@", at + 1);
  }
  return result + text.slice(offset);
}
/**
 * A credential flag in free text with an unquoted single-token value: `--password X`,
 * `--password=X`, `--token:X`, `-token X`, also right after a quote, a comma or an escape
 * (`cmd "--password=X"`, `a,--token=X`, `a\n--password=X`). Only that token becomes
 * `[REDACTED]`. It runs once, on the finished top-level text (redact and redactValue), never inside
 * the recursion, so every other rule reads exactly the text it reads without this pass and it only
 * adds redaction: a value that is quoted, holds `=`, `:`, a bracket or a backslash, continues onto
 * another line, or is the next flag is left exactly as the other rules leave it. One forward pass:
 * the value class stops at the first boundary, so nothing is rescanned.
 */
function redactCredentialFlags(text: string): string {
  if (!text.includes("-")) return text;
  return text.replace(
    /(^|[\s"',]|\\[nrt"'])(-{1,3})([a-z][a-z0-9_.-]{0,63})(?:([=:])|([ \t]+)(?![ \t-]))([^\s"',;\\]+)/gi,
    (
      whole: string,
      lead: string,
      dashes: string,
      name: string,
      separator: string | undefined,
      blanks: string | undefined,
      value: string,
      offset: number,
      input: string,
    ) => {
      if (!isSensitiveField(name)) return whole;
      // The value must be one plain token: anything else stays with the other rules.
      if (/[=:\[\]<>{}()`]/.test(value) || value === "^" || value === "$") return whole;
      // A token cut short by a comma or semicolon that runs on, or by a quote inside a word
      // (`Pa,X`, `ab"X"`, `$'X'`), is only part of the value: leave it to the other rules.
      const after = input.charAt(offset + whole.length),
        next = input.charAt(offset + whole.length + 1);
      if ((after === "," || after === ";") && next !== "" && !/\s/.test(next)) return whole;
      if ((after === '"' || after === "'") && /[\w$]/.test(next)) return whole;
      return lead + dashes + name + (separator ?? blanks) + "[REDACTED]";
    },
  );
}

/** A private key from its BEGIN line to its END line or, without one, to the end of the text, as in fi-core.
 * Also encrypted and PGP keys. Public keys and certificates have other labels. */
const PRIVATE_KEY_BLOCK =
  /-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z0-9 ]{0,32}PRIVATE KEY(?: BLOCK)?-----|$)/g;
function redactText(
  text: string,
  depth = 0,
  secrets: readonly string[] = [],
  contextKey: (key: string) => boolean = () => false,
): string {
  // First: behind a name, as in `PRIVATE_KEY=-----BEGIN ...`, the rule for names takes the BEGIN line,
  // and no later rule finds the block. The marker is fi-core's: a bracket would read as a structure.
  if (text.includes("-----BEGIN "))
    text = text.replace(PRIVATE_KEY_BLOCK, JSON_MEMBER_PLACEHOLDER);
  let out = redactAssignments(
    exactSecrets(redactEmbeddedJson(text, depth, secrets, contextKey), secrets),
  );
  // URI userinfo is credential-bearing for every scheme, including local databases.
  // Only the userinfo is replaced, so where the match starts inside the scheme does
  // not change the output. The scheme is bounded so each "://" is reached from a
  // bounded number of start positions; a run of more than 64 scheme characters is
  // matched by its 65-character tail, so its userinfo is still redacted. A tail
  // match applies only where `\b[a-z][a-z0-9+.-]*://` (the unbounded rule) would
  // match: some letter of the scheme run starts at a word boundary. Otherwise the
  // text is left for the later rules, exactly as before (each run is read once).
  if (out.includes("://"))
    out = out.replace(
      /(?:\b[a-z][a-z0-9+.-]{0,63}|[a-z0-9+.-]{65}):\/\/[^\s/"'<>]*@/gi,
      (uri: string, offset: number, whole: string) => {
        const colon = offset + uri.indexOf("://");
        let start = offset;
        while (start > 0 && /[a-z0-9+.-]/i.test(whole.charAt(start - 1))) start--;
        let schemeStart = false;
        for (let i = start; i < colon && !schemeStart; i++)
          schemeStart =
            /[a-z]/i.test(whole.charAt(i)) && (i === 0 || !/\w/.test(whole.charAt(i - 1)));
        return schemeStart ? uri.slice(0, uri.indexOf("://") + 3) + "[REDACTED]@" : uri;
      },
    );
  out = out
    .replace(/\b(?:bearer|basic)\s+[^\s,;"']+/gi, "[REDACTED]")
    .replace(/\b(?:sk-|ghp_|github_pat_)[a-zA-Z0-9_-]{8,}/g, "[REDACTED]");
  out = redactEmails(out);
  out = out.replace(
    /(?:https?:\/\/|\/(?:Users|home|tmp)\/)[^\s"'<>]+/g,
    "[REDACTED_LOCATION]",
  );
  return out;
}
function usage(u: Usage): Usage {
  return {
    scope: u.scope,
    contribution: u.contribution,
    planId: u.planId,
    factIds: [...u.factIds],
    inclusions: u.inclusions,
    complete: u.complete,
    ...(u.contribution === "none"
      ? {}
      : Object.fromEntries(
          [
            "input",
            "output",
            "cacheRead",
            "cacheWrite",
            "reasoning",
            "total",
            "costUsd",
          ]
            .filter((k) => (u as any)[k] !== undefined)
            .map((k) => [k, (u as any)[k]]),
        )),
  };
}
/** Rebuild, never spread source objects. Unknown fields, names, events, URLs and status text disappear. */
export function minimize(
  f: CanonicalFact,
  policy: Policy = STRUCTURE_POLICY,
): CanonicalFact {
  validateFact(f);
  const result: CanonicalFact = {
    schemaVersion: 1,
    sourceWorkId: f.sourceWorkId,
    identityProfile: f.identityProfile,
    sessionId: f.sessionId,
    turnId: f.turnId,
    traceId: f.traceId,
    spanId: f.spanId,
    agent: f.agent,
    surface: f.surface,
    source: f.source,
    sourceSchema: f.sourceSchema,
    reconstructionVersion: f.reconstructionVersion,
    policyRevision: policy.revision,
    unit: f.unit,
    timing: f.timing,
    startNs: f.startNs,
    endNs: f.endNs,
    outcome: f.outcome,
    inputCompleteness: f.inputCompleteness,
    outputCompleteness: f.outputCompleteness,
  };
  for (const key of [
    "parentSpanId",
    "agentVersion",
    "model",
    "provider",
    "tool",
    "causedBy",
  ] as const)
    if (f[key] !== undefined) result[key] = f[key];
  if (f.incomplete === true) result.incomplete = true;
  if (f.lateCapture === true) result.lateCapture = true;
  if (f.links)
    result.links = f.links.map((l) => ({
      traceId: l.traceId,
      spanId: l.spanId,
    }));
  if (f.usage) result.usage = usage(f.usage);
  for (const category of CATEGORIES) {
    if (
      !policy.categories.includes(category) ||
      !policy.ceiling.includes(category)
    )
      continue;
    const text = f.content?.[category];
    if (typeof text !== "string") continue;
    // Structural redaction has its own processing bound; truncate only sanitized
    // content, without splitting UTF-8 code points.
    const clean = Buffer.from(redact(text));
    const bytes = clean.subarray(0, LIMITS.content);
    (result.content ??= {})[category] = bytes
      .toString("utf8")
      .replace(/�$/, "");
  }
  if (Buffer.byteLength(JSON.stringify(result)) > LIMITS.span)
    throw new Error("OVERSIZE_FACT");
  return result;
}
