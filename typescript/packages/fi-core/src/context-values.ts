// Values of the active FI context (session, user, metadata, tags) for spans that other libraries start.
// The span stays as the library made it, because every processor and exporter of the application receives it.
// The values are added where the span enters an exporter of this package on its way to Future AGI, and only when
// every other processor and exporter on the provider is a standard one of OpenTelemetry or one of this package:
// other code may mask or drop spans, and it would not see the values.
import type { Attributes } from "@opentelemetry/api";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { BatchSpanProcessor, ConsoleSpanExporter, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import type { SpanExporter, SpanProcessor } from "@opentelemetry/sdk-trace-base";
import { contextValues, exporterRoutes, processorRoutes, type ExporterRoute } from "./runtime-metadata";

export function rememberContextValues(span: object, values: Attributes, mayCarry: (exporter: object) => boolean): void {
  contextValues.set(span, { values, mayCarry });
}
/** The values that were kept for `span`, whoever receives them. */
export function keptContextValues(span: object): Attributes | undefined {
  return contextValues.get(span)?.values;
}
/** @internal The values that `exporter` adds to `span`: none when other code may stand in between. */
export function contextValuesFor(exporter: object, span: object): Attributes | undefined {
  const kept = contextValues.get(span);
  return kept?.mayCarry(exporter) ? kept.values : undefined;
}

/** Called by the exporters of this package. */
export function rememberExporterRoute(exporter: SpanExporter, route: ExporterRoute): void {
  exporterRoutes.set(exporter, route);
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
const STANDARD_BASES = new Set([SimpleSpanProcessor, BatchSpanProcessor, OTLPTraceExporter, InMemorySpanExporter, ConsoleSpanExporter]
  .map(({ prototype }) => [prototype, ...prototypesOf(prototype)].at(-1)));
/** The same base classes in another installed copy: their names, each with a member that it always has. */
const STANDARD_NAMES = new Map([["SimpleSpanProcessor", "_shutdownOnce"], ["BatchSpanProcessorBase", "_shutdownOnce"],
  ["OTLPExporterBase", "_delegate"], ["InMemorySpanExporter", "_finishedSpans"], ["ConsoleSpanExporter", "_exportInfo"]]);
const LIFECYCLE = new Set(["constructor", "forceFlush", "shutdown", "_shutdown", "onShutdown"]);
/** A standard processor or exporter. A subclass or an instance that changes more than flush and shutdown is not one. */
function isStandard(part: object): boolean {
  const levels = [part, ...prototypesOf(part)], base = levels.pop()!;
  if (!STANDARD_BASES.has(base)) {
    const member = STANDARD_NAMES.get(base.constructor.name);
    if (member === undefined || !(member in part)) return false;
  }
  return levels.every(level => Object.getOwnPropertyNames(level).every(key => LIFECYCLE.has(key) || !(key in base || key === "onEnding")));
}

/** The route of an exporter of this package, unless its `export` was replaced. */
function routeOf(exporter: SpanExporter): ExporterRoute | undefined {
  const route = exporterRoutes.get(exporter);
  return route && exporter.export === route.send ? route : undefined;
}
function leadsToFutureAgi(exporter: SpanExporter): boolean {
  const route = routeOf(exporter);
  return route !== undefined && (route.next ? leadsToFutureAgi(route.next) : route.futureAgi === true);
}
/** Neither changes the span that the other exporters get too, nor shows it to other code. */
function leavesSpanAlone(exporter: SpanExporter): boolean {
  return exporterRoutes.has(exporter) ? routeOf(exporter)?.transforms === false : isStandard(exporter);
}

/** The exporter behind a processor, null when it has none, undefined when the processor is not a known one. */
function exporterBehind(processor: SpanProcessor): SpanExporter | null | undefined {
  const route = processorRoutes.get(processor);
  if (!route) return isStandard(processor) ? (processor as unknown as { _exporter: SpanExporter })._exporter : undefined;
  return route.next && "onEnd" in route.next ? exporterBehind(route.next) : route.next ?? null;
}

/** Whether `exporter` leads to Future AGI from a provider with these processors, and no other code gets the span. */
export function carriesContextValues(exporter: object, processors: readonly SpanProcessor[]): boolean {
  try {
    const exporters = processors.map(exporterBehind);
    return exporters.some(item => item === exporter && leadsToFutureAgi(item as SpanExporter))
      && exporters.every(item => item === null || item !== undefined && (leadsToFutureAgi(item) || leavesSpanAlone(item)));
  } catch {
    return false; // An unusual object is not a known one.
  }
}
