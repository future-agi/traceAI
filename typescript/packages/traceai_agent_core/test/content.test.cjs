const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createContentBuffer, createContentSanitizer } = require('../dist/src/content.js');
const { registerSecret } = require('@traceai/fi-core');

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
