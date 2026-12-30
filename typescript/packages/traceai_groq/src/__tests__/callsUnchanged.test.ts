import * as sdk from "groq-sdk";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { GroqInstrumentation } from "../instrumentation";

// Tracing never changes a call: the application gets what the SDK gives it, also
// for an empty message or an answer in another shape.
const reply = {
  id: "chat-1", object: "chat.completion", created: 1, model: "fixture-model",
  choices: [{ index: 0, message: { role: "assistant", content: "hello" }, finish_reason: "stop" }],
};
const request = { model: "fixture-model", messages: [{ role: "user", content: "hi" }] };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new GroqInstrumentation();
let answer: () => Response;
const json = (body: unknown) => () => new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
const client = new (sdk as any).Groq({ apiKey: "test-key", baseURL: "http://localhost", maxRetries: 0, fetch: async () => answer() });

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(sdk as any);
});
beforeEach(() => { exporter.reset(); answer = json(reply); });
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it.each([
  ["no messages", undefined], ["an empty entry", [null]],
])("a chat request with %s reaches the provider", async (_name, messages) => {
  await expect(client.chat.completions.create({ ...request, messages })).resolves.toEqual(reply);
  expect(exporter.getFinishedSpans()).toHaveLength(1);
});

it.each([
  ["no choices", { detail: "warming up" }], ["choices null", { ...reply, choices: null }], ["a choice without a message", { ...reply, choices: [{}] }],
  ["an empty choice", { ...reply, choices: [null] }], ["an empty body", null], ["plain text", "warming up"],
])("an answer with %s is returned as it came", async (_name, body) => {
  answer = json(body);
  await expect(client.chat.completions.create(request)).resolves.toEqual(body);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe(JSON.stringify(body));
});

it.each<[string, unknown]>([
  ["an empty choice", { choices: [null] }],
  ...[5, { index: 0 }].map((choices): [string, unknown] => [`choices ${JSON.stringify(choices)}`, { choices }]),
  ...[5, {}, "x", [null]].map((tool_calls): [string, unknown] => [`tool calls ${JSON.stringify(tool_calls)}`, { choices: [{ index: 0, delta: { tool_calls } }] }]),
  ["an entry that is null", null],
])("a stream with %s is delivered completely", async (_name, unusual) => {
  const chunks = [{ choices: [{ index: 0, delta: { content: "hel" } }] }, unusual, { choices: [{ index: 0, delta: { content: "lo" }, finish_reason: "stop" }] }];
  answer = () => new Response(chunks.map(chunk => `data: ${JSON.stringify(chunk)}\n\n`).join("") + "data: [DONE]\n\n", { headers: { "content-type": "text/event-stream" } });
  const got = [];
  for await (const chunk of await client.chat.completions.create({ ...request, stream: true })) got.push(chunk);
  expect(got).toEqual(chunks);
  expect(exporter.getFinishedSpans()[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe("hello");
});
