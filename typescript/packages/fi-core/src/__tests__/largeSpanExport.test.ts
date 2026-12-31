// A span with more content than the export step reads is withheld. It keeps its project: a server refuses the whole
// request when one of its spans has none, and the spans next to it in the batch would be lost too.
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

interface Large { prompt?: string; attributes?: Attributes; resource?: Attributes; native?: boolean; destination?: Attributes }
/** Sends one batch: a small call, the large one, a small call. Both small ones arrive whole. */
async function batch({ prompt = "hello", attributes, resource, native = false, destination }: Large): Promise<ReadableSpan[]> {
  const sent = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({
    resource: resourceFromAttributes({ ...PROJECT, "service.name": "museum-guide", ...resource }),
    spanProcessors: [new BatchSpanProcessor(withExportPrivacy(sent, { resourceAttributes: destination }))],
  });
  const call = (name: string, text: string, more?: Attributes, tracer: Pick<Tracer, "startSpan"> = new FITracer({ tracer: provider.getTracer("test") })) => {
    const messages = [{ role: "user", content: text }];
    const body = JSON.stringify({ model: "gpt-4o", messages });
    const span = tracer.startSpan(name, { attributes: { "input.value": body, "raw.input": body, "gen_ai.input.messages": JSON.stringify(messages), ...more } });
    span.setAttributes({ "output.value": ANSWER, "gen_ai.usage.total_tokens": 18 });
    span.end();
  };
  call("before", "hello");
  call("large", prompt, attributes, native ? provider.getTracer("test") : undefined);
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

it.each([
  ["a prompt of 240,000 characters of source code", { prompt: sourceCode(240_000) }],
  ["a prompt of 400,000 characters of ordinary text", { prompt: `${ANSWER} `.repeat(9_000) }],
  ["a list of 16,000 texts", { native: true, attributes: { list: LIST } }],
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
