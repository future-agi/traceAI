import { describe, it, expect, afterAll } from "@jest/globals";
import Anthropic from "@anthropic-ai/sdk";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { AnthropicInstrumentation } from "../instrumentation";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";

const received: unknown[] = [];
class PlainSDK {
  static Messages = class {
    create(params: unknown) {
      received.push(params);
      return Promise.resolve({ id: "msg", type: "message", role: "assistant", model: "m", content: [{ type: "text", text: "hello" }], stop_reason: "end_turn", stop_sequence: null, usage: { input_tokens: 1, output_tokens: 1 } });
    }
  };
}

const memory = new InMemorySpanExporter();
const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(memory)] });
const instrumentation = new AnthropicInstrumentation({ instrumentationConfig: { enabled: false } });
instrumentation.setTracerProvider(provider);
instrumentation.enable();
instrumentation.manuallyInstrument(PlainSDK as unknown as typeof Anthropic);

describe("MCP servers of a request", () => {
  afterAll(async () => {
    instrumentation.disable();
    await provider.shutdown();
  });

  it("are recorded without the values that can be a credential, and sent as given", async () => {
    const params = {
      model: "m",
      max_tokens: 8,
      messages: [{ role: "user" as const, content: "hi" }],
      mcp_servers: [{ type: "url", name: "crm", url: "https://mcp.example.com/s/made-up-a8F3kd92Ls0qPz81XvTn/mcp", authorization_token: "made-up-token", headers: { "X-Team": "made-up-header" } }],
      tools: [
        { type: "mcp", server_label: "docs", server_url: "https://docs.example.com/api/v2/github?team=made-up" },
        { name: "lookup", input_schema: { type: "object" as const } },
      ],
    };
    const before = JSON.stringify(params);
    await (new PlainSDK.Messages() as unknown as Anthropic.Messages).create(params as unknown as Anthropic.MessageCreateParamsNonStreaming);

    expect(received).toEqual([params]);
    expect(JSON.stringify(received[0])).toBe(before);
    const { attributes } = memory.getFinishedSpans()[0];
    const mcp_servers = [{ type: "url", name: "crm", url: "https://mcp.example.com/s/<redacted>/mcp", authorization_token: "<redacted>", headers: { "X-Team": "<redacted>" } }];
    const tools = [{ type: "mcp", server_label: "docs", server_url: "https://docs.example.com/api/v2/github?team=<redacted>" }, params.tools[1]];
    expect(JSON.parse(attributes[SemanticConventions.LLM_INVOCATION_PARAMETERS] as string)).toEqual({ model: "m", max_tokens: 8, mcp_servers });
    expect(JSON.parse(attributes[SemanticConventions.LLM_TOOLS] as string)).toEqual(tools);
    expect(JSON.parse(attributes[SemanticConventions.RAW_INPUT] as string)).toEqual({ ...params, mcp_servers, tools });
    expect(JSON.stringify(attributes)).not.toContain("made-up");
  });
});
