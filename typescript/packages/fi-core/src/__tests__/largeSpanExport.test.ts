// A span with more content than the export step reads is read again, with a mark in place of its longest texts. When that
// is too much too, it is withheld. It keeps its project: a server refuses the whole request when one of its spans has
// none, and the spans next to it in the batch would be lost too.
import type { Attributes, Tracer } from "@opentelemetry/api";
import { resourceFromAttributes } from "@opentelemetry/resources";
import { BasicTracerProvider, BatchSpanProcessor, InMemorySpanExporter, ReadableSpan } from "@opentelemetry/sdk-trace-base";
import { withExportPrivacy } from "../otel";
import { FITracer } from "../trace";

const PROJECT = { project_name: "shop", project_type: "observe", project_version_name: "v2", project_version_id: "7f3a9c1e-2b4d-4c6e-8a10-3b5c7d9e1f20" };
const ANSWER = "The museum opens at nine and closes at five.";
const sourceCode = (length: number) => {
  let text = "";
  for (let i = 0; text.length < length; i++) text += `  const row${i} = await load("table_${i % 97}", { limit: ${i} });\n  if (!row${i}) return null;\n`;
  return text.slice(0, length);
};
const LIST = Array.from({ length: 16_000 }, (_, i) => `w${i}`);
/** 15 texts of about 290,000 characters, and `last` after them. */
const texts = (last: string): Attributes => ({ ...Object.fromEntries(Array.from({ length: 15 }, (_, i) => [`text${i}`, `${ANSWER} `.repeat(6_450)])), last });

interface Large { prompt?: string | string[]; answer?: string; request?: object; attributes?: Attributes; resource?: Attributes; native?: boolean; destination?: Attributes; limit?: number; raw?: boolean }
/** Sends one batch: a small call, the large one, a small call. Both small ones arrive whole. */
async function batch({ prompt = "hello", answer = ANSWER, request, attributes, resource, native = false, destination, limit, raw = true }: Large): Promise<ReadableSpan[]> {
  const sent = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({
    ...(limit && { spanLimits: { attributeValueLengthLimit: limit } }),
    resource: resourceFromAttributes({ ...PROJECT, "service.name": "museum-guide", ...resource }),
    spanProcessors: [new BatchSpanProcessor(withExportPrivacy(sent, { resourceAttributes: destination }))],
  });
  const tracer: Pick<Tracer, "startSpan"> = native ? provider.getTracer("test") : new FITracer({ tracer: provider.getTracer("test") });
  const call = (name: string, text: string | string[], reply = ANSWER, fields?: object, more?: Attributes) => {
    const messages = [text].flat().map((content, i) => ({ role: i % 2 ? "assistant" : "user", content }));
    const body = JSON.stringify({ model: "gpt-4o", messages, ...fields });
    const span = tracer.startSpan(name, { attributes: { "gen_ai.request.model": "gpt-4o", "input.value": body, ...(raw && { "raw.input": body }), "gen_ai.input.messages": JSON.stringify(messages), ...more } });
    span.setAttributes({ "output.value": reply, "gen_ai.usage.total_tokens": 18 });
    span.end();
  };
  call("before", "hello");
  call("large", prompt, answer, request, attributes);
  call("after", "hello");
  await provider.forceFlush();
  const spans = [...sent.getFinishedSpans()];
  await provider.shutdown();
  expect(spans).toHaveLength(3);
  for (const [at, name] of [[0, "before"], [2, "after"]] as const) {
    expect(spans[at].name).toBe(name);
    expect(spans[at].resource.attributes).toMatchObject({ project_type: "observe", project_version_id: PROJECT.project_version_id });
    expect(spans[at].attributes).toMatchObject({ "output.value": ANSWER, "gen_ai.usage.total_tokens": 18 });
    expect(spans[at].attributes["input.value"]).toContain("hello");
  }
  return spans;
}

describe.each([["a tracer of FI", false], ["another tracer", true]])("too much text for one reading, with %s", (_tracer, native) => {
  it.each([
    ["240,000 characters of source code", sourceCode(240_000)],
    ["400,000 characters of ordinary text", `${ANSWER} `.repeat(9_000)],
  ])("a prompt of %s: the span arrives, with a mark in place of its longest texts", async (_name, prompt) => {
    const [, large] = await batch({ prompt, native, resource: { note: "from the resource" } });
    expect(large.name).toBe("large");
    expect(large.resource.attributes).toEqual({ ...PROJECT, "service.name": "museum-guide", note: "from the resource" });
    expect(large.attributes).toMatchObject({ "gen_ai.request.model": "gpt-4o", "input.value": "__REDACTED__", "output.value": ANSWER, "gen_ai.usage.total_tokens": 18 });
  });

  it.each([700_000, 1_000_000])("a conversation of %d characters of source code in 50 messages arrives with its name, model, tokens and answer", async (length) => {
    const part = sourceCode(length / 50), key = `Lm4Tz8WKx7Rq2Vb9${native ? "native" : "traced"}${length}`;
    const [, large, after] = await batch({ prompt: Array(50).fill(part), raw: false, native, request: { api_key: key }, answer: `${ANSWER} ${key}` });
    expect(large.name).toBe("large");
    expect(large.resource.attributes).toMatchObject(PROJECT);
    expect(large.attributes).toMatchObject({ "gen_ai.request.model": "gpt-4o", "gen_ai.usage.total_tokens": 18 });
    expect(large.attributes["output.value"]).toContain(ANSWER);
    expect(JSON.stringify([large.attributes, after.attributes])).not.toContain(key);
  }, 60_000);

  it("a key that only a replaced text makes known stays hidden where the answer repeats it", async () => {
    const key = `Kx7Rq2Vb9Lm4Tz8W${native ? "native" : "traced"}`;
    const [, large, after] = await batch({ prompt: sourceCode(300_000), native, request: { api_key: key }, answer: `Refused: ${key}. ${ANSWER}` });
    expect(large.attributes["input.value"]).toBe("__REDACTED__");
    expect(large.attributes["output.value"]).toContain(ANSWER);
    expect(JSON.stringify([large.attributes, large.status, large.events, after.attributes])).not.toContain(key);
  });
});

it("more JSON values than one reading takes, in several fields", async () => {
  const values = JSON.stringify(Array.from({ length: 1_500 }, (_, i) => ({ i })));
  const [, large] = await batch({ native: true, attributes: { first: values, second: `${values} `, third: ` ${values}` } });
  expect(large).toMatchObject({ name: "large", attributes: { first: "__REDACTED__", second: "__REDACTED__", third: "__REDACTED__", "output.value": ANSWER } });
});

it("more attributes than a span takes, with too much text: the span arrives in its own project", async () => {
  const chunks = Object.fromEntries(Array.from({ length: 130 }, (_, i) => [`chunk.${i}`, `${ANSWER} `.repeat(256)]));
  const [, large] = await batch({ attributes: chunks });
  expect(large.name).toBe("large");
  expect(large.resource.attributes).toMatchObject(PROJECT);
  expect(large.attributes).toMatchObject({ "gen_ai.request.model": "gpt-4o", "gen_ai.usage.total_tokens": 18 });
});

it.each([
  ["a text that is too large to be searched on its own", { native: true, prompt: sourceCode(3_000_000) }],
  ["a list of 16,000 texts", { native: true, attributes: { list: LIST } }],
  ["a long text with the mark of a cut at its end, after 15 others", { native: true, attributes: texts(`${ANSWER} `.repeat(6_700) + "[truncated]") }],
  ["a long text cut by the limit of the tracer, after 15 others", { native: true, limit: 300_000, attributes: texts(`${ANSWER} `.repeat(7_500)) }],
])("%s: the span is withheld and has its project, and nothing else of its resource", async (_name, large: Large) => {
  const [, withheld] = await batch({ ...large, resource: { note: "from the resource" } });
  expect(withheld.name).not.toBe("large");
  expect(withheld.attributes).toEqual({});
  expect(withheld.resource.attributes).toEqual(PROJECT);
});

it("the project is cleaned like any other field", async () => {
  const [before, withheld] = await batch({ native: true, attributes: { list: LIST }, resource: { project_version_name: "v2 password=ObjPw7R4n6v" } });
  expect(withheld.resource.attributes).toEqual({ ...PROJECT, project_version_name: before.resource.attributes.project_version_name });
  expect(withheld.resource.attributes.project_version_name).not.toContain("ObjPw7R4n6v");
});

it("the project of the destination comes first", async () => {
  const [, withheld] = await batch({ native: true, attributes: { list: LIST }, destination: { project_name: "destination" } });
  expect(withheld.resource.attributes).toEqual({ ...PROJECT, project_name: "destination" });
});
