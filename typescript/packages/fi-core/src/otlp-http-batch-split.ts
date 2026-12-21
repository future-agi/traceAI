import { diag } from "@opentelemetry/api";
import { ExportResult, ExportResultCode } from "@opentelemetry/core";
import { JsonTraceSerializer } from "@opentelemetry/otlp-transformer";
import type { ReadableSpan } from "@opentelemetry/sdk-trace-base";

/** Collector body limit is 16 MiB after decompression; 15 MiB leaves headroom. */
export const DEFAULT_OTLP_HTTP_MAX_REQUEST_BYTES = 15 * 1024 * 1024;
export const OTLP_HTTP_MAX_REQUEST_BYTES_ENV = "FI_OTLP_HTTP_MAX_REQUEST_BYTES";
export const DEFAULT_MAX_SPLIT_DEPTH = 32;
export const OVERSIZE_WARNING_INTERVAL_MS = 60_000;

/**
 * Resolve the OTLP/HTTP request-size limit: explicit option, else
 * `FI_OTLP_HTTP_MAX_REQUEST_BYTES`, else 15 MiB.
 *
 * An invalid explicit value throws `RangeError` because the caller wrote it;
 * an invalid environment value logs a warning and falls back to 15 MiB so a
 * deployment typo does not stop tracing.
 */
export function resolveHttpMaxRequestBytes(
  explicit?: number,
  env: NodeJS.ProcessEnv = process.env,
): number {
  if (explicit !== undefined) {
    if (
      typeof explicit !== "number" ||
      !Number.isFinite(explicit) ||
      !Number.isInteger(explicit) ||
      explicit <= 0
    ) {
      throw new RangeError("maxRequestBytes must be a positive integer");
    }
    return explicit;
  }
  const raw = env[OTLP_HTTP_MAX_REQUEST_BYTES_ENV]?.trim();
  if (raw) {
    if (/^\d+$/.test(raw)) {
      const parsed = Number(raw);
      if (Number.isSafeInteger(parsed) && parsed > 0) {
        return parsed;
      }
    }
    diag.warn(`${OTLP_HTTP_MAX_REQUEST_BYTES_ENV} must be a positive integer; using 15 MiB`);
  }
  return DEFAULT_OTLP_HTTP_MAX_REQUEST_BYTES;
}

/** True when an export failure carries HTTP 413 Payload Too Large. */
export function isPayloadTooLargeError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const candidate = error as { code?: unknown; statusCode?: unknown; status?: unknown };
  return candidate.code === 413 || candidate.statusCode === 413 || candidate.status === 413;
}

export type SpanBatchSerializer = (spans: ReadableSpan[]) => Uint8Array | undefined;

export interface BatchSplitOptions {
  maxRequestBytes?: number;
  maxSplitDepth?: number;
  now?: () => number;
  serialize?: SpanBatchSerializer;
}

interface PendingChunk {
  spans: ReadableSpan[];
  depth: number;
}

/**
 * Resolve the serializer the OTLP/HTTP exporter uses, falling back to
 * `@opentelemetry/otlp-transformer`'s `JsonTraceSerializer`.
 */
export function resolveExporterSerializer(exporter: unknown): SpanBatchSerializer {
  const delegateSerializer = (exporter as { _delegate?: { _serializer?: { serializeRequest?: SpanBatchSerializer } } })
    ?._delegate?._serializer;
  if (delegateSerializer && typeof delegateSerializer.serializeRequest === "function") {
    return (spans: ReadableSpan[]) => delegateSerializer.serializeRequest!(spans);
  }
  return (spans: ReadableSpan[]) => JsonTraceSerializer.serializeRequest(spans);
}

/**
 * Byte-bounded and HTTP-413-splitting coordinator for OTLP/HTTP span exports.
 *
 * - A batch whose serialized body fits within `maxRequestBytes` is sent whole.
 * - A larger batch is split at span boundaries in span order into chunks that
 *   each fit; any single span exceeding `maxRequestBytes` is dropped with a
 *   rate-limited counts/sizes-only warning and counted in `oversizeSpansDropped`.
 * - If a collector still responds with HTTP 413 for a multi-span chunk (for
 *   example, a proxy or collector with a lower body cap), the chunk is split in
 *   half up to `maxSplitDepth` and retried in span order. A single span that
 *   receives HTTP 413 is dropped with a clear warning rather than retried.
 */
export class OtlpHttpBatchSplitter {
  readonly maxRequestBytes: number;
  private readonly maxSplitDepth: number;
  private readonly now: () => number;
  private readonly serialize: SpanBatchSerializer;
  private _oversizeSpansDropped = 0;
  private _dropWarnedAtMs: number | undefined = undefined;
  private _dropsUnreported = 0;

  constructor(options: BatchSplitOptions = {}) {
    this.maxRequestBytes = resolveHttpMaxRequestBytes(options.maxRequestBytes);
    const depth = options.maxSplitDepth ?? DEFAULT_MAX_SPLIT_DEPTH;
    if (!Number.isInteger(depth) || depth < 0) {
      throw new RangeError("maxSplitDepth must be a non-negative integer");
    }
    this.maxSplitDepth = depth;
    this.now = options.now ?? (() => Date.now());
    this.serialize = options.serialize ?? ((spans) => JsonTraceSerializer.serializeRequest(spans));
  }

  /** Spans dropped because a single span alone exceeded the request size limit or received HTTP 413. */
  get oversizeSpansDropped(): number {
    return this._oversizeSpansDropped;
  }

  private measure(spans: ReadableSpan[]): number | undefined {
    try {
      const encoded = this.serialize(spans);
      return encoded ? encoded.byteLength : undefined;
    } catch {
      return undefined;
    }
  }

  private recordOversizeDrops(
    oversizeSizes: number[],
    totalInBatch: number,
    reason: "configured_limit" | "collector_413",
  ): void {
    if (oversizeSizes.length === 0) return;
    this._oversizeSpansDropped += oversizeSizes.length;
    const at = this.now();
    const shouldReport =
      this._dropWarnedAtMs === undefined ||
      at - this._dropWarnedAtMs >= OVERSIZE_WARNING_INTERVAL_MS;
    if (!shouldReport) {
      this._dropsUnreported += oversizeSizes.length;
      return;
    }
    const unreported = this._dropsUnreported;
    this._dropsUnreported = 0;
    this._dropWarnedAtMs = at;

    let largest = 0;
    let totalBytes = 0;
    for (const size of oversizeSizes) {
      if (size > largest) largest = size;
      totalBytes += size;
    }

    // Counts and sizes only: span names, attributes, and content stay out of logs.
    if (reason === "collector_413") {
      diag.warn(
        `Dropped ${oversizeSizes.length} of ${totalInBatch} spans after collector rejected single-span OTLP/HTTP request with HTTP 413 ` +
          `(largest ${largest} bytes, ${totalBytes} bytes in total; ${unreported} more dropped since the last warning, logged at most once a minute). ` +
          `Reduce span payload size or raise the collector request body limit.`,
      );
      return;
    }

    diag.warn(
      `Dropped ${oversizeSizes.length} of ${totalInBatch} spans whose OTLP/HTTP request alone would exceed ${this.maxRequestBytes} bytes ` +
        `(largest ${largest} bytes, ${totalBytes} bytes in total; ${unreported} more dropped since the last warning, logged at most once a minute). ` +
        `Raise ${OTLP_HTTP_MAX_REQUEST_BYTES_ENV} or maxRequestBytes if the collector accepts larger requests.`,
    );
  }

  private sendOne(
    send: (batch: ReadableSpan[], cb: (result: ExportResult) => void) => void,
    batch: ReadableSpan[],
  ): Promise<ExportResult> {
    return new Promise((resolve) => {
      let settled = false;
      const done = (result: ExportResult) => {
        if (settled) return;
        settled = true;
        resolve(result);
      };
      try {
        send(batch, done);
      } catch (error) {
        done({
          code: ExportResultCode.FAILED,
          error: error instanceof Error ? error : new Error("OTLP/HTTP export failed"),
        });
      }
    });
  }

  async exportBatch(
    spans: ReadableSpan[],
    send: (batch: ReadableSpan[], cb: (result: ExportResult) => void) => void,
    isShutDown: () => boolean,
  ): Promise<ExportResult> {
    if (isShutDown()) {
      diag.warn("OTLP/HTTP exporter already shut down; the batch was not sent.");
      return { code: ExportResultCode.FAILED };
    }
    if (spans.length === 0) {
      return this.sendOne(send, spans);
    }

    const total = spans.length;
    const limit = this.maxRequestBytes;
    const batchSize = this.measure(spans);

    // Build initial queue of chunks to send in span order.
    const initialChunks: ReadableSpan[][] = [];
    let droppedAny = false;

    if (batchSize === undefined || batchSize <= limit) {
      initialChunks.push(spans);
    } else {
      const sizes: number[] = [];
      let measurementFailed = false;
      if (total === 1) {
        sizes.push(batchSize);
      } else {
        for (const span of spans) {
          const spanSize = this.measure([span]);
          if (spanSize === undefined) {
            measurementFailed = true;
            break;
          }
          sizes.push(spanSize);
        }
      }

      if (measurementFailed) {
        initialChunks.push(spans);
      } else {
        const kept: Array<{ span: ReadableSpan; size: number }> = [];
        const oversizeSizes: number[] = [];
        for (let i = 0; i < spans.length; i += 1) {
          const size = sizes[i];
          if (size > limit) {
            oversizeSizes.push(size);
          } else {
            kept.push({ span: spans[i], size });
          }
        }
        if (oversizeSizes.length > 0) {
          droppedAny = true;
          this.recordOversizeDrops(oversizeSizes, total, "configured_limit");
        }
        let current: ReadableSpan[] = [];
        let currentBytes = 0;
        for (const item of kept) {
          if (current.length > 0 && currentBytes + item.size > limit) {
            initialChunks.push(current);
            current = [];
            currentBytes = 0;
          }
          current.push(item.span);
          currentBytes += item.size;
        }
        if (current.length > 0) {
          initialChunks.push(current);
        }
      }
    }

    // LIFO stack reversed so chunks are sent in original span order.
    const pending: PendingChunk[] = [];
    for (let i = initialChunks.length - 1; i >= 0; i -= 1) {
      pending.push({ spans: initialChunks[i], depth: 0 });
    }

    let lastError: Error | undefined;
    let remainingSpans = initialChunks.reduce((acc, chunk) => acc + chunk.length, 0);

    while (pending.length > 0) {
      const next = pending.pop()!;
      const { spans: chunk, depth } = next;

      // Guard against non-empty split and re-verify serialized chunk size before sending.
      if (chunk.length > 1) {
        const chunkSize = this.measure(chunk);
        if (chunkSize !== undefined && chunkSize > limit && depth < this.maxSplitDepth) {
          const mid = Math.floor(chunk.length / 2);
          if (mid > 0 && mid < chunk.length) {
            pending.push({ spans: chunk.slice(mid), depth: depth + 1 });
            pending.push({ spans: chunk.slice(0, mid), depth: depth + 1 });
            continue;
          }
        }
      }

      if (isShutDown()) {
        diag.warn(
          `OTLP/HTTP export stopped at shutdown: ${remainingSpans} of ${total} spans were not sent.`,
        );
        return { code: ExportResultCode.FAILED };
      }

      const result = await this.sendOne(send, chunk);
      if (result.code === ExportResultCode.SUCCESS) {
        remainingSpans -= chunk.length;
        continue;
      }

      // Reactive 413 split: collector rejected this batch with Payload Too Large.
      if (isPayloadTooLargeError(result.error)) {
        if (chunk.length > 1 && depth < this.maxSplitDepth) {
          const mid = Math.floor(chunk.length / 2);
          if (mid > 0 && mid < chunk.length) {
            diag.warn(
              `OTLP/HTTP collector returned HTTP 413 for batch of ${chunk.length} spans; splitting into ${mid} and ${chunk.length - mid} spans (depth ${depth + 1}/${this.maxSplitDepth}).`,
            );
            pending.push({ spans: chunk.slice(mid), depth: depth + 1 });
            pending.push({ spans: chunk.slice(0, mid), depth: depth + 1 });
            continue;
          }
        }
        if (chunk.length === 1) {
          droppedAny = true;
          lastError = result.error;
          const singleSize = this.measure(chunk) ?? 0;
          this.recordOversizeDrops([singleSize], total, "collector_413");
          remainingSpans -= 1;
          continue;
        }
      }

      const unsentAfter = Math.max(0, remainingSpans - chunk.length);
      if (unsentAfter > 0) {
        diag.warn(
          `OTLP/HTTP export stopped after a request for ${chunk.length} spans failed: ${unsentAfter} more of ${total} spans were not sent.`,
        );
      }
      return { code: ExportResultCode.FAILED, error: result.error };
    }

    if (droppedAny) {
      return lastError
        ? { code: ExportResultCode.FAILED, error: lastError }
        : { code: ExportResultCode.FAILED };
    }
    return { code: ExportResultCode.SUCCESS };
  }
}
