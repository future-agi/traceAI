import { spawn } from "node:child_process";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { resolve } from "node:path";

// A program that is started with the agent and calls a model through a real client: the credential catalog reads each text as it was
// written, the markers for known keys are written after it. Read from what leaves the process.
const TAIL = "cZ3kcTO6DcuxBzAGz2iU", KEY = "sk-" + "proj-Jk8bcHqWq9cNMOEbBGIf-" + TAIL, AWS = "AK" + "IAQ7RT2MNB4KLP8XYZ";
const VALUE = "wJalrXUtnFEMIbPxRfiCYEXAMPLE99", TOKEN = "wq71Zk08Rt5Lm2Xs", PASSWORD = "pw-Zk08Rt5Lm2", FILE = "/data/session_date=2026-01-01/part-0.parquet";
const texts = [
  `https://${KEY}:${PASSWORD}@h.example/x`,
  `Read https://b.s3.example/r.pdf?X-Amz-Credential=${AWS}%2F20261231%2Fs3&X-Amz-Signature=${TOKEN}&type=pdf please`,
  JSON.stringify({ url: `https://h.example/v1?key=${AWS}&token=${TOKEN}` }),
  `密钥: ${KEY}登录失败`,
  `Upload with ${AWS}:${VALUE} failed`,
  FILE,
];
const root = resolve(__dirname, ".."), apps = resolve(__dirname, "apps");
let server: Server, url: string, collected: any[] = [];

beforeAll(async () => {
  server = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => {
      const body = JSON.parse(Buffer.concat(chunks).toString()), send = (code: number, value: unknown) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(value)); };
      if (req.url === "/tracer/v1/traces") { collected.push(body); return send(200, {}); }
      const content = body.messages.at(-1).content;
      if (body.model === "refuse") return send(400, { error: { message: `could not read ${content}`, type: "invalid_request_error" } });
      send(200, { id: "chat-fixture", object: "chat.completion", created: 1, model: body.model, choices: [{ index: 0, finish_reason: "stop", message: { role: "assistant", content } }], usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 } });
    });
  });
  await new Promise<void>(done => server.listen(0, "127.0.0.1", done));
  url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});
afterAll(async () => { server.closeAllConnections(); await new Promise<void>(done => server.close(() => done())); });

test.each([undefined, "true"])("the catalog reads before the key markers in a program started with the agent (PII redaction: %s)", async pii => {
  collected = [];
  const env: NodeJS.ProcessEnv = { ...process.env };
  for (const name of Object.keys(env)) if (/^(?:FI_|OTEL_|NODE_OPTIONS$)/.test(name)) delete env[name];
  Object.assign(env, { FI_CONFIG_FILE: resolve(apps, "empty.toml"), FI_API_KEY: "mock-fi-api-key", FI_SECRET_KEY: "mock-fi-secret-key", FI_BASE_URL: url, FI_PROJECT_NAME: "auto-test",
    MOCK_URL: url, TEXTS: JSON.stringify(texts), STORAGE_SECRET: `${AWS}:${VALUE}`, ...(pii ? { FI_PII_REDACTION: pii } : {}) });
  await new Promise<void>((done, reject) => {
    const child = spawn(process.execPath, ["--import", "@traceai/auto/register", resolve(apps, "key-order.cjs")], { cwd: root, env, stdio: ["ignore", "ignore", "pipe"] });
    let stderr = "";
    child.stderr.on("data", chunk => { stderr += chunk; });
    child.on("error", reject);
    child.on("close", code => code === 0 ? done() : reject(new Error(`Child exited ${code}: ${stderr}`)));
  });
  const spans = collected.flatMap(body => body.resourceSpans).flatMap(resource => resource.scopeSpans).flatMap(scope => scope.spans);
  expect(spans).toHaveLength(texts.length * 2);
  expect(spans.filter(span => span.status.code === 2 && span.events.length)).toHaveLength(texts.length);
  const wire = JSON.stringify(spans);
  for (const value of [TAIL, PASSWORD, TOKEN, VALUE, AWS]) expect(wire).not.toContain(value);
  if (!pii) {
    const refused = spans.filter(span => span.status.code === 2).map(span => span.status.message);
    expect(refused).toEqual(expect.arrayContaining([expect.stringContaining("https://<redacted>@h.example/x"), expect.stringContaining("Upload with <redacted> failed"), expect.stringContaining(FILE)]));
  }
}, 40000);
