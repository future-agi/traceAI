import { afterEach, describe, expect, jest, test } from "@jest/globals";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { UnchangedTexts } from "../unchanged-texts";

// A long text is read once for each rule, however many steps of a span meet it, and with the result a read of its own would have.

type Modules = {
  runtime: typeof import("../privacy-runtime"); images: typeof import("../trace/trace-config/imageCap");
  filter: typeof import("../export-privacy"); tracer: typeof import("../trace/trace-config/FITracer"); secrets: typeof import("../secrets");
};
/** The modules as they are, or with a store that never finds a text, so that each read is made. `kept` holds the key of every read that changed nothing. */
function load(lookUp: boolean): Modules & { kept: string[] } {
  const kept: string[] = [];
  class Store extends UnchangedTexts<unknown> {
    get(key: string) { return lookUp ? super.get(key) : undefined; }
    keep(key: string, value: unknown) { kept.push(key); super.keep(key, value); }
  }
  let modules: Modules;
  jest.isolateModules(() => {
    jest.doMock("../unchanged-texts", () => ({ UnchangedTexts: Store }));
    modules = {
      filter: require("../export-privacy"), runtime: require("../privacy-runtime"), images: require("../trace/trace-config/imageCap"),
      tracer: require("../trace/trace-config/FITracer"), secrets: require("../secrets"),
    };
  });
  return { ...modules!, kept };
}
afterEach(() => { jest.dontMock("../unchanged-texts"); });

const prose = "The teacher follows the river, and the market opens at 9. ".repeat(40);
const code = 'for (const item of list) { if (!item || a && b % 3) continue; console.log(`x=${item}\\t"${n}%"`); }\n'.repeat(30);

function exportedSpan({ filter, runtime, tracer }: Modules, prompt: string, answer: string) {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  const messages = [{ role: "user", content: prompt }];
  const span = new tracer.FITracer({ tracer: provider.getTracer("long-texts") }).startSpan("chat", {
    attributes: { "input.value": JSON.stringify(messages), "gen_ai.input.messages": JSON.stringify(messages), "raw.input": JSON.stringify({ model: "m", messages }) },
  });
  const body = JSON.stringify({ id: "1", choices: [{ index: 0, message: { role: "assistant", content: answer }, finish_reason: "stop" }] });
  const output = { "output.value": body, "raw.output": body, "gen_ai.output.messages": JSON.stringify([{ role: "assistant", content: answer }]) };
  runtime.rememberProviderResponse(span.spanContext(), output, "openai.chat");
  span.setAttributes(output);
  span.setAttribute("gen_ai.request.model", "m");
  span.end();
  return filter.privacyFilter({}).span(exporter.getFinishedSpans()[0]).attributes;
}

test("no step of a span reads a long text that an earlier step has read", () => {
  const once = load(true), always = load(false);
  const attributes = exportedSpan(once, code, prose);
  expect(attributes).toEqual(exportedSpan(always, code, prose));
  expect(attributes["raw.input"]).toBe(JSON.stringify({ model: "m", messages: [{ role: "user", content: code }] }));
  expect(new Set(once.kept).size).toBe(once.kept.length);
  expect(always.kept.length).toBeGreaterThan(4 * once.kept.length);
});

describe("a text that was read before gives what a read of its own gives", () => {
  const nested = (levels: number, inner: string) => '[{"a":'.repeat(levels) + inner + "}]".repeat(levels);
  const texts = [
    prose, code, prose + "\ud83d", prose + "\ud83e", prose + "password=", prose + "password=abcdefgh1234", prose + "known-value-0001",
    prose + nested(3, '"x"') + code, prose + nested(12, '{"password":"abcdefgh1234"}'), prose + "{".repeat(20) + "x" + "}".repeat(20),
    JSON.stringify([{ role: "user", content: code }, 1.5]), `[NaN, ${JSON.stringify(code)}, {"password": "abcdefgh1234"}]`, `[NaN, ${JSON.stringify(prose)}]`,
    JSON.stringify(prose), "data:image/png;base64," + "iVBORw0KGgo".repeat(150), prose + "data:image/png;base64,iVBORw0KGgoAAAA",
  ];
  const lists = [[], ["known-value-0001"]];

  test("at every depth, budget, rule and list of registered values", () => {
    const [once, always] = [load(true), load(false)].map(({ runtime }) => (text: unknown, secrets: string[], depth: number, nodes: number, characters: number, framed: boolean, incomplete: boolean) => {
      const budget = { nodes, text: characters, seen: new WeakSet<object>() };
      let result: unknown;
      try { result = runtime.scrubValue(text, secrets, "", depth, false, budget, undefined, framed, false, incomplete); } catch (error) { result = String(error); }
      return { result, nodes: budget.nodes, text: budget.text };
    });
    for (const text of texts) for (const secrets of lists) {
      const left = always(text, secrets, 0, 16384, 4194304, true, false), nodes = 16384 - left.nodes, characters = 4194304 - left.text;
      for (const value of [text, [text], `say ${JSON.stringify({ q: text })} now`]) {
        for (const [depth, framed, incomplete] of [[0, true, false], [28, true, false], [31, true, false], [0, false, false], [0, true, true], [20, true, false], [32, true, false], [33, true, false], [2, true, false]] as const)
          expect(once(value, secrets, depth, 16384, 4194304, framed, incomplete)).toEqual(always(value, secrets, depth, 16384, 4194304, framed, incomplete));
        for (const [n, c] of [[0, 0], [-1, 0], [0, -1], [1, 0], [-nodes, 9]])
          expect(once(value, secrets, 0, nodes + n, characters + c, true, false)).toEqual(always(value, secrets, 0, nodes + n, characters + c, true, false));
      }
    }
  }, 60000);

  test("at every image limit, also one letter apart", () => {
    const once = load(true).images.capBase64Images, always = load(false).images.capBase64Images;
    for (const text of texts) for (const limit of [32000, 0, 100, 32000, 0]) for (const value of [text, text.slice(0, -1) + "=", text + "A"]) expect(once(value, limit)).toBe(always(value, limit));
  });

  test("after a value in it was registered", () => {
    const { filter, secrets } = load(true), privacy = filter.privacyFilter({});
    const text = `${prose} plain-looking-value-77 ${code}`;
    expect(privacy.admissionAttributes({ "input.value": text })["input.value"]).toBe(text);
    secrets.registerSecret("plain-looking-value-77");
    expect(privacy.admissionAttributes({ "input.value": text })["input.value"]).toBe(text.replace("plain-looking-value-77", "<redacted>"));
  });
});

test("keeps digests of a bounded number of texts, and no text", () => {
  const store = new UnchangedTexts<number>();
  for (let i = 0; i < 3000; i++) store.keep(store.key(prose + i, "rule")!, i);
  const kept = [...(store as unknown as { kept: Map<string, number> }).kept.keys()];
  expect(kept).toHaveLength(1024);
  expect(Math.max(...kept.map(key => key.length))).toBeLessThan(64);
  expect(store.get(store.key(prose + 2999, "rule")!)).toBe(2999);
  expect(store.key("short", "rule")).toBeUndefined();
});
