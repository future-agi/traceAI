import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { HuggingFaceInstrumentation } from "../instrumentation";

const call = { id: "call_1", type: "function", function: { name: "get_weather", arguments: '{"city":"Paris"}' } };
const request = {
  model: "fixture-model",
  messages: [
    { role: "user", content: "weather?" },
    { role: "assistant", content: null, tool_calls: [call] },
    { role: "tool", tool_call_id: "call_1", content: "sunny" },
  ],
};
const delta = (value: object) => ({ choices: [{ index: 0, delta: value, finish_reason: null }] });

const streamed = [
  delta({ role: "assistant", tool_calls: [{ index: 0, id: "call_1", type: "function", function: { name: "get_weather", arguments: '{"city":' } }] }),
  delta({ tool_calls: [{ index: 0, function: { arguments: '"Paris"}' } }] }),
];

async function run(method: "chatCompletion" | "chatCompletionStream", traceConfig: object, chunks: object[] = streamed) {
  const exporter = new InMemorySpanExporter();
  const provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  class HfInference {
    async chatCompletion(_request: object): Promise<any> {
      return { id: "1", model: "fixture-model", created: 1, choices: [{ index: 0, finish_reason: "tool_calls", message: { role: "assistant", content: null, tool_calls: [call] } }] };
    }
    async *chatCompletionStream(_request: object): AsyncGenerator<any> {
      yield* chunks;
    }
  }
  const module = { HfInference };
  const instrumentation = new HuggingFaceInstrumentation({ traceConfig });
  instrumentation.setTracerProvider(provider);
  instrumentation.manuallyInstrument(module);
  try {
    const client = new module.HfInference();
    if (method === "chatCompletion") await client.chatCompletion(request);
    else for await (const _ of client.chatCompletionStream(request));
    return exporter.getFinishedSpans()[0].attributes;
  } finally {
    instrumentation.disable();
    await provider.shutdown();
  }
}

describe("streamed tool calls", () => {
  const output = async (chunks: object[]) => {
    const attributes = await run("chatCompletionStream", {}, chunks);
    return { attributes, message: JSON.parse(String(attributes[SemanticConventions.LLM_OUTPUT_MESSAGES]))[0] };
  };

  it("accepts one object instead of a list, as older client types declare it", async () => {
    const { message } = await output([
      delta({ tool_calls: { index: 0, id: "call_1", type: "function", function: { name: "get_weather", arguments: '{"city":' } } }),
      delta({ tool_calls: { index: 0, function: { arguments: '"Paris"}' } } }),
    ]);
    expect(message.tool_calls).toEqual([call]);
  });

  it("joins fragments by the provider's index, whatever number it starts with", async () => {
    const { message } = await output([
      delta({ tool_calls: [{ index: 1, id: "call_1", type: "function", function: { name: "get_weather", arguments: '{"city":' } }] }),
      delta({ tool_calls: [{ index: 1, function: { arguments: '"Paris"}' } }] }),
    ]);
    expect(message.tool_calls).toEqual([call]);
  });

  it("records an answer that is only a tool call as the output", async () => {
    const { attributes } = await output(streamed);
    expect(attributes[SemanticConventions.OUTPUT_MIME_TYPE]).toBe("application/json");
    expect(JSON.parse(String(attributes[SemanticConventions.OUTPUT_VALUE])).tool_calls).toEqual([call]);
  });

  it("does not disturb the stream when a chunk has another shape", async () => {
    const { message } = await output([delta({ tool_calls: [null] }), { choices: 1 }, ...streamed]);
    expect(message.tool_calls).toEqual([call]);
  });
});

describe.each(["chatCompletion", "chatCompletionStream"] as const)("%s", method => {
  it("records tool calls and tool results in the messages", async () => {
    const attributes = await run(method, {});
    const input = JSON.parse(String(attributes[SemanticConventions.LLM_INPUT_MESSAGES]));
    expect(input[1].tool_calls).toEqual([call]);
    expect(input[2]).toEqual({ role: "tool", tool_call_id: "call_1", content: "sunny" });
    const [output] = JSON.parse(String(attributes[SemanticConventions.LLM_OUTPUT_MESSAGES]));
    expect(output.tool_calls).toEqual([call]);
  });

  it("hides tool arguments with the inputs and outputs", async () => {
    const attributes = await run(method, { hideInputs: true, hideOutputs: true });
    expect(JSON.stringify(attributes)).not.toContain("Paris");
  });
});
