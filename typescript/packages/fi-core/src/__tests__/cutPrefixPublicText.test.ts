import { afterEach, describe, expect, it } from "@jest/globals";
import { getRegisteredSecrets, registerSecret } from "../secrets";
import { discoverSecrets, isRedactionPlaceholder, scrubAttribute, scrubText, scrubValue } from "../privacy-runtime";

const registryKey = Symbol.for("traceai.secrets");
afterEach(() => { delete (globalThis as any)[registryKey]; });

// Every placeholder spelling a traceAI runtime writes in place of content (git grep over the TypeScript packages).
const PLACEHOLDERS = ["<redacted>", "__REDACTED__", "[REDACTED]", "[REDACTED_SIZE_LIMIT]", "[REDACTED_DEPTH_LIMIT]", "[REDACTED_EMAIL]",
  "[REDACTED_LOCATION]", "[redacted]", "[OMITTED]", "[TRUNCATED]", "[truncated]", "<truncated>", "<omitted>", "<omitted: media>",
  "<omitted: incomplete JSON>", "<omitted: incomplete audio>", "<omitted: incomplete tool arguments>", "<omitted: 4096 base64 chars>",
  "<omitted: data URI>", "<unknown: host-truncated>", "[image-redacted]", "<base64 omitted>", "<binary omitted>", "[ERROR_DETAILS_HIDDEN]"];

describe("the secret registry does not learn a redaction placeholder", () => {
  it("ignores each placeholder, as written, padded or quoted, and keeps learning real values", () => {
    for (const value of PLACEHOLDERS) {
      expect(isRedactionPlaceholder(value)).toBe(true);
      for (const spelled of [value, ` ${value}\n`, `\t${value}  `, value.toUpperCase(), value.toLowerCase()]) registerSecret(spelled);
    }
    expect(getRegisteredSecrets()).toEqual([]);
    registerSecret("SYNTHETIC_REAL_CREDENTIAL_1");
    expect(getRegisteredSecrets()).toEqual(["SYNTHETIC_REAL_CREDENTIAL_1"]);
  });
  it("learns and masks a secret that only contains a placeholder", () => {
    // Assembled at run time around each placeholder, so no such value is written in this file.
    const head = ["SYN", "THETIC", "PART", "A"].join(""), tail = ["SYN", "THETIC", "PART", "B"].join("");
    for (const placeholder of PLACEHOLDERS) {
      delete (globalThis as any)[registryKey];
      const secret = head + placeholder + tail;
      expect(isRedactionPlaceholder(secret)).toBe(false);
      registerSecret(secret);
      expect(getRegisteredSecrets()).toContain(secret);
      for (const text of [`note ${secret} end`, JSON.stringify({ note: "PUBLIC_CONTENT", value: secret })]) {
        const out = scrubAttribute(text, getRegisteredSecrets());
        expect(out).not.toContain(head);
        expect(out).not.toContain(tail);
      }
    }
    for (const spelled of ["[REDACTED]@", "Bearer [REDACTED]", "x".repeat(9) + "...[truncated]", '"[REDACTED]"']) expect(isRedactionPlaceholder(spelled)).toBe(false);
  });
  it("registers and masks values assembled around a placeholder, and does not learn a bare placeholder", () => {
    const pad = ["Q", "7", "Z", "4", "K", "9"].join("");
    const assembled = [["abc", "<redacted>", "def", pad], ["x", "[hidden]", "y", pad, pad]].map(parts => parts.join(""));
    for (const secret of assembled) {
      delete (globalThis as any)[registryKey];
      expect(secret.length).toBeGreaterThanOrEqual(16);
      registerSecret(secret);
      expect(getRegisteredSecrets()).toEqual([secret]);
      const known = getRegisteredSecrets();
      // As written, inside JSON, and with its JSON escapes spelled out (every non-alphanumeric character as \uXXXX).
      const escaped = JSON.stringify({ note: "PUBLIC_CONTENT", value: secret }).replace(/[<>\[\]]/g, c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
      for (const text of [`note ${secret} end`, JSON.stringify({ note: "PUBLIC_CONTENT", value: secret }), escaped]) {
        for (const out of [scrubAttribute(text, known), scrubText(text, known), scrubValue(text, known) as string]) {
          const shown = out.replace(/\\u([0-9a-f]{4})/gi, (_, hex) => String.fromCharCode(parseInt(hex, 16)));
          expect(shown).not.toContain(secret);
          expect(shown).not.toContain(secret.slice(0, 4));
          expect(shown).not.toContain(secret.slice(-4));
        }
      }
    }
    delete (globalThis as any)[registryKey];
    for (const bare of ["<redacted>", "[REDACTED]", "<omitted: media>"]) registerSecret(bare);
    expect(getRegisteredSecrets()).toEqual([]);
  });
  it("what discovery reads from redacted credential pairs is not learned", () => {
    const sources = PLACEHOLDERS.map(value => ({ password: value, api_key: value, note: `password: ${value}` }));
    for (const secret of discoverSecrets(sources)) registerSecret(secret);
    expect(getRegisteredSecrets()).toEqual([]);
    for (const secret of discoverSecrets([{ password: "SYNTHETIC_REAL_CREDENTIAL_2" }])) registerSecret(secret);
    expect(getRegisteredSecrets()).toEqual(["SYNTHETIC_REAL_CREDENTIAL_2"]);
  });
  it("an older copy's shared holder neither learns a placeholder through this copy nor hands one back", () => {
    const learned: string[] = [];
    // The cross-copy protocol of a copy that predates the placeholder rule: it keeps whatever it is given.
    (globalThis as any)[registryKey] = Object.freeze({ register(value: unknown) { if (typeof value === "string") learned.push(value); }, values: () => Object.freeze([...learned]) });
    for (const value of PLACEHOLDERS) registerSecret(value);
    expect(learned).toEqual([]);
    learned.push("[REDACTED]", "SYNTHETIC_REAL_CREDENTIAL_3", "<omitted: media>");
    expect(getRegisteredSecrets()).toEqual(["SYNTHETIC_REAL_CREDENTIAL_3"]);
  });
  it("a read after placeholders were offered is the read of a fresh process", () => {
    const encoded = "tool result: " + JSON.stringify({ content: "service:\n  [REDACTED]\n  public: retained" });
    const fresh = scrubAttribute(encoded, getRegisteredSecrets());
    for (const value of PLACEHOLDERS) registerSecret(value);
    expect(scrubAttribute(encoded, getRegisteredSecrets())).toBe(fresh);
    expect(fresh).toContain("public: retained");
  });
});

describe("a JSON text cut at a display limit keeps its public text", () => {
  const payload = (size: number) => {
    const value = { clientSecretKey: "SYNTHETIC_CUT_CREDENTIAL", visible: "PUBLIC_CONTENT", padding: "" };
    value.padding = "x".repeat(size - JSON.stringify(value).length);
    return JSON.stringify(value);
  };
  it("masks only the credential member's value", () => {
    for (const size of [21000, 1048576]) {
      const cut = payload(size).slice(0, 20000);
      for (const out of [scrubAttribute(cut), scrubValue(cut), scrubAttribute(cut, ["SYNTHETIC_CUT_CREDENTIAL"])]) {
        expect(out).toContain("PUBLIC_CONTENT");
        expect(out).toContain('"clientSecretKey":"<redacted>"');
        expect(out).not.toContain("SYNTHETIC_CUT_CREDENTIAL");
        expect(out.length).toBe(cut.length - "SYNTHETIC_CUT_CREDENTIAL".length + "<redacted>".length);
      }
    }
  });
  it("masks a credential whose value the cut falls inside, at every depth of the cut", () => {
    const text = '{"visible":"PUBLIC_CONTENT","nested":{"password":"QQQQPWQQQQPWQQQQ","list":[1,{"token":"ZZZZTKZZZZTKZZZZ"}]}}';
    for (let end = 1; end < text.length; end++) {
      const out = scrubAttribute(text.slice(0, end));
      for (const marker of ["QQQQPWQQQQPWQQQQ", "ZZZZTKZZZZTKZZZZ"])
        for (let i = 0; i + 4 <= marker.length; i++) expect(out).not.toContain(marker.slice(i, i + 4));
      // A cut between a credential member name and its value keeps the whole-text rule; any other cut keeps the public member.
      if (/"(?:password|token)":?$/.test(text.slice(0, end))) expect(out).toBe("<redacted>");
      else if (end > '{"visible":"PUBLIC_CONTENT"'.length) expect(out).toContain("PUBLIC_CONTENT");
    }
  });
  it("hides the part of a known secret a cut leaves at the end", () => {
    const secret = "SYNTHETIC_KNOWN_SECRET_12345";
    for (let k = 1; k < secret.length; k++) {
      const out = scrubAttribute('{"note":"PUBLIC_CONTENT","other":"' + secret.slice(0, k), [secret]);
      expect(out).toContain("PUBLIC_CONTENT");
      if (k >= 4) for (let i = 0; i + 4 <= k; i++) expect(out).not.toContain(secret.slice(i, i + 4));
    }
  });
  it("hides a known secret the cut text spells with JSON escapes", () => {
    const secret = "QQQQESCAPEDQQQQ1";
    const spell = (text: string, at: number) => text.slice(0, at) + "\\u" + text.charCodeAt(at).toString(16).padStart(4, "0") + text.slice(at + 1);
    for (let at = 0; at < secret.length; at++) for (let k = 4; k <= secret.length; k++) {
      const piece = secret.slice(0, k);
      const source = at < k ? spell(piece, at) : piece;
      for (const cut of [source, source + "\\u00", source + "\\"]) {
        const out = scrubAttribute('{"note":"PUBLIC_CONTENT","other":"' + cut, [secret]);
        const shown = out.replace(/\\u([0-9a-f]{4})/g, (_, hex) => String.fromCharCode(parseInt(hex, 16)));
        for (let i = 0; i + 4 <= k; i++) expect(shown).not.toContain(secret.slice(i, i + 4));
      }
    }
  });
  it("keeps the public member when the cut falls inside a literal, a number or an escape", () => {
    for (const tail of ["tru", "fals", "nul", "1e", "1.5e+", "-", "1.", '"\\u00', '"ab\\', "NaN", "-Infin"]) {
      const out = scrubAttribute('{"visible":"PUBLIC_CONTENT","password":"QQQQPWQQQQPWQQQQ","tail":' + tail);
      expect(out).toContain("PUBLIC_CONTENT");
      expect(out).not.toContain("QQQQPW");
    }
  });
  it("reads its own output of a cut text the same way again", () => {
    const secret = "QQQQKNOWNQQQQ123";
    for (const text of ['401 {"n":14142135', '{"visible":"PUBLIC_CONTENT","password":"QQQQPWQQQQPWQQQQ","tail":tru',
      '{"visible":"PUBLIC_CONTENT","password":{"a":1},"x":"y', '{"note":"PUBLIC_CONTENT","other":"QQQQKNOWN', '[{"token":"ZZZZTKZZZZTKZZZZ"},{"note":"PUBLIC']) {
      for (const known of [[], [secret], ["14142135"]]) {
        const once = scrubAttribute(text, known);
        expect(scrubAttribute(once, known)).toBe(once);
        expect(scrubText(once, known)).toBe(scrubText(text, known));
      }
    }
  });
  it("keeps the media and whole-field rules that do not depend on the cut", () => {
    expect(scrubAttribute('{"audio":{"data":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA')).toBe("<omitted: incomplete audio>");
    expect(scrubAttribute('{"note":"PUBLIC","x":"' + "iVBORw0KGgoAAAANSUhEUgAA".repeat(100))).toMatch(/<omitted: [0-9]+ base64 chars>$/);
    // Not a cut prefix: a complete JSON value followed by more text keeps the whole-field rule.
    expect(scrubAttribute('{"note": "hello", "password": "pw123456789"}\nlog', ["pw123456789"])).toBe("<redacted>");
    // A credential name spelled with escapes in a cut prefix is still masked.
    const escaped = scrubAttribute('{"pass\\u0077ord":"ZZZZESCAPEDZZZZ","note":"PUBLIC');
    expect(escaped).not.toContain("ZZZZESCAPEDZZZZ");
  });
});

describe("the cut JSON prefix read stays linear", () => {
  // 4x input at most about 5x time (a 40 ms floor absorbs timer noise), on the shapes the new read adds work for: a tail that
  // self-overlaps 1024 registered secrets, cut prefixes nested to the depth limit, a tail of escapes, and members past the node budget.
  const secrets = Array.from({ length: 1024 }, (_, i) => "a".repeat(250) + i.toString(36).padStart(5, "b"));
  const shapes: [string, (n: number) => string, string[]][] = [
    ["self-overlapping tail", n => '{"note":"PUBLIC","x":"' + "a".repeat(n), secrets],
    ["nested cut prefixes", n => '{"v":"PUBLIC",' + '"o":{'.repeat(30) + '"s":"' + "x".repeat(n), []],
    ["a tail of escapes", n => '{"note":"PUBLIC","x":"' + "\\u0061".repeat(Math.ceil(n / 6)), secrets],
    ["members past the node budget", n => "{" + '"k":"v",'.repeat(Math.ceil(n / 8)) + '"t":"', []],
  ];
  test.each(shapes)("%s", (_name, make, known) => {
    let previous = 0;
    for (const size of [25_000, 100_000, 400_000]) {
      const text = make(size), start = process.hrtime.bigint();
      expect(typeof scrubAttribute(text, known)).toBe("string");
      const elapsed = Number(process.hrtime.bigint() - start) / 1e6;
      if (previous >= 40) expect({ size, grew: elapsed / previous <= 5.5 }).toEqual({ size, grew: true });
      previous = elapsed;
    }
  }, 120_000);
});

describe("a cut JSON text whose names are escaped or whose known secrets are encoded is omitted whole", () => {
  // Every value is assembled at run time from parts; the checks count shown 4-character windows and do not print one.
  const value = ["QZ7K", "W9XJ", "R2VM", "L8TB", "N4HD"].join("");
  const unescape = (text: string) => text.replace(/\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))/g, (_, hex, simple) =>
    hex ? String.fromCharCode(parseInt(hex, 16)) : ({ b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" } as Record<string, string>)[simple] ?? simple);
  const percent = (text: string) => [...Buffer.from(text)].map(b => "%" + b.toString(16).toUpperCase().padStart(2, "0")).join("");
  const views = (out: string) => {
    const all = [out];
    for (let i = 0; i < 3; i++) all.push(unescape(all[all.length - 1]));
    try { all.push(decodeURIComponent(out)); } catch { /* not percent-encoded */ }
    for (const run of out.match(/[A-Za-z0-9+/_-]{6,}/g) ?? []) for (let at = 0; at < 4; at++)
      all.push(Buffer.from(run.slice(at).replace(/-/g, "+").replace(/_/g, "/"), "base64").toString("latin1"));
    return all;
  };
  // How many 4-character windows of the secret any spelling of the output shows (raw, JSON-decoded, percent-decoded, base64-decoded,
  // or the secret's own percent and base64 spellings).
  const shown = (out: unknown, secret: string) => {
    const text = typeof out === "string" ? out : JSON.stringify(out), read = views(text);
    const spelled = [percent(secret), Buffer.from(secret).toString("base64"), Buffer.from(secret).toString("base64url")];
    let n = 0;
    for (let i = 0; i + 4 <= secret.length; i++) if (read.some(view => view.includes(secret.slice(i, i + 4)))) n++;
    for (const form of spelled) for (let i = 0; i + 8 <= form.length; i++) if (text.includes(form.slice(i, i + 8))) n++;
    return n;
  };
  const apis = (text: string, known: string[]) => [scrubAttribute(text, known), scrubText(text, known), scrubValue(text, known)];
  const escapedNames = () => {
    const names: string[] = [];
    for (const name of ["password", "api_key", "apiKey", "secret", "token", "authorization", "access_token", "client_secret", "passwd"])
      for (let at = 0; at < name.length; at++) for (const upper of [false, true]) {
        const hex = name.charCodeAt(at).toString(16).padStart(4, "0");
        names.push(name.slice(0, at) + "\\u" + (upper ? hex.toUpperCase() : hex) + name.slice(at + 1));
      }
    return names;
  };
  it("shape 1: a credential name spelled with escapes after a prose prefix", () => {
    for (const name of escapedNames()) for (const text of ['401 {"' + name + '":"' + value.slice(0, 14), '401 {"' + name + '":"' + value + '","z":"ab',
      '{"note":"PUBLIC_CONTENT","' + name + '":"' + value.slice(0, 14), JSON.stringify('401 {"' + name + '":"' + value.slice(0, 14))])
      for (const out of apis(text, [])) expect({ name: name.length, shown: shown(out, value) }).toEqual({ name: name.length, shown: 0 });
  });
  it("shape 1, nested: the same inside a JSON string that quotes it with escaped quotes", () => {
    for (const name of escapedNames()) for (const spelled of [name, name.replace("\\u", "\\\\u")])
      for (const text of ['{"m":"401 {\\"' + spelled + '\\":\\"' + value + '\\",\\"z\\":\\"abc', '{"m":"401 {\\"' + spelled + '\\":\\"' + value.slice(0, 14)])
        for (const out of apis(text, [])) expect({ name: name.length, shown: shown(out, value) }).toEqual({ name: name.length, shown: 0 });
  });
  it("shape 2: an escaped quote in a member name, the cut inside the value", () => {
    for (const name of ['password\\"x', 'pass\\"word', 'x\\"password', 'token\\"', 'api_key\\"\\"'])
      for (const text of ['{"' + name + '":"' + value.slice(0, 14), '401 {"' + name + '":"' + value.slice(0, 14), '{"note":"PUBLIC_CONTENT","' + name + '":"' + value.slice(0, 14)])
        for (const out of apis(text, [])) expect({ name: name.length, shown: shown(out, value) }).toEqual({ name: name.length, shown: 0 });
  });
  it("shape 3: a registered secret percent-encoded or in base64 in a public member", () => {
    const spellings = [percent(value), percent(value).toLowerCase(), Buffer.from(value).toString("base64"), Buffer.from(value).toString("base64url"),
      Buffer.from("ab" + value).toString("base64"), percent(value).slice(0, 40), Buffer.from(value).toString("base64").slice(0, 16)];
    // The first characters of a secret are hidden where the cut ends them (as in raw spelling); a whole secret anywhere.
    for (const [k, spelled] of spellings.entries()) for (const text of (k < 5 ? ['{"note":"PUBLIC_CONTENT","other":"' + spelled + '","x":"ab',
      '401 {"note":"PUBLIC_CONTENT","other":"' + spelled + '","x":"ab'] : []).concat(['{"note":"PUBLIC_CONTENT","other":"' + spelled, '401 {"note":"PUBLIC_CONTENT","other":"' + spelled]))
      for (const out of apis(text, [value])) expect({ k, shown: shown(out, value) }).toEqual({ k, shown: 0 });
  });
  it("shape 4: a JSON-escaped registered secret that holds the placeholder", () => {
    const secret = ["ABCD", "EFGH"].join("") + "<redacted>" + ["IJKL", "MNOP"].join("");
    const spell = (text: string, at: number) => text.slice(0, at) + "\\u" + text.charCodeAt(at).toString(16).padStart(4, "0") + text.slice(at + 1);
    const outside = (text: string) => text.split("<redacted>").join("");
    for (let at = 0; at < secret.length; at++) for (const text of ['{"note":"PUBLIC_CONTENT","other":"' + spell(secret, at) + '","x":"ab',
      '401 {"note":"PUBLIC_CONTENT","other":"' + spell(secret, at) + '","x":"ab', '{"note":"PUBLIC_CONTENT","other":"' + spell(secret, at)])
      for (const out of apis(text, [secret])) expect({ at, shown: shown(outside(typeof out === "string" ? out : JSON.stringify(out)), outside(secret)) }).toEqual({ at, shown: 0 });
  });
});

describe("a cut JSON text whose known secret is encoded inside a JSON-escaped layer is omitted whole", () => {
  const value = ["QZ7K", "W9XJ", "R2VM", "L8TB", "N4HD"].join(""), spaced = ["QZ7K W9XJ", "R2VM L8TB", "N4HD"].join(" ");
  const percent = (text: string) => [...Buffer.from(text)].map(b => "%" + b.toString(16).toUpperCase().padStart(2, "0")).join("");
  const unescape = (text: string) => text.replace(/\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))/g, (_, hex, simple) => hex ? String.fromCharCode(parseInt(hex, 16)) : simple);
  const views = (out: string) => {
    const all = [out, unescape(out), unescape(unescape(out))];
    for (const view of all.slice()) {
      try { all.push(decodeURIComponent(view), decodeURIComponent(view.replace(/\+/g, " "))); } catch { /* not percent-encoded */ }
      for (const run of view.match(/[A-Za-z0-9+/_-]{6,}/g) ?? []) for (let at = 0; at < 4; at++) all.push(Buffer.from(run.slice(at), "base64").toString("latin1"));
    }
    return all;
  };
  const shown = (out: unknown, secret: string) => {
    const read = views(typeof out === "string" ? out : JSON.stringify(out));
    let n = 0;
    for (let i = 0; i + 4 <= secret.length; i++) if (read.some(view => view.includes(secret.slice(i, i + 4)))) n++;
    return n;
  };
  it("a percent form whose percent signs are JSON escapes, base64 with escaped slashes or one escaped character, and '+' for a space", () => {
    // A secret whose base64 holds '/' (bytes 0x3f), built from parts.
    const slashy = ["??", "?>", "~~", "QZ7K", "W9XJ"].join(""), slashed = Buffer.from(slashy).toString("base64");
    const forms: [string, string][] = [[percent(value).replace(/%/g, "\\u0025"), value], [percent(value).replace("%", "\\u0025"), value],
      [slashed.replace(/\//g, "\\/"), slashy], [Buffer.from(value).toString("base64").replace(/^(.)/, c => "\\u00" + c.charCodeAt(0).toString(16)), value],
      [spaced.replace(/ /g, "+"), spaced]];
    for (const [k, [spelled, secret]] of forms.entries()) for (let end = 8; end <= spelled.length; end++)
      for (const text of ['{"note":"PUBLIC_CONTENT","other":"' + spelled.slice(0, end), '401 {"note":"PUBLIC_CONTENT","other":"' + spelled.slice(0, end) + (end === spelled.length ? '","x":"ab' : "")]) {
        if (/\\(?:u[0-9a-fA-F]{0,3})?$/.test(text)) continue;
        for (const out of [scrubAttribute(text, [secret]), scrubText(text, [secret]), scrubValue(text, [secret])])
          expect({ k, end, shown: shown(out, secret) }).toEqual({ k, end, shown: 0 });
      }
  });
  it("a long plain cut text keeps its public text when a secret is registered", () => {
    const words = Array.from({ length: 12000 }, (_, i) => "word" + i.toString(36)).join(" ");
    const text = '{"note":"PUBLIC_CONTENT","other":"' + words;
    for (const out of [scrubAttribute(text, [value]), scrubText(text, [value])]) expect(out.includes("PUBLIC_CONTENT")).toBe(true);
  });
});

describe("the placeholder match stays linear", () => {
  it("reads a long bracketed value without a closing bracket in linear time", () => {
    let previous = 0;
    for (const size of [20_000, 80_000, 320_000]) {
      const text = "[" + "hidden ".repeat(Math.ceil(size / 7)), start = process.hrtime.bigint();
      expect(isRedactionPlaceholder(text)).toBe(false);
      const elapsed = Number(process.hrtime.bigint() - start) / 1e6;
      if (previous >= 5) expect({ size, grew: elapsed / previous <= 6 }).toEqual({ size, grew: true });
      previous = elapsed;
    }
    expect(isRedactionPlaceholder("[" + "x".repeat(64) + "redacted" + "y".repeat(64) + "]")).toBe(true);
    expect(isRedactionPlaceholder("[" + "x".repeat(65) + "redacted]")).toBe(false);
  });
});
