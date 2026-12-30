import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { context, ROOT_CONTEXT } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { InMemorySpanExporter, SimpleSpanProcessor as OTelSimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import {
  createSpanExporter,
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

  it("propagates session.id, gen_ai.conversation.id, user.id, and tag.tags on streaming Anthropic calls and plain NodeTracerProvider", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new NodeTracerProvider({
      spanProcessors: [new OTelSimpleSpanProcessor(exporter)],
    });

    try {
      instrumentation.setTracerProvider(provider);
      instrumentation.enable();

      class FakeStreamingMessages {
        async create(_params: any) {
          async function* stream() {
            yield {
              type: "message_start",
              message: {
                id: "msg_stream_1",
                model: "claude-sonnet-4-20250514",
                usage: { input_tokens: 4, output_tokens: 0 },
              },
            };
            yield {
              type: "content_block_delta",
              index: 0,
              delta: { type: "text_delta", text: "hello" },
            };
            yield {
              type: "message_delta",
              delta: { stop_reason: "end_turn" },
              usage: { output_tokens: 3 },
            };
            yield { type: "message_stop" };
          }
          return stream();
        }
      }
      instrumentation.manuallyInstrument({ Messages: FakeStreamingMessages } as any);

      let ctx = setSession(ROOT_CONTEXT, { sessionId: "anth-stream-sess" });
      ctx = setUser(ctx, { userId: "anth-stream-user" });
      ctx = setTags(ctx, ["stream-a", "stream-b"]);

      const client = new FakeStreamingMessages();
      await context.with(ctx, async () => {
        const iter = await client.create({
          model: "claude-sonnet-4-20250514",
          max_tokens: 16,
          stream: true,
          messages: [{ role: "user", content: "hi" }],
        });
        for await (const _chunk of iter as any) {
          // consume stream to completion
        }
      });

      const spans = exporter.getFinishedSpans();
      expect(spans).toHaveLength(1);
      const attrs = spans[0].attributes;
      expect(attrs["session.id"]).toBe("anth-stream-sess");
      expect(attrs["gen_ai.conversation.id"]).toBe("anth-stream-sess");
      expect(attrs["user.id"]).toBe("anth-stream-user");
      expect(attrs["tag.tags"]).toBe('["stream-a","stream-b"]');
    } finally {
      await provider.shutdown();
    }
  });

  it("sends active FI context attributes with native Anthropic SDK spans to Future AGI only", async () => {
    let received: any;
    const collector = createServer(async (request, response) => {
      const chunks: Buffer[] = [];
      for await (const chunk of request) chunks.push(chunk as Buffer);
      received = JSON.parse(Buffer.concat(chunks).toString());
      response.end("{}");
    });
    await new Promise<void>((resolve) => collector.listen(0, "127.0.0.1", resolve));
    const baseUrl = process.env.FI_BASE_URL;
    process.env.FI_BASE_URL = `http://127.0.0.1:${(collector.address() as AddressInfo).port}`;
    const exporter = new InMemorySpanExporter();
    const provider = register({
      projectName: "anthropic-native-context-test",
      projectType: ProjectType.OBSERVE,
      spanProcessors: [createSpanExporter(), exporter].map((destination) => new SimpleSpanProcessor(destination as any)),
    });

    try {
      const nativeTracer = provider.getTracer("@anthropic-ai/sdk");
      let ctx = setSession(ROOT_CONTEXT, { sessionId: "native-anth-sess" });
      ctx = setUser(ctx, { userId: "native-anth-user" });
      ctx = setTags(ctx, ["native-1", "native-2"]);

      context.with(ctx, () => {
        const span = nativeTracer.startSpan("anthropic.messages.create", {
          attributes: { "gen_ai.system": "anthropic", "gen_ai.operation.name": "chat" },
        });
        span.end();
      });
      await provider.forceFlush();

      const [span] = received.resourceSpans[0].scopeSpans[0].spans;
      const attrs = Object.fromEntries(span.attributes.map((item: any) => [item.key, item.value.stringValue]));
      expect(attrs["session.id"]).toBe("native-anth-sess");
      expect(attrs["gen_ai.conversation.id"]).toBe("native-anth-sess");
      expect(attrs["user.id"]).toBe("native-anth-user");
      expect(attrs["tag.tags"]).toBe('["native-1","native-2"]');
      expect(exporter.getFinishedSpans().map((own) => own.attributes)).toEqual([
        { "gen_ai.system": "anthropic", "gen_ai.operation.name": "chat" },
      ]);
    } finally {
      await provider.shutdown();
      collector.close();
      if (baseUrl === undefined) delete process.env.FI_BASE_URL;
      else process.env.FI_BASE_URL = baseUrl;
    }
  });
});
