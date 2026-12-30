// The span of a stream is written once, when the stream ends: completely, early or with an error.
import { SpanStatusCode } from "@opentelemetry/api";
import { InMemorySpanExporter, SimpleSpanProcessor, SpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions as S } from "@traceai/fi-semantic-conventions";
import { HuggingFaceInstrumentation } from "../instrumentation";

const usage = { prompt_tokens: 7, completion_tokens: 3, total_tokens: 10 };
const part = (i: number) => ({ id: "chat-1", model: "resolved-model", choices: [{ index: 0, delta: { content: `w${i} ` }, finish_reason: null }] });
const last = { id: "chat-1", model: "resolved-model", choices: [{ index: 0, delta: { content: "end" }, finish_reason: "stop" }], usage };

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
const instrumentation = new HuggingFaceInstrumentation();
/** An Error in the list breaks the connection there. */
let answer: Array<object | Error>;
class HfInference {
  async chatCompletion() {}
  async *chatCompletionStream(_request: object): AsyncGenerator<any> {
    for (const chunk of answer) { if (chunk instanceof Error) throw chunk; yield chunk; }
  }
}
const module_ = { HfInference };

beforeAll(() => { instrumentation.setTracerProvider(provider); instrumentation.manuallyInstrument(module_); });
beforeEach(() => exporter.reset());
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

async function spanOf(chunks: Array<object | Error>, leaveAfter = Infinity) {
  answer = chunks;
  let count = 0, error: unknown;
  try {
    for await (const _ of new module_.HfInference().chatCompletionStream({ model: "m", messages: [{ role: "user", content: "hi" }] })) if (++count === leaveAfter) break;
  } catch (caught) { error = caught; }
  expect(exporter.getFinishedSpans()).toHaveLength(1);
  return { count, error, ...exporter.getFinishedSpans()[0] };
}

it("a complete stream", async () => {
  // A later chunk without a number does not take the number of an earlier one away.
  const span = await spanOf([part(0), { ...part(1), usage: { ...usage, total_tokens: 4 } }, last, { choices: [], usage: { total_tokens: null } }]);
  expect(span.count).toBe(4);
  expect(span.attributes).toMatchObject({
    [S.OUTPUT_VALUE]: "w0 w1 end", [S.GEN_AI_RESPONSE_MODEL]: "resolved-model", [S.GEN_AI_RESPONSE_ID]: "chat-1", [S.LLM_TOKEN_COUNT_TOTAL]: 10,
  });
  expect(span.status.code).toBe(SpanStatusCode.OK);
});

it("the application leaves the loop", async () => {
  const span = await spanOf([part(0), part(1), part(2), last], 2);
  expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: "w0 w1 ", [S.GEN_AI_RESPONSE_MODEL]: "resolved-model" });
});

it("the connection breaks", async () => {
  const span = await spanOf([part(0), part(1), new Error("connection lost")]);
  expect(span.error).toBeDefined();
  expect(span.attributes).toMatchObject({ [S.OUTPUT_VALUE]: "w0 w1 ", [S.GEN_AI_RESPONSE_MODEL]: "resolved-model" });
  expect(span.status.code).toBe(SpanStatusCode.ERROR);
});

it("a long stream is written as often as a short one", async () => {
  const written = async (count: number) => { exporter.reset(); await spanOf([...Array.from({ length: count }, (_, i) => part(i)), last]); return writes; };
  expect(await written(100)).toBe(await written(3));
});
