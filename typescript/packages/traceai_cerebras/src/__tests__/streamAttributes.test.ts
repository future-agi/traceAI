// The span of a stream is written once, when the stream ends: completely, early, with an error or by an abort.
import { SpanStatusCode } from "@opentelemetry/api";
import { InMemorySpanExporter, SimpleSpanProcessor, SpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { privacyFilter } from "@traceai/fi-core";
import { SemanticConventions as S } from "@traceai/fi-semantic-conventions";
import { CerebrasInstrumentation } from "../instrumentation";

// CI runs the same contract against separately installed floor/current SDKs.
// eslint-disable-next-line @typescript-eslint/no-var-requires
const sdk = require(process.env.CEREBRAS_SDK_PATH || "@cerebras/cerebras_cloud_sdk");
const usage = { prompt_tokens: 7, completion_tokens: 3, total_tokens: 10 };
const part = (i: number) => ({ id: "chat-1", model: "resolved-model", choices: [{ index: 0, delta: { content: `w${i} ` }, finish_reason: null }] });
const last = { id: "chat-1", model: "resolved-model", choices: [{ index: 0, delta: { content: "end" }, finish_reason: "stop" }], usage, time_info: { total_time: 0.06 } };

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
/** The span as the exporter of fi-core sends it. */
const sentSpan = () => privacyFilter().span(exporter.getFinishedSpans()[0] as any);
const provider = new NodeTracerProvider({ spanProcessors: [countWrites, new SimpleSpanProcessor(exporter)] });
const instrumentation = new CerebrasInstrumentation();
let answer: Array<object | Error>;
const client = new sdk.Cerebras({
  apiKey: "offline-test-key", baseURL: "http://127.0.0.1:9", warmTCPConnection: false, maxRetries: 0, fetch: async () => eventStream(answer),
});

beforeAll(() => { instrumentation.setTracerProvider(provider); instrumentation.manuallyInstrument(sdk); });
beforeEach(() => exporter.reset());
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

async function spanOf(chunks: Array<object | Error>, onChunk: (count: number, stream: any) => boolean | void = () => {}, content = "hi") {
  answer = chunks;
  const stream = await client.chat.completions.create({ model: "m", messages: [{ role: "user", content }], stream: true });
  let count = 0, received = "", error: unknown;
  try {
    for await (const chunk of stream) { received += chunk.choices[0].delta.content; if (onChunk(++count, stream)) break; }
  } catch (caught) { error = caught; }
  expect(exporter.getFinishedSpans()).toHaveLength(1);
  return { count, received, error, ...exporter.getFinishedSpans()[0] };
}

it("a complete stream", async () => {
  const span = await spanOf([part(0), part(1), last]);
  expect(span.count).toBe(3);
  expect(span.attributes).toMatchObject({
    [S.OUTPUT_VALUE]: "w0 w1 end", [S.GEN_AI_RESPONSE_MODEL]: "resolved-model", [S.GEN_AI_RESPONSE_ID]: "chat-1",
    [S.GEN_AI_RESPONSE_FINISH_REASONS]: '["stop"]', [S.LLM_TOKEN_COUNT_TOTAL]: 10, "cerebras.total_time": 0.06,
  });
  expect(span.status.code).toBe(SpanStatusCode.OK);
});

it("the application leaves the loop", async () => {
  const span = await spanOf([part(0), part(1), part(2), last], count => count === 2);
  expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: "w0 w1 ", [S.GEN_AI_RESPONSE_MODEL]: "resolved-model" });
});

it("the connection breaks", async () => {
  const span = await spanOf([part(0), part(1), new Error("connection lost")]);
  expect(span.error).toBeDefined();
  expect(span.received).toMatch(/^w0 /);
  expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: span.received,[S.GEN_AI_RESPONSE_MODEL]: "resolved-model" });
  expect(span.status.code).toBe(SpanStatusCode.ERROR);
});

it("the application aborts", async () => {
  const span = await spanOf([part(0), part(1), part(2), part(3), last], (count, stream) => { if (count === 2) stream.controller.abort(); });
  expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: "w0 w1 ", [S.GEN_AI_RESPONSE_MODEL]: "resolved-model" });
});

it("raw.output is the joined answer", async () => {
  const span = await spanOf([part(0), part(1), last]);
  expect(JSON.parse(String(span.attributes[S.RAW_OUTPUT]))).toEqual({
    id: "chat-1", model: "resolved-model", usage, time_info: { total_time: 0.06 },
    choices: [{ index: 0, message: { role: "assistant", content: "w0 w1 end" }, finish_reason: "stop" }],
  });
});

// SDK 1.0.0 has chat completions only.
(client.completions ? it : it.skip)("raw.output of a text completion has its text", async () => {
  answer = [{ id: "t", model: "m", choices: [{ index: 0, text: "one ", delta: null }] }, { id: "t", model: "m", choices: [{ index: 0, text: "two", delta: null, finish_reason: "stop" }] }];
  for await (const chunk of await client.completions.create({ model: "m", prompt: "hi", stream: true })) void chunk;
  expect(JSON.parse(String(exporter.getFinishedSpans()[0].attributes[S.RAW_OUTPUT]))).toEqual({
    id: "t", model: "m", choices: [{ index: 0, text: "one two", finish_reason: "stop" }],
  });
});

it("a long stream keeps its attributes on the way to the server", async () => {
  await spanOf([...Array.from({ length: 2_000 }, (_, i) => part(i)), last]);
  const sent = sentSpan();
  expect(sent.attributes).toMatchObject({ [S.GEN_AI_RESPONSE_MODEL]: "resolved-model", [S.LLM_TOKEN_COUNT_TOTAL]: 10 });
  expect(sent.attributes[S.OUTPUT_VALUE]).toMatch(/^w0 .*w1999 end$/);
});

it("a very long stream after a long prompt keeps its attributes on the way to the server", async () => {
  // Chunks as long as the ones of the service: 6,001 of them are more than 1 MiB of JSON.
  const chunk = (i: number) => ({ ...part(i), system_fingerprint: "fp_0123456789", object: "chat.completion.chunk", created: 1735000000, note: "x".repeat(40) });
  const prompt = "The model reads a line, then writes. ".repeat(6_000).slice(0, 210_000);
  await spanOf([...Array.from({ length: 6_000 }, (_, i) => chunk(i)), last], undefined, prompt);
  const sent = sentSpan();
  expect(sent.name).toBe("Cerebras Chat Completions");
  expect(sent.attributes).toMatchObject({ [S.GEN_AI_RESPONSE_MODEL]: "resolved-model", [S.LLM_TOKEN_COUNT_TOTAL]: 10 });
  expect(sent.attributes[S.INPUT_VALUE]).toContain(prompt);
  expect(sent.attributes[S.OUTPUT_VALUE]).toMatch(/^w0 .*w5999 end$/);
  expect(sent.attributes[S.LLM_OUTPUT_MESSAGES]).toContain("w5999 end");
  expect(sent.attributes).not.toHaveProperty([S.RAW_OUTPUT]);
});

it("tool calls without an index stay apart by their id", async () => {
  const tools = (...tool_calls: object[]) => ({ ...part(0), choices: [{ index: 0, delta: { content: "", tool_calls }, finish_reason: null }] });
  const span = await spanOf([
    tools({ id: "a", type: "function", function: { name: "weather", arguments: "{" } }, { id: "b", type: "function", function: { name: "time", arguments: "{}" } }),
    tools({ id: "a", function: { arguments: '"city":' } }), tools({ id: "a", function: { arguments: '"Oslo"}' } }), last,
  ]);
  const [message] = JSON.parse(String(span.attributes[S.LLM_OUTPUT_MESSAGES]));
  expect(message.tool_calls).toEqual([
    { id: "a", type: "function", function: { name: "weather", arguments: '{"city":"Oslo"}' } },
    { id: "b", type: "function", function: { name: "time", arguments: "{}" } },
  ]);
});

it("a credential that two chunks share is hidden in raw.output too", async () => {
  const text = (content: string) => ({ ...part(0), choices: [{ index: 0, delta: { content }, finish_reason: null }] });
  await spanOf([text("the key is sk-proj-AbCdEf0123"), text("456789AbCdEfGhIjKlMnOpQrStUv ok"), last]);
  const sent = sentSpan();
  expect(sent.attributes[S.RAW_OUTPUT]).toContain("the key is ");
  expect(JSON.stringify(sent.attributes)).not.toMatch(/AbCdEf0123|456789AbCdEf/);
});

it("a chunk in another shape reaches the application", async () => {
  for (const tool_calls of [5, { index: 0 }, "text", [null], [{ index: 0, function: 7 }]]) {
    exporter.reset();
    const span = await spanOf([part(0), { ...part(1), choices: [{ index: 0, delta: { content: "w1 ", tool_calls }, finish_reason: null }] }, last]);
    expect(span.error).toBeUndefined();
    expect(span.received).toBe("w0 w1 end");
    expect(span.attributes[S.LLM_OUTPUT_MESSAGES]).toContain("w0 w1 end");
  }
});

it("a long stream is written as often as a short one", async () => {
  const written = async (count: number) => { exporter.reset(); await spanOf([...Array.from({ length: count }, (_, i) => part(i)), last]); return writes; };
  expect(await written(100)).toBe(await written(3));
});
