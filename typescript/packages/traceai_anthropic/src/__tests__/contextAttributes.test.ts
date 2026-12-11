import { context, ROOT_CONTEXT } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { InMemorySpanExporter } from "@opentelemetry/sdk-trace-base";
import {
  ProjectType,
  register,
  setSession,
  setTags,
  setUser,
  SimpleSpanProcessor,
} from "@traceai/fi-core";
import { AnthropicInstrumentation } from "../instrumentation";

describe("@traceai/anthropic context attribute propagation", () => {
  let instrumentation: AnthropicInstrumentation;

  beforeEach(() => {
    context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
    instrumentation = new AnthropicInstrumentation();
  });

  afterEach(() => {
    instrumentation.disable();
    context.disable();
  });

  it("propagates session.id, gen_ai.conversation.id, user.id, and tag.tags on Anthropic spans", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = register({
      projectName: "anthropic-context-test",
      projectType: ProjectType.OBSERVE,
      spanProcessors: [new SimpleSpanProcessor(exporter as any)],
    });

    try {
      instrumentation.setTracerProvider(provider);
      instrumentation.enable();

      class FakeMessages {
        async create(_params: any) {
          return {
            id: "msg_ctx_1",
            type: "message",
            role: "assistant",
            model: "claude-sonnet-4-20250514",
            stop_reason: "end_turn",
            stop_sequence: null,
            content: [{ type: "text", text: "ok" }],
            usage: { input_tokens: 3, output_tokens: 2 },
          };
        }
      }
      const fakeModule = { Messages: FakeMessages } as any;
      instrumentation.manuallyInstrument(fakeModule);

      let ctx = setSession(ROOT_CONTEXT, { sessionId: "anth-session-99" });
      ctx = setUser(ctx, { userId: "anth-user-7" });
      ctx = setTags(ctx, ["anth-tag-1", "anth-tag-2"]);

      const client = new FakeMessages();
      await context.with(ctx, async () => {
        await client.create({
          model: "claude-sonnet-4-20250514",
          max_tokens: 16,
          messages: [{ role: "user", content: "hi" }],
        });
      });

      const spans = exporter.getFinishedSpans();
      expect(spans).toHaveLength(1);
      const attrs = spans[0].attributes;
      expect(attrs["session.id"]).toBe("anth-session-99");
      expect(attrs["gen_ai.conversation.id"]).toBe("anth-session-99");
      expect(attrs["user.id"]).toBe("anth-user-7");
      expect(attrs["tag.tags"]).toBe('["anth-tag-1","anth-tag-2"]');
    } finally {
      await provider.shutdown();
    }
  });
});
