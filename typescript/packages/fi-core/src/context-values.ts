// Values of the active FI context (session, user, metadata, tags) for spans that other libraries start.
// The span stays as the library made it, because every processor and exporter of the application receives it.
// The values are added where the span enters an exporter of this package on its way to Future AGI, and only when
// no code of the application comes before it: such code may mask or drop spans, and it would not see the values.
import type { Attributes } from "@opentelemetry/api";
import { BatchSpanProcessor, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import type { SpanExporter, SpanProcessor } from "@opentelemetry/sdk-trace-base";
import { contextValues, exporterRoutes, processorRoutes } from "./runtime-metadata";

export function rememberContextValues(span: object, values: Attributes, mayCarry: (exporter: object) => boolean): void {
  contextValues.set(span, { values, mayCarry });
}
/** The values that were kept for `span`, whoever receives them. */
export function keptContextValues(span: object): Attributes | undefined {
  return contextValues.get(span)?.values;
}
/** @internal The values that `exporter` adds to `span`: none when application code comes before it. */
export function contextValuesFor(exporter: object, span: object): Attributes | undefined {
  const kept = contextValues.get(span);
  return kept?.mayCarry(exporter) ? kept.values : undefined;
}

/**
 * Called by the exporters of this package. `send` is the class's own `export`: a replaced one is application code.
 * Without `next` the exporter sends to Future AGI, else it passes its spans to `next`.
 */
export function rememberExporterRoute(exporter: SpanExporter, send: SpanExporter["export"], next?: SpanExporter): void {
  exporterRoutes.set(exporter, { send, next });
}
function leadsToFutureAgi(exporter: SpanExporter): boolean {
  const route = exporterRoutes.get(exporter);
  if (!route || exporter.export !== route.send) return false;
  return route.next === undefined || leadsToFutureAgi(route.next);
}

/**
 * @internal Called for processors of our packages that pass each span on as it is: to the processor or exporter
 * `next`, or nowhere when they only mark spans.
 */
export function rememberProcessorRoute(processor: SpanProcessor, next?: SpanProcessor | SpanExporter): void {
  processorRoutes.set(processor, { next });
}

function prototypesOf(value: object): object[] {
  const prototypes: object[] = [];
  for (let next = Object.getPrototypeOf(value); next && next !== Object.prototype; next = Object.getPrototypeOf(next)) prototypes.push(next);
  return prototypes;
}
const SDK_CLASSES = new Set([SimpleSpanProcessor, BatchSpanProcessor].map(({ prototype }) => [prototype, ...prototypesOf(prototype)].at(-1)));
const LIFECYCLE = new Set(["constructor", "forceFlush", "shutdown", "_shutdown", "onShutdown"]);
/**
 * The simple or batch processor of the SDK: from this package's copy, or by name from another installed copy.
 * A subclass or an instance that changes more than flush and shutdown is application code.
 */
function isSdkProcessor(processor: object): processor is { _exporter: SpanExporter } {
  if (!("_exporter" in processor && "_shutdownOnce" in processor)) return false;
  const levels = [processor, ...prototypesOf(processor)], base = levels.pop()!;
  if (!SDK_CLASSES.has(base) && !["SimpleSpanProcessor", "BatchSpanProcessorBase"].includes(base.constructor.name)) return false;
  return levels.every(level => Object.getOwnPropertyNames(level).every(key => LIFECYCLE.has(key) || !(key in base || key === "onEnding")));
}

/** The exporter behind a processor, null when it has none, undefined when application code comes before it. */
function exporterBehind(processor: SpanProcessor): SpanExporter | null | undefined {
  const route = processorRoutes.get(processor);
  if (!route) return isSdkProcessor(processor) ? processor._exporter : undefined;
  return route.next && "onEnd" in route.next ? exporterBehind(route.next) : route.next ?? null;
}

/** Whether `exporter` leads to Future AGI from a provider with these processors, and none of them is application code. */
export function carriesContextValues(exporter: object, processors: readonly SpanProcessor[]): boolean {
  try {
    const exporters: unknown[] = processors.map(exporterBehind);
    return !exporters.includes(undefined) && exporters.includes(exporter) && leadsToFutureAgi(exporter as SpanExporter);
  } catch {
    return false; // An unusual processor object is application code.
  }
}
