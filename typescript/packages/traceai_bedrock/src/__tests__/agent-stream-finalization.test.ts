import { afterEach, describe, expect, it, jest } from "@jest/globals";
import { Span, SpanStatusCode } from "@opentelemetry/api";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { FITracer } from "@traceai/fi-core";

const OriginalRegistry = globalThis.FinalizationRegistry;
afterEach(() => { globalThis.FinalizationRegistry = OriginalRegistry; });

function setup() {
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
  const next = jest.fn(async () => ({ done: true as const, value: undefined }));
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
      expect(Object.keys(run.registrations[0].held as object).sort()).toEqual(["ended", "span"]);
      const token = run.registrations[0].token;
      expect((run.completion as unknown as { lifetime: object }).lifetime).toBe(token);
      const iterator = run.completion[Symbol.asyncIterator]();
      expect((iterator as unknown as { lifetime: object }).lifetime).toBe(token);
      // Deterministic delivery of the GC notification, not a timing assertion.
      run.cleanup(run.registrations[0].held);
      const spans = run.exporter.getFinishedSpans();
      expect(spans).toHaveLength(1);
      expect(spans[0].status.code).toBe(SpanStatusCode.UNSET);
      expect(spans[0].attributes["fi.stream.consumed"]).toBe(false);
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
});
