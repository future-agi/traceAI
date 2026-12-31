import * as http from "http";
import { AddressInfo } from "net";
import type * as AgentsSDK from "@openai/agents/dist/index";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { FITracingProcessor, OpenAIAgentsInstrumentation, _resetPatchedStateForTesting } from "../instrumentation";

const agents: typeof AgentsSDK = require("@openai/agents");
// Use the same real OTLP exporter as fi-core without a second exporter dependency.
const corePaths = [require.resolve("@traceai/fi-core")];
const { OTLPTraceExporter } = require(require.resolve("@opentelemetry/exporter-trace-otlp-http", { paths: corePaths }));
const { BasicTracerProvider: WireProvider, SimpleSpanProcessor: WireProcessor } = require(require.resolve("@opentelemetry/sdk-trace-base", { paths: corePaths }));

const START = "2026-01-01T00:00:00.123Z";
const END = "2026-01-01T00:00:00.456Z";
const ROOT = { traceId: "trace_contract", name: "workflow", groupId: "conversation-42" };
type CallbackSpan = Parameters<FITracingProcessor["onSpanStart"]>[0];

function nativeSpan(processor: FITracingProcessor, data: AgentsSDK.SpanData, id = "span_contract") {
  return new agents.Span({ traceId: ROOT.traceId, spanId: id, startedAt: START, endedAt: END, data },
    processor);
}
function emit(processor: FITracingProcessor, span: ReturnType<typeof nativeSpan>) {
  // Also exercises the native SDK's null-valued parent/error accessors.
  processor.onSpanStart(span as unknown as CallbackSpan);
  processor.onSpanEnd(span as unknown as CallbackSpan);
}

function setup(options: { traceMetadataKeys?: string[]; traceConfig?: { hideInputs?: boolean; hideOutputs?: boolean } } = {}) {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  const instrumentation = new OpenAIAgentsInstrumentation(options);
  instrumentation.setTracerProvider(provider);
  instrumentation.enable();
  return { exporter, provider, instrumentation, processor: instrumentation.getProcessor() };
}

describe("processor semantics and lifecycle", () => {
  let fixture: ReturnType<typeof setup>;
  beforeEach(() => { _resetPatchedStateForTesting(); fixture = setup(); });
  afterEach(async () => { fixture.instrumentation.disable(); await fixture.provider.shutdown(); });

  it("preserves groupId and only explicitly approved trace metadata", async () => {
    fixture.instrumentation.disable();
    await fixture.provider.shutdown();
    fixture = setup({ traceMetadataKeys: ["release", "count"] });
    const root = new agents.Trace({ ...ROOT, metadata: { release: "canary", count: 0, secret: "not-approved" } });
    fixture.processor.onTraceStart(root);
    fixture.processor.onTraceEnd(root);
    const [span] = fixture.exporter.getFinishedSpans();
    expect(span.attributes["session.id"]).toBe(ROOT.groupId);
    expect(JSON.parse(String(span.attributes.metadata))).toEqual({ release: "canary", count: 0 });
    expect(JSON.stringify(span.attributes)).not.toContain("not-approved");
  });

  it("does not export arbitrary metadata or tracing credentials by default", () => {
    const root = new agents.Trace({ ...ROOT, metadata: { secret: "private-metadata" }, tracingApiKey: "fake-private-key" });
    fixture.processor.onTraceStart(root);
    fixture.processor.onTraceEnd(root);
    const [span] = fixture.exporter.getFinishedSpans();
    expect(span.attributes.metadata).toBeUndefined();
    expect(JSON.stringify(span.attributes)).not.toMatch(/private-metadata|fake-private-key/);
  });

  it("uses native start/end timestamps even when callbacks are delayed", () => {
    emit(fixture.processor, nativeSpan(fixture.processor, { type: "guardrail", name: "policy", triggered: false }));
    const [span] = fixture.exporter.getFinishedSpans();
    expect(span.startTime).toEqual([1767225600, 123000000]);
    expect(span.endTime).toEqual([1767225600, 456000000]);
    expect(span.duration).toEqual([0, 333000000]);
  });

  it("records what the SDK says about each kind of step, without results", () => {
    const steps: Array<[object, object, object?]> = [
      [{ type: "agent", name: "Triage", handoffs: ["Billing"], tools: ["lookup"], output_type: "text" }, { type: "agent", name: "Triage", handoffs: ["Billing"], tools: ["lookup"], output_type: "text" }],
      [{ type: "turn", turn: 1, agent_name: "Triage" }, { type: "turn", turn: 1, agent_name: "Triage" }],
      [{ type: "task", name: "Agent workflow" }, { type: "task", name: "Agent workflow" }],
      [{ type: "function", name: "lookup", input: "", output: "" }, { type: "function", name: "lookup", input: "", output: "" }],
      [{ type: "guardrail", name: "policy", triggered: false }, { type: "guardrail", name: "policy", triggered: false }],
      [{ type: "custom", name: "step", data: { value: 1 } }, { type: "custom", name: "step", data: { value: 1 } }],
      [{ type: "response" }, { type: "response" }],
      [{ type: "function", name: "early", input: "in", output: "RESULT" }, { type: "function", name: "early", input: "in" }],
      [{ type: "mcp_tools", server: "catalog", result: ["RESULT"] }, { type: "mcp_tools", server: "catalog" }],
      // The SDK adds these while the span is open.
      [{ type: "agent", name: "Triage", handoffs: [], tools: [] }, { type: "agent", name: "Triage", handoffs: ["Billing"], tools: ["lookup"] }, { handoffs: ["Billing"], tools: ["lookup"] }],
      [{ type: "handoff", from_agent: "Triage" }, { type: "handoff", from_agent: "Triage", to_agent: "Billing" }, { to_agent: "Billing" }],
    ];
    for (const [index, [data, expected, added]] of steps.entries()) {
      const span = nativeSpan(fixture.processor, { ...data } as any, `span_${index}`) as unknown as CallbackSpan;
      fixture.processor.onSpanStart(span);
      Object.assign(span.spanData, added);
      fixture.processor.onSpanEnd(span);
      expect(JSON.parse(String(fixture.exporter.getFinishedSpans()[index].attributes["raw.input"]))).toEqual(expected);
    }
  });

  it.each(["hideInputs", "hideOutputs", "hideInputText", "hideOutputText", "hideInputMessages", "hideOutputMessages"])("leaves the raw values out with %s", setting => {
    const instrumentation = new OpenAIAgentsInstrumentation({ traceConfig: { [setting]: true } });
    instrumentation.setTracerProvider(fixture.provider);
    const processor = instrumentation.getProcessor();
    emit(processor, nativeSpan(processor, { type: "agent", name: "Triage", handoffs: ["Billing"], tools: ["lookup"] }));
    expect(fixture.exporter.getFinishedSpans()[0].attributes["raw.input"]).toBeUndefined();
  });

  it("records a remote MCP server that is named after its address without credentials", () => {
    const address = "streamable-http: https://user:pass-1234@mcp.example.com/s/Zk3nQ8vT1xLr5WbY9dHs/github/mcp?api_key=k-secret-77";
    emit(fixture.processor, nativeSpan(fixture.processor, { type: "mcp_tools", server: address, result: [] }));
    const { attributes } = fixture.exporter.getFinishedSpans()[0];
    const readable = "streamable-http: https://<redacted>@mcp.example.com/s/<redacted>/github/mcp?api_key=<redacted>";
    expect(attributes["mcp.server.name"]).toBe(readable);
    expect(JSON.parse(String(attributes["raw.input"])).server).toBe(readable);
    expect(JSON.stringify(attributes)).not.toMatch(/pass-1234|Zk3nQ8vT1xLr5WbY9dHs|k-secret-77/);
  });

  it("records a response that repeats the settings of a remote MCP server without credentials", () => {
    const tool = { type: "mcp", server_label: "crm", server_url: "https://mcp.example.com/mcp?api_key=k-secret-77", headers: { "X-Team": "h-secret-5521" } };
    const response = { id: "resp_1", tools: [tool], output: [] };
    fixture.processor.onTraceStart(ROOT);
    emit(fixture.processor, nativeSpan(fixture.processor, { type: "response", _response: response }));
    fixture.processor.onTraceEnd(ROOT);
    const spans = fixture.exporter.getFinishedSpans();
    expect(spans).toHaveLength(2);
    for (const span of spans) {
      expect(JSON.parse(String(span.attributes["raw.output"]))).toEqual({ ...response, tools: [{ ...tool, server_url: "https://mcp.example.com/mcp?api_key=<redacted>", headers: { "X-Team": "<redacted>" } }] });
    }
    expect(tool.headers["X-Team"]).toBe("h-secret-5521");
  });

  it("maps guardrails and MCP tool discovery", () => {
    fixture.processor.onTraceStart(ROOT);
    emit(fixture.processor, nativeSpan(fixture.processor, { type: "guardrail", name: "policy", triggered: false }));
    emit(fixture.processor, nativeSpan(fixture.processor, { type: "mcp_tools", server: "catalog", result: ["lookup"] }, "span_mcp"));
    fixture.processor.onTraceEnd(ROOT);
    const [guardrail, mcp, root] = fixture.exporter.getFinishedSpans();
    expect(guardrail.attributes["fi.span.kind"]).toBe("GUARDRAIL");
    expect(guardrail.attributes["guardrail.triggered"]).toBe(false);
    expect(mcp.attributes["fi.span.kind"]).toBe("CHAIN");
    expect(mcp.attributes["mcp.server.name"]).toBe("catalog");
    expect(mcp.attributes["tool.name"]).toBe("list_tools");
    expect(JSON.parse(String(mcp.attributes["output.value"]))).toEqual(["lookup"]);
    expect(guardrail.parentSpanId).toBe(root.spanContext().spanId);
    expect(mcp.parentSpanId).toBe(root.spanContext().spanId);
  });

  it("records traces that start after shutdown()", () => {
    const { processor, exporter } = fixture;
    processor.onTraceStart(ROOT);
    processor.shutdown();
    processor.onTraceEnd(ROOT);
    const later = { ...ROOT, traceId: "later", name: "later workflow" };
    processor.onTraceStart(later);
    processor.onTraceEnd(later);
    expect(exporter.getFinishedSpans().map(span => [span.name, span.status.code])).toEqual([[ROOT.name, 2], ["later workflow", 1]]);
  });

  it("ends outstanding spans once, child before root, and ignores all callbacks after disable()", () => {
    const { processor, exporter } = fixture;
    processor.onTraceStart(ROOT);
    const child = nativeSpan(processor, { type: "function", name: "pending", input: "", output: "" });
    processor.onSpanStart(child as unknown as CallbackSpan);
    fixture.instrumentation.disable();
    fixture.instrumentation.disable();
    processor.shutdown();
    processor.onSpanEnd(child as unknown as CallbackSpan);
    processor.onTraceEnd(ROOT);
    processor.onTraceStart({ ...ROOT, traceId: "late" });
    emit(processor, nativeSpan(processor, { type: "guardrail", name: "late", triggered: true }, "span_late"));
    processor.forceFlush();
    const spans = exporter.getFinishedSpans();
    expect(spans.map(s => s.name)).toEqual(["pending", "workflow"]);
    expect(spans.every(s => s.status.code === 2)).toBe(true);
  });

  it("does not abandon spans on duplicate start callbacks", () => {
    const { processor, exporter } = fixture;
    processor.onTraceStart(ROOT);
    processor.onTraceStart(ROOT);
    const child = nativeSpan(processor, { type: "guardrail", name: "policy", triggered: true });
    processor.onSpanStart(child as unknown as CallbackSpan);
    processor.onSpanStart(child as unknown as CallbackSpan);
    processor.onSpanEnd(child as unknown as CallbackSpan);
    processor.onTraceEnd(ROOT);
    expect(exporter.getFinishedSpans()).toHaveLength(2);
    const [span, root] = exporter.getFinishedSpans();
    expect(span.parentSpanId).toBe(root.spanContext().spanId);
  });

  describe("when a run rejects and the SDK reports no trace end", () => {
    const turn = () => new Promise(resolve => setImmediate(resolve));
    const agentSpan = (id: string, error?: string): CallbackSpan => ({
      traceId: ROOT.traceId, spanId: id, startedAt: START, endedAt: END,
      spanData: { type: "agent", name: id }, error: error ? { message: error } : null,
    });
    const run = (id: string, error?: string) => {
      const span = agentSpan(id, error);
      fixture.processor.onSpanStart(span);
      fixture.processor.onSpanEnd(span);
    };

    it("ends the root span with the run's error", async () => {
      agents.setTracingDisabled(false);
      fixture.instrumentation.manuallyInstrument(agents);
      const failure = new Error("model failed");
      await expect(agents.withTrace("failing workflow", async root => {
        const span = agents.createAgentSpan({ data: { name: "assistant" } }, root);
        span.start();
        span.setError({ message: failure.message });
        span.end();
        throw failure;
      })).rejects.toBe(failure);
      fixture.instrumentation.disable();
      const [child, root] = fixture.exporter.getFinishedSpans();
      expect(root.name).toBe("failing workflow");
      expect(root.status).toEqual({ code: 2, message: "model failed" });
      expect(child.parentSpanId).toBe(root.spanContext().spanId);
      agents.setTraceProcessors([]);
    });

    it("keeps one root with the full duration and the last output when a workflow retries after a wait", async () => {
      agents.setTracingDisabled(false);
      fixture.instrumentation.manuallyInstrument(agents);
      const attempt = (root: AgentsSDK.Trace, error?: string) => {
        const span = agents.createAgentSpan({ data: { name: error ? "first" : "second" } }, root);
        span.start();
        const response = agents.createResponseSpan({}, span);
        response.start();
        if (error) response.setError({ message: error });
        else Object.assign(response.spanData, { _response: { output: [{ type: "message", content: [{ type: "output_text", text: "final answer" }] }] } });
        response.end();
        if (error) span.setError({ message: error });
        span.end();
      };
      await agents.withTrace("retry workflow", async root => {
        attempt(root, "rate limited");
        await new Promise(resolve => setTimeout(resolve, 60));
        expect(fixture.exporter.getFinishedSpans().map(s => s.name)).not.toContain("retry workflow");
        attempt(root);
      });
      const spans = fixture.exporter.getFinishedSpans();
      const roots = spans.filter(s => s.name === "retry workflow");
      expect(roots).toHaveLength(1);
      expect(spans[spans.length - 1]).toBe(roots[0]);
      expect(roots[0].duration[0] * 1000 + roots[0].duration[1] / 1e6).toBeGreaterThanOrEqual(55);
      expect(roots[0].attributes["output.value"]).toBe("final answer");
      // The workflow recovered. The step that failed keeps its error.
      expect(roots[0].status.code).toBe(1);
      expect(spans.filter(s => s.name === "first").map(s => s.status)).toEqual([{ code: 2, message: "rate limited" }]);
      agents.setTraceProcessors([]);
    });

    it.each([
      ["a success after the error", ["first failed", undefined], { code: 1 }],
      ["an error after the success", [undefined, "last failed"], { code: 2, message: "last failed" }],
      ["another error after a recovery", ["first failed", undefined, "last failed"], { code: 2, message: "last failed" }],
      ["two errors", ["first failed", "last failed"], { code: 2, message: "first failed" }],
    ])("gives the root the outcome of %s when the trace ends", (_name, outcomes, status) => {
      fixture.processor.onTraceStart(ROOT);
      outcomes.forEach((error, index) => run(`run ${index}`, error));
      fixture.processor.onTraceEnd(ROOT);
      expect(fixture.exporter.getFinishedSpans().find(s => s.name === ROOT.name)?.status).toEqual(status);
    });

    describe("with real runs", () => {
      const model = (fail: boolean) => ({
        async getResponse() {
          if (fail) throw new Error("model failed");
          return { usage: new agents.Usage(), output: [{ type: "message", role: "assistant", status: "completed", content: [{ type: "output_text", text: "fine" }] }] };
        },
        async *getStreamedResponse() {
          const { output } = await this.getResponse();
          yield { type: "response_done", response: { id: "r", usage: { inputTokens: 1, outputTokens: 1, totalTokens: 2 }, output } };
        },
      }) as any;
      const agent = (fail: boolean) => new agents.Agent({ name: "assistant", model: model(fail) });
      const good = () => agents.run(agent(false), "hi");
      const bad = () => agents.run(agent(true), "hi");
      const stream = async (fail: boolean) => agents.run(agent(fail), "hi", { stream: true });
      const read = async (result: any) => { for await (const event of result) void event; await result.completed; };
      const own = () => "own answer";
      const { run: original } = agents.Runner.prototype;
      beforeEach(() => { agents.setTracingDisabled(false); fixture.instrumentation.manuallyInstrument(agents); });
      afterEach(() => { fixture.instrumentation.disable(); agents.setTraceProcessors([]); expect(agents.Runner.prototype.run).toBe(original); });

      it.each<[string, () => Promise<unknown>, number]>([
        ["catches the error and gives an answer of its own", () => agents.withTrace("wf", () => bad().catch(own)), 1],
        ["catches the error of a second run", () => agents.withTrace("wf", async () => { await good(); return bad().catch(own); }), 1],
        ["waits for two runs, the failed one last", () => agents.withTrace("wf", () => Promise.allSettled([good(), new Promise(z => setTimeout(z, 20)).then(bad)])), 1],
        ["catches the error of a stream", () => agents.withTrace("wf", () => stream(true).then(read).catch(own)), 1],
        ["succeeds", () => agents.withTrace("wf", good), 1],
        ["streams its own trace and fails", () => stream(true).then(read).catch(own), 2],
        ["streams its own trace and succeeds", () => stream(false).then(read), 1],
      ])("a workflow that %s", async (_name, workflow, code) => {
        await workflow();
        await new Promise(resolve => setTimeout(resolve, 20));
        const roots = fixture.exporter.getFinishedSpans().filter(span => !span.parentSpanId);
        expect(roots.map(span => span.status.code)).toEqual([code]);
      });

      it("two streams at the same time, one fails", async () => {
        await Promise.allSettled([stream(true).then(read), stream(false).then(read)]);
        await new Promise(resolve => setTimeout(resolve, 20));
        const roots = fixture.exporter.getFinishedSpans().filter(span => !span.parentSpanId);
        expect(roots.map(span => span.status.code).sort()).toEqual([1, 2]);
      });

      const roots = async () => {
        await new Promise(resolve => setTimeout(resolve, 20));
        return fixture.exporter.getFinishedSpans().filter(span => !span.parentSpanId).map(span => [span.name, span.status.code]);
      };

      it.each([
        ["handles with errorHandlers", { maxTurns: () => ({ finalOutput: "limit reached" }) }, 1],
        ["does not handle", undefined, 2],
      ])("a stream whose turn limit the application %s", async (_name, errorHandlers, code) => {
        // The model asks for the tool each time. The limit is then an error of the agent step, also when it is handled.
        const again = agents.tool({ name: "again", description: "again", strict: false, parameters: { type: "object", properties: {}, required: [], additionalProperties: true }, execute: async () => "again" });
        const calls = { async *getStreamedResponse() {
          const output = [{ type: "function_call", callId: "call", name: "again", arguments: "{}", status: "completed" }];
          yield { type: "response_done", response: { id: "r", usage: { inputTokens: 1, outputTokens: 1, totalTokens: 2 }, output } };
        } } as any;
        const result = await agents.run(new agents.Agent({ name: "looping", model: calls, tools: [again] }), "hi", { stream: true, maxTurns: 1, errorHandlers } as any) as any;
        await read(result).catch(own);
        expect(result.error == null).toBe(code === 1);
        expect(await roots()).toEqual([["Agent workflow", code]]);
      });

      it.each<[string, boolean, () => Promise<unknown>, number]>([
        ["works, and then the stream fails", true, () => agents.withTrace("summary", good), 2],
        ["fails and is caught, and then the stream fails", true, () => agents.withTrace("summary", () => bad().catch(own)), 2],
        ["fails and is caught, and then the stream works", false, () => agents.withTrace("summary", () => bad().catch(own)), 1],
      ])("a session callback of a stream runs an agent that %s", async (_name, fail, summary, code) => {
        const sessionInputCallback = async (history: any[], input: any[]) => { await summary(); return [...history, ...input]; };
        const options = { stream: true, session: new agents.MemorySession(), sessionInputCallback } as const;
        await agents.run(agent(fail), "hi", options).then(read).catch(own);
        expect(await roots()).toEqual([["summary", 1], ["Agent workflow", code]]);
      });

      it("the error of a stream that does not start has the lines of the application", async () => {
        // Not compiled: the async functions of the application are native ones. The error comes after a wait.
        const application = new Function("start", `
          const getItems = async () => { await new Promise(resolve => setTimeout(resolve, 5)); throw new Error("no history"); };
          return (async function applicationCode() { await start({ getSessionId: async () => "s", getItems }); })()`);
        const start = (session: unknown) => new agents.Runner().run(agent(false), "hi", { stream: true, session } as any);
        const failure = await application(start).catch((error: Error) => error);
        expect(failure.message).toBe("no history");
        expect(failure.stack).toContain("applicationCode");
      });

      it("disable() leaves a wrapper that the application has put on run()", async () => {
        const { prototype } = agents.Runner;
        const ours = prototype.run;
        const theirs = function (this: any, ...args: any[]) { return (ours as any).apply(this, args); };
        // Prints a message when the function is not the one that was put there.
        const unwrap = jest.spyOn(fixture.instrumentation as any, "_unwrap");
        try {
          prototype.run = theirs as any;
          fixture.instrumentation.disable();
          expect(prototype.run).toBe(theirs);
          expect(unwrap).not.toHaveBeenCalled();
          expect((await good()).finalOutput).toBe("fine");
        } finally {
          prototype.run = original;
          unwrap.mockRestore();
        }
      });

      it("a run that fails and is not caught keeps its error", async () => {
        await expect(agents.withTrace("wf", bad)).rejects.toThrow("model failed");
        fixture.instrumentation.disable();
        expect(fixture.exporter.getFinishedSpans().find(span => span.name === "wf")?.status.code).toBe(2);
      });
    });

    it("keeps the error on the root when the trace does not end, also after another run succeeded", () => {
      fixture.processor.onTraceStart(ROOT);
      const other = agentSpan("other");
      fixture.processor.onSpanStart(other);
      run("first", "first failed");
      fixture.processor.onSpanEnd(other);
      fixture.instrumentation.disable();
      const root = fixture.exporter.getFinishedSpans().find(s => s.name === ROOT.name);
      expect(root?.status.code).toBe(2);
    });

    describe("and the application neither goes on nor shuts down", () => {
      const minutes = (n: number) => jest.advanceTimersByTime(n * 60_000);
      const step = (root: AgentsSDK.Trace, name: string, error?: string) => {
        const span = agents.createAgentSpan({ data: { name } }, root);
        span.start();
        const response = agents.createResponseSpan({}, span);
        response.start();
        if (!error) Object.assign(response.spanData, { _response: { output: [{ type: "message", content: [{ type: "output_text", text: `answer of ${name}` }] }] } });
        response.end();
        if (error) span.setError({ message: error });
        span.end();
      };
      const named = (name: string) => fixture.exporter.getFinishedSpans().filter(s => s.name === name);
      const seconds = (span: { duration: [number, number] }) => span.duration[0] + span.duration[1] / 1e9;
      const reject = () => { throw new Error("left the workflow"); };
      beforeEach(() => {
        jest.useFakeTimers();
        agents.setTracingDisabled(false);
        fixture.instrumentation.manuallyInstrument(agents);
      });
      afterEach(() => { jest.useRealTimers(); agents.setTraceProcessors([]); });

      it("never ends the root while the workflow still runs, however long it waits", async () => {
        await agents.withTrace("approval", async root => {
          step(root, "first", "rate limited");
          minutes(24 * 60);
          expect(named("approval")).toHaveLength(0);
          step(root, "second");
        });
        const [root] = named("approval");
        expect(named("approval")).toHaveLength(1);
        expect(root.status.code).toBe(1);
        expect(root.attributes["output.value"]).toBe("answer of second");
      });

      it("ends the root after the workflow function has ended, with the time and the error of its last step", async () => {
        await expect(agents.withTrace("failing", async root => { step(root, "first", "model failed"); reject(); })).rejects.toThrow("left");
        minutes(4);
        expect(named("failing")).toHaveLength(0);
        minutes(2);
        const [root] = named("failing");
        expect(root.status).toEqual({ code: 2, message: "model failed" });
        expect(seconds(root)).toBeLessThan(60);
      });

      it.each([
        ["after a run that worked", (root: AgentsSDK.Trace) => step(root, "first")],
        ["before any run", () => undefined],
      ])("reports an error of the workflow's own code %s", async (_name, work) => {
        await expect(agents.withTrace("own error", async root => { work(root); reject(); })).rejects.toThrow("left");
        minutes(6);
        const expected = { code: 2, message: "The workflow ended with an error" };
        expect(named("own error").map(s => s.status)).toEqual([expected]);
        await expect(agents.withTrace("then disabled", async root => { work(root); reject(); })).rejects.toThrow("left");
        fixture.instrumentation.disable();
        expect(named("then disabled").map(s => s.status)).toEqual([expected]);
      });

      it("waits for a run that goes on beside the one that failed", async () => {
        let other: AgentsSDK.Span<any> | undefined;
        await expect(agents.withTrace("parallel", async root => {
          other = agents.createAgentSpan({ data: { name: "slow" } }, root);
          other.start();
          step(root, "fast", "fast failed");
          reject();
        })).rejects.toThrow("left");
        minutes(30);
        expect(named("parallel")).toHaveLength(0);
        other?.end();
        minutes(6);
        expect(named("parallel").map(s => s.status)).toEqual([{ code: 2, message: "fast failed" }]);
      });

      it("loses nothing when the same trace is used again after its root ended", async () => {
        const again = agents.getGlobalTraceProvider().createTrace({ name: "again" });
        await expect(agents.withTrace(again, async root => { step(root, "first", "first failed"); reject(); })).rejects.toThrow("left");
        minutes(6);
        await agents.withTrace(again, async root => { step(root, "second"); });
        const [first, second] = named("again");
        expect(named("again")).toHaveLength(2);
        expect(second.parentSpanId).toBe(first.spanContext().spanId);
        expect(second.status.code).toBe(1);
        expect(second.attributes["output.value"]).toBe("answer of second");
        expect(named("second")[0].parentSpanId).toBe(second.spanContext().spanId);
      });

      it("keeps a limited number of open roots, oldest first and with one warning, when the SDK does not say whether the workflow runs", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
        try {
          for (let i = 0; i < 1003; i += 1) {
            const started = { ...ROOT, traceId: `trace ${i}`, name: `open ${i}` };
            fixture.processor.onTraceStart(started);
            const span = { ...agentSpan(`span ${i}`, "failed"), traceId: started.traceId };
            fixture.processor.onSpanStart(span);
            fixture.processor.onSpanEnd(span);
          }
          minutes(24 * 60);
          expect(fixture.exporter.getFinishedSpans().map(s => s.name).filter(name => name.startsWith("open"))).toEqual(["open 0", "open 1", "open 2"]);
          expect(warn).toHaveBeenCalledTimes(1);
        } finally {
          warn.mockRestore();
        }
      });
    });

    it("ends the root span with the run's error when disabled right away", async () => {
      fixture.processor.onTraceStart(ROOT);
      run("first", "first failed");
      await turn();
      expect(fixture.exporter.getFinishedSpans()).toHaveLength(1);
      fixture.instrumentation.disable();
      const spans = fixture.exporter.getFinishedSpans();
      expect(spans).toHaveLength(2);
      expect(spans[1].status).toEqual({ code: 2, message: "first failed" });
    });
  });

  it("falls back safely for invalid timestamps", () => {
    const before = Date.now();
    const child = { traceId: ROOT.traceId, spanId: "bad-time", startedAt: "not-a-date", endedAt: "invalid", spanData: { type: "agent" } };
    fixture.processor.onSpanStart(child);
    fixture.processor.onSpanEnd(child);
    const [span] = fixture.exporter.getFinishedSpans();
    expect(span.startTime[0] * 1000).toBeGreaterThanOrEqual(before - 1000);
    expect(span.duration[0]).toBeGreaterThanOrEqual(0);
  });

  it("receives native guardrail and MCP callbacks through the SDK registration", async () => {
    agents.setTracingDisabled(false);
    fixture.instrumentation.manuallyInstrument(agents);
    await agents.withTrace("native workflow", async root => {
      const guardrail = agents.createGuardrailSpan({ data: { name: "policy", triggered: true } }, root);
      guardrail.start();
      guardrail.end();
      const mcp = agents.createMCPListToolsSpan({ data: { server: "catalog", result: ["lookup"] } }, root);
      mcp.start();
      mcp.end();
      await agents.getGlobalTraceProvider().forceFlush();
      const [guardSpan, mcpSpan] = fixture.exporter.getFinishedSpans();
      expect(guardSpan.attributes["fi.span.kind"]).toBe("GUARDRAIL");
      expect(guardSpan.attributes["guardrail.triggered"]).toBe(true);
      expect(mcpSpan.attributes["fi.span.kind"]).toBe("CHAIN");
      for (const [native, otel] of [[guardrail, guardSpan], [mcp, mcpSpan]] as const) {
        expect(otel.startTime[0] * 1000 + otel.startTime[1] / 1e6).toBe(Date.parse(native.startedAt!));
        expect(otel.endTime[0] * 1000 + otel.endTime[1] / 1e6).toBe(Date.parse(native.endedAt!));
      }
    }, { groupId: "native-session" });
    const spans = fixture.exporter.getFinishedSpans();
    expect(spans).toHaveLength(3);
    expect(spans[2].attributes["session.id"]).toBe("native-session");
    agents.setTraceProcessors([]);
  });

  it("allows retry after failed registration without poisoning the global state", () => {
    const module = { setTraceProcessors: jest.fn((): void => { throw new Error("synthetic registration failure"); }), addTraceProcessor: jest.fn() };
    fixture.instrumentation.manuallyInstrument(module);
    module.setTraceProcessors.mockImplementation(() => {});
    fixture.instrumentation.manuallyInstrument(module);
    expect(module.setTraceProcessors).toHaveBeenCalledTimes(2);
  });

  it("disables manually registered callbacks and re-enables without duplicate spans", async () => {
    agents.setTracingDisabled(false);
    // A second processor stands in for a separately configured exporter; no vendor calls.
    const other = { onTraceStart: jest.fn(async () => {}), onTraceEnd: jest.fn(async () => {}), onSpanStart: jest.fn(async () => {}), onSpanEnd: jest.fn(async () => {}), forceFlush: jest.fn(async () => {}), shutdown: jest.fn(async () => {}) };
    agents.setTraceProcessors([other]);
    fixture.instrumentation.disable();
    await fixture.provider.shutdown();
    const config = { exclusiveProcessor: false };
    fixture = setup();
    fixture.instrumentation.disable();
    fixture.instrumentation = new OpenAIAgentsInstrumentation(config);
    fixture.instrumentation.setTracerProvider(fixture.provider);
    fixture.instrumentation.manuallyInstrument(agents);
    await agents.withTrace("before", async () => {});
    fixture.instrumentation.disable();
    await agents.withTrace("disabled", async () => {});
    fixture.instrumentation.enable();
    fixture.instrumentation.manuallyInstrument(agents);
    await agents.withTrace("after", async () => {});
    expect(fixture.exporter.getFinishedSpans().map(s => s.name)).toEqual(["before", "after"]);
    expect(other.onTraceEnd).toHaveBeenCalledTimes(3);
    agents.setTraceProcessors([]);
  });
});

describe("OTLP wire contract", () => {
  it.each([false, true])("exports native times and parentage with hideOutputs=%s", async hideOutputs => {
    const bodies: string[] = [];
    const server = http.createServer((req, res) => {
      let body = "";
      req.on("data", chunk => { body += chunk; });
      req.on("end", () => { bodies.push(body); res.writeHead(200, { "content-type": "application/json" }); res.end("{}"); });
    });
    await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
    const { port } = server.address() as AddressInfo;
    const provider = new WireProvider({ spanProcessors: [new WireProcessor(new OTLPTraceExporter({ url: `http://127.0.0.1:${port}/v1/traces` }))] });
    const instrumentation = new OpenAIAgentsInstrumentation({ traceMetadataKeys: ["release"], traceConfig: { hideInputs: !hideOutputs, hideOutputs } });
    instrumentation.setTracerProvider(provider);
    instrumentation.enable();
    const processor = instrumentation.getProcessor();
    try {
      processor.onTraceStart({ ...ROOT, metadata: { release: "canary", secret: "wire-private-metadata" } });
      emit(processor, nativeSpan(processor, { type: "mcp_tools", server: "catalog", result: ["wire-private-tool"] }));
      emit(processor, nativeSpan(processor, { type: "custom", name: "custom", data: { value: "wire-private-custom" } }, "span_custom"));
      processor.onTraceEnd(ROOT);
      await provider.forceFlush();
      const wire = bodies.join("\n");
      expect(wire).not.toContain("wire-private-metadata");
      if (hideOutputs) expect(wire).not.toMatch(/wire-private-tool|wire-private-custom/);
      const spans = bodies.flatMap(body => JSON.parse(body).resourceSpans.flatMap((r: any) => r.scopeSpans.flatMap((s: any) => s.spans)));
      const child = spans.find((s: any) => s.name === "mcp_tools");
      const root = spans.find((s: any) => s.name === ROOT.name);
      expect(String(child.startTimeUnixNano)).toBe("1767225600123000000");
      expect(String(child.endTimeUnixNano)).toBe("1767225600456000000");
      expect(child.parentSpanId).toBe(root.spanId);
      const attrs = Object.fromEntries(child.attributes.map((a: any) => [a.key, a.value.stringValue]));
      expect(attrs["fi.span.kind"]).toBe("CHAIN");
      expect(attrs["output.value"]).toBe(hideOutputs ? "__REDACTED__" : '["wire-private-tool"]');
      const rootAttrs = Object.fromEntries(root.attributes.map((a: any) => [a.key, a.value.stringValue]));
      expect(rootAttrs["session.id"]).toBe(ROOT.groupId);
      expect(JSON.parse(rootAttrs.metadata)).toEqual({ release: "canary" });
      const custom = spans.find((s: any) => s.name === "custom");
      const customAttrs = Object.fromEntries(custom.attributes.map((a: any) => [a.key, a.value.stringValue]));
      expect(customAttrs["output.value"]).toBe(hideOutputs ? "__REDACTED__" : '{"value":"wire-private-custom"}');
    } finally {
      instrumentation.disable();
      await provider.shutdown();
      server.closeAllConnections();
      await new Promise<void>(resolve => server.close(() => resolve()));
    }
  });
});
