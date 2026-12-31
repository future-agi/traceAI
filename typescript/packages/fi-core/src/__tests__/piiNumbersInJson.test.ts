// PII redaction reads the finished JSON text of an attribute. A number that it replaces becomes a string there, so that
// the text stays JSON: the export step parses the answer of a provider again, and refuses a span when it cannot.
import { resourceFromAttributes } from "@opentelemetry/resources";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { once } from "node:events";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { privacyFilter } from "../export-privacy";
import { ProjectType } from "../fi_types";
import { register, withExportPrivacy } from "../otel";
import { rememberProviderResponse } from "../privacy-runtime";
import { registerSecret } from "../secrets";
import { FITracer } from "../trace";
import { redactPiiInString, redactPiiInValue } from "../trace/trace-config/piiRedaction";

const PHONE = "<PHONE_NUMBER>";
const answer = (more: object = {}, message: object = {}) => ({
  id: "chatcmpl-1", object: "chat.completion", created: 1798690616, model: "gpt-4o",
  choices: [{ index: 0, message: { role: "assistant", content: "The museum opens at nine.", ...message }, finish_reason: "stop" }],
  usage: { prompt_tokens: 9, completion_tokens: 6, total_tokens: 15 }, ...more,
});

/** The span of one chat completion as `@traceai/openai` writes it. */
async function sent(response: object, traceConfig?: object, prompt = "Hello") {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ resource: resourceFromAttributes({ project_name: "shop" }), spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(exporter))] });
  const span = new FITracer({ tracer: provider.getTracer("test"), traceConfig }).startSpan("chat", { attributes: { "raw.input": JSON.stringify({ messages: [{ role: "user", content: prompt }] }) } });
  const raw = JSON.stringify(response);
  rememberProviderResponse(span.spanContext(), { "raw.output": raw }, "openai.chat");
  span.setAttributes({ "raw.output": raw, "output.value": "The museum opens at nine.", "gen_ai.request.model": "gpt-4o", "gen_ai.usage.total_tokens": 15 });
  span.end();
  const [only] = exporter.getFinishedSpans();
  expect(only.name).toBe("chat");
  expect(only.attributes).toMatchObject({ "output.value": "The museum opens at nine.", "gen_ai.request.model": "gpt-4o", "gen_ai.usage.total_tokens": 15 });
  return only.attributes["raw.output"] as string;
}

describe("FI_PII_REDACTION=true", () => {
  const before = process.env.FI_PII_REDACTION;
  beforeEach(() => { process.env.FI_PII_REDACTION = "true"; });
  afterEach(() => { if (before === undefined) delete process.env.FI_PII_REDACTION; else process.env.FI_PII_REDACTION = before; });

  it("an answer with the time of today arrives with all its fields", async () => {
    expect(JSON.parse(await sent(answer()))).toEqual(answer({ created: PHONE }));
  });

  it.each([
    ["a price", { cost: 0.1234567891 }, { cost: `0.${PHONE}` }],
    ["an ID", { user: 17986906160 }, { user: PHONE }],
    ["a card number", { card: 4111111111111111 }, { card: "<CREDIT_CARD>" }],
    ["numbers in a list", { list: [5, -4155550142, 1.5e3] }, { list: [5, `-${PHONE}`, 1500] }],
  ])("%s with as many digits as a phone or card number", async (_name, more, clean) => {
    expect(JSON.parse(await sent(answer({ created: 17, ...more })))).toEqual(answer({ created: 17, ...clean }));
  });

  const chunk = (delta: object, more: object = { index: 0 }) => ({ id: "chatcmpl-1", object: "chat.completion.chunk", created: 17, model: "gpt-4o", choices: [{ ...more, delta, finish_reason: null }] });
  const deltas = async (...sentDeltas: object[]) => JSON.parse(await sent(sentDeltas.map((delta) => chunk(delta)))).map((c: any) => c.choices[0].delta);

  it.each<[string, (text: string) => object]>([
    ["content", (content) => ({ content })],
    ["refusal", (refusal) => ({ refusal })],
    ["reasoning_content", (reasoning_content) => ({ reasoning_content })],
    ["reasoning", (reasoning) => ({ reasoning })],
    ["function_call", (text) => ({ function_call: { arguments: text } })],
    ["audio", (transcript) => ({ audio: { transcript } })],
    ["a tool", (text) => ({ tool_calls: [{ index: 0, function: { arguments: text } }] })],
    ["a custom tool", (input) => ({ tool_calls: [{ index: 0, custom: { input } }] })],
  ])("a stream: personal data that comes in pieces, in %s", async (_name, delta) => {
    for (const pieces of [["Call 415-", "555-", "0144 now"], ["Write to jo.mil", "ler@sho", "p.example"], ['{"phone": 41', "55550", "143}"]]) {
      expect(await deltas(...pieces.map(delta))).toEqual(pieces.map(() => delta("<redacted>")));
      expect(await deltas(...["The mus", "eum opens ", "at 9."].map(delta))).toEqual(["The mus", "eum opens ", "at 9."].map(delta));
      const raw = await sent(pieces.map((text) => chunk(delta(text), {})));
      expect(JSON.parse(raw).map((c: any) => c.choices[0].delta)).toEqual(pieces.map(() => delta("<redacted>")));
    }
  });

  const PERSONAL = "Call Ann at 415-555-0144 or write to ann.lee@shop.example, please.";
  const cut = (text: string, size: number) => text.match(new RegExp(`[\\s\\S]{1,${size}}`, "g"))!;
  const every = (value: unknown): unknown[] => value && typeof value === "object" ? Object.values(value).flatMap(every) : [value];
  it.each<[string, (text: string) => object]>([
    ["reasoning_details, text", (text) => ({ reasoning: "", reasoning_details: [{ type: "reasoning.text", text, format: "x", index: 0 }] })],
    ["reasoning_details, summary", (summary) => ({ reasoning_details: [{ type: "reasoning.summary", summary, index: 0 }] })],
    ["thinking_blocks", (thinking) => ({ thinking_blocks: [{ type: "thinking", thinking }] })],
    ["a field that nobody knows yet", (text) => ({ plan: { steps: [{ index: 3, notes: [{ parts: [[{ draft: text }]] }] }] } })],
    ["a list of texts", (text) => ({ plan: { lines: [[text]] } })],
  ])("a stream: every text of a delta is read as a whole, in %s", async (_name, delta) => {
    for (const size of [1, 4, 25]) {
      const raw = await sent(cut(PERSONAL, size).map((text) => chunk(delta(text))));
      const texts = JSON.parse(raw).map((c: any) => every(c.choices[0].delta).filter((text) => !["", "x", "reasoning.text", "reasoning.summary", "thinking", 0, 3].includes(text as string)));
      expect(texts).toEqual(texts.map(() => ["<redacted>"]));
      const harmless = cut("The museum opens at nine and closes at five.", size).map((text) => chunk(delta(text)));
      expect(await sent(harmless)).toBe(JSON.stringify(harmless));
    }
  });

  it("a stream with two choices, and list items with and without an index: only the text with personal data goes", async () => {
    const part = (choice: number, index: number | undefined, text: string) => chunk({ reasoning_details: [{ text, ...(index === undefined ? {} : { index }) }] }, { index: choice });
    const stream = [part(0, 0, "to 415-"), part(1, 0, "in Par"), part(0, 1, "a fine "), part(0, 0, "555-01"), part(1, 0, "is, 9"), part(0, 1, "day"), part(0, 0, "44")];
    expect(JSON.parse(await sent(stream)).map((c: any) => c.choices[0].delta.reasoning_details[0].text)).toEqual(["<redacted>", "in Par", "a fine ", "<redacted>", "is, 9", "day", "<redacted>"]);
    const loose = [part(0, 0, "to 415-"), part(0, undefined, "555-01"), part(0, undefined, "44")];
    expect(JSON.parse(await sent(loose)).map((c: any) => c.choices[0].delta.reasoning_details[0].text)).toEqual(["<redacted>", "<redacted>", "<redacted>"]);
  });

  it.each(["", "true"])("a long stream of a tool call keeps its fields, with the setting %j", async (setting) => {
    process.env.FI_PII_REDACTION = setting;
    const stream = Array.from({ length: 670 }, (_, i) => chunk({ tool_calls: [{ index: 0, function: { arguments: `w${i} ` } }] }));
    expect(await sent(stream)).toBe(JSON.stringify(stream));
  });

  it("a stream with two tool calls: only the pieces of the one with personal data go", async () => {
    const call = (index: number, text: string) => ({ tool_calls: [{ index, function: { arguments: text } }] });
    expect(await deltas({ content: "One mo" }, call(0, "to 415-"), call(1, "in Par"), call(0, "555-01"), { content: "ment." }, call(1, "is, 9"), call(0, "44")))
      .toEqual([{ content: "One mo" }, call(0, "<redacted>"), call(1, "in Par"), call(0, "<redacted>"), { content: "ment." }, call(1, "is, 9"), call(0, "<redacted>")]);
  });

  it("the tokens of a refusal go with its text", async () => {
    const tokens = ["415", "-555", "-0144"].map((token) => ({ token, bytes: [...Buffer.from(token)], logprob: -0.1, top_logprobs: [] }));
    const whole = answer({ created: 17 }, { content: null, refusal: "415-555-0144" });
    whole.choices[0] = { ...whole.choices[0], logprobs: { content: null, refusal: tokens } } as any;
    expect(JSON.parse(await sent(whole)).choices[0]).toMatchObject({ logprobs: "<redacted>", message: { refusal: PHONE } });
    const stream = tokens.map((token) => chunk({ refusal: token.token }, { index: 0, logprobs: { content: null, refusal: [token] } }));
    expect(JSON.parse(await sent(stream)).map((c: any) => c.choices[0].logprobs)).toEqual(["<redacted>", "<redacted>", "<redacted>"]);
  });

  // The tokens as a server with `logprobs` sends them, whatever field the text stands in.
  const PHONES = "Call Ann at 415-555-0144 or write to ann.lee@shop.example.", CLEAN = "The museum in the old town opens at nine.";
  const token = (text: string) => ({ token: text, logprob: -0.1, bytes: [...Buffer.from(text)], top_logprobs: [{ token: text, logprob: -0.1, bytes: [...Buffer.from(text)] }] });
  const codes = (text: string) => [...text].map((letter) => letter.charCodeAt(0));
  const lists: [string, (pieces: string[]) => object][] = [
    ["logprobs", (pieces) => ({ logprobs: { content: pieces.map(token) } })],
    ["logprobs as lists of texts", (pieces) => ({ logprobs: { tokens: pieces, text_offset: pieces.map(() => 0) } })],
    ["a list of numbers with a name that nobody knows yet", (pieces) => ({ meta: { codes: codes(pieces.join("")) } })],
  ];
  const fields: [string, (text: string) => object][] = [
    ["reasoning", (reasoning) => ({ reasoning })],
    ["reasoning_details", (text) => ({ reasoning_details: [{ type: "reasoning.text", text, index: 0 }] })],
    ["a tool", (text) => ({ tool_calls: [{ index: 0, function: { arguments: text } }] })],
  ];
  it.each(lists.flatMap(([list, tokens]) => fields.map(([field, delta]) => [list, field, tokens, delta] as const)))("%s go with the text they repeat, in %s, streamed and whole", async (_list, _field, tokens, delta) => {
    const [name] = Object.keys(tokens(["a"]));
    const listOf = (choice: any) => name === "meta" ? choice.meta.codes : choice[name];
    for (const [text, changed] of [[PHONES, true], [CLEAN, false]] as const) {
      const pieces = cut(text, 4);
      const stream = [...pieces.map((piece) => chunk(delta(piece), { index: 0, ...tokens([piece]) })), chunk(delta("The end."), { index: 1, ...tokens(["The end."]) })];
      const chunks = JSON.parse(await sent(stream));
      if (changed) expect(chunks.map((c: any) => listOf(c.choices[0]))).toEqual([...pieces.map(() => "<redacted>"), listOf(stream[pieces.length].choices[0])]);
      else expect(chunks).toEqual(stream);
      const whole = answer({ created: 17 }, { content: null, ...delta(text) });
      whole.choices = [{ ...whole.choices[0], ...tokens(pieces) }, { ...answer().choices[0], index: 1, ...tokens(["The end."]) } as any];
      const { choices } = JSON.parse(await sent(whole));
      if (changed) expect(choices.map(listOf)).toEqual(["<redacted>", listOf(whole.choices[1])]);
      else expect(choices).toEqual(whole.choices);
    }
  });

  it("the tokens go too when the server leaves out the text they make up", async () => {
    const pieces = cut(PHONES, 4), stream = pieces.map((piece) => chunk({}, { index: 0, logprobs: { content: [token(piece)] } }));
    expect(JSON.parse(await sent(stream)).map((c: any) => c.choices[0].logprobs)).toEqual(pieces.map(() => "<redacted>"));
    const whole = answer({ created: 17 });
    whole.choices[0] = { ...whole.choices[0], logprobs: { content: pieces.map(token) } } as any;
    expect(JSON.parse(await sent(whole)).choices[0]).toEqual({ ...whole.choices[0], logprobs: "<redacted>" });
  });

  it("the tokens go too when the first pass, without the setting, already hid the text", async () => {
    delete process.env.FI_PII_REDACTION;
    // Its own text: the first pass takes a long `token` for a credential and hides that text from then on.
    const pieces = cut("Ring Bo Kay on 415-555-0177 or send a line to bo.kay@shop.example soon.", 25), exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(exporter, { traceConfig: { piiRedaction: true } }))] });
    const span = new FITracer({ tracer: provider.getTracer("test") }).startSpan("chat");
    const raw = JSON.stringify(pieces.map((refusal) => chunk({ refusal }, { index: 0, logprobs: { content: null, refusal: [token(refusal)] } })));
    rememberProviderResponse(span.spanContext(), { "raw.output": raw }, "openai.chat");
    span.setAttributes({ "raw.output": raw });
    span.end();
    const sentChunks = JSON.parse(exporter.getFinishedSpans()[0].attributes["raw.output"] as string);
    expect(sentChunks.map((c: any) => [c.choices[0].delta.refusal, c.choices[0].logprobs])).toEqual(pieces.map(() => ["<redacted>", "<redacted>"]));
  });

  it.each<[string, object, object]>([
    ["token_ids: null", { token_ids: null }, {}],
    ["a number and a truth value under such a name", { access_token: 5, secret: true }, {}],
    ["a signature", {}, { signature: "c2lnbmF0dXJl", reasoning: "Look it up." }],
  ])("the tokens of a harmless answer stay beside a field that its name hides: %s", async (_name, more, message) => {
    const pieces = cut(CLEAN, 4), all = { content: pieces.map(token) };
    const whole = answer({ created: 17 }, message);
    whole.choices[0] = { ...whole.choices[0], ...more, logprobs: all } as any;
    expect(JSON.parse(await sent(whole)).choices[0].logprobs).toEqual(all);
    const stream = pieces.map((piece) => chunk({ content: piece, ...message }, { index: 0, ...more, logprobs: { content: [token(piece)] } }));
    expect(JSON.parse(await sent(stream)).map((c: any) => c.choices[0].logprobs)).toEqual(pieces.map((piece) => ({ content: [token(piece)] })));
  });

  const list = (length: number, make: (i: number) => unknown) => Array.from({ length }, (_, i) => make(i));
  const number = (i: number) => Math.sin(i * 1.7) * 0.03;
  const nested = (levels: number): unknown => levels ? { inner: nested(levels - 1) } : { at: 4155550142 };
  it.each<[string, object, boolean]>([
    ["an embedding with 3,072 numbers", { data: [{ embedding: list(3072, number) }] }, true],
    ["two embeddings with 1,536 numbers", { data: list(2, () => ({ embedding: list(1536, number) })) }, true],
    ["coordinates", { boxes: list(1500, (i) => [number(i), number(i + 1)]) }, true],
    ["a table", { rows: list(700, (i) => ({ id: i, phone: 4155550100 + i, name: `Ann ${i}`, at: 1798690616 + i })) }, true],
    ["a long history with an address after a line break", { messages: list(700, (i) => ({ role: "user", content: i ? `Hello ${i}` : "Write to:\njo@shop.example" })) }, true],
    ["more numbers than the export step reads", { data: [{ embedding: list(6000, number) }] }, false],
    ["more values than the export step reads", { rows: list(3500, (i) => [i, 4155550100 + i, i, i, i]) }, false],
    ["more levels than the export step reads", { deep: nested(30) }, false],
  ])("a span with large JSON in three attributes keeps its fields: %s", (_name, value, valid) => {
    const exporter = new InMemorySpanExporter(), text = JSON.stringify(value);
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(exporter))] });
    const span = new FITracer({ tracer: provider.getTracer("test") }).startSpan("tool", { attributes: { "input.value": "Hello", "gen_ai.request.model": "gpt-4o" } });
    span.setAttributes({ "output.value": text, "raw.output": text, "gen_ai.output.messages": text, "gen_ai.usage.total_tokens": 15 });
    span.end();
    const { attributes } = exporter.getFinishedSpans()[0];
    expect(attributes).toMatchObject({ "input.value": "Hello", "gen_ai.request.model": "gpt-4o", "gen_ai.usage.total_tokens": 15 });
    for (const key of ["output.value", "raw.output", "gen_ai.output.messages"]) {
      const sentText = attributes[key] as string;
      expect(sentText).toMatch(/<[A-Z_]+>/);
      expect(sentText).not.toMatch(/415555\d{4}|jo@shop/);
      if (valid) expect(Object.keys(JSON.parse(sentText))).toEqual(Object.keys(value));
      else expect(() => JSON.parse(sentText)).toThrow();
    }
  });

  /** The span of an embeddings call as `@traceai/openai` writes it: the answer, and the vector of each text as a list. */
  const embedding = (vectors: unknown[], more: object = {}) => {
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(exporter))] });
    const span = new FITracer({ tracer: provider.getTracer("test") }).startSpan("embeddings", { attributes: { "input.value": '["Hello"]', "gen_ai.request.model": "text-embedding-3-large" } });
    span.setAttributes({
      ...Object.fromEntries(vectors.map((vector, i) => [`embedding.embeddings.${i}.embedding.vector`, vector])) as any,
      "raw.output": JSON.stringify({ data: vectors.map((vector, index) => ({ index, embedding: vector })) }), "gen_ai.usage.total_tokens": 4, ...more,
    });
    span.end();
    return exporter.getFinishedSpans()[0].attributes;
  };
  let seed = 7;
  const random = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648 * 0.12 - 0.06; };
  const written = [(value: number) => Number(value.toFixed(8)), Math.fround];
  it.each([[4, 1536], [100, 1536], [2, 3072]])("an embeddings call with %i x %i numbers has too many of them and is given up", (texts, length) => {
    for (const write of written) expect(embedding(list(texts, () => list(length, () => write(random()))))).toEqual({});
  });

  it.each([[1, 3072], [2, 1536], [3, 1024], [3, 1536]])("an embeddings call with %i x %i numbers keeps its fields, whatever its numbers look like", (texts, length) => {
    for (const write of written) for (let call = 0; call < 3; call++) {
      const attributes = embedding(list(texts, () => list(length, () => write(random()))));
      expect(attributes).toMatchObject({ "input.value": '["Hello"]', "gen_ai.request.model": "text-embedding-3-large", "gen_ai.usage.total_tokens": 4 });
      expect(JSON.parse(attributes["raw.output"] as string).data).toHaveLength(texts);
      expect(attributes[`embedding.embeddings.${texts - 1}.embedding.vector`]).toHaveLength(length);
    }
  });

  it("a card number and a known secret in a long list of numbers stay hidden", () => {
    registerSecret("90817263540918");
    const vector = [...list(1500, (i) => i / 8), 4111111111111111, 90817263540918, 4155550142];
    for (const form of [vector, vector.map(String)]) {
      const attributes = embedding([form], { "output.value": "It was 90817263540918." });
      expect(attributes["gen_ai.usage.total_tokens"]).toBe(4);
      expect(JSON.stringify(attributes)).not.toMatch(/4111111111111111|90817263540918|4155550142/);
    }
  });

  it("each number of a list is judged by itself, next to numbers that stay", () => {
    registerSecret("73005519281");
    registerSecret("48151623");
    const filter = privacyFilter({ piiRedaction: true });
    const clean = (list: unknown[]) => filter.admissionAttributes({ "embedding.embeddings.0.embedding.vector": list as any })["embedding.embeddings.0.embedding.vector"];
    expect(clean([0.5, -3, 1e-7, 4155550142, 4111111111111, 48151623, 73005519281, 415, 555, 142])).toEqual([0.5, -3, 1e-7, PHONE, "<CREDIT_CARD>", "<redacted>", "<redacted>", 415, 555, 142]);
    expect(clean(["0.5", "4155550142", "48151623", "0.<PHONE_NUMBER>", "-1"])).toEqual(["0.5", PHONE, "<redacted>", "0.<PHONE_NUMBER>", "-1"]);
    expect(clean([0.5, 4111111111111111, 2])).toEqual([0.5, "<CREDIT_CARD>", 2]);
    expect(clean([0.5, 2, Infinity])).toEqual([0.5, 2, "Infinity"]);
  });

  it("a list of a class of the application is read without its methods", () => {
    const called: string[] = [];
    class Vector extends Array<number> {
      map(...args: any[]): any { called.push("map"); return (super.map as any)(...args); }
      some(...args: any[]): any { called.push("some"); return (super.some as any)(...args); }
    }
    const attributes = privacyFilter({ piiRedaction: true }).admissionAttributes({ "embedding.embeddings.0.embedding.vector": Vector.from([0.5, 4155550142, 2]) as any });
    expect(attributes["embedding.embeddings.0.embedding.vector"]).toEqual([0.5, PHONE, 2]);
    expect(called).toEqual([]);
  });

  it("a known secret that spans two neighbours stays hidden in JSON", () => {
    registerSecret("1500.75,2125");
    const attributes = embedding([[0.5, 1500.75, 2125, 3]]);
    expect(attributes["raw.output"]).not.toContain("1500.75,2125");
  });

  it("the numbers in a list with the name of a credential are still known to the other attributes", () => {
    const attributes = embedding([[1, 2]], { "output.value": JSON.stringify({ access_token: list(1500, (i) => 7000123400000 + i) }), "input.value": "It was 7000123400007." });
    expect(attributes["input.value"]).toBe("It was <redacted>.");
  });

  it("a password in large JSON is still known to the other attributes", () => {
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(exporter))] });
    const span = new FITracer({ tracer: provider.getTracer("test") }).startSpan("tool");
    span.setAttributes({ "output.value": JSON.stringify({ rows: list(3500, (i) => [i, 4155550100 + i]), password: "made-up-winter-07" }), "input.value": "It says made-up-winter-07 there." });
    span.end();
    expect(exporter.getFinishedSpans()[0].attributes["input.value"]).toBe("It says <redacted> there.");
  });

  it("a message beside the delta that grows with every chunk is read as a whole", async () => {
    const pieces = cut(PHONES, 4), stream = pieces.map((piece, i) => chunk({ content: piece }, { index: 0, message: { role: "assistant", content: pieces.slice(0, i + 1).join("") } }));
    expect(JSON.parse(await sent(stream)).map((c: any) => [c.choices[0].delta.content, c.choices[0].message.content])).toEqual(pieces.map(() => ["<redacted>", "<redacted>"]));
  });

  it("a text beside the choices: one in pieces goes, one that stands whole in every chunk keeps the rest of its words", async () => {
    const pieces = cut(PHONES, 4), more = { citations: ["https://shop.example/a"], search_results: [{ snippet: "Call 415-555-0144", title: "Shop" }] };
    const chunks = JSON.parse(await sent(pieces.map((piece) => ({ ...chunk({}), ...more, notes: { text: piece }, codes: codes(piece) }))));
    expect(chunks).toEqual(pieces.map(() => ({ ...chunk({}), ...more, search_results: [{ snippet: `Call ${PHONE}`, title: "Shop" }], notes: { text: "<redacted>" }, codes: "<redacted>" })));
  });

  it("a field that holds the same date in every chunk stays", async () => {
    const stream = Array.from({ length: 5 }, () => ({ ...chunk({ content: "Hi", day: "2026-12-31" }), day: "2026-12-31" }));
    expect(await sent(stream)).toBe(JSON.stringify(stream));
  });

  it("the tokens of the prompt go when a rule changes the prompt, and stay when none does", async () => {
    const more = (text: string) => ({ created: 17, prompt_logprobs: [null, ...codes(text).map((id) => ({ [id]: { logprob: -0.1, rank: 1 } }))] });
    for (const response of [answer(more(PHONES)), [{ ...chunk({ content: "Hi" }), ...more(PHONES) }, chunk({ content: "." })]]) {
      const [first] = [JSON.parse(await sent(response, undefined, PHONES))].flat();
      expect(first.prompt_logprobs).toBe("<redacted>");
    }
    for (const response of [answer(more(CLEAN)), [{ ...chunk({ content: "Hi" }), ...more(CLEAN) }]]) expect(JSON.parse(await sent(response, undefined, CLEAN))).toEqual(response);
  });

  it("without the setting the tokens stay as they are", async () => {
    delete process.env.FI_PII_REDACTION;
    const stream = cut(PHONES, 4).map((piece) => ({ ...chunk({ reasoning: piece }, { index: 0, logprobs: { content: [token(piece)] }, codes: codes(piece) }), prompt_logprobs: [{ 415: { rank: 1 } }] }));
    expect(await sent(stream, undefined, PHONES)).toBe(JSON.stringify(stream));
    const whole = answer({}, { reasoning: PHONES });
    whole.choices[0] = { ...whole.choices[0], logprobs: { content: cut(PHONES, 4).map(token) }, codes: codes(PHONES) } as any;
    expect(await sent(whole, undefined, PHONES)).toBe(JSON.stringify(whole));
  });

  it("without the setting a stream stays as it is", async () => {
    delete process.env.FI_PII_REDACTION;
    const stream = [chunk({ tool_calls: [{ index: 0, function: { arguments: "to 415-" } }] }), chunk({ tool_calls: [{ index: 0, function: { arguments: "555-0144" } }] }), chunk({ refusal: "415-" }), chunk({ refusal: "555-0144" })];
    expect(await sent(stream)).toBe(JSON.stringify(stream));
  });

  it("an email address at the start of a line", async () => {
    const raw = await sent(answer({ created: 17 }, { content: "Write to:\njo@shop.example" }));
    expect(JSON.parse(raw)).toEqual(answer({ created: 17 }, { content: "Write to: <EMAIL_ADDRESS>" }));
  });

  it("through register(): a prompt with an address after a line break and with numbers stays JSON", async () => {
    const saved = { ...process.env }, bodies: string[] = [];
    const server = createServer((request, response) => {
      let body = "";
      request.on("data", (part) => { body += part; }).on("end", () => { bodies.push(body); response.setHeader("content-type", "application/json").end("{}"); });
    }).listen(0, "127.0.0.1");
    await once(server, "listening");
    try {
      Object.assign(process.env, { FI_BASE_URL: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, FI_API_KEY: "made-up-api", FI_SECRET_KEY: "made-up-secret" });
      const provider = register({ projectName: "shop", projectType: ProjectType.OBSERVE, batch: false, setGlobalTracerProvider: false });
      const prompt = (phone: unknown, mail: string, at: unknown) => ({ messages: [{ role: "user", content: `Write to:${mail}` }], phone, at });
      const text = JSON.stringify(prompt(4155550142, "\njo@shop.example", 1798690616));
      const span = new FITracer({ tracer: provider.getTracer("test") }).startSpan("chat", { attributes: { "input.value": text } });
      span.setAttribute("output.value", text);
      span.end();
      await provider.forceFlush();
      await provider.shutdown();
      const { attributes } = JSON.parse(bodies.join("")).resourceSpans[0].scopeSpans[0].spans[0];
      for (const key of ["input.value", "output.value"]) {
        expect(JSON.parse(attributes.find((attribute: any) => attribute.key === key).value.stringValue)).toEqual(prompt(PHONE, " <EMAIL_ADDRESS>", PHONE));
      }
    } finally {
      process.env = saved;
      server.close();
    }
  });

  it("a phone number stays hidden in the answer and in the arguments of a tool, as text and as a number", async () => {
    const args = JSON.stringify({ call: 4155550142, or: "415-555-0143" });
    const raw = await sent(answer({}, { content: "Call 415-555-0144.", tool_calls: [{ id: "call_1", type: "function", function: { name: "dial", arguments: args } }] }));
    const { message } = JSON.parse(raw).choices[0];
    expect(message.content).toBe(`Call ${PHONE}.`);
    expect(message.tool_calls[0].function.name).toBe("dial");
    expect(raw).not.toMatch(/555/);
  });
});

describe("redactPiiInValue", () => {
  it("replaces the same characters as before, with quotes around a number", () => {
    const text = JSON.stringify({ "415-555-0142": [4155550142, "a \\\" 4155550143", { b: 12, c: 0.4155550144 }], ip: "10.1.2.3" }, null, 2);
    const clean = redactPiiInValue(text);
    expect(JSON.parse(clean)).toEqual({ [PHONE]: [PHONE, `a \\" ${PHONE}`, { b: 12, c: `0.${PHONE}` }], ip: "<IP_ADDRESS>" });
    expect(clean.replace(`: "0.${PHONE}"`, `: 0.${PHONE}`).replace(`\n    "${PHONE}",`, `\n    ${PHONE},`)).toBe(redactPiiInString(text));
  });

  it("a control character before an address or a card number", () => {
    expect(JSON.parse(redactPiiInValue(JSON.stringify(["a\u0001jo@shop.example", "b\u0001 4111 1111 1111 1111", "C:\\new\\jo@shop.example"]))))
      .toEqual(["a <EMAIL_ADDRESS>", "b <CREDIT_CARD>", "C:\\new\\<EMAIL_ADDRESS>"]);
  });

  it("an emoji before an address or a number is whole or away, as an escape and as a character", () => {
    const text = JSON.stringify({ "📧jo@shop.example": ["📧jo@shop.example", "😀.4111 1111 1111 1111", "😀 4155550142 😀", "电jo@shop.example"], at: 4155550142 });
    const escaped = text.replace(/[^\x00-\x7f]/g, (c) => `\\u${c.charCodeAt(0).toString(16)}`);
    expect(JSON.parse(redactPiiInValue(text))).toEqual({ "📧<EMAIL_ADDRESS>": ["📧<EMAIL_ADDRESS>", "😀.<CREDIT_CARD>", `😀 ${PHONE} 😀`, "电<EMAIL_ADDRESS>"], at: PHONE });
    for (const written of [escaped, escaped.replace(/\\u\w{4}/g, (escape) => `\\u${escape.slice(2).toUpperCase()}`)]) {
      expect(JSON.parse(redactPiiInValue(written))).toEqual({ " <EMAIL_ADDRESS>": [" <EMAIL_ADDRESS>", " <CREDIT_CARD>", `😀 ${PHONE} 😀`, " <EMAIL_ADDRESS>"], at: PHONE });
    }
  });

  it.each([
    ["a first half, as an escape", '[{"content":"Hi \\ud83d","created":1798690616}]', "Hi "],
    ["a second half, as an escape", '[{"content":"\\uDCE7 Hi","created":1798690616}]', " Hi"],
    ["a first half, as a character", '[{"content":"Hi \ud83d","created":1798690616}]', "Hi "],
    ["a second half, as a character", '[{"content":"\udce7 Hi","created":1798690616}]', " Hi"],
    ["halves next to whole ones", '[{"content":"\\ud83d\\ud83d\\udce7\\udce7 \ud83d📧\udce7","created":1798690616}]', "📧 📧"],
    ["a whole one, half escape and half character", '[{"content":"\\ud83d\udce7 \ud83d\\udce7","created":1798690616}]', "📧 📧"],
    ["the name of an escape as text", '[{"content":"\\\\ud83d \\\\\\ud83d","created":1798690616}]', "\\ud83d \\"],
  ])("a text that was cut inside an emoji has no half of it next to a replaced number: %s", (_name, text, content) => {
    expect(JSON.parse(redactPiiInValue(text))).toEqual([{ content, created: PHONE }]);
    const untouched = text.replace("1798690616", "17");
    expect(redactPiiInValue(untouched)).toBe(untouched);
  });

  it("a long text takes time in proportion to its length", () => {
    const text = (numbers: number) => JSON.stringify([4155550142, "9".repeat(1_000_000), "\\\"<A>".repeat(200_000), ...Array(numbers).fill(4155550142)]);
    for (const numbers of [3_000, 20_000]) {
      const long = text(numbers), start = performance.now(), clean = redactPiiInValue(long);
      expect(performance.now() - start).toBeLessThan(5_000);
      if (numbers === 3_000) expect(JSON.parse(clean).at(-1)).toBe(PHONE);
    }
  });

  it.each(["[INFO] call 4155550142", "{call} 4155550142", "4155550142", '{"cut": 4155550142, "b', '{"text": "call 415-555-0142"}'])("does not change how %s is written", (text) => {
    expect(redactPiiInValue(text)).toBe(redactPiiInString(text));
    expect(redactPiiInValue(text)).toContain(PHONE);
  });
});
