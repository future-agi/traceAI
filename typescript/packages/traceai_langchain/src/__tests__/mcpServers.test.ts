import { describe, it, expect } from "@jest/globals";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { FITracer } from "@traceai/fi-core";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import { LangChainTracer } from "../tracer";

describe("MCP servers of a model call", () => {
  it("are recorded with their name and origin only", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
    const tracer = new LangChainTracer(new FITracer({ tracer: provider.getTracer("test") }));
    const invocation_params = {
      model: "m",
      mcp_servers: [{ type: "url", name: "crm", url: "https://mcp.example.com/made-up-path", headers: { "X-Team": "made-up-header" } }],
      tools: [
        { type: "mcp", server_label: "docs", server_url: "https://docs.example.com/made-up-path", headers: { "X-Team": "made-up-header" } },
        { type: "function", function: { name: "lookup" } },
      ],
    };
    const before = JSON.stringify(invocation_params);
    const runId = "00000000-0000-4000-8000-000000000201";
    await tracer.handleLLMStart({ lc: 1, type: "not_implemented", id: ["model"] }, ["hi"], runId, undefined, { invocation_params });
    await tracer.handleLLMEnd({ generations: [[{ text: "hello" }]] }, runId);

    const [span] = exporter.getFinishedSpans();
    const tools = [{ type: "mcp", server_label: "docs", server_url: "https://docs.example.com" }, invocation_params.tools[1]];
    expect(JSON.parse(span.attributes[SemanticConventions.LLM_TOOLS] as string)).toEqual(tools);
    expect(JSON.parse(span.attributes[SemanticConventions.LLM_INVOCATION_PARAMETERS] as string)).toEqual({
      model: "m",
      mcp_servers: [{ type: "url", name: "crm", url: "https://mcp.example.com" }],
      tools,
    });
    expect(JSON.stringify(span.attributes)).not.toContain("made-up");
    expect(JSON.stringify(invocation_params)).toBe(before);
  });
});
