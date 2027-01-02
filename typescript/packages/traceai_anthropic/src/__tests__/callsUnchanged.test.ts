import Anthropic from "@anthropic-ai/sdk";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { AnthropicInstrumentation } from "../instrumentation";

// Tracing never changes a call: a request without a list of messages goes to the
// provider, and the application gets the answer or the error of the SDK.
const reply = { id: "m-1", type: "message", role: "assistant", model: "fixture-model", content: [{ type: "text", text: "hello" }], stop_reason: "end_turn" };

const exporter = new InMemorySpanExporter();
const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
const instrumentation = new AnthropicInstrumentation();
const client = new Anthropic({
  apiKey: "test-key", baseURL: "http://localhost", maxRetries: 0,
  fetch: (async () => new Response(JSON.stringify(reply), { headers: { "content-type": "application/json" } })) as any,
}) as any;

beforeAll(() => {
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(Anthropic);
});
beforeEach(() => exporter.reset());
afterAll(async () => { instrumentation.disable(); await provider.shutdown(); });

it.each([
  ["no messages", undefined], ["null", null], ["text instead of a list", "hi"], ["an empty entry", [null]],
  ["an empty content block", [{ role: "user", content: [null] }]],
])("a request with %s reaches the provider", async (_name, messages) => {
  await expect(client.messages.create({ model: "fixture-model", max_tokens: 5, messages })).resolves.toEqual(reply);
  const spans = exporter.getFinishedSpans();
  expect(spans).toHaveLength(1);
  expect(spans[0].attributes[SemanticConventions.LLM_OUTPUT_MESSAGES]).toContain("hello");
});

it("a call without a request gives the error of the SDK", () => {
  let expected = "";
  instrumentation.disable();
  try { client.messages.create(); } catch (error) { expected = (error as Error).message; }
  instrumentation.enable();
  instrumentation.manuallyInstrument(Anthropic);
  expect(expected).not.toBe("");
  expect(() => client.messages.create()).toThrow(expected);
});
