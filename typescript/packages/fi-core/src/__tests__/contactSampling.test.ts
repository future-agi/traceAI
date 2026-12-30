import { ROOT_CONTEXT, SpanStatusCode, trace, type Tracer } from "@opentelemetry/api";
import {
  BasicTracerProvider,
  InMemorySpanExporter,
  SimpleSpanProcessor,
  type ReadableSpan,
  type Sampler,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import {
  ContactFilteringSpanProcessor,
  ContactSampler,
  DEFAULT_CONTACT_ATTRIBUTE,
  SAMPLE_BUCKET_ATTRIBUTE,
  SAMPLE_BUCKET_MODULUS,
  SampleBucketSpanProcessor,
  contactSampleBucket,
  parentBasedContactSampler,
} from "../sampling";
import { setAttributes, setSession } from "../trace/contextAttributes";
import { FITracer } from "../trace/trace-config/FITracer";

function findContactWithBucket(predicate: (bucket: number) => boolean, prefix = "contact"): string {
  for (let i = 0; i < 50_000; i += 1) {
    const id = `${prefix}-${i}`;
    if (predicate(contactSampleBucket(id))) {
      return id;
    }
  }
  throw new Error("Could not find matching contact id");
}

describe("contactSampleBucket", () => {
  test("matches cross-language SHA-256 mod 10,000 test vectors", () => {
    expect(contactSampleBucket("contact-1")).toBe(7527);
    expect(contactSampleBucket("contact-2")).toBe(2517);
    expect(contactSampleBucket("contact-1", "prod")).toBe(6886);
    expect(contactSampleBucket("session-abc-123")).toBe(9982);
  });

  test("stays within [0, 9999] and is deterministic", () => {
    for (let i = 0; i < 200; i += 1) {
      const id = `user-${i}`;
      const bucket = contactSampleBucket(id);
      expect(Number.isInteger(bucket)).toBe(true);
      expect(bucket).toBeGreaterThanOrEqual(0);
      expect(bucket).toBeLessThan(SAMPLE_BUCKET_MODULUS);
      expect(contactSampleBucket(id)).toBe(bucket);
    }
  });
});

describe("ContactSampler and parentBasedContactSampler", () => {
  test("validates rate bounds", () => {
    expect(() => new ContactSampler({ rate: -0.01 })).toThrow(RangeError);
    expect(() => new ContactSampler({ rate: 1.01 })).toThrow(RangeError);
    expect(() => new ContactSampler({ rate: Number.NaN })).toThrow(RangeError);
    expect(() => new ContactSampler({ rate: Number.POSITIVE_INFINITY })).toThrow(RangeError);
    expect(new ContactSampler({ rate: 0 }).rate).toBe(0);
    expect(new ContactSampler({ rate: 0.0001 }).rate).toBe(0.0001);
    expect(new ContactSampler({ rate: 1 }).rate).toBe(1);
    expect(new ContactSampler({ rate: 0.01 }).contactAttribute).toBe(DEFAULT_CONTACT_ATTRIBUTE);
  });

  test("keeps every trace of a kept contact and drops every trace of a dropped contact", async () => {
    const keptContact = findContactWithBucket(b => b < 100, "kept");
    const droppedContact = findContactWithBucket(b => b >= 100, "dropped");

    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({
      sampler: parentBasedContactSampler({ rate: 0.01 }),
      spanProcessors: [new SimpleSpanProcessor(exporter)],
    });
    const tracer = provider.getTracer("contact-sampler-test");

    try {
      const keptCtx = setSession(ROOT_CONTEXT, { sessionId: keptContact });
      const droppedCtx = setSession(ROOT_CONTEXT, { sessionId: droppedContact });

      for (let i = 0; i < 5; i += 1) {
        const keptParent = tracer.startSpan(`kept-root-${i}`, undefined, keptCtx);
        const keptChildCtx = trace.setSpan(keptCtx, keptParent);
        const keptChild = tracer.startSpan(`kept-child-${i}`, undefined, keptChildCtx);
        keptChild.end();
        keptParent.end();

        const droppedParent = tracer.startSpan(`dropped-root-${i}`, undefined, droppedCtx);
        const droppedChildCtx = trace.setSpan(droppedCtx, droppedParent);
        const droppedChild = tracer.startSpan(`dropped-child-${i}`, undefined, droppedChildCtx);
        droppedChild.end();
        droppedParent.end();
      }

      const spans = exporter.getFinishedSpans();
      expect(spans.length).toBe(10);
      expect(spans.every(s => s.name.startsWith("kept-"))).toBe(true);
      const roots = spans.filter(s => s.name.startsWith("kept-root-"));
      expect(roots.length).toBe(5);
      for (const root of roots) {
        expect(root.attributes[SAMPLE_BUCKET_ATTRIBUTE]).toBe(contactSampleBucket(keptContact));
      }
    } finally {
      await provider.shutdown();
    }
  });

  test("supports 0.01% (0.0001) rate and custom contact attribute", async () => {
    const exactBucketZero = findContactWithBucket(b => b === 0, "zero");
    const bucketOne = findContactWithBucket(b => b === 1, "one");

    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({
      sampler: new ContactSampler({ rate: 0.0001, contactAttribute: "customer.contact_id" }),
      spanProcessors: [new SimpleSpanProcessor(exporter)],
    });
    const tracer = provider.getTracer("contact-sampler-custom-attr");

    try {
      const keptCtx = setAttributes(ROOT_CONTEXT, { "customer.contact_id": exactBucketZero });
      const dropCtx = setAttributes(ROOT_CONTEXT, { "customer.contact_id": bucketOne });

      const s1 = tracer.startSpan("kept-zero", undefined, keptCtx);
      s1.end();
      const s2 = tracer.startSpan("dropped-one", undefined, dropCtx);
      s2.end();

      const spans = exporter.getFinishedSpans();
      expect(spans.map(s => s.name)).toEqual(["kept-zero"]);
      expect(spans[0].attributes[SAMPLE_BUCKET_ATTRIBUTE]).toBe(0);
    } finally {
      await provider.shutdown();
    }
  });
});

describe("SampleBucketSpanProcessor", () => {
  test("stamps fi.sample.bucket on every span for collector tail sampling", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({
      spanProcessors: [
        new SampleBucketSpanProcessor(),
        new SimpleSpanProcessor(exporter),
      ],
    });
    const tracer = provider.getTracer("bucket-processor-test");

    try {
      const ctx = setSession(ROOT_CONTEXT, { sessionId: "contact-1" });
      const s1 = tracer.startSpan("with-session", undefined, ctx);
      s1.end();

      const s2 = tracer.startSpan("fallback-trace-id", undefined, ROOT_CONTEXT);
      s2.end();

      const spans = exporter.getFinishedSpans();
      expect(spans.length).toBe(2);
      expect(spans[0].attributes[SAMPLE_BUCKET_ATTRIBUTE]).toBe(7527);
      expect(spans[1].attributes[SAMPLE_BUCKET_ATTRIBUTE]).toBe(
        contactSampleBucket(spans[1].spanContext().traceId),
      );
    } finally {
      await provider.shutdown();
    }
  });
});

describe("ContactFilteringSpanProcessor", () => {
  test("filters only the wrapped exporter while sibling exporter receives all spans and errors are retained", async () => {
    const keptContact = findContactWithBucket(b => b < 100, "dual-kept");
    const droppedContact = findContactWithBucket(b => b >= 100, "dual-drop");

    const fullExporter = new InMemorySpanExporter();
    const sampledExporter = new InMemorySpanExporter();

    const provider = new BasicTracerProvider({
      spanProcessors: [
        new SimpleSpanProcessor(fullExporter),
        new ContactFilteringSpanProcessor({
          delegate: new SimpleSpanProcessor(sampledExporter),
          rate: 0.01,
          keepErrors: true,
        }),
      ],
    });
    const tracer = provider.getTracer("dual-exporter-test");

    try {
      const keptCtx = setSession(ROOT_CONTEXT, { sessionId: keptContact });
      const droppedCtx = setSession(ROOT_CONTEXT, { sessionId: droppedContact });

      const sKept = tracer.startSpan("kept-ok", undefined, keptCtx);
      sKept.end();

      const sDropOk = tracer.startSpan("dropped-ok", undefined, droppedCtx);
      sDropOk.end();

      const sDropErr = tracer.startSpan("dropped-error", undefined, droppedCtx);
      sDropErr.setStatus({ code: SpanStatusCode.ERROR, message: "boom" });
      sDropErr.end();

      expect(fullExporter.getFinishedSpans().map(s => s.name)).toEqual([
        "kept-ok",
        "dropped-ok",
        "dropped-error",
      ]);
      expect(sampledExporter.getFinishedSpans().map(s => s.name)).toEqual([
        "kept-ok",
        "dropped-error",
      ]);
      expect(sampledExporter.getFinishedSpans()[0].attributes[SAMPLE_BUCKET_ATTRIBUTE]).toBe(
        contactSampleBucket(keptContact),
      );
    } finally {
      await provider.shutdown();
    }
  });

  test("respects keepErrors=false and rate=0", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({
      spanProcessors: [
        new ContactFilteringSpanProcessor({
          delegate: new SimpleSpanProcessor(exporter),
          rate: 0,
          keepErrors: false,
        }),
      ],
    });
    const tracer = provider.getTracer("drop-all-test");

    try {
      const span = tracer.startSpan("err-span", undefined, ROOT_CONTEXT);
      span.setStatus({ code: SpanStatusCode.ERROR });
      span.end();

      expect(exporter.getFinishedSpans()).toHaveLength(0);
    } finally {
      await provider.shutdown();
    }
  });

  test("preserves multi-trace contact consistency when stampBucket=false and rejects out-of-range bucket attributes", async () => {
    const keptContact = findContactWithBucket(b => b < 100, "nostamp-kept");
    const droppedContact = findContactWithBucket(b => b >= 100, "nostamp-drop");

    const fullExporter = new InMemorySpanExporter();
    const sampledExporter = new InMemorySpanExporter();

    const provider = new BasicTracerProvider({
      spanProcessors: [
        new SimpleSpanProcessor(fullExporter),
        new ContactFilteringSpanProcessor({
          delegate: new SimpleSpanProcessor(sampledExporter),
          rate: 0.01,
          stampBucket: false,
          keepErrors: false,
        }),
      ],
    });
    const tracer = provider.getTracer("nostamp-test");

    try {
      const keptCtx = setSession(ROOT_CONTEXT, { sessionId: keptContact });
      const droppedCtx = setSession(ROOT_CONTEXT, { sessionId: droppedContact });

      for (let i = 0; i < 4; i += 1) {
        const sKeep = tracer.startSpan(`kept-${i}`, undefined, keptCtx);
        sKeep.end();
        const sDrop = tracer.startSpan(
          `dropped-${i}`,
          { attributes: { [SAMPLE_BUCKET_ATTRIBUTE]: -1 } },
          droppedCtx,
        );
        sDrop.end();
      }

      expect(fullExporter.getFinishedSpans()).toHaveLength(8);
      expect(sampledExporter.getFinishedSpans().map(s => s.name)).toEqual([
        "kept-0",
        "kept-1",
        "kept-2",
        "kept-3",
      ]);
      // stampBucket=false must not mutate fi.sample.bucket onto sibling spans
      for (const s of sampledExporter.getFinishedSpans()) {
        expect(s.attributes[SAMPLE_BUCKET_ATTRIBUTE]).toBeUndefined();
      }
    } finally {
      await provider.shutdown();
    }
  });

  test("recomputes bucket with custom salt even when a default fi.sample.bucket is already stamped", async () => {
    // contact-1: default bucket = 7527 (>= 7000), salt="prod" bucket = 6886 (< 7000)
    const sampledExporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({
      spanProcessors: [
        new SampleBucketSpanProcessor(),
        new ContactFilteringSpanProcessor({
          delegate: new SimpleSpanProcessor(sampledExporter),
          rate: 0.7,
          salt: "prod",
          keepErrors: false,
        }),
      ],
    });
    const tracer = provider.getTracer("custom-salt-test");

    try {
      const ctx = setSession(ROOT_CONTEXT, { sessionId: "contact-1" });
      const span = tracer.startSpan("salted-span", undefined, ctx);
      span.end();

      expect(sampledExporter.getFinishedSpans().map(s => s.name)).toEqual(["salted-span"]);
    } finally {
      await provider.shutdown();
    }
  });
});

describe("traces in which only the root names the contact", () => {
  const TRACES = 60;
  const expectedKept = Array.from({ length: TRACES }, (_, i) => `root-only-${i}`).filter(id => contactSampleBucket(id) < 5_000);
  const tracers: Record<string, (tracer: Tracer) => Tracer> = {
    "an OpenTelemetry tracer": tracer => tracer,
    // Its span wrapper does not show the attributes of the parent.
    "an FITracer": tracer => new FITracer({ tracer }) as unknown as Tracer,
  };
  const contactOn = ["when the root starts", "after the root started"] as const;

  /** root > child > grandchild, and a second grandchild whose parent has already ended. */
  function record(tracer: Tracer, when: (typeof contactOn)[number]) {
    for (let i = 0; i < TRACES; i += 1) {
      const contact = { [DEFAULT_CONTACT_ATTRIBUTE]: `root-only-${i}` };
      const root = tracer.startSpan("root", when === contactOn[0] ? { attributes: contact } : {}, ROOT_CONTEXT);
      if (when === contactOn[1]) root.setAttributes(contact);
      const inRoot = trace.setSpan(ROOT_CONTEXT, root);
      const child = tracer.startSpan("child", {}, inRoot);
      const inChild = trace.setSpan(inRoot, child);
      tracer.startSpan("grandchild", {}, inChild).end();
      child.end();
      tracer.startSpan("late grandchild", {}, inChild).end();
      root.end();
    }
  }
  function byTrace(spans: ReadableSpan[]): ReadableSpan[][] {
    const traces = new Map<string, ReadableSpan[]>();
    for (const span of spans) {
      const { traceId } = span.spanContext();
      traces.set(traceId, [...(traces.get(traceId) ?? []), span]);
    }
    return [...traces.values()];
  }

  describe.each(Object.keys(tracers))("with %s", name => {
    describe.each(contactOn)("and the contact set %s", when => {
      async function run(options: { processors?: SpanProcessor[]; sampler?: Sampler }) {
        const exporter = new InMemorySpanExporter();
        const provider = new BasicTracerProvider({
          sampler: options.sampler,
          spanProcessors: options.processors ?? [new SimpleSpanProcessor(exporter)],
        });
        record(tracers[name](provider.getTracer("root-contact")), when);
        const spans = [...exporter.getFinishedSpans()];
        await provider.shutdown();
        return spans;
      }

      test.each([{}, { stampBucket: false }, { fallbackToTraceId: false }, { salt: "prod" }])(
        "the filter keeps or drops whole traces: %j", async options => {
          const kept: ReadableSpan[] = [];
          const collect = { onStart() {}, onEnd: (span: ReadableSpan) => { kept.push(span); }, forceFlush: async () => {}, shutdown: async () => {} };
          await run({ processors: [new ContactFilteringSpanProcessor({ delegate: collect, rate: 0.5, ...options })] });
          const traces = byTrace(kept);
          expect(traces.every(spans => spans.length === 4)).toBe(true);
          const contacts = traces.map(spans => spans.find(span => span.name === "root")?.attributes[DEFAULT_CONTACT_ATTRIBUTE]);
          const expected = options.salt === undefined ? expectedKept
            : Array.from({ length: TRACES }, (_, i) => `root-only-${i}`).filter(id => contactSampleBucket(id, options.salt) < 5_000);
          expect(contacts.sort()).toEqual([...expected].sort());
        });

      test("the bucket processor gives every descendant the bucket of the contact", async () => {
        const spans: ReadableSpan[] = [];
        const collect = { onStart() {}, onEnd: (span: ReadableSpan) => { spans.push(span); }, forceFlush: async () => {}, shutdown: async () => {} };
        await run({ processors: [new SampleBucketSpanProcessor(), collect] });
        for (const traceSpans of byTrace(spans)) {
          const root = traceSpans.find(span => span.name === "root") as ReadableSpan;
          const bucket = contactSampleBucket(String(root.attributes[DEFAULT_CONTACT_ATTRIBUTE]));
          const buckets = traceSpans.filter(span => span !== root).map(span => span.attributes[SAMPLE_BUCKET_ATTRIBUTE]);
          expect(buckets).toEqual([bucket, bucket, bucket]);
          // A root that started before its contact was known keeps the bucket of the trace ID.
          expect(root.attributes[SAMPLE_BUCKET_ATTRIBUTE]).toBe(when === contactOn[0] ? bucket : contactSampleBucket(root.spanContext().traceId));
        }
      });

      test.each([true, false])("the sampler keeps or drops whole traces, fallbackToTraceId=%s", async fallbackToTraceId => {
        const traces = byTrace(await run({ sampler: new ContactSampler({ rate: 0.5, fallbackToTraceId }) }));
        expect(traces.every(spans => spans.length === 4)).toBe(true);
        if (when === contactOn[0]) expect(traces).toHaveLength(expectedKept.length);
      });

      test.each([0.5, 1])("the sampler gives a descendant the contact's bucket or none, rate %s", async rate => {
        for (const spans of byTrace(await run({ sampler: new ContactSampler({ rate }) }))) {
          const root = spans.find(span => span.name === "root") as ReadableSpan;
          const bucket = contactSampleBucket(String(root.attributes[DEFAULT_CONTACT_ATTRIBUTE]));
          // FITracer does not show the parent's attributes to a sampler.
          const expected = name === "an FITracer" ? undefined : bucket;
          expect(spans.filter(span => span !== root).map(span => span.attributes[SAMPLE_BUCKET_ATTRIBUTE])).toEqual([expected, expected, expected]);
        }
      });

      test.each([0.5, 1])("the filter behind a sampler of rate %s keeps or drops whole traces", async rate => {
        const kept: ReadableSpan[] = [];
        const collect = { onStart() {}, onEnd: (span: ReadableSpan) => { kept.push(span); }, forceFlush: async () => {}, shutdown: async () => {} };
        await run({ sampler: new ContactSampler({ rate }), processors: [new ContactFilteringSpanProcessor({ delegate: collect, rate: 0.5 })] });
        const traces = byTrace(kept);
        expect(traces.length).toBeGreaterThan(0);
        expect(traces.every(spans => spans.length === 4)).toBe(true);
        if (when === contactOn[0] || rate === 1) expect(traces).toHaveLength(expectedKept.length);
      });
    });
  });

  test("a child with a contact of its own is still judged by that contact", async () => {
    const kept = findContactWithBucket(b => b < 5_000);
    const dropped = findContactWithBucket(b => b >= 5_000);
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({
      spanProcessors: [new ContactFilteringSpanProcessor({ delegate: new SimpleSpanProcessor(exporter), rate: 0.5 })],
    });
    const tracer = provider.getTracer("own-contact");
    const root = tracer.startSpan("root", { attributes: { [DEFAULT_CONTACT_ATTRIBUTE]: kept } }, ROOT_CONTEXT);
    const inRoot = trace.setSpan(ROOT_CONTEXT, root);
    tracer.startSpan("other contact", { attributes: { [DEFAULT_CONTACT_ATTRIBUTE]: dropped } }, inRoot).end();
    tracer.startSpan("in a session", {}, setSession(inRoot, { sessionId: dropped })).end();
    tracer.startSpan("child", {}, inRoot).end();
    root.end();
    expect(exporter.getFinishedSpans().map(span => span.name)).toEqual(["child", "root"]);
    await provider.shutdown();
  });

  test("a span under a remote parent uses the trace ID, and nothing without the fallback", async () => {
    const remote = trace.setSpanContext(ROOT_CONTEXT, { traceId: "1".repeat(32), spanId: "2".repeat(16), traceFlags: 1, isRemote: true });
    for (const fallbackToTraceId of [true, false]) {
      const exporter = new InMemorySpanExporter();
      const provider = new BasicTracerProvider({
        spanProcessors: [new SampleBucketSpanProcessor({ fallbackToTraceId }), new SimpleSpanProcessor(exporter)],
      });
      provider.getTracer("remote").startSpan("server", {}, remote).end();
      expect(exporter.getFinishedSpans()[0].attributes[SAMPLE_BUCKET_ATTRIBUTE])
        .toBe(fallbackToTraceId ? contactSampleBucket("1".repeat(32)) : undefined);
      await provider.shutdown();
    }
  });

  test("filtered spans leave the filter's own list when they end", async () => {
    const filter = new ContactFilteringSpanProcessor({ delegate: new SimpleSpanProcessor(new InMemorySpanExporter()), rate: 0, stampBucket: false });
    const provider = new BasicTracerProvider({ spanProcessors: [filter] });
    const tracer = provider.getTracer("release");
    for (let i = 0; i < 100; i += 1) tracer.startSpan("filtered", {}, ROOT_CONTEXT).end();
    const open = tracer.startSpan("open", {}, ROOT_CONTEXT);
    expect((filter as unknown as { pendingBuckets: Map<string, number> }).pendingBuckets.size).toBe(1);
    open.end();
    await provider.shutdown();
  });
});
