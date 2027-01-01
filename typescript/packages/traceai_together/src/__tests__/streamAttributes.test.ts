// The span of a stream is written once, when the stream ends: completely, early, with an error or by an abort.
import * as sdk from "together-ai";
import { SpanStatusCode } from "@opentelemetry/api";
import { InMemorySpanExporter, SimpleSpanProcessor, SpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions as S } from "@traceai/fi-semantic-conventions";
import { TogetherInstrumentation } from "../instrumentation";

const usage = { prompt_tokens: 7, completion_tokens: 3, total_tokens: 10 };
const part = (i: number) => ({ id: "chat-1", model: "resolved-model", choices: [{ index: 0, text: `w${i} `, delta: { content: `w${i} ` }, finish_reason: null }] });
const last = { id: "chat-1", model: "resolved-model", choices: [{ index: 0, text: "end", delta: { content: "end" }, finish_reason: "stop" }], usage };

/** An answer that arrives chunk by chunk; an Error in the list breaks the connection there. */
function eventStream(chunks: Array<object | Error>): Response {
  let next = 0;
  return new Response(new ReadableStream({
    pull(controller) {
      const chunk = chunks[next++];
      if (chunk instanceof Error) controller.error(chunk);
      else controller.enqueue(new TextEncoder().encode(`data: ${chunk ? JSON.stringify(chunk) : "[DONE]"}\n\n`));
      if (!chunk) controller.close();
    },
  }), { headers: { "content-type": "text/event-stream" } });
}

let writes = 0;
const countWrites: SpanProcessor = {
  onStart(span) {
    writes = 0;
    for (const name of ["setAttribute", "setAttributes"] as const) {
      const original = span[name].bind(span) as (...args: any[]) => any;
      (span as any)[name] = (...args: any[]) => { writes += 1; return original(...args); };
    }
  },
  onEnd() {}, forceFlush: async () => {}, shutdown: async () => {},
};
const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [countWrites, new SimpleSpanProcessor(exporter)] });
const instrumentation = new TogetherInstrumentation();
let answer: Array<object | Error>;
const client = new (sdk as any).Together({ apiKey: "test-key", baseURL: "http://localhost/v1", maxRetries: 0, fetch: async () => eventStream(answer) });

beforeAll(() => { instrumentation.setTracerProvider(provider); instrumentation.manuallyInstrument(sdk as any); });
beforeEach(() => exporter.reset());
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

const calls: Array<[string, () => Promise<any>]> = [
  ["chat", () => client.chat.completions.create({ model: "m", messages: [{ role: "user", content: "hi" }], stream: true })],
  ["completions", () => client.completions.create({ model: "m", prompt: "hi", stream: true })],
];
describe.each(calls)("%s", (_name, create) => {
  const spanOf = async (chunks: Array<object | Error>, onChunk: (count: number, stream: any) => boolean | void = () => {}) => {
    answer = chunks;
    const stream = await create();
    let count = 0, received = "", error: unknown;
    try {
      for await (const chunk of stream) { received += chunk.choices[0].text; if (onChunk(++count, stream)) break; }
    } catch (caught) { error = caught; }
    expect(exporter.getFinishedSpans()).toHaveLength(1);
    return { count, received, error, ...exporter.getFinishedSpans()[0] };
  };

  it("a complete stream", async () => {
    const span = await spanOf([part(0), part(1), last]);
    expect(span.count).toBe(3);
    expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: "w0 w1 end", [S.LLM_MODEL_NAME]: "resolved-model", [S.LLM_TOKEN_COUNT_TOTAL]: 10 });
    expect(span.status.code).toBe(SpanStatusCode.OK);
  });

  it("the application leaves the loop", async () => {
    const span = await spanOf([part(0), part(1), part(2), last], count => count === 2);
    expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: "w0 w1 ", [S.LLM_MODEL_NAME]: "resolved-model" });
  });

  it("the connection breaks", async () => {
    const span = await spanOf([part(0), part(1), new Error("connection lost")]);
    expect(span.error).toBeDefined();
    expect(span.received).toMatch(/^w0 /);
    expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: span.received,[S.LLM_MODEL_NAME]: "resolved-model" });
    expect(span.status.code).toBe(SpanStatusCode.ERROR);
  });

  it("the application aborts", async () => {
    const span = await spanOf([part(0), part(1), part(2), part(3), last], (count, stream) => { if (count === 2) stream.controller.abort(); });
    // The SDK may still deliver what it has read.
    expect(span.received).toMatch(/^w0 w1 /);
    expect(span.attributes[S.OUTPUT_VALUE]).toBe(span.received);
  });

  it("a long stream is written as often as a short one", async () => {
    const written = async (count: number) => { exporter.reset(); await spanOf([...Array.from({ length: count }, (_, i) => part(i)), last]); return writes; };
    expect(await written(100)).toBe(await written(3));
  });
});
