import { context, ROOT_CONTEXT } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import {
  clearSession,
  getAttributesFromContext,
  setSession,
  setTags,
  setUser,
} from "../trace/contextAttributes";
import { FITracer } from "../trace/trace-config/FITracer";
import { register } from "../otel";
import { ProjectType } from "../fi_types";

describe("context attributes on FITracer and native OTel spans", () => {
  beforeEach(() => {
    context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  });

  afterEach(() => {
    context.disable();
  });

  it("emits session.id from setSession and clears it", () => {
    const withSession = setSession(ROOT_CONTEXT, { sessionId: "conv-session-42" });
    expect(getAttributesFromContext(withSession)).toEqual({ "session.id": "conv-session-42" });

    const cleared = clearSession(withSession);
    expect(getAttributesFromContext(cleared)).toEqual({});
  });

  it("propagates session.id, user.id, and tag.tags onto FITracer spans and leaves native OTel spans as made", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = register({
      projectName: "context-propagation-test",
      projectType: ProjectType.OBSERVE,
      spanProcessors: [new SimpleSpanProcessor(exporter)],
    });

    try {
      let ctx = setSession(context.active(), { sessionId: "probe-session" });
      ctx = setUser(ctx, { userId: "probe-user" });
      ctx = setTags(ctx, ["probe-one", "probe-two"]);

      const fiTracer = new FITracer({ tracer: provider.getTracer("fi-wrapper") });
      const nativeTracer = provider.getTracer("native-sdk");

      context.with(ctx, () => {
        const fiSpan = fiTracer.startSpan("OpenAI Chat Completions");
        fiSpan.end();

        // Mirrors a native OTel SDK span (such as @anthropic-ai/sdk native tracing).
        const nativeSpan = nativeTracer.startSpan("anthropic.messages.create");
        nativeSpan.end();

        const overrideSpan = nativeTracer.startSpan("anthropic.messages.override", {
          attributes: { "session.id": "explicit-session" },
        });
        overrideSpan.end();
      });

      const spans = exporter.getFinishedSpans();
      expect(spans).toHaveLength(3);

      expect(spans.map((span) => span.attributes)).toEqual([
        { "session.id": "probe-session", "user.id": "probe-user", "tag.tags": '["probe-one","probe-two"]' },
        {},
        { "session.id": "explicit-session" },
      ]);
    } finally {
      await provider.shutdown();
    }
  });
  it("preserves phone-shaped correlation IDs at export when piiRedaction is enabled while still redacting free-text PII and secrets", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = register({
      projectName: "qa-pii-correlation-id",
      projectType: ProjectType.OBSERVE,
      spanProcessors: [new SimpleSpanProcessor(exporter)],
      traceConfig: { piiRedaction: true },
    });

    try {
      const tracer = new FITracer({
        tracer: provider.getTracer("fi-pii-test"),
        traceConfig: { piiRedaction: true },
      });
      const phoneSessionId = "session-415-555-0199";
      const phoneUserId = "415-555-0142";
      let ctx = setSession(ROOT_CONTEXT, { sessionId: phoneSessionId });
      ctx = setUser(ctx, { userId: phoneUserId });
      ctx = setTags(ctx, ["tier-1", "pii-check"]);

      context.with(ctx, () => {
        const span = tracer.startSpan("fi-pii-span");
        span.setAttribute("input.value", "call me at 415-555-0199");
        span.setAttribute("conversation.id", "conv-415-555-0188");
        span.end();

        const secretSpan = tracer.startSpan("fi-secret-session-span");
        secretSpan.setAttribute(
          "session.id",
          ["ghp", "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q7R8"].join("_"),
        );
        secretSpan.end();
      });

      const spans = exporter.getFinishedSpans();
      expect(spans).toHaveLength(2);

      const attrs = spans[0].attributes;
      expect(attrs["session.id"]).toBe(phoneSessionId);
      expect(attrs["user.id"]).toBe(phoneUserId);
      expect(attrs["conversation.id"]).toBe("conv-415-555-0188");
      expect(attrs["input.value"]).toBe("call me at <PHONE_NUMBER>");

      expect(spans[1].attributes["session.id"]).not.toContain("ghp_");
    } finally {
      await provider.shutdown();
    }
  });
});
