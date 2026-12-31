const assert = require('node:assert/strict');
const { execFile } = require('node:child_process');
const http = require('node:http');
const { test } = require('node:test');
const { promisify } = require('node:util');
const { GoogleADKSpanExporter, configure } = require('../dist/src');
const { trace } = require('@opentelemetry/api');
const { BasicTracerProvider, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace-base');

function collect(options, spanLimits) {
  const spans = [];
  const delegate = {export(batch, done) { spans.push(...batch); done({code: 0}); }, shutdown: async () => {}, forceFlush: async () => {}};
  const exporter = new GoogleADKSpanExporter(delegate, options);
  const provider = new BasicTracerProvider({spanLimits, spanProcessors: [new SimpleSpanProcessor(exporter)]});
  return {spans, exporter, provider, tracer: provider.getTracer('gcp.vertex.agent')};
}

const sensitive = {
  'gen_ai.request.model': 'gemini-test',
  'gen_ai.usage.input_tokens': 11,
  'gen_ai.usage.output_tokens': 7,
  'gcp.vertex.agent.llm_request': JSON.stringify({contents: [{role: 'user', parts: [{text: 'PRIVATE_INPUT'}]}]}),
  'gcp.vertex.agent.llm_response': JSON.stringify({content: {parts: [{text: 'PRIVATE_OUTPUT'}]}, usageMetadata: {promptTokenCount: 11, candidatesTokenCount: 7, thoughtsTokenCount: 5, totalTokenCount: 23}}),
  'gen_ai.conversation.id': 'PRIVATE_SESSION',
  'gen_ai.agent.description': 'PRIVATE_DESCRIPTION',
  'gcp.vertex.agent.future_content_field': 'PRIVATE_FUTURE',
};

test('default privacy removes native payloads, sessions, errors and future attributes before export', async () => {
  const c = collect();
  const original = c.tracer.startSpan('call_llm', {attributes: sensitive, links: [{context: {traceId: 'a'.repeat(32), spanId: 'b'.repeat(16), traceFlags: 1}, attributes: {private: 'PRIVATE_LINK'}}]});
  original.setStatus({code: 2, message: 'PRIVATE_ERROR'});
  original.recordException(new Error('PRIVATE_ERROR'));
  original.addEvent('PRIVATE_EVENT', {private: 'PRIVATE_EVENT_ATTRIBUTE'});
  original.end();
  await c.provider.forceFlush();
  const span = c.spans[0];
  assert.equal(span.attributes['fi.span.kind'], 'LLM');
  assert.equal(span.attributes['gen_ai.usage.output_tokens'], 12);
  assert.equal(span.attributes['gen_ai.usage.output_tokens.reasoning'], 5);
  assert.equal(span.attributes['gen_ai.usage.total_tokens'], 23);
  assert.equal(span.status.code, 2);
  assert.equal(span.status.message, undefined);
  assert(!JSON.stringify({attributes: span.attributes, status: span.status, events: span.events, links: span.links}).includes('PRIVATE_'));
  assert.equal(original.attributes['gcp.vertex.agent.llm_request'], sensitive['gcp.vertex.agent.llm_request']);
  assert.equal(original.status.message, 'PRIVATE_ERROR');
  assert.equal(span.spanContext().spanId, original.spanContext().spanId);
  await c.provider.shutdown();
});

test('translated spans retain SDK getter-backed timing and dropped counts for downstream exporters', async () => {
  const c = collect(undefined, {attributeCountLimit: 2, eventCountLimit: 1, linkCountLimit: 1});
  try {
    const link = {context: {traceId: 'a'.repeat(32), spanId: 'b'.repeat(16), traceFlags: 1}};
    const original = c.tracer.startSpan('call_llm', {
      startTime: [100, 0],
      attributes: sensitive,
      links: [link, link],
    });
    original.addEvent('exception', {'exception.type': 'Error'});
    original.addEvent('exception', {'exception.type': 'Error'});
    original.end([101, 123]);
    await c.provider.forceFlush();
    const span = c.spans[0];
    assert.deepEqual(span.duration, [1, 123]);
    assert.equal(span.ended, true);
    assert(original.droppedAttributesCount > 0);
    assert(original.droppedEventsCount > 0);
    for (const key of ['droppedAttributesCount', 'droppedEventsCount', 'droppedLinksCount']) {
      assert.equal(span[key], original[key], key);
    }
    for (const key of ['name', 'kind', 'parentSpanContext', 'startTime', 'endTime', 'resource', 'instrumentationScope']) {
      assert.deepEqual(span[key], original[key], key);
    }
    // ConsoleSpanExporter and other exporters read duration through this API.
    const { hrTimeToMicroseconds } = require('@opentelemetry/core');
    assert.equal(hrTimeToMicroseconds(span.duration), hrTimeToMicroseconds(original.duration));
  } finally {
    await c.provider.shutdown();
  }
});

test('explicit content and session opt-in maps native input, output and conversation', async () => {
  const c = collect({captureContent: true, captureSessionId: true});
  c.tracer.startSpan('call_llm', {attributes: sensitive}).end();
  await c.provider.forceFlush();
  const a = c.spans[0].attributes;
  assert.equal(a['input.value'], sensitive['gcp.vertex.agent.llm_request']);
  assert.equal(a['output.value'], sensitive['gcp.vertex.agent.llm_response']);
  assert.equal(a['session.id'], 'PRIVATE_SESSION');
  assert.equal(a['gen_ai.conversation.id'], 'PRIVATE_SESSION');
  assert.equal(a['input.mime_type'], 'application/json');
  assert.equal(a['gcp.vertex.agent.llm_request'], undefined);
  await c.provider.shutdown();
});

test('agent, workflow, tool and legacy-native names classify without extra spans', async () => {
  const c = collect({captureContent: true, captureSessionId: true});
  const cases = [
    ['invoke_agent agent', {'gen_ai.operation.name': 'invoke_agent'}, 'AGENT'],
    ['agent_run [agent]', {}, 'AGENT'],
    ['invocation', {}, 'CHAIN'],
    ['workflow', {'gen_ai.operation.name': 'invoke_workflow'}, 'CHAIN'],
    ['node', {'gen_ai.operation.name': 'execute_node'}, 'CHAIN'],
    ['tool', {'gen_ai.operation.name': 'execute_tool', 'gcp.vertex.agent.tool_call_args': '{"x":1}', 'gcp.vertex.agent.tool_response': '{"result":2}', 'gcp.vertex.agent.session_id': 'session'}, 'TOOL'],
  ];
  cases.forEach(([name, attributes]) => c.tracer.startSpan(name, {attributes}).end());
  await c.provider.forceFlush();
  assert.deepEqual(c.spans.map(s => s.attributes['fi.span.kind']), cases.map(c => c[2]));
  assert.equal(c.spans.at(-1).attributes['input.value'], '{"x":1}');
  assert.equal(c.spans.at(-1).attributes['output.value'], '{"result":2}');
  assert.equal(c.spans.at(-1).attributes['session.id'], 'session');
  await c.provider.shutdown();
});

test('absent, malformed or invalid usage never invents totals or crashes', async () => {
  const c = collect();
  for (const response of ['{}', 'bad json', 'null', '{"usageMetadata":{"thoughtsTokenCount":-1}}']) {
    c.tracer.startSpan('call_llm', {attributes: {'gen_ai.usage.output_tokens': 7, 'gcp.vertex.agent.llm_response': response}}).end();
  }
  await c.provider.forceFlush();
  for (const span of c.spans) {
    assert.equal(span.attributes['gen_ai.usage.output_tokens'], 7);
    assert.equal(span.attributes['gen_ai.usage.total_tokens'], undefined);
    assert.equal(span.attributes['gen_ai.usage.output_tokens.reasoning'], undefined);
  }
  await c.provider.shutdown();
});

test('non-ADK spans pass through unchanged and exporter lifecycle is forwarded', async () => {
  let flushed = 0, stopped = 0, received;
  const exporter = new GoogleADKSpanExporter({export(spans, done) {received = spans[0]; done({code: 0});}, forceFlush: async () => {flushed++;}, shutdown: async () => {stopped++;}});
  const other = {instrumentationScope: {name: 'other'}};
  exporter.export([other], result => assert.equal(result.code, 0));
  assert.equal(received, other);
  await exporter.forceFlush(); await exporter.shutdown();
  assert.equal(flushed, 1); assert.equal(stopped, 1);
});

test('the destination follows the environment unless an endpoint is passed', async () => {
  const received = [];
  const server = http.createServer((req, res) => {
    received.push(`${req.headers.host}${req.url}`);
    req.resume();
    res.writeHead(200, {'content-type': 'application/json'}).end('{}');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const host = `127.0.0.1:${server.address().port}`;
  const {port} = server.address();
  // configure() installs global tracing once per process, so each case gets its own.
  // Every host name resolves to this machine: nothing leaves it.
  const send = (env, options = {}) => promisify(execFile)(process.execPath, ['-e', `
    require('node:dns').lookup = (name, options, done) => options.all ? done(null, [{address: '127.0.0.1', family: 4}]) : done(null, '127.0.0.1', 4);
    const provider = require(process.argv[1]).configure({projectName: 'app', apiKey: 'a', secretKey: 's', ...JSON.parse(process.argv[2])});
    provider.getTracer('gcp.vertex.agent').startSpan('call_llm').end();
    provider.shutdown().then(() => console.log('application finished'));
  `, require.resolve('../dist/src'), JSON.stringify(options)], {env: {PATH: process.env.PATH, ...env}});
  const delivered = async (env, options) => {
    received.length = 0;
    const {stdout, stderr} = await send(env, options);
    assert.match(stdout, /application finished/);
    return {received: [...received], stderr};
  };
  try {
    const traces = `${host}/tracer/v1/traces`;
    assert.deepEqual((await delivered({FI_BASE_URL: `http://${host}`})).received, [traces]);
    assert.deepEqual((await delivered({FI_BASE_URL: 'http://127.0.0.1:9', FI_TRACES_URL: `http://${host}/`})).received, [traces]);
    // A trace address may have a path of its own, or already be the full one.
    assert.deepEqual((await delivered({FI_TRACES_URL: `http://${host}/behind/a/path/`})).received, [`${host}/behind/a/path/tracer/v1/traces`]);
    assert.deepEqual((await delivered({FI_TRACES_URL: `http://${host}/tracer/v1/traces`})).received, [traces]);
    assert.deepEqual((await delivered({FI_TRACES_URL: `http://${host}/v1/traces`})).received, [traces]);
    // This version of the OpenTelemetry exporter sends the path without the query.
    assert.deepEqual((await delivered({FI_TRACES_URL: `http://${host}/otel/v1/traces/?tenant=a`})).received, [`${host}/otel/tracer/v1/traces`]);
    assert.deepEqual((await delivered({FI_BASE_URL: 'http://127.0.0.1:9'}, {endpoint: `http://${host}/custom`})).received, [`${host}/custom`]);
    // null and a blank endpoint count as not given.
    for (const endpoint of [null, '', ' ']) {
      assert.deepEqual((await delivered({FI_BASE_URL: `http://${host}`}, {endpoint})).received, [traces]);
    }
    // Private hosts over HTTP, as register() accepts them.
    assert.deepEqual((await delivered({FI_BASE_URL: `http://collector:${port}`})).received, [`collector:${port}/tracer/v1/traces`]);
    // A blank line in a .env file is not an address.
    assert.deepEqual((await delivered({FI_TRACES_URL: ' ', FI_BASE_URL: '', FI_COLLECTOR_ENDPOINT: `http://${host}/full`})).received, [`${host}/full`]);
    // A public host over HTTP needs the opt-in; without it nothing is sent and the application goes on.
    const publicHost = {FI_BASE_URL: `http://collector.example.com:${port}`};
    const refused = await delivered(publicHost);
    assert.deepEqual(refused.received, []);
    assert.match(refused.stderr, /No traces are exported: the address in FI_BASE_URL cannot be used/);
    assert.match(refused.stderr, /set FI_ALLOW_INSECURE_HTTP=1\./);
    assert.doesNotMatch(refused.stderr, /example\.com|allowInsecureHttp/);
    assert.deepEqual((await delivered({...publicHost, FI_ALLOW_INSECURE_HTTP: '1'})).received, [`collector.example.com:${port}/tracer/v1/traces`]);
    for (const [variable, address] of [['FI_TRACES_URL', 'collector'], ['FI_TRACES_URL', 'https:///v1/traces'], ['FI_BASE_URL', 'https://'],
      ['FI_BASE_URL', `http://made-up-user:made-up-password@${host}`]]) {
      const invalid = await delivered({[variable]: address});
      assert.deepEqual(invalid.received, []);
      assert.equal(invalid.stderr.split(`the address in ${variable} cannot be used`).length, 2, invalid.stderr);
      assert.doesNotMatch(invalid.stderr, /made-up/);
    }
  } finally { await new Promise(resolve => server.close(resolve)); }
});

test('configuration validates inputs and refuses to replace an existing provider', async () => {
  const options = {projectName: 'synthetic', apiKey: 'synthetic', secretKey: 'synthetic'};
  assert.throws(() => configure({...options, projectName: ''}), /projectName/);
  assert.throws(() => configure({...options, apiKey: ''}), /FI_API_KEY/);
  assert.throws(() => configure({...options, endpoint: 'http://collector.example/traces'}), /HTTPS/);
  assert.throws(() => configure({...options, endpoint: new URL('http://collector.example/traces')}), /HTTPS/);
  assert.throws(() => configure({...options, endpoint: 'https://user:password@collector.example/traces'}), /credentials/);
  const existing = new BasicTracerProvider();
  assert.equal(trace.setGlobalTracerProvider(existing), true);
  assert.throws(() => configure({...options, endpoint: 'http://127.0.0.1:9/v1/traces'}), /already registered/);
  assert.equal(trace.getTracerProvider().getDelegate(), existing);
  await existing.shutdown();
  trace.disable();
});


for (const captureContent of [false, true]) {
  test(`audio input counts use only valid reported details (captureContent=${captureContent})`, async () => {
    const c = collect({captureContent});
    const audio = tokenCount => ({modality: 'AUDIO', tokenCount});
    const cases = [
      ['single audio count', [audio(80)], 80],
      ['aggregate audio only', [{modality: 'TEXT', tokenCount: 20}, audio(30), {modality: 'IMAGE', tokenCount: 10}, audio(50)], 80],
      ['reported zero', [audio(0)], 0],
      ['missing details', undefined, undefined],
      ['empty details', [], undefined],
      ['null details', null, undefined],
      ['non-array details', audio(80), undefined],
      ['string details', '[{"modality":"AUDIO","tokenCount":80}]', undefined],
      ['text only', [{modality: 'TEXT', tokenCount: 100}], undefined],
      ['unknown modality', [{modality: 'audio', tokenCount: 80}, {tokenCount: 80}], undefined],
      ['invalid counts', [audio(-1), audio('80'), audio(null), audio(true), audio(1.5), audio(Number.MAX_VALUE), audio(undefined)], undefined],
      ['invalid entries alongside valid audio', [null, 80, 'AUDIO', [], {}, audio(-1), audio('90'), audio(30), audio(50)], 80],
      ['unsafe sum', [audio(Number.MAX_SAFE_INTEGER), audio(1)], undefined],
    ];
    try {
      for (const [, promptTokensDetails] of cases) {
        c.tracer.startSpan('call_llm', {attributes: {
          'gcp.vertex.agent.llm_response': JSON.stringify({content: {parts: [{text: 'PRIVATE_OUTPUT'}]}, usageMetadata: {
            promptTokenCount: 100, cachedContentTokenCount: 40, candidatesTokenCount: 10, thoughtsTokenCount: 4,
            totalTokenCount: 114, promptTokensDetails,
          }}),
        }}).end();
      }
      // JSON permits numeric literals that parse to Infinity; never export them.
      c.tracer.startSpan('call_llm', {attributes: {
        'gcp.vertex.agent.llm_response': '{"usageMetadata":{"promptTokensDetails":[{"modality":"AUDIO","tokenCount":1e400}]}}',
      }}).end();
      // Audio detail alone must not fabricate aggregate or cache totals.
      c.tracer.startSpan('call_llm', {attributes: {
        'gcp.vertex.agent.llm_response': JSON.stringify({usageMetadata: {promptTokensDetails: [audio(80)]}}),
      }}).end();
      await c.provider.forceFlush();
      for (let i = 0; i < cases.length; i++) {
        const a = c.spans[i].attributes;
        assert.equal(a['gen_ai.usage.input_tokens.audio'], cases[i][2], cases[i][0]);
        assert.equal(a['gen_ai.usage.input_tokens'], 100);
        assert.equal(a['gen_ai.usage.cache_read_tokens'], 40);
        assert.equal(a['gen_ai.usage.output_tokens'], 14);
        assert.equal(a['gen_ai.usage.total_tokens'], 114);
        assert.equal(a['gcp.vertex.agent.llm_response'], undefined);
        assert.equal(a['output.value'] !== undefined, captureContent);
        if (!captureContent) assert(!JSON.stringify(a).includes('PRIVATE_OUTPUT'));
      }
      assert.equal(c.spans.at(-2).attributes['gen_ai.usage.input_tokens.audio'], undefined);
      const detailOnly = c.spans.at(-1).attributes;
      assert.equal(detailOnly['gen_ai.usage.input_tokens.audio'], 80);
      for (const key of ['input_tokens', 'cache_read_tokens', 'output_tokens', 'total_tokens']) {
        assert.equal(detailOnly[`gen_ai.usage.${key}`], undefined);
      }
    } finally { await c.provider.shutdown(); }
  });
}

for (const captureContent of [false, true]) {
  for (const modality of ['AUDIO', 'IMAGE']) {
    test(`${modality} output counts use only valid reported details (captureContent=${captureContent})`, async () => {
      const c = collect({captureContent});
      const detail = tokenCount => ({modality, tokenCount});
      const other = modality === 'AUDIO' ? 'IMAGE' : 'AUDIO';
      const key = `gen_ai.usage.output_tokens.${modality.toLowerCase()}`;
      const cases = [
        ['single count', [detail(14)], 14],
        ['aggregate only this modality', [{modality: 'TEXT', tokenCount: 2}, detail(6), {modality: other, tokenCount: 3}, detail(8)], 14],
        ['reported zero', [detail(0)], 0],
        ['missing details', undefined, undefined],
        ['empty details', [], undefined],
        ['null details', null, undefined],
        ['non-array details', detail(14), undefined],
        ['string details', JSON.stringify([detail(14)]), undefined],
        ['other modality only', [{modality: other, tokenCount: 14}], undefined],
        ['unknown modality', [{modality: modality.toLowerCase(), tokenCount: 14}, {tokenCount: 14}], undefined],
        ['invalid counts', [detail(-1), detail('14'), detail(null), detail(true), detail(1.5), detail(Number.MAX_VALUE), detail(undefined)], undefined],
        ['invalid entries alongside valid counts', [null, 14, modality, [], {}, detail(-1), detail('14'), detail(6), detail(8)], 14],
        ['maximum safe count', [detail(Number.MAX_SAFE_INTEGER), detail(0)], Number.MAX_SAFE_INTEGER],
        ['unsafe sum', [detail(Number.MAX_SAFE_INTEGER), detail(1), detail(0)], undefined],
      ];
      try {
        for (const [, candidatesTokensDetails] of cases) {
          c.tracer.startSpan('call_llm', {attributes: {
            'gcp.vertex.agent.llm_response': JSON.stringify({content: {parts: [{text: 'PRIVATE_OUTPUT'}]}, usageMetadata: {
              promptTokenCount: 100, cachedContentTokenCount: 40, candidatesTokenCount: 14, thoughtsTokenCount: 4,
              totalTokenCount: 118, promptTokensDetails: [{modality: 'AUDIO', tokenCount: 80}], candidatesTokensDetails,
            }}),
          }}).end();
        }
        c.tracer.startSpan('call_llm', {attributes: {
          'gcp.vertex.agent.llm_response': `{"usageMetadata":{"candidatesTokensDetails":[{"modality":"${modality}","tokenCount":1e400}]}}`,
        }}).end();
        // Overflow in one modality must not suppress a valid different modality.
        c.tracer.startSpan('call_llm', {attributes: {
          'gcp.vertex.agent.llm_response': JSON.stringify({usageMetadata: {candidatesTokensDetails: [
            {modality: other, tokenCount: Number.MAX_SAFE_INTEGER}, {modality: other, tokenCount: 1}, detail(14),
          ]}}),
        }}).end();
        await c.provider.forceFlush();
        for (let i = 0; i < cases.length; i++) {
          const a = c.spans[i].attributes;
          assert.equal(a[key], cases[i][2], cases[i][0]);
          assert.equal(a['gen_ai.usage.input_tokens.audio'], 80);
          assert.equal(a['gen_ai.usage.input_tokens'], 100);
          assert.equal(a['gen_ai.usage.cache_read_tokens'], 40);
          assert.equal(a['gen_ai.usage.output_tokens'], 18);
          assert.equal(a['gen_ai.usage.output_tokens.reasoning'], 4);
          assert.equal(a['gen_ai.usage.total_tokens'], 118);
          assert.equal(a['gcp.vertex.agent.llm_response'], undefined);
          assert.equal(a['output.value'] !== undefined, captureContent);
          if (!captureContent) assert(!JSON.stringify(a).includes('PRIVATE_OUTPUT'));
        }
        assert.equal(c.spans.at(-2).attributes[key], undefined);
        const detailOnly = c.spans.at(-1).attributes;
        assert.equal(detailOnly[key], 14);
        assert.equal(detailOnly[`gen_ai.usage.output_tokens.${other.toLowerCase()}`], undefined);
        for (const missing of ['input_tokens', 'input_tokens.audio', 'cache_read_tokens', 'output_tokens', 'output_tokens.reasoning', 'total_tokens']) {
          assert.equal(detailOnly[`gen_ai.usage.${missing}`], undefined, 'details alone must not fabricate totals');
        }
      } finally { await c.provider.shutdown(); }
    });
  }
}

for (const captureContent of [false, true]) {
  test(`provider-side tool prompts contribute once to input tokens (captureContent=${captureContent})`, async () => {
    const c = collect({captureContent});
    const cases = [
      ['reported tool prompts', {promptTokenCount: 100, toolUsePromptTokenCount: 300}, 100, 400],
      ['already-combined native summary', {promptTokenCount: 100, toolUsePromptTokenCount: 300}, 400, 400],
      ['no native summary', {promptTokenCount: 100, toolUsePromptTokenCount: 300}, undefined, 400],
      ['explicit zero tool prompts', {promptTokenCount: 100, toolUsePromptTokenCount: 0}, 100, 100],
      ['explicit zero prompt', {promptTokenCount: 0, toolUsePromptTokenCount: 300}, 0, 300],
      ['both zero', {promptTokenCount: 0, toolUsePromptTokenCount: 0}, 0, 0],
      ['missing tool count', {promptTokenCount: 100}, 100, 100],
      ['missing prompt count', {toolUsePromptTokenCount: 300}, undefined, undefined],
      ['missing prompt with native summary', {toolUsePromptTokenCount: 300}, 100, undefined],
      ['missing both counts', {}, undefined, undefined],
      ['native-only summary remains available', {}, 100, 100],
      ['maximum safe sum', {promptTokenCount: Number.MAX_SAFE_INTEGER - 1, toolUsePromptTokenCount: 1}, undefined, Number.MAX_SAFE_INTEGER],
      ['overflowing sum', {promptTokenCount: Number.MAX_SAFE_INTEGER, toolUsePromptTokenCount: 1}, 100, undefined],
      ...[-1, '300', null, true, 1.5, Number.MAX_VALUE].flatMap(value => [
        [`invalid tool count ${value}`, {promptTokenCount: 100, toolUsePromptTokenCount: value}, 100, undefined],
        [`invalid prompt count ${value}`, {promptTokenCount: value, toolUsePromptTokenCount: 300}, 100, undefined],
      ]),
    ];
    try {
      for (const [, counts, nativeInput] of cases) {
        c.tracer.startSpan('call_llm', {attributes: {
          'gen_ai.request.model': 'unknown-price-model',
          ...(nativeInput === undefined ? {} : {'gen_ai.usage.input_tokens': nativeInput}),
          'gcp.vertex.agent.llm_response': JSON.stringify({usageMetadata: {
            ...counts, cachedContentTokenCount: 40,
            promptTokensDetails: [{modality: 'TEXT', tokenCount: 100}],
            toolUsePromptTokensDetails: [{modality: 'TEXT', tokenCount: 300}],
          }}),
        }}).end();
      }
      c.tracer.startSpan('call_llm', {attributes: {
        'gen_ai.usage.input_tokens': 100,
        'gcp.vertex.agent.llm_response': '{"usageMetadata":{"promptTokenCount":100,"toolUsePromptTokenCount":1e400}}',
      }}).end();
      await c.provider.forceFlush();
      for (let i = 0; i < cases.length; i++) {
        const a = c.spans[i].attributes;
        assert.equal(a['gen_ai.usage.input_tokens'], cases[i][3], cases[i][0]);
        assert.equal(a['gen_ai.usage.cache_read_tokens'], 40, 'cache is a subset, never added or subtracted');
        assert.equal(a['gen_ai.usage.total_tokens'], undefined, 'no inferred overall total');
        assert.equal(a['gen_ai.usage.output_tokens'], undefined);
        assert(!Object.keys(a).some(key => /cost|price/.test(key)), 'unknown prices remain unknown');
        assert.equal(a['gcp.vertex.agent.llm_response'], undefined);
        assert.equal(a['output.value'] !== undefined, captureContent);
      }
      assert.equal(c.spans.at(-1).attributes['gen_ai.usage.input_tokens'], undefined, 'nonfinite input is rejected');
    } finally { await c.provider.shutdown(); }
  });
}

test('reported cache reads are independent of content capture and never subtracted from prompt totals', async () => {
  for (const captureContent of [false, true]) {
    const c = collect({captureContent});
    try {
      for (const cachedContentTokenCount of [60, 0, -1, '60', null]) {
        c.tracer.startSpan('call_llm', {attributes: {
          'gcp.vertex.agent.llm_response': JSON.stringify({usageMetadata: {promptTokenCount: 100, cachedContentTokenCount}}),
        }}).end();
      }
      await c.provider.forceFlush();
      assert.deepEqual(c.spans.map(s => s.attributes['gen_ai.usage.cache_read_tokens']), [60, 0, undefined, undefined, undefined]);
      assert(c.spans.every(s => s.attributes['gen_ai.usage.input_tokens'] === 100));
      assert(c.spans.every(s => s.attributes['gen_ai.usage.total_tokens'] === undefined));
    } finally { await c.provider.shutdown(); }
  }
});

// The attributes ADK 2.7.0 writes with OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY.
const inputMessages = [{role: 'user', parts: [{content: 'PRIVATE_INPUT', type: 'text'}]}];
const systemInstructions = [{content: 'PRIVATE_SYSTEM', type: 'text'}];
const toolDefinitions = [{name: 'lookup', description: 'PRIVATE_TOOL', parameters: null, type: 'function'}];
const outputMessages = [{role: 'assistant', parts: [{content: 'PRIVATE_OUTPUT', type: 'text'}], finish_reason: 'stop'}];
const messageSpan = {
  'gen_ai.operation.name': 'generate_content',
  'gen_ai.request.model': 'gemini-test',
  'gen_ai.provider.name': 'gcp.gemini',
  'gen_ai.usage.input_tokens': 100,
  'gen_ai.usage.output_tokens': 12,
  'gen_ai.usage.reasoning.output_tokens': 5,
  'gen_ai.usage.cache_read.input_tokens': 60,
  'gen_ai.input.messages': JSON.stringify(inputMessages),
  'gen_ai.system_instructions': JSON.stringify(systemInstructions),
  'gen_ai.tool.definitions': JSON.stringify(toolDefinitions),
  'gen_ai.output.messages': JSON.stringify(outputMessages),
};
const toolSpan = {
  'gen_ai.operation.name': 'execute_tool',
  'gen_ai.tool.name': 'lookup',
  'gen_ai.tool.call.arguments': '{"city":"PRIVATE_CITY"}',
  'gen_ai.tool.call.result': '{"weather":"PRIVATE_WEATHER"}',
};

test('ADK message attributes map to input and output only with content opt-in', async () => {
  for (const captureContent of [false, true]) {
    const c = collect({captureContent});
    try {
      c.tracer.startSpan('generate_content gemini-test', {attributes: messageSpan}).end();
      c.tracer.startSpan('execute_tool lookup', {attributes: toolSpan}).end();
      await c.provider.forceFlush();
      const [model, tool] = c.spans.map(s => s.attributes);
      assert.equal(model['fi.span.kind'], 'LLM');
      assert.equal(model['gen_ai.provider.name'], 'gcp.gemini');
      assert.equal(model['gen_ai.usage.input_tokens'], 100);
      assert.equal(model['gen_ai.usage.output_tokens'], 12);
      assert.equal(model['gen_ai.usage.output_tokens.reasoning'], 5);
      assert.equal(model['gen_ai.usage.cache_read_tokens'], 60);
      assert.equal(model['gen_ai.usage.total_tokens'], undefined);
      if (!captureContent) {
        assert(!JSON.stringify([model, tool]).includes('PRIVATE_'));
        continue;
      }
      assert.deepEqual(JSON.parse(model['input.value']), {
        messages: inputMessages, system_instructions: systemInstructions, tool_definitions: toolDefinitions,
      });
      assert.deepEqual(JSON.parse(model['output.value']), outputMessages);
      assert.equal(model['input.mime_type'], 'application/json');
      assert.equal(model['gen_ai.input.messages'], undefined);
      assert.equal(tool['input.value'], toolSpan['gen_ai.tool.call.arguments']);
      assert.equal(tool['output.value'], toolSpan['gen_ai.tool.call.result']);
    } finally { await c.provider.shutdown(); }
  }
});

test('tool definitions without messages are not reported as model input', async () => {
  const c = collect({captureContent: true});
  try {
    c.tracer.startSpan('generate_content gemini-test', {attributes: {
      'gen_ai.request.model': 'gemini-test', 'gen_ai.tool.definitions': JSON.stringify(toolDefinitions),
    }}).end();
    await c.provider.forceFlush();
    assert.equal(c.spans[0].attributes['input.value'], undefined);
  } finally { await c.provider.shutdown(); }
});
