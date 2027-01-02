import * as sdk from "openai";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { VLLMInstrumentation } from "../instrumentation";

// Tracing never changes a call: the application gets what the SDK gives it, also
// for a request without a list of messages or an answer in another shape.
const reply = {
  id: "chat-1", object: "chat.completion", created: 1, model: "fixture-model",
  choices: [{ index: 0, message: { role: "assistant", content: "hello" }, finish_reason: "stop" }],
};
const request = { model: "fixture-model", messages: [{ role: "user", content: "hi" }] };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new VLLMInstrumentation();
let answer: unknown;
const client = new sdk.OpenAI({
  apiKey: "test-key", baseURL: "http://localhost:8000/v1", maxRetries: 0,
  fetch: (async () => new Response(JSON.stringify(answer), { headers: { "content-type": "application/json" } })) as any,
}) as any;

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(sdk as any);
});
beforeEach(() => { exporter.reset(); answer = reply; });
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it.each([
  ["no messages", undefined], ["text instead of a list", "hi"], ["an empty entry", [null]],
])("a chat request with %s reaches the server", async (_name, messages) => {
  await expect(client.chat.completions.create({ ...request, messages })).resolves.toMatchObject(reply);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toContain("hello");
});

it.each([
  ["no choices", { detail: "warming up" }], ["a choice without a message", { ...reply, choices: [{}] }], ["an empty choice", { ...reply, choices: [null] }],
])("an answer with %s is returned as it came", async (_name, body) => {
  answer = body;
  for (const call of [client.chat.completions.create(request), client.completions.create({ model: "fixture-model", prompt: "hi" })]) {
    expect(JSON.parse(JSON.stringify(await call))).toEqual(body);
  }
  expect(exporter.getFinishedSpans()).toHaveLength(2);
});
