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
