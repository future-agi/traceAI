import { ExportResultCode, type ExportResult } from "@opentelemetry/core";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor, type ReadableSpan } from "@opentelemetry/sdk-trace-base";
import { withExportPrivacy } from "../otel";
import { registerSecret } from "../secrets";

// A registered secret spelled with one layer of JSON escapes reaches final export as the span
// name, an attribute key and an attribute value. Final emit reads them with the span's secret
// snapshot: each leaves as the placeholder, a second export of that result is the same, and an
// unregistered look-alike spelling is not changed.
test("an escaped registered secret is redacted in the span name, an attribute key and an attribute value at export", async () => {
  const secret = "FABLE/123", spelling = String.raw`FABLE\/123`, lookalike = String.raw`FABLE\/124`;
  registerSecret(secret);
  const memory = new InMemorySpanExporter();
  const exporter = withExportPrivacy(memory);
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  try {
    const span = provider.getTracer("escaped-export").startSpan(spelling);
    span.setAttributes({ [spelling]: "plain", note: spelling, other: lookalike });
    span.end();
    await provider.forceFlush();
    const first = memory.getFinishedSpans().at(-1)!;
    expect(first).toBeDefined();
    expect(first.name).toBe("<redacted>");
    expect(first.attributes["<redacted>"]).toBe("plain");
    expect(first.attributes.note).toBe("<redacted>");
    expect(first.attributes.other).toBe(lookalike);
    const shown = [first.name, ...Object.keys(first.attributes), ...Object.values(first.attributes).map(String)];
    expect(shown.filter(text => text.includes(spelling) || text.includes(secret))).toEqual([]);

    const done = await new Promise<ExportResult>(resolve => exporter.export([first], resolve));
    expect(done.code).toBe(ExportResultCode.SUCCESS);
    const second: ReadableSpan = memory.getFinishedSpans().at(-1)!;
    expect(second).not.toBe(first);
    expect(second.name).toBe(first.name);
    expect({ ...second.attributes }).toEqual({ ...first.attributes });
  } finally { await provider.shutdown(); }
});
