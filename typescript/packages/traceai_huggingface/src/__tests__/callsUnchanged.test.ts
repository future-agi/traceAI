import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { HuggingFaceInstrumentation } from "../instrumentation";

// Tracing never changes a call: the application gets what the client gives it, also
// for a request without messages or an answer in another shape.
const reply = {
  id: "chat-1", created: 1, model: "fixture-model",
  choices: [{ index: 0, message: { role: "assistant", content: "hello" }, finish_reason: "stop" }],
};
const request = { model: "fixture-model", messages: [{ role: "user", content: "hi" }] };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new HuggingFaceInstrumentation();
let answer: unknown;
class InferenceClient {
  async chatCompletion(_request?: object): Promise<any> { return answer; }
  async *chatCompletionStream(_request?: object): AsyncGenerator<any> { yield answer; }
  async textGeneration(_request?: object): Promise<any> { return answer; }
  async featureExtraction(_request?: object): Promise<any> { return answer; }
  async summarization(_request?: object): Promise<any> { return answer; }
  async translation(_request?: object): Promise<any> { return answer; }
  async questionAnswering(_request?: object): Promise<any> { return answer; }
}
const module_ = { InferenceClient };
let client: InferenceClient;

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(module_);
  client = new module_.InferenceClient();
});
beforeEach(() => { exporter.reset(); answer = reply; });
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it.each([
  ["no messages", undefined], ["null", null], ["text instead of a list", "hi"], ["an empty entry", [null]],
])("a chat request with %s reaches the client", async (_name, messages) => {
  await expect(client.chatCompletion({ ...request, messages })).resolves.toBe(reply);
  const chunks = [];
  for await (const chunk of client.chatCompletionStream({ ...request, messages })) chunks.push(chunk);
  expect(chunks).toEqual([reply]);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(2);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe(JSON.stringify(reply));
});

it.each([
  ["no choices", { detail: "warming up" }], ["choices null", { ...reply, choices: null }], ["a choice without a message", { ...reply, choices: [{}] }],
  ["an empty choice", { ...reply, choices: [null] }], ["an empty body", null],
])("an answer with %s is returned as it came", async (_name, body) => {
  answer = body;
  await expect(client.chatCompletion(request)).resolves.toBe(body);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe(JSON.stringify(body));
});

it("a stream whose choices cannot be put in order is delivered completely", async () => {
  answer = { ...reply, choices: [{ index: { toString: null, valueOf: null }, delta: { content: "a" } }, { index: 1, delta: { content: "b" } }] };
  const chunks = [];
  for await (const chunk of client.chatCompletionStream(request)) chunks.push(chunk);
  expect(chunks).toEqual([answer]);
  expect(exporter.getFinishedSpans()).toHaveLength(1);
});

it.each(["textGeneration","featureExtraction", "summarization", "translation", "questionAnswering"] as const)(
  "%s keeps an empty answer and a missing request", async method => {
    answer = undefined;
    await expect(client[method]({ model: "fixture-model", inputs: "hi" })).resolves.toBeUndefined();
    expect(exporter.getFinishedSpans()).toHaveLength(1);
    await expect(client[method]()).resolves.toBeUndefined();
  },
);
