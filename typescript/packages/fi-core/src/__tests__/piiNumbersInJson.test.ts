// PII redaction reads the finished JSON text of an attribute. A number that it replaces becomes a string there, so that
// the text stays JSON: the export step parses the answer of a provider again, and refuses a span when it cannot.
import { resourceFromAttributes } from "@opentelemetry/resources";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { once } from "node:events";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { ProjectType } from "../fi_types";
import { register, withExportPrivacy } from "../otel";
import { rememberProviderResponse } from "../privacy-runtime";
import { FITracer } from "../trace";
import { redactPiiInString, redactPiiInValue } from "../trace/trace-config/piiRedaction";

const PHONE = "<PHONE_NUMBER>";
const answer = (more: object = {}, message: object = {}) => ({
  id: "chatcmpl-1", object: "chat.completion", created: 1798690616, model: "gpt-4o",
  choices: [{ index: 0, message: { role: "assistant", content: "The museum opens at nine.", ...message }, finish_reason: "stop" }],
  usage: { prompt_tokens: 9, completion_tokens: 6, total_tokens: 15 }, ...more,
});

/** The span of one chat completion as `@traceai/openai` writes it. */
async function sent(response: object, traceConfig?: object) {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ resource: resourceFromAttributes({ project_name: "shop" }), spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(exporter))] });
  const span = new FITracer({ tracer: provider.getTracer("test"), traceConfig }).startSpan("chat");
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
    const text = JSON.stringify([4155550142, "9".repeat(1_000_000), "\\\"<A>".repeat(200_000), ...Array(20_000).fill(4155550142)]);
    const start = performance.now();
    const clean = JSON.parse(redactPiiInValue(text));
    expect(performance.now() - start).toBeLessThan(5_000);
    expect(clean.at(-1)).toBe(PHONE);
  });

  it.each(["[INFO] call 4155550142", "{call} 4155550142", "4155550142", '{"cut": 4155550142, "b', '{"text": "call 415-555-0142"}'])("does not change how %s is written", (text) => {
    expect(redactPiiInValue(text)).toBe(redactPiiInString(text));
    expect(redactPiiInValue(text)).toContain(PHONE);
  });
});
