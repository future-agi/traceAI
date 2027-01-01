const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createContentBuffer, createContentSanitizer } = require('../dist/src/content.js');
const { registerSecret } = require('@traceai/fi-core');

/** The result with `known` as a configured credential, in a registry of its own. */
function withKnown(known, text) {
  const registry = Symbol.for('traceai.secrets'), saved = globalThis[registry];
  delete globalThis[registry];
  try { return createContentSanitizer(known, {})(text, 1e6); } finally { globalThis[registry] = saved; }
}
const WORDS_OF_RULES = ['password', 'postgres', 'api_token', 'smtp_password', 'authorization', 'example.com', 'https://auth.example.com', '--password', 'password: ', 'PRIVATE KEY'];

test('a known value that is a word of a rule hides no less than the rules alone', () => {
  const other = 'other-value-0123';
  const texts = [
    `password: ${other}`, `smtp_password=${other}`, `spring.datasource.password=${other}`, `export DB_PASSWORD='${other}'`,
    `mysql -u root --password=${other} -e "select 1"`, `mysql -u root --password=${other};date`, `run --password ${other} now`,
    `docker login -u app --password '${other}' registry`, `{"password": "${other}", "n": 1`, `api_token: ${other}`, `authorization: ${other}`,
    `mail ${other}@example.com ok`, `see https://auth.example.com/reset?code=${other} ok`, `postgres_password: ${other}`,
    JSON.stringify({ database: { password: other, pool: 5 } }), JSON.stringify({ note: `smtp_password=${other}` }),
  ];
  for (const known of WORDS_OF_RULES)
    for (const text of texts)
      for (const wrap of [(output) => output, (output) => JSON.stringify({ output, exit: 0 })]) {
        const form = wrap(`first: 5\n${text}\nlast: 5`), read = (clean) => (form.startsWith('{') ? JSON.parse(clean).output : clean);
        const alone = withKnown([], form), clean = withKnown([known], form);
        // The rules read a quoted value behind an option of a command as text.
        if (!text.startsWith('docker login')) assert.ok(!alone.includes(other), form);
        if (!alone.includes(other)) assert.ok(!clean.includes(other), `${known} in ${form}: ${clean}`);
        assert.match(read(clean), /^first: 5\n/);
        // The rules alone omit the end of a text after JSON that is cut off.
        if (read(alone).endsWith('last: 5')) assert.match(read(clean), /\nlast: 5$/);
      }
});

test('key blocks stay hidden next to a known value that is a word of a rule', () => {
  const lines = ['Zq101MIIEvQIBADANBg', 'Zq102MIIEvQIBADANBg'];
  const block = (kind, indent = '', body = lines) => [`-----BEGIN ${kind}-----`, ...body.map((line) => indent + line), `${indent}-----END ${kind}-----`].join('\n');
  const key = (indent, kind = 'PRIVATE KEY') => block(kind, indent), cert = (indent, kind = 'CERTIFICATE') => block(kind, indent, ['MIIDcertcert']);
  const files = {
    alone: `${key()}\n`,
    'after an environment file': `DB_PASSWORD=password\n${key()}\n${cert()}\n`,
    'password block and public key': `const PRIVATE = \`${key('', 'RSA PRIVATE KEY')}\`;\nconst user = new Schema({\n  password: { type: String, required: true },\n});\nconst PUBLIC = \`${cert('', 'PUBLIC KEY')}\`;\n`,
    'password list': `const priv = \`${key('', 'EC PRIVATE KEY')}\`;\nconst passwords = [\n  'one', 'two',\n];\nconst pub = \`${cert('', 'PUBLIC KEY')}\`;\n`,
    'YAML with a password from elsewhere': `tls:\n  key: |\n    ${key('    ')}\n  crt: |\n    ${cert('    ')}\npostgresql:\n  password:\n    valueFrom:\n      key: password\n`,
    'two keys': `tls:\n  key: |\n    ${key('    ')}\ndb:\n  password: password\nother:\n  key: |\n    ${key('    ')}\n`,
    diff: `diff --git a/k.pem b/k.pem\n+${key('+')}\ndiff --git a/user.js b/user.js\n+  password: { type: String },\ndiff --git a/c.pem b/c.pem\n+${cert('+')}\n`,
    'grep output': `config.js:const k = \`${key()}\`\nmodel.js:  password: { type: String },\nca.js:const c = \`${cert()}\`\n`,
  };
  for (const [name, text] of Object.entries(files))
    for (const known of [[], ...WORDS_OF_RULES.map((word) => [word]), WORDS_OF_RULES])
      for (const form of [text, JSON.stringify({ output: text, exit: 0 }), `tool says\n${text}`]) {
        const clean = withKnown(known, form);
        for (const line of lines) assert.ok(!clean.includes(line), `${name}, ${known}: ${clean}`);
      }
});

test('ordinary text around a known value stays as the rules alone leave it', () => {
  const known = 'sample-value-0123';
  for (const [text, expected] of [
    [`the value ${known} was used, status: ok`, 'the value [REDACTED] was used, status: ok'],
    [`GET /x?q=${known}&page=2 200`, 'GET /x?q=[REDACTED]&page=2 200'],
    [`a-${known}-b (${known}) 5 5`, 'a-[REDACTED]-b ([REDACTED]) 5 5'],
    ['image: postgres:16\nport: 5432', 'image: [REDACTED]:16\nport: 5432'],
    ['nothing known here\\n, port: 5432', 'nothing known here\\n, port: 5432'],
  ]) assert.equal(withKnown([known, 'postgres'], text), expected);
  // A rule that hides several lines does not touch the lines before and after them.
  const clean = withKnown(['password'], 'user: a 5\ndb:\n  password:\n    from: vault 5\nuse password here\nport: 5\nend: a 5');
  assert.match(clean, /^user: a 5\ndb:\n/);
  assert.match(clean, /\nport: 5\nend: a 5$/);
});

test('JSON with a known value stays valid, with its numbers and keys', () => {
  const value = { user: 'shop', port: 5432, on: true, none: null, list: [1, 'use password here', { n: 1.5 }], inner: JSON.stringify({ port: 1, text: 'password ok' }), db: { password: 'other-value-0123', pool: 5 } };
  const clean = JSON.parse(withKnown(['password'], JSON.stringify(value)));
  assert.deepEqual({ ...clean, db: undefined }, {
    ...value, db: undefined, list: [1, 'use [REDACTED] here', { n: 1.5 }], inner: JSON.stringify({ port: 1, text: '[REDACTED] ok' }),
  });
  assert.equal(JSON.stringify(clean.db).includes('other-value-0123'), false);
});

for (const shape of ['text', 'json', 'encoded', 'double']) {
  for (const source of ['configured', 'registered', 'environment']) {
    test(`complete ${source} secret before PII and the 20,000 character cut: ${shape}`, () => {
      const secret = `SYNTHETIC_OVERLAP-${source}-${shape}-123-45-6789-PRIVATE_SUFFIX`;
      const old = process.env.TEST_PRIVATE_KEY;
      if (source === 'environment') process.env.TEST_PRIVATE_KEY = secret;
      if (source === 'registered') registerSecret(secret);
      try {
        const sanitize = createContentSanitizer(source === 'configured' ? [secret] : [], { piiRedaction: true });
        // An emoji counts as two characters, so the secret crosses the cut.
        let value = 'PUBLIC ' + '😀'.repeat(9960) + secret + ' trailing public';
        if (shape === 'json') value = JSON.stringify({ stdout: value });
        if (shape === 'encoded') value = JSON.stringify({ encoded: JSON.stringify({ stdout: value }) });
        if (shape === 'double') value = JSON.stringify(JSON.stringify({ stdout: value }));
        const clean = sanitize(value);
        assert.ok(clean.length <= 20000);
        assert.match(clean, /PUBLIC/);
        assert.doesNotMatch(clean, /SYNTHETIC_OVERLAP|PRIVATE_SUFFIX|123-45-6|�/);
        if (shape !== 'text') assert.doesNotThrow(() => JSON.parse(clean));
      } finally {
        if (old === undefined) delete process.env.TEST_PRIVATE_KEY;
        else process.env.TEST_PRIVATE_KEY = old;
      }
    });
  }
}

for (const text of ['PUBLIC_TOOL_RESULT file contents\n', 'PUBLIC_TOOL_RESULT 漢字測試 😀\n', 'PUBLIC_TOOL_RESULT "quote" \\slash\n']) {
  for (let layers = 0; layers <= 3; layers++) {
    test(`readable bounded JSON at ${layers} encoded layers: ${text.slice(-10)}`, () => {
      let value = JSON.stringify({ stdout: text.repeat(1100), exitCode: 0 });
      for (let i = 0; i < layers; i++) value = JSON.stringify(value);
      const clean = createContentSanitizer()(value);
      assert.ok(clean.length <= 20000);
      assert.ok(clean.length > 19000);
      assert.match(clean, /PUBLIC_TOOL_RESULT/);
      let decoded = clean;
      for (let i = 0; i <= layers; i++) decoded = JSON.parse(decoded);
      assert.match(decoded.stdout, /PUBLIC_TOOL_RESULT/);
    });
  }
}

for (const [script, text] of Object.entries({ Hindi: 'यह एक लंबा उत्तर है। ', Chinese: '这是一个很长的回答。', Japanese: 'これはとても長い回答です。', English: 'This is a long answer. ' })) {
  test(`${script} text keeps 20,000 characters`, () => {
    const sanitize = createContentSanitizer();
    const whole = text.repeat(2000).slice(0, 15000), long = text.repeat(3000).slice(0, 25000);
    assert.equal(sanitize(whole), whole);
    assert.equal(sanitize(JSON.stringify({ stdout: whole })), JSON.stringify({ stdout: whole }));
    assert.equal(sanitize(long), long.slice(0, 20000));
    const json = sanitize(JSON.stringify({ stdout: long }));
    assert.ok(json.length <= 20000);
    assert.ok(JSON.parse(json).stdout.startsWith(long.slice(0, 19900)));
  });
}

test('the cut never splits an emoji', () => {
  for (const start of ['', 'x']) {
    const clean = createContentSanitizer()(start + '😀'.repeat(10001));
    assert.equal(clean, start + '😀'.repeat(start ? 9999 : 10000));
  }
});

test('65 and 100 item public arrays are not replaced with a size marker', () => {
  for (const length of [65, 100]) {
    const value = JSON.stringify({ purpose: 'PUBLIC', files: Array.from({ length }, (_, i) => `src/public-${i}.ts`) });
    assert.equal(createContentSanitizer()(value), value);
  }
});

test('embedding context is inspected before its late discriminator is cut', () => {
  const value = JSON.stringify({ visible: 'PUBLIC', data: [0.314159265, 0.271828182], padding: 'x'.repeat(22000), object: 'embedding' });
  const clean = createContentSanitizer([], { hideEmbeddingVectors: true })(value);
  assert.match(clean, /PUBLIC/);
  assert.doesNotMatch(clean, /0\.314159265|0\.271828182/);
});

test('JSON-encoded configured credential is matched before any structural rewrite', () => {
  const secret = JSON.stringify({ first: 'SYNTHETIC_FIRST', second: 'SYNTHETIC_SECOND' });
  const value = JSON.stringify({ visible: 'PUBLIC', padding: 'x'.repeat(19800), echo: secret, tail: 'y'.repeat(500) });
  const clean = createContentSanitizer([secret], { piiRedaction: true })(value);
  assert.match(clean, /PUBLIC/);
  assert.doesNotMatch(clean, /SYNTHETIC_FIRST|SYNTHETIC_SECOND/);
});

test('short configured keys cannot split longer registered credentials', () => {
  registerSecret('LONG_PRIVATE_abcde_SUFFIX');
  const clean = createContentSanitizer(['abcde'])('PUBLIC LONG_PRIVATE_abcde_SUFFIX and abcde');
  assert.match(clean, /PUBLIC/);
  assert.doesNotMatch(clean, /LONG_PRIVATE|SUFFIX|abcde/);
});

test('processing limits fail closed and short configured keys retain their protection', () => {
  assert.equal(createContentSanitizer()('x'.repeat(1048577)), '[REDACTED_SIZE_LIMIT]');
  const key = 'a"b\\c';
  const clean = createContentSanitizer([key])(JSON.stringify({ public: 'PUBLIC', echo: key }));
  assert.equal(JSON.parse(clean).echo, '[REDACTED]');
});

test('bounded originals are consumed once and cleared on discard', () => {
  const buffer = createContentBuffer([], 16);
  const first = buffer.capture('😀'.repeat(4));
  assert.equal(buffer.take(buffer.capture('overflow')), '[REDACTED_SIZE_LIMIT]');
  assert.equal(buffer.take(first), '😀'.repeat(4));
  assert.equal(buffer.take(first), undefined);
  const next = buffer.capture('PUBLIC');
  buffer.clear();
  assert.equal(buffer.take(next), undefined);
  assert.equal(buffer.take(buffer.capture('PUBLIC')), 'PUBLIC');
  assert.equal(buffer.take(buffer.capture('x'.repeat(1048577))), '[REDACTED_SIZE_LIMIT]');
});

test('originals of open spans stay bounded by default', () => {
  const buffer = createContentBuffer(), value = 'x'.repeat(1048576);
  const ids = Array.from({ length: 64 }, () => buffer.capture(value));
  assert.ok(ids.every(id => id >= 0));
  assert.equal(buffer.take(buffer.capture('one more')), '[REDACTED_SIZE_LIMIT]');
  assert.equal(buffer.take(ids[0]), value);
  assert.equal(buffer.take(buffer.capture('one more')), 'one more');
});

test('JSON-looking punctuation inside prose credentials does not erase public text', () => {
  for (const secret of ['SYNTHETIC_[1,2]_END', 'SYNTHETIC_{"x":"y"}_END', 'SYNTHETIC_[PASSWORD]_END']) {
    const clean = createContentSanitizer([secret])('PUBLIC ' + secret + ' public suffix');
    assert.equal(clean, 'PUBLIC [REDACTED] public suffix');
  }
});

test('cross-string matches cannot silently remove privacy framing', () => {
  const secret = 'end","mime_type":"audio/x-wav","after":"start';
  const json = '{"before":"end","mime_type":"audio/x-wav","after":"start","data":[987654,876543]}';
  for (const value of [json, 'tool says ' + json, JSON.stringify({ encoded: json })]) {
    const clean = createContentSanitizer([secret])(value);
    assert.doesNotMatch(clean, /987654|876543/);
    assert.match(clean, /REDACTED/);
  }
});

test('credential matches cannot erase media context or damage JSON framing', () => {
  for (const [secret, value] of [
    ['audio/x-wav', JSON.stringify({ mime_type: 'audio/x-wav', data: [987654, 876543] })],
    ['audio/x-wav', JSON.stringify({ mime_type: ['audio/x-wav'], data: [987654, 876543] })],
    ['"mime_type":"audio/x-wav"', '{"mime_type":"audio/x-wav","data":[987654,876543]}'],
    ['opaque-audio-marker', JSON.stringify({ 'opaque-audio-marker': [987654, 876543] })],
  ]) {
    for (const form of [value, 'tool says ' + value, JSON.stringify({ encoded: value })]) {
      const clean = createContentSanitizer([secret])(form);
      assert.doesNotMatch(clean, /987654|876543/);
      assert.match(clean, /REDACTED/);
    }
  }
});
