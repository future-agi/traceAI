import { spawn } from "node:child_process";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { resolve } from "node:path";
import type { ReadableSpan } from "@opentelemetry/sdk-trace-base";
import { scrubAttribute } from "@traceai/fi-core/privacy";
import * as auto from "../src";

// The tool capture of @traceai/mcp on the provider of the agent: its texts are read with the credential pair rule, a span of an
// integration next to them is exported as every other span.
const { MCPInstrumentation } = require("../../traceai_mcp/dist/src") as typeof import("../../traceai_mcp/dist/src");
const PASSWORD = "hunter2x9", R = "<redacted>";
const tick = () => new Promise<void>(done => setImmediate(done));

test("a program of ES modules reads the captured texts with the same rule", async () => {
  const collected: any[] = [], server = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => { collected.push(JSON.parse(Buffer.concat(chunks).toString())); res.writeHead(200, { "content-type": "application/json" }); res.end("{}"); });
  });
  await new Promise<void>(done => server.listen(0, "127.0.0.1", done));
  const text = `connect to postgres://ann:${PASSWORD}@db.example/x failed, or login --password ${PASSWORD}`;
  const env: NodeJS.ProcessEnv = { ...process.env };
  for (const name of Object.keys(env)) if (/^(?:FI_|OTEL_|NODE_OPTIONS$)/.test(name)) delete env[name];
  Object.assign(env, { FI_API_KEY: "mock-fi-api-key", FI_SECRET_KEY: "mock-fi-secret-key", FI_BASE_URL: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, TEXT: text });
  try {
    await new Promise<void>((done, reject) => {
      const child = spawn(process.execPath, [resolve(__dirname, "apps/captured-texts.mjs")], { cwd: resolve(__dirname, ".."), env, stdio: ["ignore", "ignore", "pipe"] });
      let stderr = "";
      child.stderr.on("data", chunk => { stderr += chunk; });
      child.on("error", reject);
      child.on("close", code => code === 0 ? done() : reject(new Error(`Child exited ${code}: ${stderr}`)));
    });
  } finally { server.closeAllConnections(); await new Promise<void>(done => server.close(() => done())); }
  const spans = collected.flatMap(body => body.resourceSpans).flatMap(resource => resource.scopeSpans).flatMap(scope => scope.spans);
  const places = Object.fromEntries(spans.map(span => [span.name, [span.attributes.find((pair: any) => pair.key === "output.value").value.stringValue, span.events[0].attributes[0].value.stringValue, span.status.message]]));
  const exported = `connect to postgres://${R}@db.example/x failed, or login --password ${R}`, own = Array(3).fill(scrubAttribute(text));
  expect(places).toEqual({ before: own, mcp: Array(3).fill(exported), "mcp-fi": Array(3).fill(exported), tanstack: Array(3).fill(exported), after: own });
}, 40000);

test("tool input and output that instrumentFastMCP captures", async () => {
  const sent: ReadableSpan[] = [];
  const provider = auto.init({
    apiKey: "configured-fi-api-key", secretKey: "configured-fi-secret-key", instrumentations: ["wire"],
    exporter: { export(spans, done) { sent.push(...spans); done({ code: 0 }); }, async shutdown() {} },
  })!;
  const inst = new MCPInstrumentation({ instrumentationConfig: { enabled: false } });
  inst.setTracerProvider(provider);
  class Session {
    get server() { return { connect() {}, close() {} }; }
    async connect(transport: typeof wire) { transport.onmessage = () => undefined; await transport.start(); }
  }
  const wire = { async start() {}, async send(_message: unknown) {}, async close() {}, onmessage: (_message: unknown): unknown => undefined };
  expect(inst.instrumentFastMCP({ FastMCPSession: Session } as never, { version: "4.23.8", captureContent: { input: true, output: true } })).toBe(true);
  try {
    await new Session().connect(wire);
    const text = `Account(user=ann, password=${PASSWORD}) at postgres://ann:${PASSWORD}@db.example/x, or login --password ${PASSWORD}`;
    wire.onmessage({ id: 1, method: "tools/call", params: { name: "account", arguments: { note: `login --password ${PASSWORD}`, text: "Enter the token, then your password." } } });
    await wire.send({ id: 1, result: { content: [{ type: "text", text }] } });
    await tick();
    await auto.forceFlush();
    const span = sent.find(item => item.name === "fastmcp tools/call")!;
    expect(span.instrumentationScope.name).toBe("@traceai/mcp");
    expect(JSON.parse(String(span.attributes["input.value"]))).toEqual({ note: `login --password ${R}`, text: "Enter the token, then your password." });
    expect(String(span.attributes["output.value"])).toContain(`Account(user=ann, password=${R}`);
    expect(JSON.stringify(span.attributes)).not.toContain(PASSWORD);
  } finally { inst.disable(); await auto.shutdown(); }
});
