import { context, ROOT_CONTEXT } from "@opentelemetry/api";
import { ExportResult, ExportResultCode, suppressTracing } from "@opentelemetry/core";
import type { ReadableSpan, SpanExporter } from "@opentelemetry/sdk-trace-base";

/** Requests an OTLP exporter has open at a time by default. It refuses any further one. */
export const DEFAULT_PARALLEL_REQUESTS = 30;
/** What may wait for a free request. A span beyond either limit is dropped, with one warning. */
export const MAX_WAITING_SPANS = 10_000;
export const MAX_WAITING_CHARACTERS = 64 * 1024 * 1024;
/** Waiting spans go out together, up to this size, so a burst needs few further requests. */
const MAX_JOINED_SPANS = 32;
const MAX_JOINED_CHARACTERS = 4 * 1024 * 1024;
/**
 * After a request that failed only after this long, with none answered since it was sent, waiting spans
 * are held until another one is answered. They are dropped when all open requests end without an answer.
 */
const UNANSWERED_MS = 5_000;

type Done = (result: ExportResult) => void;
type Send = (spans: ReadableSpan[], done: Done) => void;
interface Waiting { spans: ReadableSpan[]; done: Done; size: number }

const failed = (message: string): ExportResult => ({ code: ExportResultCode.FAILED, error: new Error(message) });
const atLimit = (result: ExportResult): boolean =>
  result.code !== ExportResultCode.SUCCESS && result.error?.message === "Concurrent export limit reached";

/** The characters a waiting span keeps in memory, roughly: names and the text in attributes and events. */
function sizeOf(spans: ReadableSpan[]): number {
  let size = 0;
  const add = (attributes: Record<string, unknown> | undefined) => {
    for (const key in attributes) {
      const value = attributes[key];
      size += key.length + 8;
      if (typeof value === "string") size += value.length;
      else if (Array.isArray(value)) for (const item of value) size += typeof item === "string" ? item.length + 8 : 8;
    }
  };
  for (const span of spans) {
    size += span.name.length + 200;
    add(span.attributes);
    for (const event of span.events ?? []) { size += event.name.length; add(event.attributes); }
    for (const link of span.links ?? []) add(link.attributes);
  }
  return size;
}

/**
 * Sends each export at once while a request is free. Further ones wait, in order, and go out
 * a few together when a request ends. Nothing here reads or changes the content of a span.
 */
export class SendQueue {
  private readonly waiting: Waiting[] = [];
  private waitingSpans = 0;
  private waitingCharacters = 0;
  private open = 0;
  private lastAnswer = 0;
  private unanswered = false;
  private warned = false;
  private scheduled = false;
  private readonly watchers: Array<() => void> = [];

  constructor(private readonly send: Send, private limit = DEFAULT_PARALLEL_REQUESTS) {}

  export(spans: ReadableSpan[], done: Done): void {
    if (this.open < this.limit && this.waiting.length === 0) this.start({ spans, done, size: 0 });
    else this.wait({ spans, done, size: sizeOf(spans) });
  }

  /**
   * Resolves when nothing waits and no request is open. As long as an exporter has not shown a limit,
   * its open requests are not waited for: it might never report them.
   */
  idle(): Promise<void> {
    return this.isIdle() ? Promise.resolve() : new Promise(resolve => { this.watchers.push(resolve); });
  }
  private isIdle(): boolean { return this.waiting.length === 0 && (this.open === 0 || this.limit === Infinity); }

  private wait(item: Waiting, first = false): void {
    if (!first && (this.waitingSpans + item.spans.length > MAX_WAITING_SPANS || this.waitingCharacters + item.size > MAX_WAITING_CHARACTERS)) {
      this.warn("more spans end than the collector takes");
      item.done(failed("Span dropped: too many spans wait for the collector"));
      return;
    }
    if (first) this.waiting.unshift(item); else this.waiting.push(item);
    this.waitingSpans += item.spans.length;
    this.waitingCharacters += item.size;
  }

  private start(item: Waiting): void {
    this.open += 1;
    const startedAt = Date.now();
    let ended = false;
    const end = (result: ExportResult) => {
      if (ended) return;
      ended = true;
      this.open -= 1;
      if (atLimit(result) && this.open > 0) {
        // The exporter allows fewer requests than assumed: keep to its limit from here on.
        this.limit = this.open;
        this.wait({ ...item, size: item.size || sizeOf(item.spans) }, true);
        return;
      }
      this.judge(result, startedAt);
      try { item.done(result); } finally { this.next(); }
    };
    // An export must not be traced, and a waiting one must not keep the context it was made in.
    try { context.with(suppressTracing(ROOT_CONTEXT), () => this.send(item.spans, end)); }
    catch (error) { end({ code: ExportResultCode.FAILED, error: error instanceof Error ? error : new Error("Span export failed") }); }
  }

  private next(): void {
    if (this.unanswered && this.open === 0) this.giveUp();
    if (this.mayStart() && !this.scheduled) {
      // Preparing a request takes time. The application gets its turn between two of them.
      this.scheduled = true;
      setImmediate(() => {
        this.scheduled = false;
        if (this.mayStart()) this.start(this.take());
        this.next();
      });
    }
    if (this.isIdle()) for (const resolve of this.watchers.splice(0)) resolve();
  }

  private mayStart(): boolean { return this.waiting.length > 0 && this.open < this.limit && !this.unanswered; }

  /** The first waiting export, joined with those after it that fit into one request. */
  private take(): Waiting {
    let count = 0, spans = 0, size = 0;
    for (const item of this.waiting) {
      if (count > 0 && (spans + item.spans.length > MAX_JOINED_SPANS || size + item.size > MAX_JOINED_CHARACTERS)) break;
      count += 1; spans += item.spans.length; size += item.size;
    }
    const items = this.waiting.splice(0, count);
    this.waitingSpans -= spans;
    this.waitingCharacters -= size;
    if (items.length === 1) return items[0];
    return { spans: items.flatMap(item => item.spans), size, done: result => { for (const item of items) item.done(result); } };
  }

  private judge(result: ExportResult, startedAt: number): void {
    const now = Date.now();
    if (result.code === ExportResultCode.SUCCESS) { this.lastAnswer = now; this.unanswered = false; }
    else if (now - startedAt >= UNANSWERED_MS && startedAt >= this.lastAnswer) this.unanswered = true;
  }

  /** Not one timeout after another: the application may be waiting in a flush or at its end. */
  private giveUp(): void {
    this.unanswered = false;
    if (this.waiting.length === 0) return;
    this.warn("the collector does not answer");
    const items = this.waiting.splice(0);
    this.waitingSpans = 0;
    this.waitingCharacters = 0;
    for (const item of items) item.done(failed("Span dropped: the collector does not answer"));
  }

  private warn(reason: string): void {
    if (this.warned) return;
    this.warned = true;
    console.warn(`[@traceai/fi-core] Spans are dropped: ${reason}. This is printed once.`);
  }
}

const queued = new WeakSet<object>();
/** @internal Marks an exporter that has a queue of its own. */
export function markQueued(exporter: SpanExporter): void { queued.add(exporter); }

/**
 * Gives an OTLP exporter a queue for use with one request per span (`SimpleSpanProcessor`). Without it the
 * exporter refuses, and the span is lost, when too many requests are open. Exporters from
 * `createSpanExporter()` and `register()` already have one and are returned as they are.
 */
export function withSendQueue<T extends object>(exporter: T): T {
  if (queued.has(exporter)) return exporter;
  // The span types of the SDK's major versions differ; nothing here depends on the difference.
  const target = exporter as unknown as SpanExporter;
  // No limit is assumed for an exporter of the application: it applies once the exporter has refused a request.
  const queue = new SendQueue((spans, done) => target.export(spans, done), Infinity);
  const result: SpanExporter = {
    export: (spans, done) => queue.export(spans, done),
    forceFlush: async () => { await queue.idle(); await target.forceFlush?.(); },
    shutdown: async () => { await queue.idle(); await target.shutdown(); },
  };
  queued.add(result);
  return result as unknown as T;
}
