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
    assert.match(serialized, /\[REDACTED\]/);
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
  // leave `key=[REDACTED]` in free text. Neither may delete the remaining content.
  assert.equal(redact("secret_key=[REDACTED] AWS_SECRET_ACCESS_KEY=[REDACTED] visible-marker"), "[REDACTED] [REDACTED] visible-marker");
  assert.equal(redact("token: [REDACTED]\nmodel: kept"), "[REDACTED]\nmodel: kept");
  assert.equal(redact("password=[REDACTED_SIZE_LIMIT], kept"), "[REDACTED], kept");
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

test("a sensitive key directly after an escaped line break or a closing quote is still found", () => {
  // Truncated JSON: the fragment does not parse, so only the assignment scan sees it.
  assert.equal(redact('Output: {"log":"line1\\npassword=SYNTHETIC_PRIVATE_VALUE'), 'Output: {"log":"line1\\n[REDACTED]');
  for (const escape of ["\\n", "\\r", "\\t", "\\r\\n"]) {
    const out = redact(`{"log":"a${escape}api_key=SYNTHETIC_PRIVATE_VALUE public`);
    assert.ok(!out.includes("SYNTHETIC_PRIVATE_VALUE"), JSON.stringify(out));
    assert.ok(out.includes(" public"), JSON.stringify(out));
  }
  assert.equal(redact('password="SYNTHETIC_PRIVATE_VALUE"token=SYNTHETIC_OTHER_VALUE'), 'password="[REDACTED]"[REDACTED]');
  assert.equal(redact("password='a'secret=b c"), 'password="[REDACTED]"[REDACTED] c');
  // A key glued to a non-sensitive key's separator keeps that separator as its prefix.
  assert.equal(redact("a\\nfoo:password=SYNTHETIC_PRIVATE_VALUE"), "a\\nfoo:[REDACTED]");
  assert.equal(redact("foo:password=SYNTHETIC_PRIVATE_VALUE"), "foo:[REDACTED]");
  assert.equal(redact('password="x"foo:token=SYNTHETIC_PRIVATE_VALUE'), 'password="[REDACTED]"foo:[REDACTED]');
  const logged = redact('Result: {"log":"line\\nenv:PASSWORD=SYNTHETIC_PRIVATE_VALUE"}');
  assert.ok(!logged.includes("SYNTHETIC_PRIVATE_VALUE"), logged);
  assert.equal(JSON.parse(logged.slice(logged.indexOf("{"))).log, "line\nenv:[REDACTED]");
});

test("command-line flags written as --name=value with sensitive names are redacted", () => {
  // Space-separated flags (`--password value`) have no separator and are not covered here.
  assert.equal(redact("cmd --password=SYNTHETIC_PRIVATE_VALUE --verbose"), "cmd --[REDACTED] --verbose");
  assert.equal(redact("--api-key=SYNTHETIC_PRIVATE_VALUE"), "--[REDACTED]");
  assert.equal(redact("run -token=SYNTHETIC_PRIVATE_VALUE next"), "run -[REDACTED] next");
  assert.equal(redact("ls --color=auto"), "ls --color=auto");
  // Token-count flags are usage, not credentials.
  assert.equal(redact("llm --max-tokens=4096 --model=x"), "llm --max-tokens=4096 --model=x");
  assert.equal(redact("max_output_tokens: 5\nresult: ok"), "max_output_tokens: 5\nresult: ok");
});

test("a sensitive value that is itself an assignment is redacted through its own value", () => {
  // The outer key is found first, so the inner key's value must not be left behind.
  assert.ok(!redact('deploy --build-secret=NPM_TOKEN="SYNTHETIC_PRIVATE_VALUE" --verbose').includes("SYNTHETIC_PRIVATE_VALUE"));
  assert.equal(redact('deploy --build-secret=NPM_TOKEN="SYNTHETIC_PRIVATE_VALUE" --verbose'), "deploy --[REDACTED] --verbose");
  assert.ok(!redact('env:TOKEN=password="SYNTHETIC PRIVATE VALUE"').includes("PRIVATE"));
  assert.equal(redact('x\\nSECRETS=API_KEY=\\"SYNTHETIC_PRIVATE_VALUE\\"'), "x\\n[REDACTED]");
  assert.equal(redact("--token=password: SYNTHETIC PRIVATE VALUE"), "--[REDACTED]");
  assert.equal(redact("--token=Authorization=Bearer SYNTHETIC_PRIVATE_VALUE tail"), "--[REDACTED] tail");
  // A key that opened a string it does not close keeps that opening quote.
  assert.equal(redact('{"msg":"password=SYNTHETIC_PRIVATE_VALUE","lvl":"info"'), '{"msg":"[REDACTED]","lvl":"info"');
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
    'deploy --build-secret=NPM_TOKEN="nested value" --verbose',
    'env:TOKEN=password="a b" after',
    'x\\nSECRETS=API_KEY=\\"abc\\" tail',
    "a\\nfoo:password=x and password=\"y\"token=z",
    "cmd --password=x --api-key=y -token=z --max-tokens=5",
  ];
  for (const text of corpus) {
    const once = redact(text);
    assert.equal(redact(once), once, JSON.stringify(text));
    assert.deepEqual(redactStructured({ value: once }), { value: once });
  }
});
