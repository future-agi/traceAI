import http from "node:http";
import type { AddressInfo } from "node:net";
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
  type ReadableSpan,
  type Span,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import type { Context } from "@opentelemetry/api";
import { FITracerProvider, register } from "../otel";
import { ProjectType } from "../fi_types";

interface CollectorHandle {
  endpoint: string;
  spanNames: () => string[];
  close: () => Promise<void>;
}

async function startCollector(): Promise<CollectorHandle> {
  const names: string[] = [];
  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("end", () => {
      try {
        const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8")) as {
          resourceSpans?: Array<{
            scopeSpans?: Array<{
              spans?: Array<{ name?: string }>;
            }>;
          }>;
        };
        for (const rs of parsed.resourceSpans ?? []) {
          for (const ss of rs.scopeSpans ?? []) {
            for (const sp of ss.spans ?? []) {
              if (typeof sp.name === "string") names.push(sp.name);
            }
          }
        }
      } catch {
        // Ignore malformed payloads in test collector.
      }
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end("{}");
    });
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address() as AddressInfo;
  return {
    endpoint: `http://127.0.0.1:${address.port}`,
    spanNames: () => [...names],
    close: () => new Promise<void>((resolve) => server.close(() => resolve())),
  };
}

describe("the Future AGI exporter of register() when addSpanProcessor() is called", () => {
  const providers: FITracerProvider[] = [];
  const collectors: CollectorHandle[] = [];

  async function makeCollector(): Promise<CollectorHandle> {
    const handle = await startCollector();
    collectors.push(handle);
    return handle;
  }

  function track<T extends FITracerProvider>(provider: T): T {
    providers.push(provider);
    return provider;
  }

  afterEach(async () => {
    await Promise.all(providers.splice(0).map((p) => p.shutdown()));
    await Promise.all(collectors.splice(0).map((c) => c.close()));
  });

  test.each([undefined, false])("keepDefaultProcessor: %s sends new spans only to the added processors", async (keepDefaultProcessor) => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    try {
      const collector = await makeCollector();
      const provider = track(
        register({
          projectName: "register-replaces",
          projectType: ProjectType.OBSERVE,
          endpoint: collector.endpoint,
          headers: {},
          batch: true,
          keepDefaultProcessor,
          setGlobalTracerProvider: false,
        }),
      );
      const tracer = provider.getTracer("acquired-before-add");
      tracer.startSpan("before-add").end();
      const first = new InMemorySpanExporter();
      const second = new InMemorySpanExporter();
      provider.addSpanProcessor(new SimpleSpanProcessor(first));
      provider.addSpanProcessor(new SimpleSpanProcessor(second));

      tracer.startSpan("after-add").end();
      await provider.forceFlush();

      expect(collector.spanNames()).toEqual(["before-add"]);
      expect(first.getFinishedSpans().map((s) => s.name)).toEqual(["after-add"]);
      expect(second.getFinishedSpans().map((s) => s.name)).toEqual(["after-add"]);
      expect(warn).toHaveBeenCalledTimes(keepDefaultProcessor === undefined ? 1 : 0);
      if (keepDefaultProcessor === undefined) expect(warn).toHaveBeenCalledWith(expect.stringContaining("keepDefaultProcessor: true"));
    } finally {
      warn.mockRestore();
    }
  });

  test("keepDefaultProcessor: true with batch: false keeps Future AGI exporter alongside addSpanProcessor", async () => {
    const collector = await makeCollector();
    const provider = track(
      register({
        projectName: "register-keeps-simple",
        projectType: ProjectType.OBSERVE,
        endpoint: collector.endpoint,
        headers: {},
        batch: false,
        keepDefaultProcessor: true,
        setGlobalTracerProvider: false,
      }),
    );
    const other = new InMemorySpanExporter();
    provider.addSpanProcessor(new SimpleSpanProcessor(other));

    provider.getTracer("test").startSpan("after-add-simple").end();
    await provider.forceFlush();

    expect(collector.spanNames()).toEqual(["after-add-simple"]);
    expect(other.getFinishedSpans().map((s) => s.name)).toEqual(["after-add-simple"]);
  });

  test("keepDefaultProcessor: true with batch: true queues until flush and keeps Future AGI exporter alongside addSpanProcessor", async () => {
    const collector = await makeCollector();
    const provider = track(
      register({
        projectName: "register-keeps-batch",
        projectType: ProjectType.OBSERVE,
        endpoint: collector.endpoint,
        headers: {},
        batch: true,
        keepDefaultProcessor: true,
        setGlobalTracerProvider: false,
      }),
    );
    const other = new InMemorySpanExporter();
    provider.addSpanProcessor(new SimpleSpanProcessor(other));

    provider.getTracer("test").startSpan("after-add-batch").end();
    await new Promise((resolve) => setTimeout(resolve, 80));
    expect(collector.spanNames()).toEqual([]);

    await provider.forceFlush();
    expect(collector.spanNames()).toEqual(["after-add-batch"]);
    expect(other.getFinishedSpans().map((s) => s.name)).toEqual(["after-add-batch"]);
  });

  test("with keepDefaultProcessor: true every later addSpanProcessor runs next to the Future AGI exporter including for earlier tracers", async () => {
    const collector = await makeCollector();
    const provider = track(
      register({
        projectName: "register-keeps-multiple",
        projectType: ProjectType.OBSERVE,
        endpoint: collector.endpoint,
        headers: {},
        keepDefaultProcessor: true,
        setGlobalTracerProvider: false,
      }),
    );
    const tracer = provider.getTracer("acquired-before-add");
    const first = new InMemorySpanExporter();
    const second = new InMemorySpanExporter();

    provider.addSpanProcessor(new SimpleSpanProcessor(first));
    provider.addSpanProcessor(new SimpleSpanProcessor(second));

    tracer.startSpan("after-two-adds").end();
    await provider.forceFlush();

    expect(collector.spanNames()).toEqual(["after-two-adds"]);
    expect(first.getFinishedSpans().map((s) => s.name)).toEqual(["after-two-adds"]);
    expect(second.getFinishedSpans().map((s) => s.name)).toEqual(["after-two-adds"]);
  });

  test("register({ spanProcessors }) keeps custom processors and adds later ones without a hidden FI exporter", async () => {
    const collector = await makeCollector();
    const custom = new InMemorySpanExporter();
    const other = new InMemorySpanExporter();
    const provider = track(
      register({
        projectName: "register-custom-processors",
        projectType: ProjectType.OBSERVE,
        endpoint: collector.endpoint,
        headers: {},
        spanProcessors: [new SimpleSpanProcessor(custom)],
        setGlobalTracerProvider: false,
      }),
    );

    provider.addSpanProcessor(new SimpleSpanProcessor(other));
    provider.getTracer("test").startSpan("custom-only").end();
    await provider.forceFlush();

    expect(custom.getFinishedSpans().map((s) => s.name)).toEqual(["custom-only"]);
    expect(other.getFinishedSpans().map((s) => s.name)).toEqual(["custom-only"]);
    expect(collector.spanNames()).toEqual([]);
  });

  test("forceFlush and shutdown forward to added processors alongside the Future AGI exporter", async () => {
    const collector = await makeCollector();
    const calls: string[] = [];
    const probe: SpanProcessor = {
      onStart(_span: Span, _parentContext: Context) {
        calls.push("start");
      },
      onEnd(_span: ReadableSpan) {
        calls.push("end");
      },
      async forceFlush() {
        calls.push("flush");
      },
      async shutdown() {
        calls.push("shutdown");
      },
    };
    const provider = track(
      register({
        projectName: "register-keeps-lifecycle",
        projectType: ProjectType.OBSERVE,
        endpoint: collector.endpoint,
        headers: {},
        batch: true,
        keepDefaultProcessor: true,
        setGlobalTracerProvider: false,
      }),
    );

    provider.addSpanProcessor(probe);
    provider.getTracer("test").startSpan("lifecycle-span").end();
    await provider.forceFlush();
    await provider.shutdown();

    expect(collector.spanNames()).toEqual(["lifecycle-span"]);
    expect(calls).toEqual(["start", "end", "flush", "shutdown"]);
  });

  test("direct FITracerProvider still replaces its default on the first addSpanProcessor and appends thereafter", async () => {
    const collector = await makeCollector();
    const provider = track(
      new FITracerProvider({
        endpoint: collector.endpoint,
        headers: {},
      }),
    );
    const first = new InMemorySpanExporter();
    const second = new InMemorySpanExporter();

    provider.addSpanProcessor(new SimpleSpanProcessor(first));
    provider.addSpanProcessor(new SimpleSpanProcessor(second));

    provider.getTracer("test").startSpan("direct-span").end();
    await provider.forceFlush();

    expect(first.getFinishedSpans().map((s) => s.name)).toEqual(["direct-span"]);
    expect(second.getFinishedSpans().map((s) => s.name)).toEqual(["direct-span"]);
    expect(collector.spanNames()).toEqual([]);
  });
});
