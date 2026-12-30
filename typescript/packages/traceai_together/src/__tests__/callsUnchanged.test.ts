import * as sdk from "together-ai";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { TogetherInstrumentation } from "../instrumentation";

// Tracing never changes a call: the application gets what the SDK gives it, also
// for a request without messages or an answer in another shape.
const reply = {
  id: "chat-1", object: "chat.completion", created: 1, model: "fixture-model",
  choices: [{ index: 0, message: { role: "assistant", content: "hello" }, finish_reason: "stop" }],
};
const request = { model: "fixture-model", messages: [{ role: "user", content: "hi" }] };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new TogetherInstrumentation();
let answer: unknown;
let streamed: unknown[] | undefined;
const client = new (sdk as any).Together({
  apiKey: "test-key", baseURL: "http://localhost/v1", maxRetries: 0,
  fetch: async () => streamed
    ? new Response(streamed.map(chunk => `data: ${JSON.stringify(chunk)}\n\n`).join("") + "data: [DONE]\n\n", { headers: { "content-type": "text/event-stream" } })
    : new Response(JSON.stringify(answer), { headers: { "content-type": "application/json" } }),
});

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(sdk as any);
});
beforeEach(() => { exporter.reset(); answer = reply; streamed = undefined; });
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it.each([
  ["no messages", undefined], ["null", null], ["text instead of a list", "hi"], ["an empty entry", [null]],
])("a chat request with %s reaches the provider", async (_name, messages) => {
  await expect(client.chat.completions.create({ ...request, messages })).resolves.toEqual(reply);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toContain("hello");
});

const otherAnswers: [string, unknown][] = [
  ["no choices", { detail: "warming up" }], ["choices null", { ...reply, choices: null }], ["a choice without a message", { ...reply, choices: [{}] }],
  ["an empty choice", { ...reply, choices: [null] }], ["an empty body", null],
];
it.each(otherAnswers)("an answer with %s is returned as it came", async (_name, body) => {
  answer = body;
  await expect(client.chat.completions.create(request)).resolves.toEqual(body);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe(JSON.stringify(body));
});

it.each(otherAnswers)("completions and embeddings keep an answer with %s", async (_name, body) => {
  answer = body;
  await expect(client.completions.create({ model: "fixture-model", prompt: "hi" })).resolves.toEqual(body);
  await expect(client.embeddings.create({ model: "fixture-model", input: "hi" })).resolves.toEqual(body);
  expect(exporter.getFinishedSpans()).toHaveLength(2);
});

it.each<[string, unknown]>([
  ...[5, {}, "x", [null]].map((tool_calls): [string, unknown] => [`tool calls ${JSON.stringify(tool_calls)}`, { choices: [{ index: 0, delta: { tool_calls } }] }]),
  ["an entry that is null", null],
])("a stream with %s is delivered completely", async (_name, unusual) => {
  const chunks = [{ choices: [{ index: 0, delta: { content: "hel" } }] }, unusual, { choices: [{ index: 0, delta: { content: "lo" }, finish_reason: "stop" }] }];
  streamed = chunks;
  const got = [];
  for await (const chunk of await client.chat.completions.create({ ...request, stream: true })) got.push(chunk);
  expect(got).toEqual(chunks);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(JSON.parse(spans[0].attributes[SemanticConventions.LLM_OUTPUT_MESSAGES] as string)).toEqual([{ role: "assistant", content: "hello" }]);
});

it("a call without a request gives the error of the SDK", () => {
  expect(() => client.chat.completions.create()).toThrow("Cannot read properties of undefined (reading 'stream')");
});
