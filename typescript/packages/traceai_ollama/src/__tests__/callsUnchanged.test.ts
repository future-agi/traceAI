import * as sdk from "ollama";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { OllamaInstrumentation } from "../instrumentation";

// Tracing never changes a call: the application gets what the client gives it, also
// for a request without a list of messages or an answer in another shape.
const reply = { model: "fixture-model", message: { role: "assistant", content: "hello" }, done: true };
const request = { model: "fixture-model", messages: [{ role: "user", content: "hi" }] };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new OllamaInstrumentation();
let answer: unknown;
const client = new sdk.Ollama({
  host: "http://localhost:11434",
  fetch: (async () => new Response(JSON.stringify(answer), { headers: { "content-type": "application/json" } })) as any,
}) as any;

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(sdk as any);
});
beforeEach(() => { exporter.reset(); answer = reply; });
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it.each([
  ["no messages", undefined], ["text instead of a list", "hi"],
])("a chat request with %s reaches the server", async (_name, messages) => {
  await expect(client.chat({ ...request, messages })).resolves.toEqual(reply);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toContain("hello");
});

it.each([
  ["no message", { detail: "warming up" }], ["message null", { ...reply, message: null }], ["an empty body", null],
])("an answer with %s is returned as it came", async (_name, body) => {
  answer = body;
  await expect(client.chat(request)).resolves.toEqual(body);
  await expect(client.generate({ model: "fixture-model", prompt: "hi" })).resolves.toEqual(body);
  await expect(client.embed({ model: "fixture-model", input: "hi" })).resolves.toEqual(body);
  await expect(client.embeddings({ model: "fixture-model", prompt: "hi" })).resolves.toEqual(body);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(4);
  for (const span of spans) expect(span.attributes[SemanticConventions.OUTPUT_VALUE]).toBe(JSON.stringify(body));
});

it("values that are neither text nor a number are delivered", async () => {
  const other = { toString: null, valueOf: null };
  answer = { ...reply, response: other, prompt_eval_count: 1, eval_count: other };
  await expect(client.chat(request)).resolves.toEqual(answer);
  await expect(client.generate({ model: "fixture-model", prompt: "hi" })).resolves.toEqual(answer);
  const chunks = [];
  for await (const chunk of await client.generate({ model: "fixture-model", prompt: "hi", stream: true })) chunks.push(chunk);
  expect(chunks).toEqual([answer]);
  expect(exporter.getFinishedSpans()).toHaveLength(3);
});

it("a call without a request gives the error of the client", async () => {
  await expect(client.chat()).rejects.toThrow("Cannot read properties of undefined (reading 'messages')");
});
