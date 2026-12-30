import OpenAI from "openai";
import * as sdk from "openai";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { OpenAIInstrumentation } from "../instrumentation";

// Tracing never changes a call: the application gets what the SDK gives it, also
// for a request without messages or an answer in another shape.
const reply = {
  id: "chat-1", object: "chat.completion", created: 1, model: "fixture-model",
  choices: [{ index: 0, message: { role: "assistant", content: "hello" }, finish_reason: "stop" }],
};
const request = { model: "fixture-model", messages: [{ role: "user", content: "hi" }] };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new OpenAIInstrumentation();
let answer: unknown;
const client = new OpenAI({
  apiKey: "test-key", baseURL: "http://localhost/v1", maxRetries: 0,
  fetch: (async () => new Response(JSON.stringify(answer), { headers: { "content-type": "application/json" } })) as any,
}) as any;

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(sdk);
});
beforeEach(() => { exporter.reset(); answer = reply; });
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it.each([
  ["no messages", undefined], ["null", null], ["text instead of a list", "hi"], ["an empty entry", [null]],
  ["an empty content part", [{ role: "user", content: [null] }]], ["a role the SDK does not know", [{ role: "narrator", content: "hi" }]],
])("a chat request with %s reaches the provider", async (_name, messages) => {
  await expect(client.chat.completions.create({ ...request, messages })).resolves.toMatchObject(reply);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toContain("hello");
});

it.each([
  ["no choices", {}], ["choices null", { ...reply, choices: null }], ["a choice without a message", { ...reply, choices: [{}] }],
  ["an empty choice", { ...reply, choices: [null] }], ["an empty body", null],
])("an answer with %s is returned as it came", async (_name, body) => {
  answer = body;
  const got = await client.chat.completions.create(request);
  expect(JSON.parse(JSON.stringify(got))).toEqual(body);
  expect(exporter.getFinishedSpans()).toHaveLength(1);
});

it("the other calls keep the answer too", async () => {
  answer = { id: "r-1", object: "response", status: "completed", model: "fixture-model", output: [] };
  await expect(client.responses.create({ model: "fixture-model", input: [null], tools: [null] })).resolves.toMatchObject(answer as object);
  answer = { ...reply, choices: [null] };
  await expect(client.completions.create({ model: "fixture-model", prompt: "hi" })).resolves.toMatchObject(answer as object);
  answer = { object: "list", model: "fixture-model", data: [null] };
  await expect(client.embeddings.create({ model: "fixture-model", input: "hi", encoding_format: "float" })).resolves.toMatchObject(answer as object);
  expect(exporter.getFinishedSpans()).toHaveLength(3);
});

it("a call without a request gives the error of the SDK", () => {
  expect(() => client.chat.completions.create()).toThrow("Cannot read properties of undefined (reading 'stream')");
});
