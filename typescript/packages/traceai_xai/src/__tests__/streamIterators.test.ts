import { SpanStatusCode } from "@opentelemetry/api";
import { InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SemanticConventions } from "@traceai/fi-semantic-conventions";
import * as sdk from "openai";
import { XAIInstrumentation } from "../instrumentation";

const chunk = (content: string, finish_reason: string | null = null) => ({
  id: "chatcmpl-1", object: "chat.completion.chunk", created: 1, model: "fixture-model",
  choices: [{ index: 0, delta: { content }, finish_reason }],
});
const chunks = [chunk("Hel"), chunk("lo"), chunk("", "stop")];

// The three ways SDK releases expose a chat stream's chunks.
const shapes: Record<string, (native: () => AsyncGenerator<unknown>) => any> = {
  "an iterator factory only": native => {
    class Stream { controller = new AbortController(); iterator = native; [Symbol.asyncIterator]() { return this.iterator(); } }
    return new Stream();
  },
  "a public iterator that reads the factory": native => {
    const stream: any = { controller: new AbortController(), iterator: native };
    stream[Symbol.asyncIterator] = async function* () { yield* stream.iterator(); };
    return stream;
  },
  "a public iterator that decodes the response itself": native => ({
    controller: new AbortController(),
    iterator: () => { throw new Error("the SDK does not call this factory"); },
    [Symbol.asyncIterator]: native,
  }),
};

describe.each(Object.entries(shapes))("chat stream with %s", (_name, shape) => {
  const completions = sdk.OpenAI.Chat.Completions.prototype as any;
  const originalCreate = completions.create;
  let exporter: InMemorySpanExporter;
  let provider: NodeTracerProvider;
  let instrumentation: XAIInstrumentation;
  let failure: Error | undefined;
  let cancelDuringRead: boolean;
  let unusual: unknown[];

  beforeEach(() => {
    unusual = [];
    failure = undefined;
    cancelDuringRead = false;
    completions.create = async () => {
      const stream = shape(async function* () {
        yield chunks[0];
        // The SDK ends an aborted stream without an error.
        if (cancelDuringRead) return stream.controller.abort();
        yield* unusual;
        yield* chunks.slice(1);
        if (failure) throw failure;
      });
      return stream;
    };
    exporter = new InMemorySpanExporter();
    provider = new NodeTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
    instrumentation = new XAIInstrumentation();
    instrumentation.setTracerProvider(provider);
    instrumentation.manuallyInstrument(sdk as unknown as Record<string, unknown>);
  });
  afterEach(async () => {
    instrumentation.disable();
    completions.create = originalCreate;
    await provider.shutdown();
  });
  const start = () => new sdk.OpenAI({ apiKey: "synthetic", baseURL: "https://api.x.ai/v1" })
    .chat.completions.create({ model: "fixture-model", messages: [{ role: "user", content: "hi" }], stream: true });

  it("records every chunk once in one span", async () => {
    const received: unknown[] = [];
    for await (const value of await start()) received.push(value);
    expect(received).toEqual(chunks);
    const spans = exporter.getFinishedSpans();
    expect(spans).toHaveLength(1);
    expect(spans[0].status.code).toBe(SpanStatusCode.OK);
    expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe("Hello");
    expect(JSON.parse(String(spans[0].attributes[SemanticConventions.RAW_OUTPUT]))).toEqual(chunks);
  });

  it.each([null, { choices: null }, { ...chunk(""), choices: [{ index: 0, delta: { tool_calls: 1 } }] }])(
    "delivers a chunk it cannot record: %j", async value => {
      unusual = [value];
      const received: unknown[] = [];
      for await (const item of await start()) received.push(item);
      expect(received).toEqual([chunks[0], value, ...chunks.slice(1)]);
      const spans = exporter.getFinishedSpans();
      expect(spans).toHaveLength(1);
      expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe("Hello");
    });

  it("ends one span when the consumer stops early", async () => {
    for await (const _ of await start()) break;
    const spans = exporter.getFinishedSpans();
    expect(spans).toHaveLength(1);
    expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe("Hel");
  });

  it("does not record a stream cancelled during a read as successful", async () => {
    cancelDuringRead = true;
    for await (const _ of await start());
    const spans = exporter.getFinishedSpans();
    expect(spans).toHaveLength(1);
    expect(spans[0].status.code).toBe(SpanStatusCode.UNSET);
    expect(spans[0].attributes[SemanticConventions.OUTPUT_VALUE]).toBe("Hel");
  });

  it("keeps the stream's own error and records it once", async () => {
    failure = new Error("stream broke");
    await expect((async () => { for await (const _ of await start()); })()).rejects.toBe(failure);
    const spans = exporter.getFinishedSpans();
    expect(spans).toHaveLength(1);
    expect(spans[0].status.code).toBe(SpanStatusCode.ERROR);
    expect(spans[0].events.filter(event => event.name === "exception")).toHaveLength(1);
  });
});
