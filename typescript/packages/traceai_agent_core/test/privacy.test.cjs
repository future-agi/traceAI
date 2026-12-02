const { test } = require("node:test");
const assert = require("node:assert/strict");
const { redact, redactStructured } = require("../dist/src/privacy.js");

test("shared redaction protects normalized sensitive-key aliases, nested objects and encoded JSON", () => {
  const keys = [
    "secretkey",
    "aws_secret_access_key",
    "clientSecretKey",
    "secret-key-value",
    "TOKEN_VALUE",
    "password_hash",
    "passwd_value",
    "api_key_value",
    "privateKeyPem",
    "access.key.id",
    "credentials",
    "authorization_header",
    "cookie_value",
    "session_token_value",
  ];
  const credentials = Object.fromEntries(
    keys.map((key, i) => [key, `SYNTHETIC_PRIVATE_VALUE_${i}`]),
  );
  const value = {
    visible: "public",
    nested: [credentials],
    encoded: JSON.stringify(credentials),
    doubleEncoded: JSON.stringify(JSON.stringify(credentials)),
  };
  for (const clean of [
    redactStructured(value),
    redact(JSON.stringify(value)),
  ]) {
    const serialized = JSON.stringify(clean);
    assert.match(serialized, /public/);
    assert.match(serialized, /<redacted>/);
    assert.ok(!serialized.includes("SYNTHETIC_PRIVATE_VALUE_"));
  }
  assert.equal(redact("ordinary output"), "ordinary output");
  assert.equal(redact("password=synthetic-plain"), "[REDACTED]");
});

test("shared structural redaction suppresses strings beyond the processing byte budget", () => {
  const { LIMITS } = require("../dist/src/schema.js");
  for (const padding of [
    "x".repeat(LIMITS.ingress),
    "é".repeat(LIMITS.ingress / 2),
  ]) {
    const value = JSON.stringify({
      clientSecretKey: "SYNTHETIC_OVERSIZED_CREDENTIAL",
      padding,
    });
    assert.ok(Buffer.byteLength(value) > LIMITS.ingress);
    assert.equal(redact(value), "[REDACTED_SIZE_LIMIT]");
    // Inside JSON a whole-value marker is written as the member placeholder.
    assert.deepEqual(redactStructured({ encoded: value }), {
      encoded: "<redacted>",
    });
  }
});

test("shared structural redaction bounds recursive input", () => {
  const cycle = { safe: "public" };
  cycle.next = cycle;
  // The value cut at the depth limit is a JSON member, so it carries the member placeholder.
  const bounded = redactStructured(cycle);
  assert.match(JSON.stringify(bounded), /<redacted>/);
  assert.ok(!JSON.stringify(bounded).includes("REDACTED_DEPTH_LIMIT"));
  assert.deepEqual(redactStructured(bounded), bounded);
  // A cut array item gives the same result as the string a later pass finds in its place.
  const deep = "[".repeat(17) + "]".repeat(17);
  assert.equal(redact(redact(deep)), redact(deep));
  assert.ok(redact(deep).includes('"<redacted>"'), redact(deep));
});

test("YAML block scalars under sensitive keys are redacted whole (literal, folded, nested, JSON-encoded)", () => {
  const cases = [
    "access_token: |\n  MULTILINE_CANARY",
    "access_token: >\n  MULTILINE_CANARY\n  MULTILINE_CANARY_2",
    "access_token: |-\n  MULTILINE_CANARY\n\n  MULTILINE_CANARY_2",
    "service:\n  password: >+  # comment\n    MULTILINE_CANARY\n  name: kept",
    "client_secret: |2\n    MULTILINE_CANARY\r\n    MULTILINE_CANARY_2\r\n",
  ];
  for (const text of cases) {
    const out = redact(text);
    assert.ok(!out.includes("MULTILINE_CANARY"), JSON.stringify(out));
  }
  // Following non-secret content at the parent indentation survives.
  assert.ok(redact(cases[3]).includes("name: kept"));
  assert.ok(redact("api_key: |\n  MULTILINE_CANARY\nmodel: gpt").includes("model: gpt"));
  // Escaped (JSON-string) form and structured values.
  const escaped = JSON.stringify({ config: "x: 1\naccess_token: |\n  MULTILINE_CANARY\ny: 2" });
  assert.ok(!redact(escaped).includes("MULTILINE_CANARY"), redact(escaped));
  const nested = redactStructured({ tool: { output: "token: >\n  MULTILINE_CANARY" } });
  assert.ok(!JSON.stringify(nested).includes("MULTILINE_CANARY"), JSON.stringify(nested));
});

test('sensitive YAML plain scalars redact all inline words, preserving line boundaries and shell assignment semantics', () => {
  for (const newline of ['\n', '\r\n']) {
    assert.equal(redact('password: first SYNTHETIC_PRIVATE_SUFFIX'), '[REDACTED]');
    assert.equal(redact(`password: first SYNTHETIC_PRIVATE_SUFFIX${newline}`), `[REDACTED]${newline}`);
    const text = `service:${newline}  passwd: first SYNTHETIC_PRIVATE_SUFFIX${newline}  public: retained`;
    assert.equal(redact(text), `service:${newline}  [REDACTED]${newline}  public: retained`);
    const folded = `password: first SYNTHETIC_PRIVATE_SUFFIX${newline}  FOLDED_SECRET_SUFFIX${newline}public: retained`;
    assert.equal(redact(folded), `[REDACTED]${newline}public: retained`);
  }
  assert.equal(redact('PASSWORD=synthetic-value public-command --flag'), '[REDACTED] public-command --flag');
});

test("a non-sensitive key on the previous line never hides the next sensitive key", () => {
  for (const text of ["service:\n  password: abc123SECRET", "a: 1\nb:\n  api_key: abc123SECRET", "{\"name\": \"x\",\n \"token\": abc123SECRET}"]) {
    assert.ok(!redact(text).includes("abc123SECRET"), JSON.stringify(redact(text)));
  }
});

test("an earlier pass's marker after a sensitive key keeps the text that follows it", () => {
  // Hosts redact before the tracer redacts again, and credential replacement can
  // leave `key=[REDACTED]` in free text. Text after it survives when no key follows.
  assert.equal(redact("secret_key=[REDACTED] visible-marker"), "[REDACTED] visible-marker");
  assert.equal(redact("token: [REDACTED]\nvisible line"), "[REDACTED]\nvisible line");
  assert.equal(redact("password=[REDACTED_SIZE_LIMIT], kept"), "[REDACTED], kept");
  // A separator anywhere after the marker means the tail may hold a key: omit it.
  assert.equal(redact("secret_key=[REDACTED] AWS_SECRET_ACCESS_KEY=[REDACTED] visible-marker"), "[REDACTED]");
  assert.equal(redact("token: [REDACTED]\nmodel: kept"), "[REDACTED]");
  // A marker that does not end at a value boundary is not a marker; fail closed.
  assert.ok(!redact("password=[REDACTED]SYNTHETIC_PRIVATE_TAIL").includes("SYNTHETIC_PRIVATE_TAIL"));
  assert.ok(!redact("password=[REDACTEDX] SYNTHETIC_PRIVATE_TAIL").includes("SYNTHETIC_PRIVATE_TAIL"));
  // Quotes, brackets and escape sequences are not value boundaries for a marker.
  for (const tail of ["'SYNTHETIC_PRIVATE_TAIL'", "]SYNTHETIC_PRIVATE_TAIL", "}SYNTHETIC_PRIVATE_TAIL",
    '"SYNTHETIC_PRIVATE_TAIL"', "\\tSYNTHETIC_PRIVATE_TAIL", "\\npassword=SYNTHETIC_PRIVATE_TAIL",
    "\\r\\npassword=SYNTHETIC_PRIVATE_TAIL", "\\tapi_key=SYNTHETIC_PRIVATE_TAIL"]) {
    const out = redact(`token=[REDACTED]${tail}`);
    assert.ok(!out.includes("SYNTHETIC_PRIVATE_TAIL"), JSON.stringify(out));
  }
  // A YAML plain scalar still covers its whole line, marker or not.
  assert.ok(!redact("password: [REDACTED] SYNTHETIC_PRIVATE_TAIL").includes("SYNTHETIC_PRIVATE_TAIL"));
  // Unparseable structured values remain ambiguous and still omit the tail.
  assert.ok(!redact("password=[SYNTHETIC_PRIVATE_TAIL").includes("SYNTHETIC_PRIVATE_TAIL"));
});

test("a quoted credential inside a JSON-encoded string keeps that string valid", () => {
  const text = "Final output:\n" + JSON.stringify({
    payload: 'PASSWORD="SYNTHETIC_PRIVATE_VALUE with \\"embedded\\" quotes"',
    nested: JSON.stringify({ credentials: { password: "SYNTHETIC_NESTED_VALUE" } }),
    header: "Authorization: Basic SYNTHETIC_BASIC_VALUE",
    safe: "visible-safe-result",
  });
  const out = redact(text);
  assert.ok(!/SYNTHETIC_(?:PRIVATE|NESTED|BASIC)_VALUE/.test(out), out);
  const parsed = JSON.parse(out.slice(out.indexOf("{")));
  assert.equal(parsed.safe, "visible-safe-result");
  assert.match(parsed.payload, /\[REDACTED\]/);
  const doubled = redact(JSON.stringify({ log: JSON.stringify({ cmd: 'token="SYNTHETIC_PRIVATE_VALUE" ok' }) }));
  assert.ok(!doubled.includes("SYNTHETIC_PRIVATE_VALUE"), doubled);
  assert.equal(JSON.parse(JSON.parse(doubled).log).cmd.endsWith(" ok"), true);
});

test("a marker's tail is omitted when any key separator follows it, raw or escaped", () => {
  // Keys the scan cannot see (after an escape, glued to a separator, after a closing
  // quote, as a flag) would otherwise be exported from the kept tail.
  const backslash = String.fromCharCode(92);
  for (const text of [
    "token=[REDACTED] " + backslash + "npassword=SYNTHETIC_PRIVATE_VALUE",
    "token=[REDACTED] env:password=SYNTHETIC_PRIVATE_VALUE",
    'token=[REDACTED] password="x"secret=SYNTHETIC_PRIVATE_VALUE',
    "token=[REDACTED] --password=SYNTHETIC_PRIVATE_VALUE",
    "token: [REDACTED]\nenv:password=SYNTHETIC_PRIVATE_VALUE",
    "token=[REDACTED] note " + backslash + "u003d SYNTHETIC_PRIVATE_VALUE",
    "token=[REDACTED] note %3D SYNTHETIC_PRIVATE_VALUE",
  ]) {
    assert.equal(redact(text), "[REDACTED]", JSON.stringify(text));
    assert.equal(redact(redact(text)), redact(text));
  }
});

test("assignments nested in values and padded values never expose a secret", () => {
  for (const text of [
    'deploy --build-secret=NPM_TOKEN="SYNTHETIC_PRIVATE_VALUE" --verbose',
    'env:TOKEN=password="SYNTHETIC PRIVATE VALUE"',
    'x\\nSECRETS=API_KEY=\\"SYNTHETIC_PRIVATE_VALUE\\"',
    'msg="auth token=SYNTHETIC_PRIVATE_PAD==" password="SYNTHETIC_PRIVATE_VALUE"',
    'connect(auth="token=SYNTHETIC_PRIVATE_PAD==", password="SYNTHETIC_PRIVATE_VALUE")',
    '{"c":"run \\"token=SYNTHETIC_PRIVATE_PAD==\\" password=\\"SYNTHETIC_PRIVATE_VALUE\\"',
    "--token=password:\n  SYNTHETIC_PRIVATE_VALUE",
    "--token=password: |\n  SYNTHETIC_PRIVATE_VALUE",
    "--token=password: SYNTHETIC_PRIVATE_VALUE\n  SYNTHETIC_PRIVATE_VALUE",
  ]) {
    const out = redact(text);
    assert.ok(!/SYNTHETIC[_ ]PRIVATE/.test(out), JSON.stringify(out));
    assert.equal(redact(out), out, JSON.stringify(text));
  }
});

test("redaction is idempotent, so hosts and the tracer can both apply it", () => {
  // Host shape: replace a configured credential, redact, then the tracer redacts again.
  const host = redact("secret_key=SYNTHETIC_CONFIGURED_KEY visible-marker".split("SYNTHETIC_CONFIGURED_KEY").join("[REDACTED]"));
  assert.equal(host, "[REDACTED] visible-marker");
  assert.equal(redact(host), host);
  const corpus = [
    `PASSWORD="quoted-password with spaces" TOKEN='quoted-token' API_KEY="quoted-api" secret_key=alias-secret AWS_SECRET_ACCESS_KEY=alias-aws secret-access-key='alias-dashed' password="part\\"escaped-double" token='part\\'escaped-single' visible-marker`,
    "Process exited with code 0\nFinal output:\n" + JSON.stringify({
      payload: 'PASSWORD="ESCAPED with \\"embedded\\" quotes"',
      nested: JSON.stringify({ credentials: { password: "NESTED" } }),
      header: "Authorization: Basic BASIC",
      safe: "visible-safe-result",
    }),
    "service:\n  password: first second\n  public: retained",
    "api_key: |\n  MULTILINE\nmodel: gpt",
    JSON.stringify({ config: "x: 1\naccess_token: |\n  MULTILINE\ny: 2" }),
    "PASSWORD=synthetic-value public-command --flag",
    "curl -H 'Authorization: Bearer abc.def' https://user:pw@example.com/x mail me@example.com",
    "secret_key=[REDACTED] tail and token: [REDACTED]\nnext: ok",
    'log password="prefix\\"suffix',
    "ordinary output with [brackets] and {braces}",
  ];
  for (const text of corpus) {
    const once = redact(text);
    assert.equal(redact(once), once, JSON.stringify(text));
    // Inside JSON, a value that is exactly one marker is written as the member placeholder.
    const member = /^\[REDACTED(?:_[A-Z]+)*\]$/.test(once) ? "<redacted>" : once;
    assert.deepEqual(redactStructured({ value: once }), { value: member });
  }
});

// fi-core's real secret discovery and attribute scrubbing, as the agent hosts run them at attribute write.
const { discoverSecrets, scrubValue } = require("@traceai/fi-core/privacy");
const { redactValue, JSON_MEMBER_PLACEHOLDER } = require("../dist/src/privacy.js");
const credentials = {
  token: "synthetic-token-value",
  api_key: "synthetic-api-value",
  password: "synthetic-password-value",
  authorization: "Basic synthetic-authorization-value",
};

test("credential members inside JSON carry fi-core's placeholder, which fi-core never learns as a secret", () => {
  assert.equal(JSON_MEMBER_PLACEHOLDER, "<redacted>");
  // A tool input object and a tool response with embedded JSON, as the Codex hook writes them.
  const input = JSON.stringify(redactValue({ nested: [{ ...credentials, safe: "visible-tool-content" }] }));
  const output = redact("Response: " + JSON.stringify({ nested: credentials, safe: "visible-output" }));
  assert.deepEqual(discoverSecrets([input, output]), []);
  const exported = scrubValue(output, discoverSecrets([input, output]));
  assert.ok(exported.includes("visible-output"), exported);
  assert.ok(!/synthetic-(?:token|api|password|authorization)-value/.test(input + output + exported));
  // A nested JSON string is walked from its own root by discovery.
  const nested = redact(JSON.stringify({ log: JSON.stringify({ api_key: "synthetic-api-value", safe: "kept" }) }));
  assert.deepEqual(discoverSecrets([nested]), []);
  // Invalid JSON whose quoted credential the text path rewrites into valid JSON.
  const repaired = redact('{"token":"synthetic\\qvalue","safe":"kept"}');
  assert.equal(repaired, '{"token":"<redacted>","safe":"kept"}');
  assert.deepEqual(discoverSecrets([repaired]), []);
  // The same member inside an escaped JSON string keeps its delimiters at that depth.
  assert.equal(redact('x {\\"token\\":\\"synthetic value\\" tail'), 'x {\\"token\\":\\"<redacted>\\" tail');
});

test("quoted values outside JSON members keep the free-text marker", () => {
  assert.equal(redact('password: "SYNTHETIC_PRIVATE_VALUE"'), 'password: "[REDACTED]"');
  assert.equal(redact("'token': 'SYNTHETIC_PRIVATE_VALUE'"), "'token': \"[REDACTED]\"");
  assert.equal(redact('PASSWORD="SYNTHETIC PRIVATE VALUE" next'), 'PASSWORD="[REDACTED]" next');
});

test("the JSON member placeholder is stable across agent-core and fi-core passes", () => {
  for (const text of [
    '{"token":"<redacted>","safe":"kept"}',
    'x {"token":"<redacted>","safe":"kept"} y',
    '{"token":"<redacted>", bad',
    'x {\\"token\\":\\"<redacted>\\" tail',
  ]) assert.equal(redact(text), text, JSON.stringify(text));
  // agent-core → fi-core → agent-core again never turns a member back into a learnable bracketed marker.
  const once = redact("Response: " + JSON.stringify({ nested: credentials, safe: "visible-output" }));
  const exported = scrubValue(once, discoverSecrets([once]));
  assert.ok(!/"(?:token|api_key|password|authorization)":"\[REDACTED\]"/.test(redact(exported)), redact(exported));
});

test("a JSON member is recognised from its closing quote, wherever the key match starts", () => {
  // A key with a space, or one after an escaped tab, starts the key match after its opening quote.
  const spaced = redact('{"session token":"synthetic\\qvalue","safe":"kept"}');
  assert.equal(spaced, '{"session token":"<redacted>","safe":"kept"}');
  assert.deepEqual(discoverSecrets([spaced]), []);
  // The repaired text is valid JSON, so it is walked as JSON and the nested string is re-serialised.
  const tabbed = redact('{"log":"{\\t\\"token\\":\\"synthetic\\q\\"}"}');
  assert.equal(tabbed, '{"log":"{\\"token\\":\\"<redacted>\\"}"}');
  assert.deepEqual(discoverSecrets([tabbed]), []);
  assert.equal(redact(tabbed), tabbed);
  // An existing placeholder is never turned back into the bracketed marker.
  const kept = redact('{"session token":"<redacted>","password":"synthetic\\qvalue"}');
  assert.equal(kept, '{"session token":"<redacted>","password":"<redacted>"}');
  assert.deepEqual(discoverSecrets([kept]), []);
  // A closing quote at a different escape depth from the value is not a member.
  assert.equal(redact('{"token\\":"synthetic value"'), '{"token\\":"[REDACTED]"');
  // Long backslash runs around a key are read in one pass (functional check, no timing).
  const run = "\\".repeat(50000);
  assert.ok(!redact("{" + run + '"token' + run + '":"synthetic value"').includes("synthetic value"));
});

test("a JSON value that redacts to exactly one marker carries the placeholder fi-core never learns", () => {
  // fi-core treats these member names as credential names; agent-core's key check does not, so the
  // value goes through the free-text rules and becomes exactly one bracketed marker.
  for (const [value, name] of [
    [{ auth_header: "Bearer synthetic-token-value", visible: "public-sibling" }, "auth_header"],
    [{ session: "me@example.com", visible: "public-sibling" }, "session"],
    [{ key: "https://x.y/z", visible: "public-sibling" }, "key"],
  ]) {
    const expected = { [name]: JSON_MEMBER_PLACEHOLDER, visible: "public-sibling" };
    const text = redact(JSON.stringify(value));
    assert.deepEqual(JSON.parse(text), expected, text);
    assert.deepEqual(discoverSecrets([text]), [], text);
    assert.equal(redact(text), text);
    const structured = redactValue(value);
    assert.deepEqual(structured, expected);
    assert.deepEqual(discoverSecrets([structured]), []);
    assert.deepEqual(discoverSecrets([JSON.stringify(structured)]), []);
    assert.deepEqual(redactValue(structured), structured);
    // A JSON-encoded string is walked from its own root by discovery.
    const nested = redact(JSON.stringify({ log: JSON.stringify(value) }));
    assert.deepEqual(JSON.parse(JSON.parse(nested).log), expected, nested);
    assert.deepEqual(discoverSecrets([nested]), [], nested);
    assert.equal(redact(nested), nested);
  }
  // Array items are JSON values too.
  assert.equal(redact(JSON.stringify({ session: ["me@example.com", "visible-item"] })), '{"session":["<redacted>","visible-item"]}');
  assert.deepEqual(redactValue(["Bearer synthetic-token-value", "visible-item"]), ["<redacted>", "visible-item"]);
  // A marker already written by an earlier pass is normalized the same way.
  assert.equal(redact('{"session":"[REDACTED]","visible":"public-sibling"}'), '{"session":"<redacted>","visible":"public-sibling"}');
  // Embedded JSON in free text gets the same member rule.
  assert.equal(
    redact("Response: " + JSON.stringify({ session: "me@example.com", visible: "public-sibling" })),
    'Response: {"session":"<redacted>","visible":"public-sibling"}',
  );
  // Invalid JSON that the text rules turn into valid JSON is walked as JSON, so the result is
  // stable and no member is left as a learnable bracketed marker.
  for (const [text, expected] of [
    ['{"token":"a\\qb","auth_header":"Bearer synthetic-token-value"}', '{"token":"<redacted>","auth_header":"<redacted>"}'],
    ['{"token":"a\\qb","session":"me@example.com","visible":"public-sibling"}', '{"token":"<redacted>","session":"<redacted>","visible":"public-sibling"}'],
    ['{"token":"a\\qb","key":"https://x.y/z"}', '{"token":"<redacted>","key":"<redacted>"}'],
  ]) {
    const once = redact(text);
    assert.equal(once, expected, text);
    assert.deepEqual(discoverSecrets([once]), [], once);
    assert.equal(redact(once), once);
    // The same JSON embedded in free text.
    const embedded = redact("Response: " + text);
    assert.equal(embedded, "Response: " + expected, text);
    assert.equal(redact(embedded), embedded);
    const nested = redact(JSON.stringify({ log: text }));
    assert.deepEqual(JSON.parse(JSON.parse(nested).log), JSON.parse(expected), nested);
    assert.deepEqual(discoverSecrets([nested]), [], nested);
    assert.equal(redact(nested), nested);
  }
});

test("free text and partial values keep their bracketed markers", () => {
  // Top-level free text keeps the marker and stays idempotent.
  assert.equal(redact("Bearer synthetic-token-value"), "[REDACTED]");
  assert.equal(redact(redact("Bearer synthetic-token-value")), "[REDACTED]");
  assert.equal(redact("me@example.com"), "[REDACTED_EMAIL]");
  assert.equal(redact("https://x.y/z"), "[REDACTED_LOCATION]");
  assert.equal(redactValue("Bearer synthetic-token-value"), "[REDACTED]");
  // Only a value that is exactly one marker changes; a marker among other text is kept as is.
  const partial = redact(JSON.stringify({ note: "call me@example.com now", visible: "public-sibling" }));
  assert.deepEqual(JSON.parse(partial), { note: "call [REDACTED_EMAIL] now", visible: "public-sibling" });
  assert.equal(redact(partial), partial);
});

test("hosts that replace a configured credential before redacting still export the placeholder in JSON", () => {
  // Host shape: structured redaction, configured-credential replacement with the bracketed marker,
  // then redact() again before export.
  const configured = "SYNTHETIC_CONFIGURED_KEY";
  const replace = (text) => text.split(configured).join("[REDACTED]");
  const out = redact(replace(JSON.stringify(redactValue({ session: configured, visible: "public-sibling" }))));
  assert.equal(out, '{"session":"<redacted>","visible":"public-sibling"}');
  assert.deepEqual(discoverSecrets([out]), []);
  const embedded = redact(replace("Response: " + JSON.stringify({ key: configured, visible: "public-sibling" })));
  assert.equal(embedded, 'Response: {"key":"<redacted>","visible":"public-sibling"}');
  // In free text the bracketed marker keeps a URI's userinfo match whole, so the location is
  // still redacted; a `<` there would end the userinfo match and export the host.
  const uri = redact(replace(`curl https://user:${configured}@host.example/path`));
  assert.equal(uri, "curl [REDACTED_LOCATION]");
});
