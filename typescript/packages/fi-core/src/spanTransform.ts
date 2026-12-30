import { ExportResult, ExportResultCode } from "@opentelemetry/core";
import { ReadableSpan, SpanExporter } from "@opentelemetry/sdk-trace-base";
import { contextValuesFor, rememberExporterRoute } from "./context-values";
import { rememberContextGrouping } from "./export-privacy";

/** Return an export view; never mutate the SDK's ReadableSpan or its attributes. */
export type SpanTransform = (span: ReadableSpan) => ReadableSpan;

/** Compose a normalization/privacy boundary with any standard OTel exporter. */
export class TransformingSpanExporter implements SpanExporter {
  constructor(
    private readonly exporter: SpanExporter,
    private readonly transform: SpanTransform,
  ) {
    rememberExporterRoute(this, { send: TransformingSpanExporter.prototype.export, next: exporter, transforms: true });
  }

  /** The transform sees the context values that Future AGI gets, so it decides about them too. */
  private transformed(span: ReadableSpan): ReadableSpan {
    const { transform } = this, values = contextValuesFor(this, span);
    if (!values) return transform(span);
    const copy = transform(spanWithAttributes(span, { ...values, ...span.attributes }));
    rememberContextGrouping(copy, Object.keys(values).filter(key => !(key in span.attributes)));
    return copy;
  }

  export(spans: ReadableSpan[], callback: (result: ExportResult) => void): void {
    let transformed: ReadableSpan[];
    try {
      transformed = spans.map(span => this.transformed(span));
    } catch {
      // A failed privacy transform must not fall back to the original payload.
      callback({ code: ExportResultCode.FAILED, error: new Error("Span transformation failed") });
      return;
    }
    this.exporter.export(transformed, callback);
  }

  forceFlush(): Promise<void> {
    return this.exporter.forceFlush?.() ?? Promise.resolve();
  }

  shutdown(): Promise<void> {
    return this.exporter.shutdown();
  }
}

/** Return a plain non-Proxy ReadableSpan view with replaced attributes. */
export function spanWithAttributes(
  span: ReadableSpan,
  attributes: ReadableSpan["attributes"],
): ReadableSpan {
  // Always return a plain data-property copy (never a Proxy) so export-privacy's
  // proxy-rejecting descriptor inspection preserves resource and span fields,
  // while keeping spanContext bound to the original span without mutating it.
  return {
    name: span.name, kind: span.kind, spanContext: () => span.spanContext(),
    parentSpanContext: span.parentSpanContext, startTime: span.startTime,
    endTime: span.endTime, status: span.status, attributes, links: span.links,
    events: span.events, duration: span.duration, ended: span.ended,
    resource: span.resource, instrumentationScope: span.instrumentationScope,
    droppedAttributesCount: span.droppedAttributesCount,
    droppedEventsCount: span.droppedEventsCount, droppedLinksCount: span.droppedLinksCount,
  };
}
