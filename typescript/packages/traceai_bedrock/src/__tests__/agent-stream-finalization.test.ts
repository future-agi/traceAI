import { afterEach, describe, expect, it, jest } from "@jest/globals";
import { Span, SpanStatusCode } from "@opentelemetry/api";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { FITracer } from "@traceai/fi-core";

const OriginalRegistry = globalThis.FinalizationRegistry;
afterEach(() => { globalThis.FinalizationRegistry = OriginalRegistry; });

function setup(events: unknown[] = []) {
  let cleanup!: (held: unknown) => void;
  const registrations: { target: object; held: unknown; token?: object }[] = [];
  const unregister = jest.fn((_token: object) => true);
  class TestRegistry {
    constructor(callback: (held: unknown) => void) { cleanup = callback; }
    register(target: object, held: unknown, token?: object) { registrations.push({ target, held, token }); }
    unregister = unregister;
  }
  globalThis.FinalizationRegistry = TestRegistry as unknown as typeof FinalizationRegistry;
  let observe!: typeof import("../agent-runtime").observeAgentCompletion;
  jest.isolateModules(() => {
    observe = require("../agent-runtime").observeAgentCompletion;
  });
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  const tracer = new FITracer({ tracer: provider.getTracer("offline") });
  const span: Span = tracer.startSpan("invoke_agent AGENT1/ALIAS1");
  const queue = [...events];
  const next = jest.fn(async (): Promise<IteratorResult<unknown>> =>
    queue.length > 0 ? { done: false, value: queue.shift() } : { done: true, value: undefined });
  const source = { next, [Symbol.asyncIterator]() { return this; } };
  const completion = observe({ stream: source, span, tracer,
    onDone: (cancelled) => {
      try {
        if (cancelled) span.addEvent("stream.cancelled");
        else span.setStatus({ code: SpanStatusCode.OK });
      } finally { span.end(); }
    },
    onError: () => { span.setStatus({ code: SpanStatusCode.ERROR }); span.end(); },
  });
  return { completion, exporter, next, registrations, unregister, cleanup: (held: unknown) => cleanup(held) };
}

describe("Bedrock agent completion finalization", () => {
  it("ends an AGENT span that is not iterated on GC as UNSET", () => {
    const schedule = jest.spyOn(globalThis, "setTimeout");
    try {
      const run = setup();
      expect(run.next).not.toHaveBeenCalled();
      expect(schedule).not.toHaveBeenCalled();
      expect(run.exporter.getFinishedSpans()).toHaveLength(0);
      expect(run.registrations).toHaveLength(1);
      // The token is the registered target and lives with the returned stream.
      expect(run.registrations[0].token).toBe(run.registrations[0].target);
      // Holdings are span state only; the stream and its iterators carry the token.
      expect(Object.keys(run.registrations[0].held as object).sort()).toEqual(["ended", "read", "span", "steps"]);
      const token = run.registrations[0].token;
      expect(Object.values(run.registrations[0].held as object)).not.toContain(token);
      expect((run.completion as unknown as { lifetime: object }).lifetime).toBe(token);
      const iterator = run.completion[Symbol.asyncIterator]();
      expect((iterator as unknown as { lifetime: object }).lifetime).toBe(token);
      // Deterministic delivery of the GC notification, not a timing assertion.
      run.cleanup(run.registrations[0].held);
      const spans = run.exporter.getFinishedSpans();
      expect(spans).toHaveLength(1);
      expect(spans[0].status.code).toBe(SpanStatusCode.UNSET);
      expect(spans[0].attributes["fi.stream.consumed"]).toBe(false);
      expect(spans[0].attributes["fi.stream.partial"]).toBeUndefined();
      expect(run.next).not.toHaveBeenCalled();
      run.cleanup(run.registrations[0].held);
      expect(run.exporter.getFinishedSpans()).toHaveLength(1);
    } finally { schedule.mockRestore(); }
  });

  it("disarms GC cleanup once the stream finishes", async () => {
    const run = setup();
    expect(run.registrations).toHaveLength(1);
    for await (const _event of run.completion) { /* drain */ }
    expect(run.unregister).toHaveBeenCalledWith(run.registrations[0].token);
    // A queued notification must not turn a finished stream into UNSET/unconsumed.
    run.cleanup(run.registrations[0].held);
    const spans = run.exporter.getFinishedSpans();
    expect(spans).toHaveLength(1);
    expect(spans[0].status.code).toBe(SpanStatusCode.OK);
    expect(spans[0].attributes["fi.stream.consumed"]).not.toBe(false);
  });

  it("ends open step spans and marks a partly read stream on GC", async () => {
    const encoder = new TextEncoder();
    const run = setup([
      { chunk: { bytes: encoder.encode("partial") } },
      { trace: { trace: { orchestrationTrace: { modelInvocationInput: {
        traceId: "t-1-a-b-c-0",
        foundationModel: "anthropic.claude-3-sonnet-20240229-v1:0",
        text: "hello",
      } } } } },
      { chunk: { bytes: encoder.encode(" unread") } },
    ]);
    const iterator = run.completion[Symbol.asyncIterator]();
    expect((await iterator.next()).done).toBe(false);
    expect((await iterator.next()).done).toBe(false);
    expect(run.exporter.getFinishedSpans()).toHaveLength(0);
    const held = run.registrations[0].held as { steps: Map<string, unknown> };
    expect(held.steps.size).toBe(1);
    // The holdings reach span state only, not the token.
    expect([...held.steps.values()]).not.toContain(run.registrations[0].token);

    // The iterator is dropped without return(): deterministic delivery of the GC notification.
    run.cleanup(held);
    const spans = run.exporter.getFinishedSpans();
    expect(spans.map((s) => s.name)).toEqual([
      "chat anthropic.claude-3-sonnet-20240229-v1:0",
      "invoke_agent AGENT1/ALIAS1",
    ]);
    const [step, root] = spans;
    expect(step.status.code).toBe(SpanStatusCode.UNSET);
    expect(step.parentSpanContext?.spanId).toBe(root.spanContext().spanId);
    expect(root.status.code).toBe(SpanStatusCode.UNSET);
    expect(root.attributes["fi.stream.consumed"]).toBe(false);
    expect(root.attributes["fi.stream.partial"]).toBe(true);
    expect(held.steps.size).toBe(0);
    expect(run.next).toHaveBeenCalledTimes(2);
    run.cleanup(held);
    expect(run.exporter.getFinishedSpans()).toHaveLength(2);
  });
});
