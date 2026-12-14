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

describe("gen_ai.conversation.id and native OTel span context propagation", () => {
  beforeEach(() => {
    context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
  });

  afterEach(() => {
    context.disable();
  });

  it("emits both session.id and gen_ai.conversation.id from setSession and clears both", () => {
    const withSession = setSession(ROOT_CONTEXT, { sessionId: "conv-session-42" });
    expect(getAttributesFromContext(withSession)).toEqual({
      "session.id": "conv-session-42",
      "gen_ai.conversation.id": "conv-session-42",
    });

    const cleared = clearSession(withSession);
    expect(getAttributesFromContext(cleared)).toEqual({});
  });

  it("propagates session.id, gen_ai.conversation.id, user.id, and tag.tags onto both FITracer and native OTel spans", async () => {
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

        // Explicit span attribute overrides must never be clobbered by context.
        const overrideSpan = nativeTracer.startSpan("anthropic.messages.override", {
          attributes: { "session.id": "explicit-session" },
        });
        overrideSpan.end();
      });

      const spans = exporter.getFinishedSpans();
      expect(spans).toHaveLength(3);

      const fiAttrs = spans[0].attributes;
      expect(fiAttrs["session.id"]).toBe("probe-session");
      expect(fiAttrs["gen_ai.conversation.id"]).toBe("probe-session");
      expect(fiAttrs["user.id"]).toBe("probe-user");
      expect(fiAttrs["tag.tags"]).toBe('["probe-one","probe-two"]');

      const nativeAttrs = spans[1].attributes;
      expect(nativeAttrs["session.id"]).toBe("probe-session");
      expect(nativeAttrs["gen_ai.conversation.id"]).toBe("probe-session");
      expect(nativeAttrs["user.id"]).toBe("probe-user");
      expect(nativeAttrs["tag.tags"]).toBe('["probe-one","probe-two"]');

      const overrideAttrs = spans[2].attributes;
      expect(overrideAttrs["session.id"]).toBe("explicit-session");
      expect(overrideAttrs["user.id"]).toBe("probe-user");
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
      expect(attrs["gen_ai.conversation.id"]).toBe(phoneSessionId);
      expect(attrs["user.id"]).toBe(phoneUserId);
      expect(attrs["conversation.id"]).toBe("conv-415-555-0188");
      expect(attrs["input.value"]).toBe("call me at <PHONE_NUMBER>");

      expect(spans[1].attributes["session.id"]).not.toContain("ghp_");
    } finally {
      await provider.shutdown();
    }
  });
});
