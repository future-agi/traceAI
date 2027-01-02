// The span of a stream is written once, when the stream ends: completely, early, with an error or by an abort.
import { SpanStatusCode } from '@opentelemetry/api';
import { InMemorySpanExporter, SimpleSpanProcessor, SpanProcessor } from '@opentelemetry/sdk-trace-base';
import { NodeTracerProvider } from '@opentelemetry/sdk-trace-node';
import { SemanticConventions as S } from '@traceai/fi-semantic-conventions';
import { PortkeyInstrumentation } from '../instrumentation';

const sdk = require('portkey-ai');
const usage = { prompt_tokens: 7, completion_tokens: 3, total_tokens: 10 };
const chunk = (text: string, rest: object = {}) => ({ id: 'chat-1', model: 'resolved-model', choices: [{ index: 0, text, delta: { content: text }, ...rest }] });
const delta = (text: string) => ({ type: 'response.output_text.delta', output_index: 0, delta: text });
const output = [{ type: 'message', role: 'assistant', content: [{ type: 'output_text', text: 'w0 w1 end' }] }];

/** An answer that arrives chunk by chunk; an Error in the list breaks the connection there. */
function eventStream(chunks: Array<object | Error>): Response {
  let next = 0;
  return new Response(new ReadableStream({
    pull(controller) {
      const item = chunks[next++] as any;
      if (item instanceof Error) controller.error(item);
      else controller.enqueue(new TextEncoder().encode(`${item?.type ? `event: ${item.type}\n` : ''}data: ${item ? JSON.stringify(item) : '[DONE]'}\n\n`));
      if (!item) controller.close();
    },
  }), { headers: { 'content-type': 'text/event-stream' } });
}

let writes = 0;
const countWrites: SpanProcessor = {
  onStart(span) {
    writes = 0;
    for (const name of ['setAttribute', 'setAttributes'] as const) {
      const original = span[name].bind(span) as (...args: any[]) => any;
      (span as any)[name] = (...args: any[]) => { writes += 1; return original(...args); };
    }
  },
  onEnd() {}, forceFlush: async () => {}, shutdown: async () => {},
};
const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [countWrites, new SimpleSpanProcessor(exporter)] });
const instrumentation = new PortkeyInstrumentation();
let answer: Array<object | Error>;
let fetchMock: jest.SpyInstance;
let client: any;

beforeAll(() => {
  fetchMock = jest.spyOn(globalThis, 'fetch').mockImplementation(async () => eventStream(answer));
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(sdk);
  client = new sdk.Portkey({ apiKey: 'synthetic-key', baseURL: 'http://localhost:9999/v1' });
});
beforeEach(() => exporter.reset());
afterAll(async () => { instrumentation.disable(); fetchMock.mockRestore(); await provider.shutdown(); });

const calls: Array<[string, () => Promise<any>, (text: string) => object, object]> = [
  ['chat', () => client.chat.completions.create({ model: 'm', messages: [{ role: 'user', content: 'hi' }], stream: true }),
    chunk, { ...chunk('end', { finish_reason: 'stop' }), usage }],
  ['completions', () => client.completions.create({ model: 'm', prompt: 'hi', stream: true }),
    chunk, { ...chunk('end', { finish_reason: 'stop' }), usage }],
  ['responses', () => client.responses.create({ model: 'm', input: 'hi', stream: true }),
    delta, { type: 'response.completed', response: { id: 'chat-1', model: 'resolved-model', status: 'completed', output, usage: { input_tokens: 7, output_tokens: 3, total_tokens: 10 } } }],
];
describe.each(calls)('%s', (name, create, part, last) => {
  const spanOf = async (chunks: Array<object | Error>, onChunk: (count: number, stream: any) => boolean | void = () => {}) => {
    answer = chunks;
    const stream = await create();
    let count = 0, received = '', error: unknown;
    try {
      for await (const item of stream) {
        received += item.choices?.[0].text ?? item.delta ?? 'end';
        if (onChunk(++count, stream)) break;
      }
    } catch (caught) { error = caught; }
    expect(exporter.getFinishedSpans()).toHaveLength(1);
    return { count, received, error, ...exporter.getFinishedSpans()[0] };
  };
  const text = (value: unknown) => String(value).replace(/^\[.*"text":"([^"]*)".*\]$/, '$1');
  // A Responses stream names its model in the first and the last event only.
  const model = name === 'responses' ? {} : { [S.GEN_AI_RESPONSE_MODEL]: 'resolved-model', [S.GEN_AI_RESPONSE_ID]: 'chat-1' };

  it('a complete stream', async () => {
    const span = await spanOf([part('w0 '), part('w1 '), last]);
    expect(span.count).toBe(3);
    expect(text(span.attributes[S.OUTPUT_VALUE])).toBe('w0 w1 end');
    expect(span.attributes).toMatchObject({ [S.GEN_AI_RESPONSE_MODEL]: 'resolved-model', [S.GEN_AI_RESPONSE_ID]: 'chat-1', [S.LLM_TOKEN_COUNT_TOTAL]: 10 });
  });

  it('the application leaves the loop', async () => {
    const span = await spanOf([part('w0 '), part('w1 '), part('w2 '), last], count => count === 2);
    expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: 'w0 w1 ', ...model });
  });

  it('the connection breaks', async () => {
    const span = await spanOf([part('w0 '), part('w1 '), new Error('connection lost')]);
    expect(span.error).toBeDefined();
    expect(span.received).toMatch(/^w0 /);
    expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: span.received, ...model });
    expect(span.status.code).toBe(SpanStatusCode.ERROR);
  });

  it('the application aborts', async () => {
    const span = await spanOf([part('w0 '), part('w1 '), part('w2 '), part('w3 ')], (count, stream) => { if (count === 2) stream.controller.abort(); });
    // The SDK may still deliver what it has read.
    expect(span.received).toMatch(/^w0 w1 /);
    expect(span.attributes[S.OUTPUT_VALUE]).toBe(span.received);
  });

  it('a long stream is written as often as a short one', async () => {
    const written = async (count: number) => { exporter.reset(); await spanOf([...Array.from({ length: count }, () => part('word ')), last]); return writes; };
    expect(await written(100)).toBe(await written(3));
  });
});
