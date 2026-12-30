// A library starts a span on the agent's provider with the plain tracer. Prints what the collector received.
import http from "node:http";
import type { AddressInfo } from "node:net";
import { ROOT_CONTEXT } from "@opentelemetry/api";
import type { SpanExporter } from "@opentelemetry/sdk-trace-base";
import { createSpanExporter, setSession, setUser } from "@traceai/fi-core";
import { forceFlush, init } from "../../src";

async function main(): Promise<void> {
  let body = "";
  const server = http.createServer((request, response) => {
    request.on("data", chunk => { body += chunk; });
    request.on("end", () => response.end("{}"));
  });
  await new Promise<void>(done => server.listen(0, "127.0.0.1", done));
  process.env.FI_BASE_URL = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  let exporter: SpanExporter | undefined;
  if (process.env.APP_EXPORTER) exporter = createSpanExporter();
  if (process.env.APP_EXPORTER === "wrapped") {
    const inner = exporter!;
    exporter = { export: (spans, done) => inner.export(spans.filter(span => !("user.id" in span.attributes)), done), shutdown: () => inner.shutdown() };
  }
  const provider = init(exporter ? { exporter } : {})!;
  const active = setUser(setSession(ROOT_CONTEXT, { sessionId: "session-7" }), { userId: "user-7" });
  provider.getTracer("library").startSpan("library-span", {}, active).end();
  await forceFlush();
  const [span] = JSON.parse(body).resourceSpans[0].scopeSpans[0].spans;
  console.log(JSON.stringify(Object.fromEntries(span.attributes.map((item: any) => [item.key, item.value.stringValue]))));
  process.exit(0);
}
void main();
