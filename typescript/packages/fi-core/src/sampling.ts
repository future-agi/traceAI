import { createHash } from "crypto";
import {
  Attributes,
  Context,
  Link,
  SpanContext,
  SpanKind,
  SpanStatusCode,
  TraceFlags,
  isSpanContextValid,
  trace,
} from "@opentelemetry/api";
import {
  ParentBasedSampler,
  ReadableSpan,
  Sampler,
  SamplingDecision,
  SamplingResult,
  Span,
  SpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import { getAttributesFromContext } from "./trace/contextAttributes";

export const SAMPLE_BUCKET_ATTRIBUTE = "fi.sample.bucket";
export const SAMPLE_BUCKET_MODULUS = 10_000;
export const DEFAULT_CONTACT_ATTRIBUTE = "session.id";

// 2^32 mod 10_000 = 4294967296 mod 10_000 = 7296 (avoids BigInt for ES2017 target compatibility)
const POW32_MOD_BUCKET = 7296;
const MAX_PENDING_BUCKETS = 65_536;

function isValidBucket(value: unknown): value is number {
  return (
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= 0 &&
    value < SAMPLE_BUCKET_MODULUS
  );
}

function validateRate(rate: number): number {
  if (typeof rate !== "number" || !Number.isFinite(rate) || rate < 0 || rate > 1) {
    throw new RangeError("rate must be a finite number between 0.0 and 1.0");
  }
  return rate;
}

function rateThreshold(rate: number): number {
  if (rate <= 0) {
    return 0;
  }
  if (rate >= 1) {
    return SAMPLE_BUCKET_MODULUS;
  }
  return Math.round(rate * SAMPLE_BUCKET_MODULUS);
}

/**
 * Return a deterministic integer bucket in [0, 9999] for a contact identifier.
 * Matches Python `contact_sample_bucket`: `int.from_bytes(sha256(payload)[:8], "big") % 10_000`.
 */
export function contactSampleBucket(contactId: string, salt = ""): number {
  const payload = salt ? `${salt}:${contactId}` : String(contactId);
  const digest = createHash("sha256").update(payload, "utf8").digest();
  const hi = digest.readUInt32BE(0);
  const lo = digest.readUInt32BE(4);
  return ((hi % SAMPLE_BUCKET_MODULUS) * POW32_MOD_BUCKET + (lo % SAMPLE_BUCKET_MODULUS)) % SAMPLE_BUCKET_MODULUS;
}

function normalizeContactValue(value: unknown): string | undefined {
  if (value === undefined || value === null) {
    return undefined;
  }
  const text = String(value).trim();
  return text.length > 0 ? text : undefined;
}

function extractContactId(
  parentContext: Context | undefined,
  attributes: Attributes | undefined,
  contactAttribute: string,
): string | undefined {
  if (attributes && contactAttribute in attributes) {
    const fromAttrs = normalizeContactValue(attributes[contactAttribute]);
    if (fromAttrs !== undefined) {
      return fromAttrs;
    }
  }
  if (parentContext) {
    const ctxAttrs = getAttributesFromContext(parentContext);
    if (contactAttribute in ctxAttrs) {
      const fromCtx = normalizeContactValue(ctxAttrs[contactAttribute]);
      if (fromCtx !== undefined) {
        return fromCtx;
      }
    }
  }
  return undefined;
}

interface StartedSpan {
  span: Span;
  bucket: number | undefined;
}

/**
 * The spans a processor saw start, found again as the local parent of later spans. The key is
 * the context object that children receive: FITracer's span wrapper hides the attributes but
 * returns the same object. A remote parent is never found. Entries are released with their span.
 */
class StartedSpans {
  private readonly spans = new WeakMap<SpanContext, StartedSpan>();

  add(span: Span, bucket: number | undefined): void {
    this.spans.set(span.spanContext(), { span, bucket });
  }

  parentIn(parentContext: Context): StartedSpan | undefined {
    const parent = trace.getSpanContext(parentContext);
    return parent && this.spans.get(parent);
  }
}

/**
 * Bucket of the contact that the span names, in its attributes, its context or on its local
 * parent; else the bucket of that parent; else the bucket of the trace ID.
 */
function resolveBucket(
  span: Span,
  parentContext: Context,
  parent: StartedSpan | undefined,
  options: { contactAttribute: string; salt: string; fallbackToTraceId: boolean },
): number | undefined {
  const contactId =
    extractContactId(parentContext, span.attributes, options.contactAttribute) ??
    normalizeContactValue(parent?.span.attributes?.[options.contactAttribute]);
  if (contactId !== undefined) {
    return contactSampleBucket(contactId, options.salt);
  }
  if (parent?.bucket !== undefined) {
    return parent.bucket;
  }
  const { traceId } = span.spanContext();
  return options.fallbackToTraceId && traceId ? contactSampleBucket(traceId, options.salt) : undefined;
}

export interface ContactSamplerOptions {
  /** Sampling rate in [0.0, 1.0], configurable down to 0.0001 (0.01%). */
  rate: number;
  /** Context/span attribute carrying the contact identifier. Defaults to "session.id". */
  contactAttribute?: string;
  /** Optional salt mixed into the SHA-256 hash before bucketing. */
  salt?: string;
  /** Fall back to hashing traceId when no contact identifier is present. Defaults to true. */
  fallbackToTraceId?: boolean;
  /** Stamp `fi.sample.bucket` on kept spans. Defaults to true. */
  stampBucket?: boolean;
}

/**
 * Head sampler that makes a consistent keep/drop decision per contact/session.
 *
 * Resolves `contactAttribute` (default `"session.id"`) from the span start attributes
 * or active OpenTelemetry context, hashes it into `0..9999`, and keeps every trace
 * whose bucket is strictly below `Math.round(rate * 10_000)`. A span that names no contact
 * follows the decision of its local parent, so a trace is kept or dropped as a whole.
 */
export class ContactSampler implements Sampler {
  readonly rate: number;
  readonly contactAttribute: string;
  private readonly threshold: number;
  private readonly salt: string;
  private readonly fallbackToTraceId: boolean;
  private readonly stampBucket: boolean;

  constructor(options: ContactSamplerOptions) {
    this.rate = validateRate(options.rate);
    this.threshold = rateThreshold(this.rate);
    this.contactAttribute = options.contactAttribute ?? DEFAULT_CONTACT_ATTRIBUTE;
    this.salt = options.salt ?? "";
    this.fallbackToTraceId = options.fallbackToTraceId ?? true;
    this.stampBucket = options.stampBucket ?? true;
  }

  shouldSample(
    context: Context,
    traceId: string,
    _spanName: string,
    _spanKind: SpanKind,
    attributes: Attributes,
    _links: Link[],
  ): SamplingResult {
    const parentSpanCtx = trace.getSpanContext(context);
    const traceState = parentSpanCtx?.traceState;

    const contactId = extractContactId(context, attributes, this.contactAttribute);
    // The parent's contact is not enough here: it may have been set after the parent was sampled.
    const parentDecides =
      contactId === undefined && parentSpanCtx !== undefined && isSpanContextValid(parentSpanCtx) && !parentSpanCtx.isRemote;
    let bucket: number | undefined;
    if (contactId !== undefined) {
      bucket = contactSampleBucket(contactId, this.salt);
    } else if (parentDecides) {
      // Without a readable parent (FITracer's wrapper hides the attributes) the span gets no
      // bucket: one of the trace ID would contradict the parent's for a filter behind this.
      const parent = (trace.getSpan(context) as { attributes?: Attributes } | undefined)?.attributes;
      const parentContact = normalizeContactValue(parent?.[this.contactAttribute]);
      const parentBucket = parentContact === undefined ? parent?.[SAMPLE_BUCKET_ATTRIBUTE] : contactSampleBucket(parentContact, this.salt);
      bucket = isValidBucket(parentBucket) ? parentBucket : undefined;
    } else if (this.fallbackToTraceId && traceId) {
      bucket = contactSampleBucket(traceId, this.salt);
    }

    let kept = false;
    if (this.threshold >= SAMPLE_BUCKET_MODULUS) {
      kept = true;
    } else if (this.threshold <= 0) {
      kept = false;
    } else if (parentDecides) {
      kept = (parentSpanCtx.traceFlags & TraceFlags.SAMPLED) !== 0;
    } else if (bucket !== undefined) {
      kept = bucket < this.threshold;
    }

    if (!kept) {
      return {
        decision: SamplingDecision.NOT_RECORD,
        traceState,
      };
    }

    const resultAttributes: Attributes | undefined =
      this.stampBucket && bucket !== undefined
        ? { [SAMPLE_BUCKET_ATTRIBUTE]: bucket }
        : undefined;

    return {
      decision: SamplingDecision.RECORD_AND_SAMPLED,
      attributes: resultAttributes,
      traceState,
    };
  }

  toString(): string {
    return `ContactSampler{rate=${this.rate},contactAttribute=${this.contactAttribute}}`;
  }
}

/**
 * Create a ParentBasedSampler backed by ContactSampler so child spans follow their parent decision.
 */
export function parentBasedContactSampler(options: ContactSamplerOptions): ParentBasedSampler {
  return new ParentBasedSampler({
    root: new ContactSampler(options),
  });
}

export interface SampleBucketSpanProcessorOptions {
  /** Context/span attribute carrying the contact identifier. Defaults to "session.id". */
  contactAttribute?: string;
  /** Optional salt mixed into the SHA-256 hash before bucketing. */
  salt?: string;
  /** Fall back to hashing traceId when no contact identifier is present. Defaults to true. */
  fallbackToTraceId?: boolean;
}

/**
 * Stamps `fi.sample.bucket` on every recording span on start so an external OTel Collector
 * can apply `numeric_attribute` tail-sampling policies consistently across all traces of a contact.
 * A span that names no contact takes the contact or the bucket of its local parent.
 */
export class SampleBucketSpanProcessor implements SpanProcessor {
  private readonly contactAttribute: string;
  private readonly salt: string;
  private readonly fallbackToTraceId: boolean;
  private readonly started = new StartedSpans();

  constructor(options: SampleBucketSpanProcessorOptions = {}) {
    this.contactAttribute = options.contactAttribute ?? DEFAULT_CONTACT_ATTRIBUTE;
    this.salt = options.salt ?? "";
    this.fallbackToTraceId = options.fallbackToTraceId ?? true;
  }

  onStart(span: Span, parentContext: Context): void {
    if (!span.isRecording()) {
      return;
    }
    const existing = span.attributes?.[SAMPLE_BUCKET_ATTRIBUTE];
    if (isValidBucket(existing)) {
      this.started.add(span, existing);
      return;
    }
    const bucket = resolveBucket(span, parentContext, this.started.parentIn(parentContext), {
      contactAttribute: this.contactAttribute,
      salt: this.salt,
      fallbackToTraceId: this.fallbackToTraceId,
    });
    this.started.add(span, bucket);
    if (bucket !== undefined) {
      span.setAttribute(SAMPLE_BUCKET_ATTRIBUTE, bucket);
    }
  }

  onEnd(_span: ReadableSpan): void {
    // no-op
  }

  shutdown(): Promise<void> {
    return Promise.resolve();
  }

  forceFlush(): Promise<void> {
    return Promise.resolve();
  }
}

export interface ContactFilteringSpanProcessorOptions extends ContactSamplerOptions {
  /** Destination SpanProcessor to forward kept spans to. */
  delegate: SpanProcessor;
  /** Always export spans with SpanStatusCode.ERROR regardless of bucket. Defaults to true. */
  keepErrors?: boolean;
}

/**
 * Filters spans for a single destination exporter by contact bucket without affecting sibling
 * exporters attached to the same TracerProvider. A span that names no contact takes the contact
 * or the bucket of its local parent, so a trace is kept or dropped as a whole.
 */
export class ContactFilteringSpanProcessor implements SpanProcessor {
  private readonly delegate: SpanProcessor;
  private readonly rate: number;
  private readonly threshold: number;
  private readonly contactAttribute: string;
  private readonly salt: string;
  private readonly keepErrors: boolean;
  private readonly fallbackToTraceId: boolean;
  private readonly stampBucket: boolean;
  private readonly pendingBuckets = new Map<string, number>();
  private readonly started = new StartedSpans();

  constructor(options: ContactFilteringSpanProcessorOptions) {
    this.delegate = options.delegate;
    this.rate = validateRate(options.rate);
    this.threshold = rateThreshold(this.rate);
    this.contactAttribute = options.contactAttribute ?? DEFAULT_CONTACT_ATTRIBUTE;
    this.salt = options.salt ?? "";
    this.keepErrors = options.keepErrors ?? true;
    this.fallbackToTraceId = options.fallbackToTraceId ?? true;
    this.stampBucket = options.stampBucket ?? true;
  }

  private spanKey(span: Span | ReadableSpan): string | undefined {
    const ctx = span.spanContext();
    if (!ctx || !ctx.traceId || !ctx.spanId) {
      return undefined;
    }
    return `${ctx.traceId}:${ctx.spanId}`;
  }

  private rememberBucket(span: Span, bucket: number): void {
    const key = this.spanKey(span);
    if (!key) {
      return;
    }
    if (this.pendingBuckets.size >= MAX_PENDING_BUCKETS && !this.pendingBuckets.has(key)) {
      const oldestKey = this.pendingBuckets.keys().next().value;
      if (oldestKey !== undefined) {
        this.pendingBuckets.delete(oldestKey);
      }
    }
    this.pendingBuckets.set(key, bucket);
  }

  private usesDefaultBucketSpec(): boolean {
    return this.salt === "" && this.contactAttribute === DEFAULT_CONTACT_ATTRIBUTE;
  }

  onStart(span: Span, parentContext: Context): void {
    if (span.isRecording()) {
      const bucket = resolveBucket(span, parentContext, this.started.parentIn(parentContext), {
        contactAttribute: this.contactAttribute,
        salt: this.salt,
        fallbackToTraceId: this.fallbackToTraceId,
      });
      const stamped = span.attributes?.[SAMPLE_BUCKET_ATTRIBUTE];
      const usesStamp = this.stampBucket && this.usesDefaultBucketSpec();
      // Children follow the bucket this span is judged by, which can be one stamped before.
      this.started.add(span, usesStamp && isValidBucket(stamped) ? stamped : bucket);

      if (bucket !== undefined) {
        if (!usesStamp) {
          this.rememberBucket(span, bucket);
        }
        if (this.stampBucket && !isValidBucket(stamped)) {
          span.setAttribute(SAMPLE_BUCKET_ATTRIBUTE, bucket);
        }
      }
    }
    this.delegate.onStart(span, parentContext);
  }

  private spanBucket(span: ReadableSpan, cachedBucket: number | undefined): number | undefined {
    const attrs = span.attributes ?? {};
    const fromAttrs = normalizeContactValue(attrs[this.contactAttribute]);
    if (fromAttrs !== undefined) {
      return contactSampleBucket(fromAttrs, this.salt);
    }
    if (cachedBucket !== undefined) {
      return cachedBucket;
    }
    if (this.usesDefaultBucketSpec()) {
      const existing = attrs[SAMPLE_BUCKET_ATTRIBUTE];
      if (isValidBucket(existing)) {
        return existing;
      }
    }
    if (this.fallbackToTraceId) {
      const traceId = span.spanContext().traceId;
      if (traceId) {
        return contactSampleBucket(traceId, this.salt);
      }
    }
    return undefined;
  }

  private shouldExport(span: ReadableSpan, cachedBucket: number | undefined): boolean {
    if (this.keepErrors && span.status?.code === SpanStatusCode.ERROR) {
      return true;
    }
    if (this.threshold >= SAMPLE_BUCKET_MODULUS) {
      return true;
    }
    if (this.threshold <= 0) {
      return false;
    }
    const bucket = this.spanBucket(span, cachedBucket);
    return bucket !== undefined && bucket < this.threshold;
  }

  onEnd(span: ReadableSpan): void {
    const key = this.spanKey(span);
    let cachedBucket: number | undefined;
    if (key !== undefined) {
      cachedBucket = this.pendingBuckets.get(key);
      if (cachedBucket !== undefined) {
        this.pendingBuckets.delete(key);
      }
    }
    if (this.shouldExport(span, cachedBucket)) {
      this.delegate.onEnd(span);
    }
  }

  shutdown(): Promise<void> {
    this.pendingBuckets.clear();
    return this.delegate.shutdown();
  }

  forceFlush(): Promise<void> {
    return this.delegate.forceFlush();
  }
}
