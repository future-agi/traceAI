import { createHash } from "crypto";
import {
  Attributes,
  Context,
  Link,
  SpanKind,
  SpanStatusCode,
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
 * whose bucket is strictly below `Math.round(rate * 10_000)`.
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
    let bucket: number | undefined;
    if (contactId !== undefined) {
      bucket = contactSampleBucket(contactId, this.salt);
    } else if (this.fallbackToTraceId && traceId) {
      bucket = contactSampleBucket(traceId, this.salt);
    }

    let kept = false;
    if (this.threshold >= SAMPLE_BUCKET_MODULUS) {
      kept = true;
    } else if (this.threshold <= 0) {
      kept = false;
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
 */
export class SampleBucketSpanProcessor implements SpanProcessor {
  private readonly contactAttribute: string;
  private readonly salt: string;
  private readonly fallbackToTraceId: boolean;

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
    if (typeof existing === "number" && Number.isInteger(existing)) {
      return;
    }
    const contactId = extractContactId(parentContext, span.attributes, this.contactAttribute);
    if (contactId !== undefined) {
      span.setAttribute(SAMPLE_BUCKET_ATTRIBUTE, contactSampleBucket(contactId, this.salt));
    } else if (this.fallbackToTraceId) {
      const traceId = span.spanContext().traceId;
      if (traceId) {
        span.setAttribute(SAMPLE_BUCKET_ATTRIBUTE, contactSampleBucket(traceId, this.salt));
      }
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
 * exporters attached to the same TracerProvider.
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

  onStart(span: Span, parentContext: Context): void {
    if (this.stampBucket && span.isRecording()) {
      const existing = span.attributes?.[SAMPLE_BUCKET_ATTRIBUTE];
      if (!(typeof existing === "number" && Number.isInteger(existing))) {
        const contactId = extractContactId(parentContext, span.attributes, this.contactAttribute);
        if (contactId !== undefined) {
          span.setAttribute(SAMPLE_BUCKET_ATTRIBUTE, contactSampleBucket(contactId, this.salt));
        } else if (this.fallbackToTraceId) {
          const traceId = span.spanContext().traceId;
          if (traceId) {
            span.setAttribute(SAMPLE_BUCKET_ATTRIBUTE, contactSampleBucket(traceId, this.salt));
          }
        }
      }
    }
    this.delegate.onStart(span, parentContext);
  }

  private spanBucket(span: ReadableSpan): number | undefined {
    const attrs = span.attributes ?? {};
    const existing = attrs[SAMPLE_BUCKET_ATTRIBUTE];
    if (typeof existing === "number" && Number.isInteger(existing)) {
      return existing;
    }
    const fromAttrs = normalizeContactValue(attrs[this.contactAttribute]);
    if (fromAttrs !== undefined) {
      return contactSampleBucket(fromAttrs, this.salt);
    }
    if (this.fallbackToTraceId) {
      const traceId = span.spanContext().traceId;
      if (traceId) {
        return contactSampleBucket(traceId, this.salt);
      }
    }
    return undefined;
  }

  private shouldExport(span: ReadableSpan): boolean {
    if (this.keepErrors && span.status?.code === SpanStatusCode.ERROR) {
      return true;
    }
    if (this.threshold >= SAMPLE_BUCKET_MODULUS) {
      return true;
    }
    if (this.threshold <= 0) {
      return false;
    }
    const bucket = this.spanBucket(span);
    return bucket !== undefined && bucket < this.threshold;
  }

  onEnd(span: ReadableSpan): void {
    if (this.shouldExport(span)) {
      this.delegate.onEnd(span);
    }
  }

  shutdown(): Promise<void> {
    return this.delegate.shutdown();
  }

  forceFlush(): Promise<void> {
    return this.delegate.forceFlush();
  }
}
