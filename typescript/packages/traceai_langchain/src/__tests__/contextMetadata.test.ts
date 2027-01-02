import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { context } from "@opentelemetry/api";
import { RunnableLambda } from "@langchain/core/runnables";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { FITracer, setMetadata } from "@traceai/fi-core";
import { LangChainTracer } from "../tracer";

beforeAll(() => {
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
});
afterAll(() => context.disable());

async function metadataOfSpans(
  application: Record<string, unknown> | undefined,
  run: Record<string, unknown> | undefined,
  traceConfig = {},
) {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  const tracer = new LangChainTracer(new FITracer({ tracer: provider.getTracer("test"), traceConfig }), true);
  const chain = RunnableLambda.from((input: number) => input + 1)
    .withConfig({ runName: "first" })
    .pipe(RunnableLambda.from((input: number) => input * 2).withConfig({ runName: "second" }))
    .withConfig({ runName: "root" });
  const invoke = () => chain.invoke(3, { callbacks: [tracer], ...(run ? { metadata: run } : {}) });
  expect(await (application ? context.with(setMetadata(context.active(), application), invoke) : invoke())).toBe(8);
  const spans = exporter.getFinishedSpans().map(({ name, attributes }) => [name, attributes.metadata]);
  await provider.shutdown();
  expect(spans.map(([name]) => name).sort()).toEqual(["first", "root", "second"]);
  return spans.map(([, metadata]) => (metadata === undefined ? undefined : JSON.parse(String(metadata))));
}

describe("metadata the application set on the context", () => {
  it("is kept on every span next to the metadata of the run", async () => {
    const spans = await metadataOfSpans({ tenant: "acme", plan: "pro" }, { step: 1 });
    for (const metadata of spans) expect(metadata).toMatchObject({ tenant: "acme", plan: "pro", step: 1 });
  });

  it("gives way to the run for a key in both", async () => {
    const spans = await metadataOfSpans({ tenant: "acme", plan: "pro" }, { plan: "of the run" });
    for (const metadata of spans) expect(metadata).toMatchObject({ tenant: "acme", plan: "of the run" });
  });

  it("is not needed: the metadata of the run alone is recorded as before", async () => {
    for (const metadata of await metadataOfSpans(undefined, { step: 1 })) expect(metadata).toEqual({ step: 1 });
  });
});
