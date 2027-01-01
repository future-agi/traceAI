// Content goes through the hiding rules of @traceai/fi-core: the real Agent, a local collector, made-up credentials.
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { test } from 'node:test';
import { InMemorySpanExporter, SimpleSpanProcessor } from '@opentelemetry/sdk-trace-base';
import { callModel, tool } from '@openrouter/agent';
import { OpenRouter } from '@openrouter/sdk';
import { HTTPClient } from '@openrouter/sdk/lib/http';
import { z } from 'zod';
import { buildTracerProvider, createTraceSession } from '@traceai/openrouter-agent';

const NAMES = ['FI_CAPTURE_CONTENT', 'FI_HIDE_INPUTS', 'FI_HIDE_OUTPUTS', 'FI_HIDE_ERROR_DETAILS', 'FI_PII_REDACTION'];
for (const name of NAMES) process.env[name] = 'false';
process.env.PAYMENT_API_KEY = 'EnvPayQ7w3e9r5t1y';

const SECRETS = {
  'a key of Future AGI': ['fi-made-up-api-0001', 'sent with fi-made-up-api-0001'],
  'a key of the environment': ['EnvPayQ7w3e9r5t1y', 'pay with EnvPayQ7w3e9r5t1y'],
  'a password in JSON': ['DicPw3H8j2k', '{"user":"ann","password":"DicPw3H8j2k"}'],
  'a token header': ['TokBr4X8n2m6q', 'Authorization: Bearer TokBr4X8n2m6q'],
  'a signed address': ['SrcTk5W3y9d', 'https://files.example.com/a.txt?token=SrcTk5W3y9d'],
};
const TEXT = Object.values(SECRETS).map(([, text]) => text).join('\n');
const ORDINARY = 'The weather in Paris is 21 degrees. Write to ann@example.com.';

/** One run of the real Agent: a tool that works, a tool that fails, and an answer. All of them hold the text. */
async function run(provider, text) {
  const reply = (id, output) => new Response(JSON.stringify({
    id, object: 'response', created_at: 1, completed_at: 2, status: 'completed', model: 'synthetic/model', output, error: null,
    incomplete_details: null, instructions: null, metadata: null, frequency_penalty: null, presence_penalty: null, parallel_tool_calls: true,
    temperature: null, top_p: null, tools: [], tool_choice: 'auto',
    usage: { input_tokens: 10, output_tokens: 4, total_tokens: 14, input_tokens_details: { cached_tokens: 3 }, output_tokens_details: { reasoning_tokens: 2 }, cost: 0.002 },
  }), { headers: { 'Content-Type': 'application/json' } });
  const call = name => ({ type: 'function_call', id: name, call_id: name, name, arguments: JSON.stringify({ q: text }), status: 'completed' });
  const replies = [
    reply('r1', [call('works'), call('fails')]),
    reply('r2', [{ id: 'm1', type: 'message', role: 'assistant', status: 'completed', content: [{ type: 'output_text', text, annotations: [] }] }]),
  ];
  const client = new OpenRouter({ apiKey: 'synthetic-not-a-key', retryConfig: { strategy: 'none' }, httpClient: new HTTPClient({ fetcher: async () => replies.shift() }) });
  const inputSchema = z.object({ q: z.string() });
  const tools = [
    tool({ name: 'works', inputSchema, execute: async () => text }),
    tool({ name: 'fails', inputSchema, execute: async () => { throw new Error(text); } }),
  ];
  let state = null;
  const session = createTraceSession(provider, { captureContent: true });
  const result = callModel(client, { model: 'synthetic/model', input: text, tools, hooks: session.hooks, state: { load: async () => state, save: async next => { state = next; } } });
  assert.equal(await session.getText(result), text);
  session.close();
  await provider.forceFlush();
}

/** What a collector gets from a run with the provider of this package. */
async function received(t, text) {
  const bodies = [];
  const server = createServer(async (req, res) => {
    const chunks = []; for await (const chunk of req) chunks.push(chunk);
    bodies.push(Buffer.concat(chunks).toString());
    res.writeHead(200, { 'Content-Type': 'application/json' }); res.end('{}');
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(() => new Promise(resolve => server.close(resolve)));
  const provider = buildTracerProvider({ projectName: 'offline', baseUrl: `http://127.0.0.1:${server.address().port}`, apiKey: 'fi-made-up-api-0001', secretKey: 'fi-made-up-secret-0001' });
  t.after(() => provider.shutdown());
  await run(provider, text);
  const values = attributes => Object.fromEntries(attributes.map(a => [a.key, Object.values(a.value)[0]]));
  return bodies.flatMap(body => JSON.parse(body).resourceSpans).flatMap(r => r.scopeSpans.flatMap(s => s.spans)
    .map(span => ({ ...span, attributes: values(span.attributes), project: values(r.resource.attributes).project_name })));
}

test('credentials in the prompt, tool calls, answer and errors are replaced', async t => {
  const spans = await received(t, TEXT);
  assert.equal(spans.length, 5);
  for (const [name, [secret]] of Object.entries(SECRETS)) assert.ok(!JSON.stringify(spans).includes(secret), name);
  const root = spans.find(span => span.attributes['fi.span.kind'] === 'AGENT');
  for (const key of ['input.value', 'output.value']) assert.match(root.attributes[key], /pay with <redacted>/);
  const failed = spans.find(span => span.name === 'execute_tool fails');
  assert.match(failed.attributes['error.message'], /pay with <redacted>/);
  assert.match(failed.status.message, /pay with <redacted>/);
});

test('ordinary content, names and the session arrive as they are', async t => {
  const spans = await received(t, ORDINARY);
  const root = spans.find(span => span.attributes['fi.span.kind'] === 'AGENT');
  assert.equal(root.attributes['input.value'], ORDINARY);
  assert.equal(root.attributes['output.value'], ORDINARY);
  assert.equal(spans.find(span => span.name === 'execute_tool works').attributes['output.value'], ORDINARY);
  for (const span of spans) assert.match(span.attributes['session.id'], /^(?!<redacted>$)\S{8,}$/);
  assert.equal(new Set(spans.map(span => span.attributes['session.id'])).size, 1);
});

const SENTENCE = 'The museum opens at nine and the guide waits at the door. ';
const CHINESE = '博物馆上午九点开门，下午五点关门。';
const PROSE =`Start of the text. ${SENTENCE.repeat(600)}`;
const ROWS = JSON.stringify({ title: 'Items', password: 'DicPw3H8j2k', rows: Array.from({ length: 900 }, (_, id) => ({ id, name: `Item ${id}`, city: 'Paris' })) });
/** Short values without white space. The length of the first one moves the place of the cut. */
const addresses = (scheme, first) => ['x'.repeat(first), ...Array.from({ length: 700 }, (_, id) => `${scheme}://app:MadeUp${1000 + id}Zk7Lm9Qr5t@db${id}.example.com/x`)];

for (const [name, text, check] of [
  ['a text', PROSE, value => { assert.ok(value.startsWith('Start of the text. The museum')); assert.ok(value.endsWith(' (cut: too long)')); }],
  ['JSON', ROWS, value => {
    const { title, password, rows } = JSON.parse(value);
    assert.deepEqual([title, password, rows[0]], ['Items', '<redacted>', { id: 0, name: 'Item 0', city: 'Paris' }]);
    // A span can hold a limited number of JSON values, so each field has its share.
    assert.ok(rows.length > 200 && rows.length < 900);
    assert.match(rows.at(-1), /cut: too long/);
  }],
  // The credential begins before the limit and ends after it.
  ['a text with a credential on the limit', `${SENTENCE.repeat(700).slice(0, 31_985)} EnvPayQ7w3e9r5t1y ${PROSE}`, value => { assert.ok(value.startsWith(SENTENCE)); assert.ok(!value.includes('EnvPay')); }],
  ['a text without spaces and with a credential on the limit', `${CHINESE.repeat(2_000).slice(0, 31_985)}，EnvPayQ7w3e9r5t1y，${CHINESE.repeat(700)}`, value => { assert.ok(value.startsWith(CHINESE)); assert.ok(value.length > 31_000); assert.ok(!value.includes('EnvPay')); }],
  // The rules make this text shorter, so its end is not the place of the last cut.
  ['a text without spaces and with an address at the end of what is read', `${`api_key=${'Zq7Lm9Kd'.repeat(75)}\n`.repeat(9)}Notes: ${CHINESE.repeat(3_000).slice(0, 30_497)}redis://:RedPw7,xKd9;wBn2@cache:6379/0，${CHINESE.repeat(700)}`, value => {
    assert.ok(value.startsWith('api_key=<redacted>'));
    assert.ok(value.length > 30_000);
    assert.ok(!value.includes('RedPw'));
  }],
  ['a list of addresses', JSON.stringify(addresses('postgresql', 30)), value => {
    assert.ok(JSON.parse(value).length > 400);
    assert.ok(!value.includes('MadeUp'));
  }],
  // The cut never leaves half a character.
  ['a text of emoji', `a${'😀'.repeat(20_000)}`, value => { assert.ok(value.startsWith('a😀')); assert.ok(value.isWellFormed()); assert.ok(value.length > 31_000); }],
  ['a list of texts without spaces that end with an emoji', JSON.stringify(Array(15).fill(`${'博'.repeat(2_998)}😀`)), value => {
    const items = JSON.parse(value);
    assert.equal(items[0], `${'博'.repeat(2_998)}😀`);
    assert.ok(items.every(item => item.isWellFormed()));
    assert.ok(value.length > 30_000);
  }],
  ['JSON inside a text', `Review this file: ${ROWS}${ROWS} Is it right?`, value => {
    assert.match(value, /^Review this file: \{"title":"Items","password":"<redacted>","rows":\[\{"id":0,"name":"Item 0","city":"Paris"\},/);
    assert.ok(JSON.parse(value.slice(value.indexOf('{'), value.lastIndexOf(']}') + 2)).rows.length > 200);
  }],
]) test(`more than 32,000 characters: ${name} arrives with its start, and the span with its names`, async t => {
  const spans = await received(t, text);
  assert.equal(spans.length, 5);
  assert.deepEqual(spans.map(span => span.name).sort(), ['chat synthetic/model', 'chat synthetic/model', 'execute_tool fails', 'execute_tool works', 'invoke_agent openrouter-agent']);
  assert.equal(new Set(spans.map(span => span.attributes['session.id'])).size, 1);
  assert.deepEqual([...new Set(spans.map(span => span.project))], ['offline']);
  const of = name => spans.find(span => span.name === name);
  const [root, works, fails] = ['invoke_agent openrouter-agent', 'execute_tool works', 'execute_tool fails'].map(of);
  const values = [root.attributes['input.value'], root.attributes['output.value'], works.attributes['output.value'], fails.attributes['error.message'], fails.status.message];
  for (const value of values) { check(value); assert.ok(value.length < 33_000); }
  for (const span of [works, fails]) assert.match(span.attributes['input.value'], /cut: too long/);
});

for (const scheme of ['postgresql', 'mysql', 'mongodb', 'redis', 'jdbc:mysql']) test(`a long list of ${scheme} addresses holds whole addresses only`, async t => {
  const exporter = new InMemorySpanExporter();
  const provider = buildTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  t.after(() => provider.shutdown());
  // The cut meets another part of an address each time.
  for (let first = 1; first < 70; first += 4) {
    const session = createTraceSession(provider, { captureContent: true });
    await session.hooks.PostToolUse[0].handler({ toolName: 'list', toolInput: {}, toolOutput: addresses(scheme, first), durationMs: 1 }, { sessionId: 'conversation-1' });
    session.close();
    const [, ...items] = JSON.parse(exporter.getFinishedSpans().find(span => span.name === 'execute_tool list').attributes['output.value']);
    const kept = items.filter(item => item !== '... (cut: too long)');
    assert.ok(kept.length > 400);
    for (const [id, item] of kept.entries()) assert.equal(item, `${scheme}://<redacted>@db${id}.example.com/x`);
    assert.ok(items.length - kept.length <= 2);
    exporter.reset();
  }
});

test('FI_PII_REDACTION replaces personal data', async t => {
  process.env.FI_PII_REDACTION = 'true';
  t.after(() => { process.env.FI_PII_REDACTION = 'false'; });
  const sent = JSON.stringify(await received(t, ORDINARY));
  assert.ok(!sent.includes('ann@example.com'));
  assert.ok(sent.includes('The weather in Paris is 21 degrees.'));
});

test('a provider of the application gets content with its credentials replaced', async () => {
  const exporter = new InMemorySpanExporter();
  const provider = buildTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  await run(provider, TEXT);
  const sent = JSON.stringify(exporter.getFinishedSpans().map(span => [span.attributes, span.status, span.events]));
  for (const name of ['a password in JSON', 'a token header', 'a signed address']) assert.ok(!sent.includes(SECRETS[name][0]), name);
  await provider.shutdown();
});
