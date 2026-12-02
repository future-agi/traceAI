import { privacyFilter } from "../export-privacy";
import { credentialSecrets, discoverSecrets, isRedactionMarker } from "../privacy-runtime";
import { getRegisteredSecrets, registerSecret, seedSecrets } from "../secrets";

// Bracketed markers that redaction (for example an agent host) writes in place of a hidden value. Like the placeholder, they stand
// for a value already hidden, so they are never learned as known secrets: a learned marker would replace every later copy of it.
const MARKERS = ["[REDACTED]", "[REDACTED_EMAIL]", "[REDACTED_LOCATION]", "[REDACTED_SIZE_LIMIT]", "[REDACTED_DEPTH_LIMIT]"];
const quote = (value: string) => JSON.stringify(value);
const KEY = Symbol.for("traceai.secrets");

const saved = { ...process.env };
beforeEach(() => { for (const key of Object.keys(process.env)) if (/^(FI_|OTEL_)/.test(key)) delete process.env[key]; });
afterEach(() => { process.env = { ...saved }; });

let spans = 0;
function fixture(attributes: Record<string, unknown>): any {
  const ctx = { traceId: "1".repeat(32), spanId: String(++spans).padStart(16, "0"), traceFlags: 1 };
  return { _spanContext: ctx, spanContext: () => ctx, attributes, name: "span prose", kind: 2,
    startTime: [1, 0], endTime: [2, 0], duration: [1, 0], ended: true, status: { code: 1 },
    resource: { attributes: {} }, instrumentationScope: { name: "scope prose" }, events: [], links: [] };
}

describe("a bracketed redaction marker is never a known secret", () => {
  test("a whole marker, trimmed of whitespace and read through JSON string literals", () => {
    for (const marker of MARKERS) {
      for (const value of [marker, " " + marker, marker + "\n", "\t" + marker + " \r\n", quote(marker), quote(quote(marker)), " " + quote(marker + "\n") + " "])
        expect({ value, marker: isRedactionMarker(value) }).toEqual({ value, marker: true });
    }
  });

  test("text around a marker, other bracket text and other values are not markers", () => {
    for (const value of ["[REDACTED] tail", "x[REDACTED]", "x [REDACTED]", "[REDACTED]x", "[REDACTED][REDACTED]", "[REDACTEDX]", "[redacted]",
      "[REDACTED_email]", "[REDACTED_]", "[[REDACTED]]", quote("[REDACTED] tail"), "\"[REDACTED]", "<redacted>", "synthetic-session-value", ""])
      expect({ value, marker: isRedactionMarker(value) }).toEqual({ value, marker: false });
    for (const value of [undefined, null, 42, true, { value: "[REDACTED]" }, ["[REDACTED]"]])
      expect(isRedactionMarker(value)).toBe(false);
  });

  test("discovery refuses a marker at a credential-named path in every form, and still learns other values there", () => {
    for (const name of ["session", "key", "auth_header", "api_token"]) {
      for (const marker of MARKERS) {
        for (const value of [marker, marker + "\n", "  " + marker, quote(marker), quote(quote(marker))]) {
          expect(discoverSecrets([{ [name]: value, visible: "public-sibling" }])).toEqual([]);
          expect(discoverSecrets([JSON.stringify({ [name]: value, visible: "public-sibling" })])).toEqual([]);
          expect(discoverSecrets([JSON.stringify({ log: JSON.stringify({ [name]: value }) })])).toEqual([]);
        }
      }
      expect(discoverSecrets([{ [name]: "synthetic-control-value" }])).toEqual(["synthetic-control-value"]);
      // A marker with other text is a value like any other.
      expect(discoverSecrets([{ [name]: "[REDACTED] tail" }])).toEqual(["[REDACTED] tail"]);
      expect(discoverSecrets([{ [name]: "x[REDACTED]" }])).toEqual(["x[REDACTED]"]);
    }
    // Array items under a credential-named path.
    expect(discoverSecrets([{ session: ["[REDACTED_EMAIL]", "[REDACTED]\n"] }])).toEqual([]);
    // A value cut at a depth limit inside a JSON-encoded string.
    let deep: unknown = { session: quote("[REDACTED_DEPTH_LIMIT]"), visible: "public-sibling" };
    for (let i = 0; i < 15; i++) deep = { a: deep };
    expect(discoverSecrets([deep])).toEqual([]);
    expect(discoverSecrets([JSON.stringify(deep)])).toEqual([]);
  });

  test("an authorization value whose credential is a marker is learned in neither form", () => {
    for (const value of ["Bearer [REDACTED]", "Basic [REDACTED]\n", "[REDACTED]", " Bearer [REDACTED]", "token " + quote("[REDACTED_EMAIL]")])
      expect({ value, secrets: discoverSecrets([{ authorization: value }]) }).toEqual({ value, secrets: [] });
    expect(discoverSecrets([{ authorization: "Bearer synthetic-token-value" }])).toEqual(["Bearer synthetic-token-value", "synthetic-token-value"]);
    // A first word that is not a scheme word: the whole value is learned; the marker after it is not learned on its own.
    for (const separator of [" ", "\n"]) for (const marker of ["[REDACTED]", quote("[REDACTED]")]) {
      const value = "synthetic-credential-0001" + separator + marker;
      expect(discoverSecrets([{ authorization: value }])).toEqual([value]);
    }
  });

  test("a scheme word with a marker as its credential is refused at every credential-named path", () => {
    for (const name of ["session", "key", "auth_header", "api_token"]) {
      for (const value of ["Token [REDACTED]", "Bearer [REDACTED]", "basic [REDACTED_EMAIL]\n", "Digest " + quote("[REDACTED]")]) {
        expect({ name, value, secrets: discoverSecrets([{ [name]: value, visible: "public-sibling" }]) }).toEqual({ name, value, secrets: [] });
        expect({ name, value, secrets: discoverSecrets([JSON.stringify({ [name]: value })]) }).toEqual({ name, value, secrets: [] });
      }
      // Controls: a scheme word with another credential, and a first word that is not a scheme word, are learned whole.
      expect(discoverSecrets([{ [name]: "Token synthetic-session-value" }])).toEqual(["Token synthetic-session-value"]);
      expect(discoverSecrets([{ [name]: "synthetic-word [REDACTED]" }])).toEqual(["synthetic-word [REDACTED]"]);
      // A scheme word followed by more than a whole marker reaches the remainder check and is learned whole.
      for (const value of ["Bearer [REDACTED] tail", "Bearer x[REDACTED]", "Bearer Bearer [REDACTED]", "Token sk-live-[REDACTED]-9f3c", "Token " + quote("[REDACTED] tail")])
        expect({ name, value, secrets: discoverSecrets([{ [name]: value }]) }).toEqual({ name, value, secrets: [value] });
    }
  });

  test("query pairs whose value is a marker are refused, raw or percent-encoded", () => {
    for (const text of [
      "GET /v1/items?key=[REDACTED] 200",
      "GET /callback?session=[REDACTED_EMAIL] 200",
      "GET /callback?session=%5BREDACTED_EMAIL%5D 200",
      "https://example.invalid/callback?token=%5BREDACTED%5D&model=keep",
      "https://example.invalid/callback?session=%20%5BREDACTED_LOCATION%5D%20",
      // A scheme word and a marker, spelled with "+" or "%20": neither spelling is learned.
      "GET /cb?auth=Bearer+[REDACTED] 200",
      "GET /cb?token=Bearer%20%5BREDACTED%5D 200",
    ]) expect({ text, secrets: discoverSecrets([text]) }).toEqual({ text, secrets: [] });
    // Control: a scheme word with another value is learned in both spellings.
    expect(discoverSecrets(["GET /cb?auth=Bearer+synthetic-token-value 200"])).toEqual(expect.arrayContaining(["Bearer+synthetic-token-value"]));
    // Control: other values in the same pairs are learned.
    expect(discoverSecrets(["GET /callback?session=synthetic-session-value 200"])).toEqual(["synthetic-session-value"]);
    expect(discoverSecrets(["https://example.invalid/callback?token=synthetic-token-value"])).toEqual(["synthetic-token-value"]);
  });

  test("query pairs whose marker prose punctuation follows are refused, raw or percent-encoded", () => {
    for (const text of [
      "GET /cb?key=[REDACTED], then",
      "GET /callback?session=[REDACTED_EMAIL]. Then",
      "see /cb?key=[REDACTED]; and",
      "(see /cb?token=[REDACTED_LOCATION]) for",
      "GET /cb?key=[REDACTED]?! ok",
      "GET /cb?key=[REDACTED]]: ok",
      "https://example.invalid/cb?token=%5BREDACTED%5D%2C&model=keep",
      "https://example.invalid/cb?session=%5BREDACTED_EMAIL%5D.",
      "https://example.invalid/cb?session=%5BREDACTED%5D%20%2E%20",
      // A scheme word and a marker that punctuation follows.
      "GET /cb?auth=Bearer+[REDACTED], then",
      "GET /cb?token=Bearer%20%5BREDACTED%5D. Then",
      // Markdown code and emphasis marks around a URL, alone or with punctuation after them.
      "`https://example.invalid/cb?key=[REDACTED]`",
      "see `https://example.invalid/cb?key=[REDACTED]`. Then",
      "**https://example.invalid/cb?session=[REDACTED_EMAIL]** ok",
      "*https://example.invalid/cb?token=[REDACTED_LOCATION]*, then",
      "https://example.invalid/cb?token=%5BREDACTED%5D%60",
      "https://example.invalid/cb?token=%5BREDACTED%5D%2A%2A",
      "`https://example.invalid/cb?auth=Bearer+[REDACTED]`",
      // Quotes and a closing brace after a URL, as in quoted prose or a Python-style dict.
      "{'url': 'https://example.invalid/cb?key=[REDACTED]'}",
      "see 'https://example.invalid/cb?key=[REDACTED]', then",
      "https://example.invalid/cb?token=%5BREDACTED%5D%22",
      // A JSON-quoted marker that punctuation follows, read through its closing quote.
      "https://example.invalid/cb?key=%22%5BREDACTED%5D%22%2C",
      "https://example.invalid/cb?key=%22%5BREDACTED_EMAIL%5D%22.",
    ]) expect({ text, secrets: discoverSecrets([text]) }).toEqual({ text, secrets: [] });
    // Control: a quoted value with other text before its closing quote is still learned.
    expect(discoverSecrets(["https://example.invalid/cb?key=%22%5BREDACTED%5Dx%22%2C"])).not.toEqual([]);
  });

  test("query pairs whose marker a capped text cuts before its closing bracket are refused, raw or percent-encoded", () => {
    for (const text of [
      "GET /cb?key=[REDACTE",
      "GET /cb?key=[REDACTED",
      "GET /cb?session=[REDACTED_",
      "GET /cb?session=[REDACTED_EM",
      "GET /cb?session=[REDACTED_SIZE_LI",
      "GET /cb?key=%5BREDAC",
      "GET /cb?key=%5BREDACTE",
      "GET /cb?key=%5BREDACTED",
      "GET /cb?session=%5BREDACTED_EMAI",
      // Cut inside the closing bracket's escape.
      "GET /cb?key=%5BREDACTED%5",
      "GET /cb?key=%5BREDACTED%",
      "https://example.invalid/cb?model=keep&token=%5BREDACTED_EMAIL%5",
      // A scheme word and a cut marker.
      "GET /cb?auth=Bearer+[REDACTE",
      "GET /cb?auth=Bearer%20%5BREDACTED_EM",
    ]) expect({ text, secrets: discoverSecrets([text]) }).toEqual({ text, secrets: [] });
  });

  test("query values with other text around a marker or a bracket are still learned", () => {
    for (const [text, secrets] of [
      // Text after the closing bracket that is not punctuation, or punctuation with text after it: a value like any other, as at any
      // other credential-named path. Learning it replaces only later copies of the whole value, never a bare marker.
      ["GET /cb?key=[REDACTED]x 200", ["[REDACTED]x"]],
      ["GET /cb?key=[REDACTED],x 200", ["[REDACTED],x"]],
      ["GET /cb?key=[REDACTED]-synthetic 200", ["[REDACTED]-synthetic"]],
      ["GET /cb?key=[REDACTED]`x 200", ["[REDACTED]`x"]],
      ["GET /cb?key=[REDACTED]**x 200", ["[REDACTED]**x"]],
      ["GET /cb?key=synthetic-value` 200", ["synthetic-value`"]],
      ["GET /cb?key=x[REDACTED] 200", ["x[REDACTED]"]],
      ["GET /cb?key=x[REDACTED], then", ["x[REDACTED],"]],
      // Bracket text that is not a marker, with or without punctuation after it.
      ["GET /cb?key=synthetic[1]value 200", ["synthetic[1]value"]],
      ["GET /cb?key=synthetic-value[1]. Then", ["synthetic-value[1]."]],
      ["GET /cb?key=[synthetic-value]. Then", ["[synthetic-value]."]],
      ["GET /cb?key=[REDACTEDX], then", ["[REDACTEDX],"]],
      ["GET /cb?key=[redacted-value 200", ["[redacted-value"]],
      ["GET /cb?key=[REDACTED_email 200", ["[REDACTED_email"]],
      // A first word that is not a scheme word, before a cut marker.
      ["GET /cb?auth=synthetic+[REDACTE", ["synthetic+[REDACTE", "synthetic [REDACTE"]],
      // A scheme word before bracket text that is not the start of a marker.
      ["GET /cb?auth=Bearer+[synthetic-value", ["Bearer+[synthetic-value", "Bearer [synthetic-value"]],
    ] as [string, string[]][]) expect({ text, secrets: discoverSecrets([text]) }).toEqual({ text, secrets });
  });

  test("credential headers and configured values never yield a marker", () => {
    expect(credentialSecrets({ "x-session-token": "[REDACTED]", cookie: " [REDACTED_EMAIL]\n", "x-auth-token": "synthetic-header-value" },
      ["[REDACTED_LOCATION]", quote("[REDACTED]")])).toEqual(["synthetic-header-value"]);
    // An authorization header whose credential is a marker, and a scheme word with a marker at another credential header, are refused as
    // discovery refuses them; an authorization header with another credential is kept in both forms.
    expect(credentialSecrets({ authorization: "Bearer [REDACTED]", "x-auth-token": "Token [REDACTED]\n", "x-session-token": "synthetic-header-value" }))
      .toEqual(["synthetic-header-value"]);
    expect(credentialSecrets({ authorization: "Bearer synthetic-header-token", "x-auth-token": "Token [REDACTED]" }))
      .toEqual(["Bearer synthetic-header-token", "synthetic-header-token"]);
    expect(credentialSecrets({ authorization: "synthetic-credential-0001 [REDACTED]" })).toEqual(["synthetic-credential-0001 [REDACTED]"]);
  });

  test("the process registry ignores markers, including those an earlier copy's registry holds", () => {
    for (const marker of MARKERS) for (const value of [marker, marker + "\n", quote(marker)]) registerSecret(value);
    for (const value of ["Bearer [REDACTED]", "Token [REDACTED_EMAIL]", " basic [REDACTED]\n"]) registerSecret(value);
    registerSecret("synthetic-registered-value");
    expect(getRegisteredSecrets()).toContain("synthetic-registered-value");
    // Read on the raw holder: getRegisteredSecrets() drops markers on read, so it cannot show whether one was stored.
    expect(((globalThis as any)[KEY].values() as readonly string[]).filter(value => value.includes("[REDACTED"))).toEqual([]);
    expect(getRegisteredSecrets()).toBe(getRegisteredSecrets());

    // A holder installed by an earlier copy of fi-core keeps its own register() and values().
    const own = Object.getOwnPropertyDescriptor(globalThis, KEY);
    const received: unknown[] = [];
    const held = Object.freeze(["synthetic-older-copy-value", "[REDACTED_EMAIL]", "Bearer [REDACTED]", "Token [REDACTED]"]);
    try {
      Object.defineProperty(globalThis, KEY, { configurable: true, value: Object.freeze({ register(value: unknown) { received.push(value); }, values: () => held }) });
      registerSecret("[REDACTED]");
      registerSecret(" " + quote("[REDACTED_EMAIL]"));
      registerSecret("Bearer [REDACTED]");
      registerSecret("synthetic-older-copy-other");
      expect(received).toEqual(["synthetic-older-copy-other"]);
      expect(getRegisteredSecrets()).toEqual(["synthetic-older-copy-value"]);
      expect(getRegisteredSecrets()).toBe(getRegisteredSecrets());
    } finally {
      if (own) Object.defineProperty(globalThis, KEY, own);
      else delete (globalThis as any)[KEY];
    }
  });

  test("the holder's own register() refuses markers, as an earlier copy's registerSecret calls it directly", () => {
    registerSecret("synthetic-holder-value");
    const holder = (globalThis as any)[KEY] as { register(value: unknown): void; values(): readonly string[] };
    for (const marker of MARKERS) for (const value of [marker, marker + "\n", " " + quote(marker)]) holder.register(value);
    holder.register("[REDACTED]");
    holder.register(" " + quote("[REDACTED_EMAIL]"));
    holder.register("Bearer [REDACTED]");
    holder.register("Token [REDACTED]");
    holder.register("synthetic-holder-other");
    expect(holder.values()).toEqual(expect.arrayContaining(["synthetic-holder-value", "synthetic-holder-other"]));
    expect(holder.values().filter(value => value.includes("[REDACTED"))).toEqual([]);
  });

  test("seeding from the environment skips masked credential values", () => {
    seedSecrets({ API_TOKEN: "Bearer [REDACTED]", SERVICE_SECRET: "[REDACTED]", OTHER_TOKEN: "synthetic-seeded-value" });
    expect(getRegisteredSecrets()).toContain("synthetic-seeded-value");
    expect(((globalThis as any)[KEY].values() as readonly string[]).filter(value => value.includes("[REDACTED"))).toEqual([]);
  });

  test("a marker exported at a credential-named path does not change later markers at export", () => {
    const filter = privacyFilter();
    filter.span(fixture({ "input.value": JSON.stringify({ session: "[REDACTED]", key: "[REDACTED_EMAIL]\n", visible: "public-sibling" }) }));
    filter.span(fixture({ "input.value": "GET /v1/items?key=[REDACTED] 200" }));
    filter.span(fixture({ "input.value": JSON.stringify({ auth_header: "synthetic-control-value-0002", visible: "public-sibling" }) }));
    // Discovery ran on this export path.
    expect(getRegisteredSecrets()).toContain("synthetic-control-value-0002");
    expect(((globalThis as any)[KEY].values() as readonly string[]).filter(value => value.includes("[REDACTED"))).toEqual([]);
    const later = filter.span(fixture({ "input.value": "note [REDACTED] and [REDACTED_EMAIL] kept" }));
    expect(later.attributes["input.value"]).toBe("note [REDACTED] and [REDACTED_EMAIL] kept");
  });

  test("a punctuated or cut marker in an exported query pair does not change later markers at export", () => {
    const filter = privacyFilter();
    filter.span(fixture({ "input.value": "GET /cb?key=[REDACTED], then GET /cb?session=[REDACTED_EMAIL]. Done" }));
    filter.span(fixture({ "input.value": "GET /cb?key=[REDACTE" }));
    filter.span(fixture({ "input.value": "GET /cb?token=%5BREDACTED" }));
    filter.span(fixture({ "input.value": "see `https://example.invalid/cb?key=[REDACTED]` and **https://example.invalid/cb?token=[REDACTED_EMAIL]**" }));
    filter.span(fixture({ "input.value": JSON.stringify({ auth_header: "synthetic-control-value-0003", visible: "public-sibling" }) }));
    // Discovery ran on this export path.
    expect(getRegisteredSecrets()).toContain("synthetic-control-value-0003");
    expect(((globalThis as any)[KEY].values() as readonly string[]).filter(value => value.includes("[REDACT") || value.includes("%5BREDACT"))).toEqual([]);
    const later = filter.span(fixture({ "input.value": "note [REDACTED], [REDACTED_EMAIL]. and [REDACTED] kept" }));
    expect(later.attributes["input.value"]).toBe("note [REDACTED], [REDACTED_EMAIL]. and [REDACTED] kept");
    const marked = filter.span(fixture({ "input.value": "note `[REDACTED]` and **[REDACTED_EMAIL]** kept" }));
    expect(marked.attributes["input.value"]).toBe("note `[REDACTED]` and **[REDACTED_EMAIL]** kept");
  });
});
