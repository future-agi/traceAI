import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, test } from "@jest/globals";
import { diag, DiagLogLevel, type Tracer } from "@opentelemetry/api";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { FITracer } from "../index";
import { ProjectType } from "../fi_types";
import { register } from "../otel";
import { scrubAttribute } from "../privacy-runtime";
import { textRule } from "../privacy-text-rule";
import { tanStackOtelOptions } from "../tanstack";

// The texts that the tool capture of @traceai/mcp, @traceai/openrouter-agent and the TanStack AI wrapper record are read with the
// credential pair rule. A span of the application next to them, with the same text, is exported as every other span. Read from what
// `register()` sends.
const R = "<redacted>", PASSWORD = "hunter2x9";
const texts: [text: string, exported: string][] = [
  [`Account(user=ann, password=${PASSWORD})`, `Account(user=ann, password=${R}`],
  [`connect to postgres://ann:${PASSWORD}@db.example/x failed`, `connect to postgres://${R}@db.example/x failed`],
  [`login --password ${PASSWORD}`, `login --password ${R}`],
  [JSON.stringify([{ role: "user", content: `run login --password ${PASSWORD} now` }]), JSON.stringify([{ role: "user", content: `run login --password ${R} now` }])],
  ["Enter the token, then your password.", "Enter the token, then your password."],
];

type Pairs = { key: string; value: { stringValue?: string } }[];
const requests: any[] = [], server = createServer((req, res) => {
  const chunks: Buffer[] = [];
  req.on("data", chunk => chunks.push(chunk));
  req.on("end", () => { requests.push(JSON.parse(Buffer.concat(chunks).toString())); res.writeHead(200, { "content-type": "application/json" }); res.end("{}"); });
});
const saved = { ...process.env };
beforeAll(async () => { await new Promise<void>(done => server.listen(0, "127.0.0.1", done)); });
afterAll(async () => { server.closeAllConnections(); await new Promise<void>(done => server.close(() => done())); });
beforeEach(() => {
  requests.length = 0;
  for (const name of Object.keys(process.env)) if (/^(?:FI_|OTEL_)/.test(name)) delete process.env[name];
  Object.assign(process.env, { FI_API_KEY: "local-api-key-000", FI_SECRET_KEY: "local-secret-key-000", FI_BASE_URL: `http://127.0.0.1:${(server.address() as AddressInfo).port}` });
});
afterEach(() => { process.env = { ...saved }; expect(textRule.on).toBe(false); });

const read = (pairs: Pairs) => Object.fromEntries(pairs.map(pair => [pair.key, pair.value.stringValue]));
type Provider = ReturnType<typeof register>;
/** Spans of the application before and after one of the capture, all with the same text: what each exports, by place. */
async function sent(text: string, capture: (provider: Provider) => Tracer): Promise<string[][]> {
  const provider = register({ projectName: "captured-texts", projectType: ProjectType.OBSERVE, batch: false, setGlobalTracerProvider: false });
  const app = provider.getTracer("shop");
  for (const tracer of [app, capture(provider), new FITracer({ tracer: app })]) {
    const span = tracer.startSpan("work", { attributes: { "input.value": text } });
    span.setAttribute("output.value", text);
    span.setAttributes({ "gen_ai.tool.call.result": text });
    span.addEvent("message", { content: text });
    span.recordException({ name: "Error", message: text });
    span.setStatus({ code: 2, message: text });
    span.end();
    await provider.forceFlush();
  }
  await provider.shutdown();
  return requests.flatMap(request => request.resourceSpans).flatMap(resource => resource.scopeSpans).flatMap(scope => scope.spans).map(span => {
    const attributes = read(span.attributes), [message, exception] = span.events.map((event: { attributes: Pairs }) => read(event.attributes));
    return [attributes["input.value"], attributes["output.value"], attributes["gen_ai.tool.call.result"], message.content, exception["exception.message"], span.status.message];
  });
}

describe.each<[string, (provider: Provider) => Tracer]>([
  ["the tool capture of @traceai/mcp", provider => provider.getTracer("@traceai/mcp")],
  ["the tool capture of @traceai/mcp on an FITracer", provider => new FITracer({ tracer: provider.getTracer("@traceai/mcp") })],
  ["the spans of @traceai/openrouter-agent", provider => new FITracer({ tracer: provider.getTracer("@traceai/openrouter-agent"), traceConfig: {} })],
  ["the TanStack AI wrapper", provider => tanStackOtelOptions(provider.getTracer("chat"), { captureContent: true }).tracer],
  ["the TanStack AI wrapper on an FITracer", provider => tanStackOtelOptions(new FITracer({ tracer: provider.getTracer("chat") }), { captureContent: true }).tracer],
])("%s", (_, capture) => {
  test.each(texts)("%j", async (text, exported) => {
    const [before, captured, after] = await sent(text, capture);
    expect(captured).toEqual(Array(6).fill(exported));
    expect(captured.join("\n")).not.toContain(PASSWORD);
    // The spans of the application read the same text as a value on its own.
    expect(before).toEqual(Array(6).fill(scrubAttribute(text)));
    expect(after).toEqual(before);
  });
});

test("the rule is off whenever a logger of the application is called", async () => {
  const states: boolean[] = [], note = () => { states.push(textRule.on); }, warn = console.warn;
  console.warn = note;
  diag.setLogger({ error: note, warn: note, info: note, debug: note, verbose: note }, { logLevel: DiagLogLevel.ALL, suppressOverrideMessage: true });
  try {
    // A text over the scan limit is shortened with a warning while the span is written and again while it is exported.
    const provider = register({ projectName: "captured-texts", projectType: ProjectType.OBSERVE, batch: false, setGlobalTracerProvider: false });
    for (const tracer of [provider.getTracer("@traceai/mcp"), new FITracer({ tracer: provider.getTracer("@traceai/mcp") })]) {
      const span = tracer.startSpan("work");
      span.setAttribute("output.value", `login --password ${PASSWORD} ${"and a sentence. ".repeat(80000)}`);
      span.end();
    }
    await provider.forceFlush();
    await provider.shutdown();
  } finally { diag.disable(); console.warn = warn; }
  expect(states.length).toBeGreaterThan(0);
  expect(states).not.toContain(true);
});
