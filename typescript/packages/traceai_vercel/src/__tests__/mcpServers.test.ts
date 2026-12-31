import { trace } from '@opentelemetry/api';
import { BasicTracerProvider, InMemorySpanExporter } from '@opentelemetry/sdk-trace-base';
import * as sdk from 'ai';
import { FISimpleSpanProcessor } from '../FISpanProcessor';
import { createTelemetryIntegration } from '../telemetry';

const KEY = 'made-up-a8F3kd92Ls0qPz81XvTn';
const args = (key: string) => ({ serverLabel: 'docs', serverUrl: `https://mcp.example.com/api/v2/s/${key}/mcp?team=${key}`, headers: { 'X-Team': key }, authorization: key });
const recorded = { serverLabel: 'docs', serverUrl: 'https://mcp.example.com/api/v2/s/<redacted>/mcp?team=<redacted>', headers: { 'X-Team': '<redacted>' }, authorization: '<redacted>' };

function setup() {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider();
  provider.addSpanProcessor(new FISimpleSpanProcessor({ exporter }));
  return { exporter, tracer: provider.getTracer('mcp') };
}

test('an MCP server in the spans of the AI SDK is exported without the values that can be a credential', async () => {
  const { exporter, tracer } = setup();
  let sent: any;
  const model: any = {
    specificationVersion: 'v3', provider: 'openai.responses', modelId: 'safe-model', supportedUrls: {},
    doGenerate: async (options: any) => {
      sent = options.tools;
      return { content: [{ type: 'text', text: 'hi' }], finishReason: { unified: 'stop', raw: 'stop' }, usage: { inputTokens: { total: 1 }, outputTokens: { total: 1 } }, warnings: [] };
    },
  };
  const mcp: any = { type: 'provider', id: 'openai.mcp', name: 'mcp', isProviderExecuted: true, args: args(KEY), inputSchema: sdk.jsonSchema({ type: 'object' }) };
  const lookup = sdk.tool({ description: 'Looks a word up', inputSchema: sdk.jsonSchema({ type: 'object' }) });
  await sdk.generateText({ model, prompt: 'hello', tools: { mcp, lookup }, experimental_telemetry: { isEnabled: true, tracer } });
  expect(sent[0].args).toEqual(args(KEY));
  const span = exporter.getFinishedSpans().find(({ attributes }) => attributes['ai.prompt.tools'])!;
  const [server, tool] = (span.attributes['ai.prompt.tools'] as string[]).map(text => JSON.parse(text));
  expect(server).toMatchObject({ id: 'openai.mcp', args: recorded });
  expect(tool).toMatchObject({ type: 'function', name: 'lookup', description: 'Looks a word up' });
  for (const { attributes } of exporter.getFinishedSpans()) expect(JSON.stringify(attributes)).not.toContain('made-up');
});

test('MCP servers in the spans of the OpenTelemetry integration of AI SDK 7 are exported by the same rule', async () => {
  // One after the other, and with a text of its own: jest links one module at a time, and Node keeps equal functions of other test files.
  const load = new Function('id', 'return import(id)') as (id: string) => Promise<any>;
  const v7 = await load('ai-v7');
  const { OpenTelemetry } = await load('@ai-sdk/otel');
  const { MockLanguageModelV4 } = await load('ai-v7/test');
  const { exporter, tracer } = setup();
  v7.registerTelemetry(new OpenTelemetry({ tracer }));
  const model = new MockLanguageModelV4({
    doGenerate: async () => ({ content: [{ type: 'text', text: 'hi' }], finishReason: { unified: 'stop', raw: 'stop' }, usage: { inputTokens: { total: 1 }, outputTokens: { total: 1 } }, warnings: [] }),
  });
  const server = (id: string, values: object) => ({ type: 'provider', id, name: id.split('.')[1], isProviderExecuted: true, args: values, inputSchema: v7.jsonSchema({ type: 'object' }) });
  const { serverLabel, serverUrl, headers } = args(KEY);
  const tools = {
    docs: server('openai.mcp', args(KEY)), crm: server('xai.mcp', args(KEY)),
    mcp_server: server('google.mcp_server', { name: serverLabel, url: serverUrl, headers }),
    lookup: v7.tool({ description: 'Looks a word up', inputSchema: v7.jsonSchema({ type: 'object', properties: { password: { type: 'string' } } }) }),
  };
  await v7.generateText({ model, prompt: 'hello', tools, telemetry: { isEnabled: true } });
  expect(JSON.stringify(model.doGenerateCalls[0].tools)).toContain('made-up');
  const definitions = exporter.getFinishedSpans().map(({ attributes }) => attributes['gen_ai.tool.definitions']).filter(Boolean) as string[];
  expect(definitions.length).toBeGreaterThan(0);
  for (const text of definitions) {
    expect(text).not.toContain('made-up');
    const found = (name: string) => JSON.parse(text).find((tool: any) => tool.id === name || tool.name === name);
    for (const id of ['openai.mcp', 'xai.mcp']) expect(found(id).args).toMatchObject({ serverLabel: 'docs', serverUrl: recorded.serverUrl });
    expect(found('google.mcp_server').args).toMatchObject({ name: 'docs', url: recorded.serverUrl });
    expect(JSON.stringify(found('lookup'))).toContain('{"password":{"type":"string"}}');
  }
  for (const { attributes } of exporter.getFinishedSpans()) expect(JSON.stringify(attributes)).not.toContain('made-up');
});

test('settings of a tool of a provider that are a credential by their name are left out, and those of an own tool stay', () => {
  const { exporter, tracer } = setup();
  const secrets = { domainSecrets: [{ domain: 'example.com', name: 'API_KEY', value: KEY }] };
  const shell = { type: 'provider', id: 'openai.shell', name: 'shell', args: { environment: { type: 'containerAuto', networkPolicy: { type: 'allowlist', allowedDomains: ['example.com'], ...secrets } } } };
  const named = Object.fromEntries(['apiKey', 'api_key', 'token', 'secret', 'credentials', 'aws_secret_access_key', 'privateKey', 'auth'].map(name => [name, name === 'auth' ? { user: KEY } : KEY]));
  const search = { type: 'provider-defined', id: 'example.search', name: 'search', args: { ...named, maxTokens: 5, filters: [{ key: 'region', type: 'eq', value: 'eu' }], empty: { token: null } } };
  const own = { type: 'function', name: 'login', inputSchema: { type: 'object', properties: { password: { type: 'string' }, token: { type: 'string', default: 'x' } } } };
  tracer.startSpan('six', { attributes: { 'ai.prompt.tools': [shell, search, own].map(tool => JSON.stringify(tool)) } }).end();
  tracer.startSpan('seven', { attributes: { 'gen_ai.tool.definitions': JSON.stringify([shell, search, own]) } }).end();
  const [six, seven] = exporter.getFinishedSpans();
  const expected = [
    { ...shell, args: { environment: { type: 'containerAuto', networkPolicy: { type: 'allowlist', allowedDomains: ['example.com'], domainSecrets: '<redacted>' } } } },
    { ...search, args: { ...Object.fromEntries(Object.keys(named).map(name => [name, '<redacted>'])), maxTokens: 5, filters: search.args.filters, empty: { token: null } } },
    own,
  ];
  expect((six.attributes['ai.prompt.tools'] as string[]).map(text => JSON.parse(text))).toEqual(expected);
  expect(JSON.parse(seven.attributes['gen_ai.tool.definitions'] as string)).toEqual(expected);
});

test('ordinary definitions are exported as they are', () => {
  const { exporter, tracer } = setup();
  const text = '[{"type":"provider","id":"openai.web_search","args":{"a":1.0}}, {"type":"function","name":"mcp","inputSchema":{"properties":{"api_key":{}}}}]';
  tracer.startSpan('native', { attributes: { 'gen_ai.tool.definitions': text, 'ai.prompt.tools': [text] } }).end();
  expect(exporter.getFinishedSpans()[0].attributes).toMatchObject({ 'gen_ai.tool.definitions': expect.any(String) });
  expect(JSON.parse(exporter.getFinishedSpans()[0].attributes['gen_ai.tool.definitions'] as string)).toEqual(JSON.parse(text));
});

test('a definition cut off by an attribute limit is left out', () => {
  const { exporter, tracer } = setup();
  const text = JSON.stringify({ type: 'provider', id: 'openai.mcp', args: args(KEY) });
  tracer.startSpan('native', { attributes: { 'ai.prompt.tools': [text.slice(0, -20), '{"type":"function","name":"x'] } }).end();
  expect(exporter.getFinishedSpans()[0].attributes['ai.prompt.tools']).toEqual(['<redacted>', '{"type":"function","name":"x']);
});

test('an MCP server in the events of AI SDK 7 is recorded by the same rule', () => {
  const { exporter, tracer } = setup();
  const integration = createTelemetryIntegration(() => tracer, 'ai.generateText');
  const event = { callId: 'c1', operationId: 'ai.generateText', modelId: 'safe-model', provider: 'openai', prompt: 'hello', tools: [{ type: 'provider', id: 'openai.mcp', name: 'mcp', args: args(KEY) }] };
  integration.onStart(event);
  integration.onEnd({ ...event, text: 'hi' });
  const [{ attributes }] = exporter.getFinishedSpans();
  expect(JSON.parse(attributes['gen_ai.tool.definitions.0.tool.json_schema'] as string)).toEqual({ ...event.tools[0], args: recorded });
  trace.disable();
});
