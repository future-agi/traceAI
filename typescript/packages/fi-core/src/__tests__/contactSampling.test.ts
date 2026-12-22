import { ROOT_CONTEXT, SpanStatusCode, trace } from "@opentelemetry/api";
import {
  BasicTracerProvider,
  InMemorySpanExporter,
  SimpleSpanProcessor,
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
