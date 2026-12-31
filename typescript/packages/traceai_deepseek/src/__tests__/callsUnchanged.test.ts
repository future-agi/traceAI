import * as sdk from "openai";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { DeepSeekInstrumentation } from "../instrumentation";

// Tracing never changes a call: the application gets what the SDK gives it, also
// for an answer in another shape.
const reply = {
  id: "chat-1", object: "chat.completion", created: 1, model: "fixture-model",
  choices: [{ index: 0, message: { role: "assistant", content: "hello" }, finish_reason: "stop" }],
};
const request = { model: "fixture-model", messages: [{ role: "user", content: "hi" }] };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new DeepSeekInstrumentation();
let answer: unknown;
const client = new sdk.OpenAI({
  apiKey: "test-key", baseURL: "https://api.deepseek.com/v1", maxRetries: 0,
  fetch: (async () => new Response(JSON.stringify(answer), { headers: { "content-type": "application/json" } })) as any,
}) as any;

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(sdk as any);
});
beforeEach(() => { exporter.reset(); answer = reply; });
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it("a chat request without messages reaches the provider", async () => {
  await expect(client.chat.completions.create({ model: "fixture-model" })).resolves.toMatchObject(reply);
  expect(exporter.getFinishedSpans()).toHaveLength(1);
});

it.each([
  ["no choices", {}], ["a choice without a message", { ...reply, choices: [{}] }], ["an empty choice", { ...reply, choices: [null] }],
])("an answer with %s is returned as it came", async (_name, body) => {
  answer = body;
  expect(JSON.parse(JSON.stringify(await client.chat.completions.create(request)))).toEqual(body);
  expect(exporter.getFinishedSpans()).toHaveLength(1);
});

it("a call without a request gives the error of the SDK", () => {
  expect(() => client.chat.completions.create()).toThrow("Cannot read properties of undefined (reading 'stream')");
});
