const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const core = require('../dist/src/index.js');

async function fixture(t) {
  const home = await fs.mkdtemp(path.join(os.tmpdir(), 'fi-content-wire-'));
  const bodies = [];
  const server = http.createServer((req, res) => {
    // Buffer chunks, not string concatenation: a TCP chunk may bisect a UTF-8 code point.
    const chunks = [];
    req.on('data', chunk => chunks.push(chunk));
    req.on('end', () => {
      bodies.push(JSON.parse(Buffer.concat(chunks).toString('utf8')));
      res.setHeader('content-type', 'application/json'); res.end('{}');
    });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const config = await core.resolveConfig({ agent: 'pi', home, env: {
    FI_AGENT_ENABLED: 'true', FI_API_KEY: 'synthetic-content-api', FI_SECRET_KEY: 'synthetic-content-secret',
    FI_OTLP_ENDPOINT: `http://127.0.0.1:${server.address().port}/v1/traces`,
  } });
  const tracer = core.createTurnTracer({ config });
  t.after(async () => {
    await tracer.shutdown(); server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    await fs.rm(home, { recursive: true, force: true });
  });
  const spans = (at = 0) => bodies.slice(at).flatMap(b => b.resourceSpans.flatMap(r => r.scopeSpans.flatMap(s => s.spans)));
  return { bodies, tracer, spans, config };
}

test('all five OTLP content surfaces retain readable JSON within 20,000 characters', async t => {
  const { bodies, tracer, spans: sent } = await fixture(t);
  for (const line of ['PUBLIC_RESULT ordinary stdout\n', 'PUBLIC_RESULT 漢字測試 😀\n']) {
    const text = JSON.stringify({ stdout: line.repeat(1100), exitCode: 0 });
    const at = bodies.length;
    const turn = tracer.startTurn({ sessionId: 'readable', turnId: line, input: text });
    turn.event({ name: 'input', input: text });
    turn.child({ id: 'tool', kind: 'tool', name: 'read', input: text }).end({ output: text });
    turn.end({ output: text });
    await tracer.flush();
    const spans = sent(at);
    const content = spans.flatMap(s => [...s.attributes, ...(s.events ?? []).flatMap(e => e.attributes)])
      .filter(a => a.key === 'input.value' || a.key === 'output.value').map(a => a.value.stringValue);
    assert.equal(spans.length, 2); assert.equal(content.length, 5);
    for (const value of content) {
      assert.match(value, /PUBLIC_RESULT/);
      assert.doesNotMatch(value, /�|<omitted: incomplete audio>/);
      assert.doesNotThrow(() => JSON.parse(value));
      assert.ok(value.length <= 20000);
      assert.ok(value.length > 19000);
    }
  }
});

test('a long turn with full three-byte content is delivered whole, in requests of at most 4 MiB', async t => {
  const { bodies, tracer, spans } = await fixture(t);
  const text = JSON.stringify({ stdout: '这是一个很长的回答。'.repeat(2500) });
  const turn = tracer.startTurn({ sessionId: 'long', turnId: 'long', input: text });
  for (let i = 0; i < 60; i++)
    turn.child({ id: 'tool' + i, kind: 'tool', name: 'read', input: text }).end({ output: text });
  turn.end({ output: text });
  await tracer.shutdown();
  assert.equal(tracer.state.dropped, 0);
  assert.equal(spans().length, 61);
  assert.ok(bodies.length > 1);
  for (const body of bodies) assert.ok(Buffer.byteLength(JSON.stringify(body)) <= 4 * 1024 * 1024);
});

test('the status keeps the reason when some spans were dropped and the others arrived', async t => {
  // Without the flush of every second: on a busy machine it empties the queue before the shutdown.
  t.mock.timers.enable({ apis: ['setInterval'] });
  const { tracer, spans, config } = await fixture(t);
  const turn = tracer.startTurn({ sessionId: 'count', turnId: 'count' });
  for (let i = 0; i < 300; i++) turn.child({ id: 'tool' + i, kind: 'tool', name: 'read' }).end();
  // The loss is on disk before the first request, so that a later write could clear it.
  const read = () => core.readJson(core.deliveryStatePath(config));
  // A read in the moment in which the file is replaced is refused: read again.
  while ((await read().catch(() => undefined))?.dropped !== 44) await new Promise(resolve => setTimeout(resolve, 5));
  await tracer.shutdown();
  assert.equal(spans().length, 256);
  const status = await read();
  assert.equal(status.exported, 256);
  assert.equal(status.dropped, 45);
  assert.equal(status.lastError, 'QUEUE_LIMIT');
});

test('a reason that accepted spans have cleared does not come back at shutdown', async t => {
  const { tracer, config } = await fixture(t);
  const send = async (id, count) => {
    const turn = tracer.startTurn({ sessionId: 'again', turnId: id });
    for (let i = 0; i < count; i++) turn.child({ id: 'tool' + i, kind: 'tool', name: 'read' }).end();
    turn.end();
  };
  const lastError = async () => (await core.readJson(core.deliveryStatePath(config))).lastError;
  await send('large', 300);
  for (let i = 0; i < 5; i++) await tracer.flush();
  await send('small', 1);
  await tracer.flush();
  assert.equal(await lastError(), undefined);
  await send('last', 1);
  await tracer.shutdown();
  assert.equal(tracer.state.dropped, 45);
  assert.equal(await lastError(), undefined);
});

test('a span with full three-byte input, output and ten events is delivered', async t => {
  const { tracer, spans } = await fixture(t);
  const text = '这是一个很长的回答。'.repeat(2500);
  const turn = tracer.startTurn({ sessionId: 'events', turnId: 'events', input: text });
  for (let i = 0; i < 10; i++) turn.event({ name: 'message', input: text });
  turn.end({ output: text });
  await tracer.shutdown();
  assert.equal(tracer.state.dropped, 0);
  assert.equal(spans()[0].events.length, 10);
});
