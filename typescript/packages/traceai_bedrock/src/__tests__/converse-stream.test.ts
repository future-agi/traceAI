import { describe, it, expect } from "@jest/globals";
import { BedrockRuntimeClient, ConverseStreamCommand } from "@aws-sdk/client-bedrock-runtime";
import { SpanStatusCode } from "@opentelemetry/api";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { BedrockInstrumentation } from "../instrumentation";

const PROMPT = "PROMPT-SENTINEL-41c0";
const text = [
  { messageStart: { role: "assistant" } },
  { contentBlockDelta: { contentBlockIndex: 0, delta: { text: "Hel" } } },
  { contentBlockDelta: { contentBlockIndex: 0, delta: { text: "lo" } } },
  { contentBlockStop: { contentBlockIndex: 0 } },
  { messageStop: { stopReason: "end_turn" } },
  {
    metadata: {
      usage: { inputTokens: 3, outputTokens: 4, totalTokens: 7 },
      metrics: { latencyMs: 5 },
      trace: { guardrail: { inputAssessment: { g: { match: PROMPT } } } },
    },
  },
];
const tool = [
  { messageStart: { role: "assistant" } },
  { contentBlockStart: { contentBlockIndex: 0, start: { toolUse: { toolUseId: "t1", name: "get_weather" } } } },
  { contentBlockDelta: { contentBlockIndex: 0, delta: { toolUse: { input: '{"city":' } } } },
  { contentBlockDelta: { contentBlockIndex: 0, delta: { toolUse: { input: '"Paris"}' } } } },
  { messageStop: { stopReason: "tool_use" } },
];

async function run(
  events: object[],
  consume: (stream: AsyncIterable<unknown>) => Promise<void>,
  { traceConfig = {}, failure }: { traceConfig?: Record<string, boolean>; failure?: Error } = {},
) {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  const instrumentation = new BedrockInstrumentation({
    instrumentationConfig: { enabled: false },
    tracerProvider: provider,
    traceConfig,
  });
  const module = { BedrockRuntimeClient } as unknown as Parameters<BedrockInstrumentation["manuallyInstrument"]>[0];
  instrumentation.manuallyInstrument(module);
  const client = new BedrockRuntimeClient({
    region: "us-east-1",
    credentials: { accessKeyId: "test", secretAccessKey: "test" },
  });
  const stream = (async function* () {
    yield* events;
    if (failure) throw failure;
  })();
  client.middlewareStack.add(
    () => async () => ({ output: { $metadata: { httpStatusCode: 200 }, stream }, response: {} }) as never,
    { step: "initialize", name: "stub", priority: "low" },
  );
  const response = await client.send(new ConverseStreamCommand({
    modelId: "anthropic.claude-3-haiku",
    messages: [{ role: "user", content: [{ text: PROMPT }] }],
  }));
  await consume(response.stream!);
  return exporter.getFinishedSpans();
}
const readAll = async (stream: AsyncIterable<unknown>) => {
  for await (const _ of stream);
};

describe("bedrock converse stream", () => {
  it("records one span with the joined text, usage and request", async () => {
    const received: unknown[] = [];
    const spans = await run(text, async stream => {
      for await (const event of stream) received.push(event);
    });
    expect(received).toEqual(text);
    expect(spans).toHaveLength(1);
    const [{ name, status, attributes }] = spans;
    expect(name).toBe("bedrock.converse_stream");
    expect(status.code).toBe(SpanStatusCode.OK);
    expect(attributes[SemanticConventions.LLM_MODEL_NAME]).toBe("anthropic.claude-3-haiku");
    expect(JSON.stringify(attributes)).toContain(PROMPT);
    expect(JSON.parse(String(attributes[SemanticConventions.OUTPUT_VALUE])).output.message.content).toEqual([{ text: "Hello" }]);
    expect(attributes[SemanticConventions.LLM_TOKEN_COUNT_PROMPT]).toBe(3);
    expect(attributes[SemanticConventions.LLM_TOKEN_COUNT_COMPLETION]).toBe(4);
  });

  it("joins streamed tool input", async () => {
    const [span] = await run(tool, readAll);
    expect(JSON.parse(String(span.attributes[SemanticConventions.OUTPUT_VALUE])).output.message.content).toEqual([
      { toolUse: { toolUseId: "t1", name: "get_weather", input: { city: "Paris" } } },
    ]);
  });

  it("keeps the stream's error and the text received before it", async () => {
    const failure = new Error("throttled");
    let spans: Awaited<ReturnType<typeof run>> = [];
    spans = await run(text.slice(0, 2), async stream => {
      await expect(readAll(stream)).rejects.toBe(failure);
    }, { failure });
    expect(spans).toHaveLength(1);
    expect(spans[0].status.code).toBe(SpanStatusCode.ERROR);
    expect(String(spans[0].attributes[SemanticConventions.OUTPUT_VALUE])).toContain("Hel");
  });

  it("ends the span when the caller stops reading", async () => {
    const [span] = await run(text, async stream => {
      for await (const _ of stream) break;
    });
    expect(span.status.code).toBe(SpanStatusCode.UNSET);
    expect(span.events.map(event => event.name)).toContain("stream.cancelled");
  });

  it("hides the prompt and the answer on request", async () => {
    const [span] = await run(text, readAll, { traceConfig: { hideInputs: true, hideOutputs: true } });
    expect(JSON.stringify(span.attributes)).not.toContain(PROMPT);
    expect(JSON.stringify(span.attributes)).not.toContain("Hello");
    expect(span.attributes[SemanticConventions.LLM_TOKEN_COUNT_PROMPT]).toBe(3);
  });

  it("does not record guardrail traces, which can quote the request", async () => {
    const [span] = await run(text, readAll, { traceConfig: { hideInputs: true } });
    expect(JSON.stringify(span.attributes)).toContain("Hello");
    expect(JSON.stringify(span.attributes)).not.toContain(PROMPT);
    // Not only because the inputs are hidden.
    const [open] = await run(text, readAll);
    expect(JSON.stringify(open.attributes)).toContain(PROMPT);
    expect(JSON.stringify(open.attributes)).not.toMatch(/guardrail|inputAssessment/i);
  });
});
