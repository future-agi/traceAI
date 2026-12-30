import { context, ROOT_CONTEXT } from "@opentelemetry/api";
import { ExportResult, ExportResultCode, globalErrorHandler, suppressTracing } from "@opentelemetry/core";
import type { ReadableSpan, SpanExporter } from "@opentelemetry/sdk-trace-base";

/** Requests an OTLP exporter has open at a time by default. It refuses any further one. */
export const DEFAULT_PARALLEL_REQUESTS = 30;
/** What may wait for a free request. A span beyond either limit is dropped, with one warning. */
export const MAX_WAITING_SPANS = 10_000;
export const MAX_WAITING_CHARACTERS = 64 * 1024 * 1024;
/**
 * Waiting exports of one span whose processor is told the result when they end. It is told of any further one at
 * once that it is accepted: OpenTelemetry's SimpleSpanProcessor makes every flush wait for every export it has not
 * heard of, so many flushes and many waiting spans would fill the memory. A flush waits for them here instead.
 */
export const MAX_WAITING_UNREPORTED = 100;
/** Waiting spans go out together, up to this size, so a burst needs few further requests. */
const MAX_JOINED_SPANS = 32;
/** At most 3 MiB in UTF-8: a gRPC collector takes 4 MiB by default. */
const MAX_JOINED_CHARACTERS = 1024 * 1024;
/**
 * After a request that failed only after this long, with none answered since it was sent, waiting spans
 * are held until another one is answered. They are dropped when all open requests end without an answer.
 */
const UNANSWERED_MS = 5_000;
/** The same for exporters that give up earlier. The timeout is read as OpenTelemetry's OTLP exporters read it. */
function unansweredAfter(timeoutMillis: unknown): number {
  for (const value of [timeoutMillis, process.env.OTEL_EXPORTER_OTLP_TRACES_TIMEOUT?.trim(), process.env.OTEL_EXPORTER_OTLP_TIMEOUT?.trim()]) {
    const timeout = value === undefined || value === "" ? NaN : Number(value);
    if (Number.isFinite(timeout) && timeout > 0) return Math.min(UNANSWERED_MS, timeout * 0.8);
  }
  return UNANSWERED_MS;
}

type Done = (result: ExportResult) => void;
type Send = (spans: ReadableSpan[], done: Done) => void;
/**
 * One export. `number` counts the exports in the order they were accepted; 0 when nobody waits for it. `done` is
 * missing when the processor has its answer already.
 */
interface Item { spans: ReadableSpan[]; done?: Done; size: number; number: number }
/** A flush waits for the exports up to a number. It costs one entry, however many exports wait. */
interface Flush { upTo: number; ended: Promise<Error | undefined>; end: (error?: Error) => void; error?: Error }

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
  private readonly waiting: Item[] = [];
  private waitingSpans = 0;
  private waitingCharacters = 0;
  private open = 0;
  private lastAnswer = 0;
  private unanswered = false;
  private warned = false;
  private scheduled = false;
  private readonly watchers: Array<() => void> = [];
  /** The number of the newest export, and of the oldest that has not ended. */
  private newest = 0;
  private oldest = 1;
  /** Later exports than the oldest that have ended. */
  private readonly endedEarly = new Set<number>();
  /** In the order of `upTo`. */
  private readonly flushes: Flush[] = [];
  private batches = false;
  private readonly unansweredMs: number;

  constructor(private readonly send: Send, private limit = DEFAULT_PARALLEL_REQUESTS, timeoutMillis?: number) {
    this.unansweredMs = unansweredAfter(timeoutMillis);
  }

  /** For a batch processor: it waits for its own exports only, so it is always told the result when they end. */
  reportEveryResult(): void { this.batches = true; }

  export(spans: ReadableSpan[], done: Done): void {
    // An exporter without a known limit might never report an export, so nothing is kept for it.
    const item: Item = { spans, done, size: 0, number: this.limit === Infinity ? 0 : ++this.newest };
    // One that is sent now stays in the caller's context, as without a queue.
    if (this.open < this.limit && this.waiting.length === 0) { this.start([item], send => send()); return; }
    item.size = sizeOf(spans);
    if (this.waitingSpans + spans.length > MAX_WAITING_SPANS || this.waitingCharacters + item.size > MAX_WAITING_CHARACTERS) {
      this.warn("more spans end than the collector takes");
      this.finish([item], failed("Span dropped: too many spans wait for the collector"));
      return;
    }
    this.waiting.push(item);
    this.waitingSpans += spans.length;
    this.waitingCharacters += item.size;
    if (spans.length === 1 && !this.batches && this.waiting.length > MAX_WAITING_UNREPORTED) {
      item.done = undefined;
      done({ code: ExportResultCode.SUCCESS });
    }
  }

  /**
   * For forceFlush(): resolves when the exports accepted before the call have ended. Later ones are not
   * waited for, so it also returns while spans keep ending. The value is the error of one that failed after its
   * processor had been told that it is accepted; the processor knows the others.
   */
  flush(): Promise<Error | undefined> {
    if (this.oldest > this.newest) return Promise.resolve(undefined);
    const last = this.flushes[this.flushes.length - 1];
    if (last?.upTo === this.newest && last.error === undefined) return last.ended;
    let end!: Flush["end"];
    const ended = new Promise<Error | undefined>(resolve => { end = resolve; });
    this.flushes.push({ upTo: this.newest, ended, end });
    return ended;
  }

  /** The result of exports that were sent, or dropped, together. */
  private finish(items: Item[], result: ExportResult): void {
    const accepted = result.code === ExportResultCode.SUCCESS ? undefined : items.find(item => item.done === undefined);
    if (accepted) {
      const error = result.error ?? new Error("Span export failed");
      for (let i = this.flushes.length - 1; i >= 0 && this.flushes[i].upTo >= accepted.number; i -= 1) this.flushes[i].error ??= error;
      globalErrorHandler(error); // As the processor does it with a failed export.
    }
    for (const { number } of items) {
      if (number === this.oldest) do this.oldest += 1; while (this.endedEarly.delete(this.oldest));
      else if (number > 0) this.endedEarly.add(number);
    }
    let over = 0;
    while (over < this.flushes.length && this.flushes[over].upTo < this.oldest) over += 1;
    for (const flush of this.flushes.splice(0, over)) flush.end(flush.error);
    for (const item of items) item.done?.(result);
  }

  /**
   * For shutdown(): resolves when nothing waits and no request is open. As long as an exporter has not shown
   * a limit, its open requests are not waited for: it might never report them.
   */
  idle(): Promise<void> {
    return this.isIdle() ? Promise.resolve() : new Promise(resolve => { this.watchers.push(resolve); });
  }
  private isIdle(): boolean { return this.waiting.length === 0 && (this.open === 0 || this.limit === Infinity); }

  /** Exports that the exporter refused wait again, before the others. */
  private putBack(items: Item[]): void {
    for (const item of items) {
      item.size ||= sizeOf(item.spans);
      item.number ||= ++this.newest;
      this.waitingSpans += item.spans.length;
      this.waitingCharacters += item.size;
    }
    this.waiting.unshift(...items);
  }

  /** Exports that waited must not be traced, and must not keep the context they were made in. */
  private start(items: Item[], run: (send: () => void) => void = send => context.with(suppressTracing(ROOT_CONTEXT), send)): void {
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
        this.putBack(items);
        return;
      }
      this.judge(result, startedAt);
      try { this.finish(items, result); } finally { this.next(); }
    };
    try { run(() => this.send(items.length === 1 ? items[0].spans : items.flatMap(item => item.spans), end)); }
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

  /** The first waiting export, and those after it that fit into one request with it. */
  private take(): Item[] {
    let count = 0, spans = 0, size = 0;
    for (const item of this.waiting) {
      if (count > 0 && (spans + item.spans.length > MAX_JOINED_SPANS || size + item.size > MAX_JOINED_CHARACTERS)) break;
      count += 1; spans += item.spans.length; size += item.size;
    }
    this.waitingSpans -= spans;
    this.waitingCharacters -= size;
    return this.waiting.splice(0, count);
  }

  private judge(result: ExportResult, startedAt: number): void {
    const now = Date.now();
    if (result.code === ExportResultCode.SUCCESS) { this.lastAnswer = now; this.unanswered = false; }
    else if (now - startedAt >= this.unansweredMs && startedAt >= this.lastAnswer) this.unanswered = true;
  }

  /** Not one timeout after another: the application may be waiting in a flush or at its end. */
  private giveUp(): void {
    this.unanswered = false;
    if (this.waiting.length === 0) return;
    this.warn("the collector does not accept spans");
    this.waitingSpans = 0;
    this.waitingCharacters = 0;
    this.finish(this.waiting.splice(0), failed("Span dropped: the collector does not accept spans"));
  }

  private warn(reason: string): void {
    if (this.warned) return;
    this.warned = true;
    console.warn(`[@traceai/fi-core] Spans are dropped: ${reason}. This is printed once.`);
  }
}

const queues = new WeakMap<object, SendQueue>();
/** @internal Names the queue of an exporter, or of a processor or exporter that passes everything on to it. */
export function markQueued(owner: object, queue: SendQueue | undefined): void { if (queue) queues.set(owner, queue); }
/** @internal */
export function queueOf(owner: object): SendQueue | undefined { return queues.get(owner); }
/**
 * @internal forceFlush() of a processor in front of a queue. It is rejected for a span that was lost after the
 * processor had been told that it is accepted, as the processor does it for the others.
 */
export async function flushWithQueue(owner: object, flush: () => Promise<void>): Promise<void> {
  const lost = queueOf(owner)?.flush();
  await flush();
  const error = await lost;
  if (error) throw error;
}

/**
 * Gives an OTLP exporter a queue for use with one request per span (`SimpleSpanProcessor`). Without it the
 * exporter refuses, and the span is lost, when too many requests are open. Exporters from
 * `createSpanExporter()` and `register()` already have one and are returned as they are.
 */
export function withSendQueue<T extends object>(exporter: T): T {
  if (queues.has(exporter)) return exporter;
  // The span types of the SDK's major versions differ; nothing here depends on the difference.
  const target = exporter as unknown as SpanExporter;
  // No limit is assumed for an exporter of the application: it applies once the exporter has refused a request.
  const queue = new SendQueue((spans, done) => target.export(spans, done), Infinity);
  const result: SpanExporter = {
    export: (spans, done) => queue.export(spans, done),
    forceFlush: async () => { await queue.flush(); await target.forceFlush?.(); },
    shutdown: async () => { await queue.idle(); await target.shutdown(); },
  };
  markQueued(result, queue);
  return result as unknown as T;
}
