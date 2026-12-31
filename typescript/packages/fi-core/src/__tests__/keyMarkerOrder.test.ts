import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, test } from "@jest/globals";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { FITracer, maskAttributes, redactPiiInString, redactPiiInValue } from "../index";
import { ProjectType } from "../fi_types";
import { register } from "../otel";
import { registerSecret } from "../secrets";
import { generateTraceConfig } from "../trace/trace-config/traceConfig";

// The credential catalog reads a text as it was written; the markers for known keys are written after it. Read here from what
// `register()` sends, with its default settings: attributes at the start and later, events, exceptions, status and links.
const R = "<redacted>", TAIL = "cZ3kcTO6DcuxBzAGz2iU", KEY = "sk-" + "proj-Jk8bcHqWq9cNMOEbBGIf-" + TAIL, AWS = "AK" + "IAQ7RT2MNB4KLP8XYZ";
const VALUE = "wJalrXUtnFEMIbPxRfiCYEXAMPLE99", TOKEN = "wq71Zk08Rt5Lm2Xs", PAIR = `${AWS}:${VALUE}`;
const texts: [text: string, exported: string][] = [
  [`https://${KEY}:pw-Zk08Rt5Lm2@h.example/x`, `https://${R}@h.example/x`],
  [`Clone https://bob:${KEY}@h.example/r?token=${TOKEN} first`, `Clone https://${R}@h.example/r?token=${R} first`],
  [`https://b.s3.example/r.pdf?X-Amz-Credential=${AWS}%2F20261231%2Fs3&X-Amz-Expires=900&X-Amz-Signature=${TOKEN}&type=pdf`,
    `https://b.s3.example/r.pdf?X-Amz-Credential=${R}&X-Amz-Expires=900&X-Amz-Signature=${R}&type=pdf`],
  [`{"url": "https://h.example/v1?key=${AWS}&token=${TOKEN}&alt=sse", "n": 1}`, `{"url":"https://h.example/v1?key=${R}&token=${R}&alt=sse","n":1}`],
  [`密钥: ${KEY}登录失败`, `密钥: ${R}登录失败`],
  [`Upload with ${PAIR} failed`, `Upload with ${R} failed`],
  // A file path is ordinary text, also where a folder has the name of a credential.
  ["/data/session_date=2026-01-01/part-0.parquet", "/data/session_date=2026-01-01/part-0.parquet"],
  ["read /data/key=north/token_count=12/part-0.parquet now", "read /data/key=north/token_count=12/part-0.parquet now"],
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
  registerSecret(PAIR);
});
afterEach(() => { process.env = { ...saved }; });

const read = (pairs: Pairs) => Object.fromEntries(pairs.map(pair => [pair.key, pair.value.stringValue]));
async function sent(text: string, through: "FITracer" | "provider"): Promise<string[]> {
  const provider = register({ projectName: "key-marker-order", projectType: ProjectType.OBSERVE, batch: false, setGlobalTracerProvider: false });
  const native = provider.getTracer("shop"), tracer = through === "FITracer" ? new FITracer({ tracer: native }) : native;
  const link = { context: { traceId: "1".repeat(32), spanId: "2".repeat(16), traceFlags: 1 }, attributes: { note: text } };
  const span = tracer.startSpan("work", { attributes: { "input.value": text }, links: [link] });
  span.setAttribute("output.value", text);
  span.setAttributes({ "url.full": text, "app.list": [text] });
  span.addEvent("retry", { note: text });
  span.recordException({ name: "Error", message: text, stack: `Error: ${text}\n    at run (app.js:1:2)` });
  span.setStatus({ code: 2, message: text });
  span.end();
  await provider.forceFlush();
  await provider.shutdown();
  const [wire] = requests.flatMap(request => request.resourceSpans).flatMap(resource => resource.scopeSpans).flatMap(scope => scope.spans);
  const attributes = read(wire.attributes), list = wire.attributes.find((pair: any) => pair.key === "app.list").value.arrayValue.values[0].stringValue;
  const [retry, exception] = wire.events.map((event: { attributes: Pairs }) => read(event.attributes));
  return [attributes["input.value"], attributes["output.value"], attributes["url.full"], list, retry.note, exception["exception.message"], wire.status.message, read(wire.links[0].attributes).note]
    .concat(exception["exception.stacktrace"].replace(/^Error: ([^]*)\n {4}at run \(app\.js:1:2\)$/, "$1"));
}

describe.each(["FITracer", "provider"] as const)("the catalog reads before the key markers, spans of the %s", through => {
  test.each(texts)("%j", async (text, exported) => {
    const places = await sent(text, through);
    // The status and the stack hold the JSON inside a text of their own.
    expect(places.map(place => place.replace(/": /g, '":').replace(/, "/g, ',"'))).toEqual(Array(9).fill(exported));
  });

  test.each(texts)("%j with PII redaction on shows none of the values", async text => {
    process.env.FI_PII_REDACTION = "true";
    const places = (await sent(text, through)).join("\n");
    for (const value of [TAIL, VALUE, TOKEN, "pw-Zk08Rt5Lm2", AWS]) expect(places).not.toContain(value);
  });
});

describe("masking functions that this package exports", () => {
  const values = [TAIL, VALUE, TOKEN, "pw-Zk08Rt5Lm2", AWS];
  test.each(texts)("%j", text => {
    const all = [maskAttributes({ config: generateTraceConfig({}), attributes: { value: text } }).value];
    // An e-mail marker takes the key of a login with it, and the rest is left to the export filter.
    if (!text.includes(`${KEY}@`)) all.push(redactPiiInString(text), JSON.stringify([redactPiiInValue({ list: [text] }),
      maskAttributes({ config: generateTraceConfig({ piiRedaction: true }), attributes: { value: [text] } })]));
    for (const secret of values) for (const clean of all) expect(clean).not.toContain(secret);
  });

  test("a key on its own keeps its marker", () => {
    expect(redactPiiInString(`key ${KEY} of a@b.example`)).toBe("key <API_KEY> of <EMAIL_ADDRESS>");
    expect(maskAttributes({ config: generateTraceConfig({}), attributes: { note: `key ${KEY} ok`, list: [KEY] } })).toEqual({ note: "key <API_KEY> ok", list: ["<API_KEY>"] });
  });
});
