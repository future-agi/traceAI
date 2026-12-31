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
import { privacyFilter } from "../export-privacy";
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

  it.each([
    ["register() and the tracer", { piiRedaction: true }],
    ["the tracer only", {}],
  ])("redacts emails, phone numbers and secrets in identifiers, piiRedaction set on %s", async (_label, providerConfig) => {
    const exporter = new InMemorySpanExporter();
    const provider = register({
      projectName: "qa-pii-correlation-id",
      projectType: ProjectType.OBSERVE,
      spanProcessors: [new SimpleSpanProcessor(exporter)],
      traceConfig: providerConfig,
    });

    try {
      const tracer = new FITracer({
        tracer: provider.getTracer("fi-pii-test"),
        traceConfig: { piiRedaction: true },
      });
      let ctx = setSession(ROOT_CONTEXT, { sessionId: "session-415-555-0199" });
      ctx = setUser(ctx, { userId: "jane@example.com" });
      ctx = setTags(ctx, ["tier-1", "pii-check"]);

      context.with(ctx, () => {
        const span = tracer.startSpan("fi-pii-span");
        span.setAttribute("input.value", "call me at 415-555-0199");
        span.setAttribute("conversation.id", "conv-7f3a");
        span.end();

        // A span of another library stays as made.
        provider.getTracer("native-sdk").startSpan("native-span").end();

        const secretSpan = tracer.startSpan("fi-secret-session-span");
        secretSpan.setAttribute(
          "session.id",
          ["ghp", "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q7R8"].join("_"),
        );
        secretSpan.end();
      });

      const spans = exporter.getFinishedSpans();
      expect(spans).toHaveLength(3);

      const privacy = privacyFilter(providerConfig);
      const [fi, native, secret] = spans.map((span) => privacy.span(span).attributes);
      expect(fi["session.id"]).toBe("session-<PHONE_NUMBER>");
      expect(fi["user.id"]).toBe("<EMAIL_ADDRESS>");
      expect(fi["conversation.id"]).toBe("conv-7f3a");
      expect(fi["input.value"]).toBe("call me at <PHONE_NUMBER>");
      expect(native).toEqual({});
      expect(secret["session.id"]).not.toContain("ghp_");
    } finally {
      await provider.shutdown();
    }
  });
});
