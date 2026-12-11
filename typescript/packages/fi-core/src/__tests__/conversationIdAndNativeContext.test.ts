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
});
