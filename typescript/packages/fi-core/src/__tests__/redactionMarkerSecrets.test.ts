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
});
