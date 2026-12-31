// PII redaction reads the finished JSON text of an attribute. A number that it replaces becomes a string there, so that
// the text stays JSON: the export step parses the answer of a provider again, and refuses a span when it cannot.
import { resourceFromAttributes } from "@opentelemetry/resources";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { withExportPrivacy } from "../otel";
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

  it("an email address at the start of a line", async () => {
    const raw = await sent(answer({ created: 17 }, { content: "Write to:\njo@shop.example" }));
    expect(JSON.parse(raw)).toEqual(answer({ created: 17 }, { content: "Write to: <EMAIL_ADDRESS>" }));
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
