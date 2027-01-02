const { test } = require("node:test");
const assert = require("node:assert/strict");
const { redact, redactEnvironment, redactStructured } = require("../dist/src/privacy.js");

const sample = "sample-value-0123";
test("environment values are hidden and the text around them stays", () => {
  const env = { SAMPLE_SERVICE_TOKEN: sample }, hide = (text) => redactEnvironment(text, [], env);
  for (const [text, expected] of [
    [`NODE_ENV=staging\nSAMPLE_SERVICE_TOKEN=${sample}\nPORT=3000\nLOG_LEVEL=info`, "NODE_ENV=staging\n[REDACTED]\nPORT=3000\nLOG_LEVEL=info"],
    [`service:\n  name: api\n  token: ${sample}\n  retries: 3\nregion: eu-west`, "service:\n  name: api\n  [REDACTED]\n  retries: 3\nregion: eu-west"],
    [`GET /v1/items?token=${sample}&page=2 200\nPOST /v1/orders 500 error: timeout`, "GET /v1/items?[REDACTED] 200\nPOST /v1/orders 500 error: timeout"],
    [`EDITOR=vim\nLANG=C.UTF-8\nSAMPLE_SERVICE_TOKEN=${sample}\nSHELL=/bin/bash\nTERM=dumb`, "EDITOR=vim\nLANG=C.UTF-8\n[REDACTED]\nSHELL=/bin/bash\nTERM=dumb"],
    [`SAMPLE_SERVICE_TOKEN=${sample} npm test && echo result: ok`, "[REDACTED] npm test && echo result: ok"],
    [`the value ${sample} was used, status: ok`, "the value [REDACTED] was used, status: ok"],
  ]) {
    assert.equal(hide(text), expected);
    const json = JSON.parse(hide(JSON.stringify({ result: text, next: "stays: yes" })));
    assert.deepEqual(json, { result: expected, next: "stays: yes" });
  }
});
test("environment values are hidden in their JSON spelling, also when the JSON is cut", () => {
  const env = { SAMPLE_SECRET: "first-line-0123\nsecond-line-0123", SAMPLE_PASSWORD: 'quote"slash\\0123' };
  for (const value of Object.values(env))
    for (const text of [value, JSON.stringify({ result: value }), JSON.stringify([{ inner: JSON.stringify({ result: value }) }]), JSON.stringify({ result: `${value}, then` }).slice(0, -3)]) {
      const clean = redactEnvironment(`before ${text} after`, [], env);
      assert.doesNotMatch(clean, /line-0123|slash/);
      assert.match(clean, /^before .*\[REDACTED\].* after$/s);
    }
});
test("environment values are chosen by name and length, and a changed environment counts at once", () => {
  const names = ["SAMPLE_API_KEY", "STRIPE_KEY", "DB_PASS", "MYSQL_PWD", "NPM_AUTH", "WEBHOOK_SIGNATURE", "SAMPLE_CREDENTIAL"];
  for (const name of names) assert.equal(redactEnvironment(`got ${sample} here`, [], { [name]: sample }), "got [REDACTED] here", name);
  for (const name of ["PWD", "OLDPWD", "HOME", "GIT_AUTHOR_NAME", "SSH_AUTH_SOCK", "SAMPLE_PUBLIC_KEY", "MONKEY"])
    assert.equal(redactEnvironment(`got ${sample} here`, [], { [name]: sample }), `got ${sample} here`, name);
  assert.equal(redactEnvironment('{"port":3000,"id":12345678,"mode":"short"}', [], { A_TOKEN: "short", B_TOKEN: "12345678", C_TOKEN: "" }), '{"port":3000,"id":12345678,"mode":"short"}');
  const env = { A_TOKEN: sample };
  assert.equal(redactEnvironment("value-one-0123", [], env), "value-one-0123");
  env.A_TOKEN = "value-one-0123";
  assert.equal(redactEnvironment(`value-one-0123 ${sample}`, [], env), `[REDACTED] ${sample}`);
  assert.equal(redactEnvironment(`FIRST=1\nOWN=${sample}\nLAST=2`, [undefined, sample], {}), "FIRST=1\nOWN=[REDACTED]\nLAST=2");
});

const KEY_LINES = ["Zq101MIIEvQIBADANBg", "Zq102MIIEvQIBADANBg"];
const block = (label, separator = "\n") =>
  [`-----BEGIN ${label}-----`, ...KEY_LINES, `-----END ${label}-----`].join(separator);
const shows = (text) => KEY_LINES.some((line) => text.includes(line));

test("private keys are hidden in every form, and the text around them stays", () => {
  for (const label of ["PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY", "OPENSSH PRIVATE KEY", "ENCRYPTED PRIVATE KEY", "PGP PRIVATE KEY BLOCK"])
    for (const separator of ["\n", "\r\n", "\\n"])
      for (const text of [
        `$ cat server.key\n${block(label, separator)}\nport: 1`,
        `PRIVATE_KEY=${block(label, separator)}\nport: 1`,
        `PRIVATE_KEY="${block(label, separator)}"\nport: 1`,
        `private_key: ${block(label, separator)}\nport: 1`,
        `token: ${block(label, separator)}\nport: 1`,
        `private_key: |\n  ${block(label, `${separator}  `)}\nport: 1`,
        `tls:\n  key: |\n    ${block(label, `${separator}    `)}\nport: 1`,
        `+${block(label, `${separator}+`)}\nport: 1`,
        `const a = "${block(label, separator)}";\nport: 1`,
      ]) {
        for (const clean of [redact(text), JSON.parse(redact(JSON.stringify({ output: text }))).output, redactStructured({ output: text }).output]) {
          assert.ok(!shows(clean), `${text}\n${clean}`);
          assert.match(clean, /port: 1$/);
        }
      }
  const pem = JSON.parse(redact(JSON.stringify({ pem: block("PRIVATE KEY"), private_key: block("PRIVATE KEY"), n: 1 })));
  assert.deepEqual(pem, { pem: "<redacted>", private_key: "<redacted>", n: 1 });
});
test("a private key without its END line is hidden to the end of the text, inside JSON to the end of the value", () => {
  const cut = `line 1\n${block("PRIVATE KEY").split("-----END")[0]}`;
  assert.equal(redact(cut), "line 1\n<redacted>");
  assert.deepEqual(JSON.parse(redact(JSON.stringify([{ text: cut }, { text: "line 2" }]))), [{ text: "line 1\n<redacted>" }, { text: "line 2" }]);
  assert.ok(!shows(redact(JSON.stringify({ text: cut, n: 1 }).slice(0, -9))));
});
test("public keys, certificates and texts without a key block stay as they are", () => {
  for (const text of [`a\n${block("PUBLIC KEY")}\nb`, `a\n${block("CERTIFICATE")}\nb`, `a\n${block("PGP PUBLIC KEY BLOCK")}\nb`, "-----BEGIN", "-----BEGIN x\nPRIVATE KEY-----"])
    assert.equal(redact(text), text);
});
test("a credential name can start with an underscore", () => {
  assert.equal(
    redact("registry=https:x\n//registry.example.com/:_authToken=npm_0123456789\n_password = abc\nalways-auth=true"),
    "registry=https:x\n//registry.example.com/:[REDACTED]\n[REDACTED]\nalways-auth=true",
  );
  for (const text of ["_name=x\n__init__: 5\n_: 1", "a_b = _c", "def __init__(self, _token_count=5): pass"])
    assert.equal(redact(text), text);
});
test("many BEGIN lines are read once", () => {
  for (const text of ["-----BEGIN PRIVATE KEY-----\n".repeat(35_000), "-----BEGIN CERTIFICATE-----\n".repeat(35_000), `${block("PRIVATE KEY")}\n`.repeat(10_000), "-----BEGIN AAAAAAAAAAAAAAAA ".repeat(35_000)]) {
    const start = performance.now();
    assert.ok(!redact(text).includes("Zq101"));
    assert.ok(performance.now() - start < 2_000);
  }
});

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
    assert.deepEqual(redactStructured({ encoded: value }), {
      encoded: "[REDACTED_SIZE_LIMIT]",
    });
  }
});

test("shared structural redaction bounds recursive input", () => {
  const cycle = { safe: "public" };
  cycle.next = cycle;
  assert.match(JSON.stringify(redactStructured(cycle)), /REDACTED_DEPTH_LIMIT/);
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
    assert.deepEqual(redactStructured({ value: once }), { value: once });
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
  const tabbed = redact('{"log":"{\\t\\"token\\":\\"synthetic\\q\\"}"}');
  assert.equal(tabbed, '{"log":"{\\t\\"token\\":\\"<redacted>\\"}"}');
  assert.deepEqual(discoverSecrets([tabbed]), []);
  // An existing placeholder is never turned back into the bracketed marker.
  const kept = redact('{"session token":"<redacted>","password":"synthetic\\qvalue"}');
  assert.equal(kept, '{"session token":"<redacted>","password":"<redacted>"}');
  assert.deepEqual(discoverSecrets([kept]), []);
  // A key ending in an escaped backslash still closes at the value's depth.
  const escapedKey = redact('{"token\\\\":"synthetic\\qvalue","safe":"kept"}');
  assert.equal(escapedKey, '{"token\\\\":"<redacted>","safe":"kept"}');
  assert.deepEqual(discoverSecrets([escapedKey]), []);
  // A closing quote at a different escape depth from the value is not a member.
  assert.equal(redact('{"token\\":"synthetic value"'), '{"token\\":"[REDACTED]"');
  // Long backslash runs around a key are read in one pass (functional check, no timing).
  const run = "\\".repeat(50000);
  assert.ok(!redact("{" + run + '"token' + run + '":"synthetic value"').includes("synthetic value"));
});

test("a JSON value that redacts to exactly one marker keeps the marker, and fi-core never learns it", () => {
  // fi-core treats these member names as credential names; agent-core's key check does not, so the
  // value goes through the free-text rules and becomes exactly one bracketed marker.
  for (const [value, name, marker] of [
    [{ auth_header: "Bearer synthetic-token-value", visible: "public-sibling" }, "auth_header", "[REDACTED]"],
    [{ session: "me@example.com", visible: "public-sibling" }, "session", "[REDACTED_EMAIL]"],
    [{ key: "https://x.y/z", visible: "public-sibling" }, "key", "[REDACTED_LOCATION]"],
  ]) {
    const expected = { [name]: marker, visible: "public-sibling" };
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
    // Control: a value that is not a marker is still learned at the same path.
    assert.deepEqual(discoverSecrets([{ [name]: "synthetic-control-value" }]), ["synthetic-control-value"]);
  }
  // Array items keep their markers too.
  const items = redact(JSON.stringify({ session: ["me@example.com", "Bearer synthetic-token-value"] }));
  assert.equal(items, '{"session":["[REDACTED_EMAIL]","[REDACTED]"]}');
  assert.deepEqual(discoverSecrets([items]), []);
  assert.deepEqual(redactValue(["Bearer synthetic-token-value", "visible-item"]), ["[REDACTED]", "visible-item"]);
  // A marker already written by an earlier pass is kept as it is.
  const kept = '{"session":"[REDACTED]","visible":"public-sibling"}';
  assert.equal(redact(kept), kept);
  assert.deepEqual(discoverSecrets([kept]), []);
  // Embedded JSON in free text.
  assert.equal(
    redact("Response: " + JSON.stringify({ session: "me@example.com", visible: "public-sibling" })),
    'Response: {"session":"[REDACTED_EMAIL]","visible":"public-sibling"}',
  );
});

test("fi-core refuses a marker padded by whitespace, JSON-encoded, cut at the depth limit or in a query pair", () => {
  // Trailing whitespace, as command or file output often has.
  const padded = redact(JSON.stringify({ session: "me@example.com\n", visible: "public-sibling" }));
  assert.deepEqual(JSON.parse(padded), { session: "[REDACTED_EMAIL]\n", visible: "public-sibling" });
  assert.deepEqual(discoverSecrets([padded]), []);
  // A JSON-encoded string member keeps its quotes around the marker.
  const quoted = redactValue({ session: JSON.stringify("me@example.com"), visible: "public-sibling" });
  assert.deepEqual(quoted, { session: JSON.stringify("[REDACTED_EMAIL]"), visible: "public-sibling" });
  assert.deepEqual(discoverSecrets([quoted]), []);
  assert.deepEqual(discoverSecrets([JSON.stringify(quoted)]), []);
  // A JSON-encoded string at depth 16 is cut: its member value is the quoted depth marker.
  let deep = { session: JSON.stringify({ inner: "synthetic-inner-value" }), visible: "public-sibling" };
  for (let i = 0; i < 15; i++) deep = { a: deep };
  const cut = redactValue(deep);
  let member = cut;
  for (let i = 0; i < 15; i++) member = member.a;
  assert.deepEqual(member, { session: JSON.stringify("[REDACTED_DEPTH_LIMIT]"), visible: "public-sibling" });
  assert.deepEqual(discoverSecrets([cut]), []);
  assert.deepEqual(discoverSecrets([JSON.stringify(cut)]), []);
  // Query pairs in free text: agent-core does not treat `session` or `key` as a credential name, so the
  // free-text rules write the marker as the pair's value.
  for (const [text, expected] of [
    ["GET /callback?session=alice@example.com 200", "GET /callback?session=[REDACTED_EMAIL] 200"],
    ["GET /v1/items?key=sk-abcdefgh12345678 200", "GET /v1/items?key=[REDACTED] 200"],
  ]) {
    const once = redact(text);
    assert.equal(once, expected);
    assert.deepEqual(discoverSecrets([once]), [], once);
  }
  // A percent-encoded marker is refused in both spellings.
  assert.deepEqual(discoverSecrets(["GET /callback?session=%5BREDACTED_EMAIL%5D 200"]), []);
  // Control: a value that is not a marker in the same pair is learned.
  assert.deepEqual(discoverSecrets(["GET /callback?session=synthetic-session-value 200"]), ["synthetic-session-value"]);
});

test("redaction of a quote-led string that parses only after repair is stable on a second pass", () => {
  const backslash = String.fromCharCode(92), q = backslash + '"';
  // A JSON string literal with an invalid escape: the first pass cannot parse it.
  const text = '"{' + q + "token" + q + ":" + q + "a" + backslash + "qb" + q + "," + q + "session" + q + ":" + q + "me@example.com" + q + '}"';
  const once = redact(text);
  assert.ok(!once.includes("me@example.com"), once);
  assert.ok(!once.includes("a" + backslash + "qb"), once);
  assert.equal(redact(once), once);
  assert.deepEqual(discoverSecrets([once]), []);
  // The same string as a member value of valid outer JSON.
  const outer = redact('{"log":' + text + "}");
  assert.equal(redact(outer), outer);
});

test("text the free-text rules lengthen past the ingress limit is returned, not replaced by the size marker", () => {
  const { LIMITS } = require("../dist/src/schema.js");
  // 700,000 characters on input; each 6-character address becomes the 16-character marker.
  const text = "a@b.co ".repeat(100_000);
  assert.ok(text.length < LIMITS.ingress);
  const out = redact(text);
  assert.ok(out.length > LIMITS.ingress);
  assert.equal(out, "[REDACTED_EMAIL] ".repeat(100_000));
});

test("free text and partial values keep their bracketed markers", () => {
  // Top-level free text keeps the marker and stays idempotent.
  assert.equal(redact("Bearer synthetic-token-value"), "[REDACTED]");
  assert.equal(redact(redact("Bearer synthetic-token-value")), "[REDACTED]");
  assert.equal(redact("me@example.com"), "[REDACTED_EMAIL]");
  assert.equal(redact("https://x.y/z"), "[REDACTED_LOCATION]");
  assert.equal(redactValue("Bearer synthetic-token-value"), "[REDACTED]");
  // A marker among other text inside JSON is kept as is.
  const partial = redact(JSON.stringify({ note: "call me@example.com now", visible: "public-sibling" }));
  assert.deepEqual(JSON.parse(partial), { note: "call [REDACTED_EMAIL] now", visible: "public-sibling" });
  assert.equal(redact(partial), partial);
});

test("hosts that replace a configured credential before redacting export a marker fi-core never learns", () => {
  // Host shape: structured redaction, configured-credential replacement with the bracketed marker,
  // then redact() again before export.
  const configured = "SYNTHETIC_CONFIGURED_KEY";
  const replace = (text) => text.split(configured).join("[REDACTED]");
  const out = redact(replace(JSON.stringify(redactValue({ session: configured, visible: "public-sibling" }))));
  assert.equal(out, '{"session":"[REDACTED]","visible":"public-sibling"}');
  assert.deepEqual(discoverSecrets([out]), []);
  const embedded = redact(replace("Response: " + JSON.stringify({ key: configured, visible: "public-sibling" })));
  assert.equal(embedded, 'Response: {"key":"[REDACTED]","visible":"public-sibling"}');
  assert.deepEqual(discoverSecrets([embedded]), []);
  // In free text the bracketed marker keeps a URI's userinfo match whole, so the location is
  // still redacted; a `<` there would end the userinfo match and export the host.
  const uri = redact(replace(`curl https://user:${configured}@host.example/path`));
  assert.equal(uri, "curl [REDACTED_LOCATION]");
});

test("block scalar indicator comments up to 200 characters redact exactly as before, raw or escaped", () => {
  assert.equal(
    redact("service:\n  password: >+  # comment\n    MULTILINE_CANARY\n  name: kept"),
    "service:\n  [REDACTED]\n  name: kept",
  );
  // Escaped line breaks (`\n` and `\r\n` as text) inside a log line.
  assert.equal(
    redact("cfg access_token: |  # note\\n  MULTILINE_CANARY\\n  SECOND_CANARY\\ny: 2 end"),
    "cfg [REDACTED]\\ny: 2 end",
  );
  assert.equal(
    redact("cfg access_token: |  # note\\r\\n  MULTILINE_CANARY\\r\\ny: 2"),
    "cfg [REDACTED]\\r\\ny: 2",
  );
  // A comment of exactly 200 characters is still parsed as a block scalar.
  assert.equal(
    redact("token: |  #" + "c".repeat(200) + "\n  MULTILINE_CANARY\nnext: kept"),
    "[REDACTED]\nnext: kept",
  );
});

test("an indicator comment longer than 200 characters fails closed and redacts the rest of the text", () => {
  assert.equal(
    redact("token: |  #" + "c".repeat(201) + "\n  MULTILINE_CANARY\nnext: kept"),
    "[REDACTED]",
  );
  // A shell-style assignment would otherwise fall back to redacting only `|`.
  assert.equal(redact("token=| #" + "c".repeat(201) + "\n  MULTILINE_CANARY"), "[REDACTED]");
  assert.equal(
    redact("token: | #" + "c".repeat(300_000) + "\n  MULTILINE_CANARY\nnext: kept"),
    "[REDACTED]",
  );
});

test("keys repeated inside one unterminated indicator comment are redacted in one step", () => {
  assert.equal(redact("token=| #".repeat(40_000)), "[REDACTED]");
});

test("URI userinfo redaction is unchanged for schemes up to 64 characters and still applies beyond", () => {
  assert.equal(redact("dsn postgres://user:pw@db.local/app"), "dsn postgres://[REDACTED]@db.local/app");
  assert.equal(redact("curl https://user:pw@example.com/x"), "curl [REDACTED_LOCATION]");
  assert.equal(redact("x://a@b@c rest"), "x://[REDACTED]@c rest");
  for (const length of [64, 100]) {
    const scheme = "a".repeat(length);
    assert.equal(redact(`${scheme}://user:pw@host`), `${scheme}://[REDACTED]@host`);
  }
  // The scheme text is kept, so where the match starts inside it does not matter.
  const scheme = "0".repeat(70) + "+abc";
  assert.equal(redact(`${scheme}://u@h`), `${scheme}://[REDACTED]@h`);
});

test("email redaction is unchanged, including local parts longer than 64 characters", () => {
  assert.equal(redact("mail me@example.com now"), "mail [REDACTED_EMAIL] now");
  assert.equal(redact("first.last+tag@sub.example.co.uk"), "[REDACTED_EMAIL]");
  assert.equal(redact("a".repeat(64) + "@example.com"), "[REDACTED_EMAIL]");
  assert.equal(redact("a".repeat(65) + "@example.com"), "[REDACTED_EMAIL]");
  // Percent-encoded text glued to an address is one local part and is replaced whole.
  assert.equal(
    redact(
      "GET /cb?next=%2Fapp%3Faccess_token%3DSECRET123%26state%3D" +
        "x".repeat(60) +
        "%26email%3Djohn@example.com",
    ),
    "GET /cb?next=%[REDACTED_EMAIL]",
  );
  // The local part starts at its first word boundary, not at the start of the run.
  assert.equal(redact("..ab@c.com"), "..[REDACTED_EMAIL]");
  assert.equal(redact("....@example.com"), "....@example.com");
  assert.equal(redact("a@b.com@c.org"), "[REDACTED_EMAIL]@c.org");
  assert.equal(redact("a@b.com.x@c.org"), "[REDACTED_EMAIL][REDACTED_EMAIL]");
  // The domain is not bounded, so a long one is still redacted whole.
  assert.equal(redact("me@" + "a".repeat(300) + ".com"), "[REDACTED_EMAIL]");
});

test("long runs that never complete an email address or URI userinfo are left unchanged", () => {
  // Every character starts a word boundary, and the "@" has no dotted domain after it.
  const local = "a.".repeat(100_000) + "@" + "b".repeat(100_000);
  assert.equal(redact(local), local);
  // A long dotted scheme before "://" and a long userinfo-like run with no "@".
  const uri = "a.".repeat(50_000) + "a://" + "b".repeat(200_000);
  assert.equal(redact(uri), uri);
});

test("a scheme-like run that the unbounded rule would not read as a scheme leaves the email rule in charge", () => {
  // No letter of the run starts at a word boundary, so it is not a URI scheme.
  assert.equal(redact("1".repeat(65) + "://john@example.com"), "1".repeat(65) + "://[REDACTED_EMAIL]");
  assert.equal(redact("_" + "a".repeat(65) + "://john@example.com"), "_" + "a".repeat(65) + "://[REDACTED_EMAIL]");
  // A letter-led scheme longer than 64 characters still has its userinfo redacted.
  assert.equal(redact("a".repeat(100) + "://user:pw@host"), "a".repeat(100) + "://[REDACTED]@host");
});

test("an email after a non-address @ is still redacted", () => {
  assert.equal(redact("@scope/pkg by bob@example.com"), "@scope/pkg by [REDACTED_EMAIL]");
  assert.equal(redact("postgres://u:p@db then alice@example.com"), "postgres://[REDACTED]@db then [REDACTED_EMAIL]");
});

test("the URI and email rules give exactly the previous output, including case and scheme-like runs", () => {
  // A frozen copy of the previous free-text rule chain (unbounded scheme, email regex).
  const previous = (text) => text
    .replace(/\b[a-z][a-z0-9+.-]*:\/\/[^\s/"'<>]*@/gi, (uri) => uri.slice(0, uri.indexOf("://") + 3) + "[REDACTED]@")
    .replace(/\b(?:bearer|basic)\s+[^\s,;"']+/gi, "[REDACTED]")
    .replace(/\b(?:sk-|ghp_|github_pat_)[a-zA-Z0-9_-]{8,}/g, "[REDACTED]")
    .replace(/\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/gi, "[REDACTED_EMAIL]")
    .replace(/(?:https?:\/\/|\/(?:Users|home|tmp)\/)[^\s"'<>]+/g, "[REDACTED_LOCATION]");
  const schemes = ["http", "HTTP", "svn+ssh", "Git+SSH", "1".repeat(65), "_" + "a".repeat(65), "a".repeat(65),
    "A".repeat(70), "a1+.-b", "9a", "-a"];
  const suffixes = ["://u:p@h", "://John@Example.COM", "://@x", "://user@host.example.org"];
  const cases = [];
  for (const prefix of ["", "see ", "_"])
    for (const scheme of schemes) for (const suffix of suffixes) cases.push(prefix + scheme + suffix);
  cases.push(
    "HTTP://user:pw@host",
    "1".repeat(65) + "://John@Example.COM",
    "@scope/pkg by bob@example.com",
    "://user@host at the start",
    "ends with a scheme x://",
    "two urls: a://u@h b://v@k and c@d.io",
    "postgres://u:p@db then alice@example.com",
    "mail a.b+c@sub.example.co.uk now",
    "x".repeat(70) + "://" + "y".repeat(70) + "@z.example.com",
  );
  for (const text of cases) assert.equal(redact(text), previous(text), JSON.stringify(text));
});

// A credential carried as a name/value pair: the credential name is a value, not a key.
const PAIR_SECRET = "SYNTHETIC_PAIR_VALUE_";
const pairShapes = [
  { label: "container environment entry (name/value)", nameField: "name", name: "DB_PASSWORD", valueField: "value" },
  { label: "task definition environment entry (Name/Value)", nameField: "Name", name: "DB_PASSWORD", valueField: "Value" },
  { label: "stack parameter (ParameterKey/ParameterValue)", nameField: "ParameterKey", name: "DbPassword", valueField: "ParameterValue" },
  { label: "key/value entry", nameField: "key", name: "API_TOKEN", valueField: "value" },
  { label: "tag or parameter-store entry (Key/Value)", nameField: "Key", name: "api_key", valueField: "Value" },
  { label: "stack output (OutputKey/OutputValue)", nameField: "OutputKey", name: "DbPassword", valueField: "OutputValue" },
];
pairShapes.forEach((shape, i) => {
  test(`a credential name carried as a value redacts its pair value: ${shape.label}`, () => {
    const secret = PAIR_SECRET + i;
    const pair = { [shape.nameField]: shape.name, [shape.valueField]: secret, note: "visible-sibling" };
    // Exact structured output: only the value member changes.
    assert.deepEqual(redactValue(pair), {
      [shape.nameField]: shape.name,
      [shape.valueField]: JSON_MEMBER_PLACEHOLDER,
      note: "visible-sibling",
    });
    const variants = [
      pair,
      [pair],
      { env: [pair], region: "visible-region" },
      { log: JSON.stringify(pair), region: "visible-region" },
      { log: JSON.stringify({ env: [pair] }), region: "visible-region" },
    ];
    for (const variant of variants) {
      const structured = redactValue(variant);
      assert.deepEqual(redactValue(structured), structured);
      const outputs = [
        JSON.stringify(structured),
        redact(JSON.stringify(variant)),
        redact("Response: " + JSON.stringify(variant)),
      ];
      for (const out of outputs) {
        assert.ok(!out.includes(PAIR_SECRET), out);
        assert.ok(out.includes(shape.name), out);
        assert.ok(out.includes("visible-sibling"), out);
        assert.ok(out.includes(JSON_MEMBER_PLACEHOLDER), out);
        if (variant !== pair && !Array.isArray(variant)) assert.ok(out.includes("visible-region"), out);
        assert.equal(redact(out), out);
      }
      // fi-core learns nothing from the redacted output: not the value, not the placeholder.
      // fi-core treats a member named `key` as a credential, so it may learn the pair name itself
      // (over-redaction, never a leak); nothing else.
      for (const source of [structured, ...outputs]) {
        const learned = discoverSecrets([source]);
        assert.deepEqual(learned.filter((item) => item !== shape.name), [], JSON.stringify(learned));
        if (!/key/i.test(shape.nameField)) assert.deepEqual(learned, []);
      }
    }
  });
});

test("a credential-named pair redacts its value whatever the value's type", () => {
  for (const value of [{ nested: PAIR_SECRET + "object" }, [PAIR_SECRET + "array"], 12345678, true]) {
    const pair = { name: "DB_PASSWORD", value, note: "visible-sibling" };
    const expected = { name: "DB_PASSWORD", value: JSON_MEMBER_PLACEHOLDER, note: "visible-sibling" };
    assert.deepEqual(redactValue(pair), expected);
    assert.equal(redact(JSON.stringify(pair)), JSON.stringify(expected));
    assert.equal(redact("Response: " + JSON.stringify(pair)), "Response: " + JSON.stringify(expected));
  }
});

test("any credential-named pair field redacts every pair value field", () => {
  const pair = {
    name: "region",
    Key: "API_TOKEN",
    value: PAIR_SECRET + "lower",
    Value: PAIR_SECRET + "upper",
    note: "visible-sibling",
  };
  const expected = {
    name: "region",
    Key: "API_TOKEN",
    value: JSON_MEMBER_PLACEHOLDER,
    Value: JSON_MEMBER_PLACEHOLDER,
    note: "visible-sibling",
  };
  assert.deepEqual(redactValue(pair), expected);
  assert.equal(redact(JSON.stringify(pair)), JSON.stringify(expected));
  assert.equal(redact(redact(JSON.stringify(pair))), redact(JSON.stringify(pair)));
});

test("name/value pairs without a credential name, or without a value, are unchanged", () => {
  // Guards: these pass before and after the pair rule; they pin what it must not touch.
  for (const pair of [
    { name: "region", value: "us-east-1" },
    { Name: "LOG_LEVEL", Value: "debug" },
    { ParameterKey: "InstanceType", ParameterValue: "t3.micro" },
    { Key: "team", Value: "platform" },
    { name: "DB_PASSWORD" },
    { value: "x" },
    { name: 12345678, value: "x" },
    { env: [{ name: "region", value: "us-east-1" }] },
    // Token counts and limits are not credentials, whatever their spelling.
    { name: "max_tokens", value: 4096 },
    { name: "gen_ai.usage.input_tokens", value: 12 },
    { key: "llm.token_count.prompt", value: 7 },
    { Name: "completion_tokens", Value: "34" },
    { OutputKey: "TokenizerName", OutputValue: "cl100k_base" },
    { name: "TOKEN_COUNT", value: 9 },
    { name: "MaxTokens", value: 1024 },
    { Key: "cache_read_tokens", Value: 5 },
    { key: "usage.cachedTokens", value: 3 },
  ]) {
    assert.deepEqual(redactValue(pair), pair);
    assert.equal(redact(JSON.stringify(pair)), JSON.stringify(pair));
    assert.equal(redact("Response: " + JSON.stringify(pair)), "Response: " + JSON.stringify(pair));
  }
});

test("a credential name that also holds a token-usage phrase is still a credential name", () => {
  for (const name of [
    "TOKENIZER_API_KEY", "HF_TOKENIZER_AUTH_TOKEN", "TOKENIZER_SECRET", "TOKENCOUNT_SECRET", "TOKENUSAGE_SECRET",
    "secret_max_tokens", "api_key_input_tokens",
    // A token-usage phrase is matched on whole words: the plural must not borrow the next word's first letter.
    "MAX_TOKEN_SECRET", "INPUT_TOKEN_SECRET", "CACHED_TOKEN_SECRET", "cachedTokenSecret", "maxTokenSecret",
    "OUTPUT_TOKEN_SIGNING_KEY", "num_tokens_secret",
  ]) {
    const pair = { name, value: PAIR_SECRET + "usage", note: "visible-sibling" };
    const expected = { name, value: JSON_MEMBER_PLACEHOLDER, note: "visible-sibling" };
    assert.deepEqual(redactValue(pair), expected, name);
    assert.ok(!redact(JSON.stringify(pair)).includes(PAIR_SECRET), name);
    assert.ok(!redact("Response: " + JSON.stringify({ env: [pair] })).includes(PAIR_SECRET), name);
  }
});

test("a stack parameter's resolved value is redacted with its parameter value", () => {
  const parameter = { ParameterKey: "DbPassword", ParameterValue: "****", ResolvedValue: "synthetic-resolved-secret" };
  const out = redactValue({ Parameters: [parameter] });
  assert.deepEqual(out, { Parameters: [{ ParameterKey: "DbPassword", ParameterValue: "<redacted>", ResolvedValue: "<redacted>" }] });
  assert.ok(!redact(JSON.stringify({ Parameters: [parameter] })).includes("synthetic-resolved-secret"));
  // A non-credential parameter keeps its resolved value.
  const plain = { ParameterKey: "InstanceType", ParameterValue: "t3.micro", ResolvedValue: "t3.micro" };
  assert.deepEqual(redactValue(plain), plain);
});

// Credential flags in free text: only an unquoted single-token value is redacted, after every
// other rule, so the result is never less redacted than without the flag pass.
// redactStructured is the same pipeline without the flag pass, which runs only on top-level text.
const redactWithoutCredentialFlags = (text) => redactStructured(text);

test("a credential flag's unquoted single-token value is redacted", () => {
  const cases = [
    ["mysql --password hunter2 --host db", "mysql --password [REDACTED] --host db"],
    ["--token abc", "--token [REDACTED]"],
    ["run -token abc next", "run -token [REDACTED] next"],
    ["run --password=hunter2", "run --password=[REDACTED]"],
    ["run --token:abc", "run --token:[REDACTED]"],
    ['cmd "--password=hunter2"', 'cmd "--password=[REDACTED]"'],
    ["a,--token=abc", "a,--token=[REDACTED]"],
    ["a\\n--password=hunter2", "a\\n--password=[REDACTED]"],
    ["---password=hunter2", "---password=[REDACTED]"],
    // An escape ends a value, and the flag after it is still read.
    ["mysql --user root\\n--password=hunter2", "mysql --user root\\n--password=[REDACTED]"],
    ['sh -c \\"mysql --password=hunter2\\"', 'sh -c \\"mysql --password=[REDACTED]\\"'],
    // Not credential flags, or no value: unchanged.
    ["ssh -p 2222 host", "ssh -p 2222 host"],
    ["mysql --password --user root", "mysql --password --user root"],
    ["login --password --token abc", "login --password --token [REDACTED]"],
    ["make --jobs 4", "make --jobs 4"],
  ];
  for (const [input, expected] of cases) {
    assert.equal(redact(input), expected, input);
    assert.equal(redact(redact(input)), redact(input), `twice: ${input}`);
  }
});

// Inputs from the earlier, broader attempt's reviews. Each shape is outside the narrow rule, so
// the output must be exactly what the other rules give on their own.
const OUT_OF_SCOPE = [
  'cmd = "mysql --password=" + pw\napi_key = "SYNTHETIC_A"',
  "x = \"it's\"; cmd = 'mysql --token=' + t; api_key = 'SYNTHETIC_B'",
  'tool --token=api_key="SYNTHETIC_C\nSYNTHETIC_D"',
  "docker build --build-arg PRIVATE_KEY='SYNTHETIC_E\nSYNTHETIC_F'",
  "tool --token-type Bearer\npassword: SYNTHETIC_I",
  'mysql --password "SYNTHETIC_K" --host db',
  "mysql --password='SYNTHETIC_L'",
  "echo \"don't\"; mysql --password='SYNTHETIC_M'",
  "docker login --password \\\n  SYNTHETIC_N",
  "MYSQL_OPTS=--password=SYNTHETIC_O",
  "kubectl create secret --from-literal=password=SYNTHETIC_P",
  "--api-key: SYNTHETIC_Q",
  // A token cut short by a comma, semicolon or a quote inside the word, or a lone ^ or $.
  "mysql --password Pa,SYNTHETIC_R --host db",
  '--password ab"SYNTHETIC_S"',
  "--password $'SYNTHETIC_T'",
  "--password ^\nSYNTHETIC_U",
];

test("shapes outside the narrow flag rule are left exactly as the other rules leave them", () => {
  for (const input of OUT_OF_SCOPE)
    assert.equal(redact(input), redactWithoutCredentialFlags(input), input);
});

test("the flag pass never exports a value the other rules hide", () => {
  const corpus = [
    ...OUT_OF_SCOPE,
    '--token password = "SYNTHETIC_G\nSYNTHETIC_H"',
    "--token x,pwd\n= SYNTHETIC_J",
    "mysql --password SYNTHETIC_R --host db",
    "run --password=SYNTHETIC_S and --token:SYNTHETIC_T",
    'cmd "--password=SYNTHETIC_U", a,--token=SYNTHETIC_V',
    "Authorization: Bearer SYNTHETIC_W --token SYNTHETIC_X",
    '{"note": "run --password SYNTHETIC_Y", "password": "SYNTHETIC_Z"}',
    // Embedded JSON in free text: the outer rules must read the fragment as they do without the pass.
    'token=[REDACTED] ["run --password a%3Db"] SYNTHETIC_TAIL',
    'token=[REDACTED] ["run --cookie sid%3Dabc"] mysql --password "SYNTHETIC_Q"',
    "SECRET_CONFIG='{\"cmd\":\"login --password SYNTHETIC_A\",\"note\":\"don\\u0027t\",\"extra\":\"SYNTHETIC_Z\"}'",
    '    {"cmd": "mysql --password SYNTHETIC_A",\n"ok": true} api_key: |\n  SYNTHETIC_Z',
    // An escape ends a value: the flag after it is still read.
    "mysql --user root\\n--password=SYNTHETIC_X",
    'sh -c \\"mysql --password=SYNTHETIC_W\\"',
  ];
  for (const input of corpus) {
    const base = redactWithoutCredentialFlags(input),
      out = redact(input);
    for (const secret of input.match(/SYNTHETIC_[A-Z]/g) ?? []) {
      if (!base.includes(secret))
        assert.ok(!out.includes(secret), `${secret} exported for: ${input}`);
    }
  }
});
