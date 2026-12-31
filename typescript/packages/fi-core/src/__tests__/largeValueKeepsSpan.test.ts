// A value with very many parts (rows of a tool result, messages of a long conversation) does not take the other attributes of
// its span with it: it is kept, or replaced alone, and what it names as a credential is hidden in the whole span.
import type { Attributes } from "@opentelemetry/api";
import { privacyFilter } from "../export-privacy";
import { rememberProviderResponse } from "../privacy-runtime";
import { getRegisteredSecrets } from "../secrets";
import { REDACTED_VALUE } from "../trace/trace-config/constants";
import type { TraceConfigOptions } from "../trace/trace-config/types";

const secretKey = Symbol.for("traceai.secrets");
let savedRegistry: PropertyDescriptor | undefined;
beforeEach(() => {
  savedRegistry = Object.getOwnPropertyDescriptor(globalThis, secretKey);
  Reflect.deleteProperty(globalThis, secretKey);
});
afterEach(() => {
  Reflect.deleteProperty(globalThis, secretKey);
  if (savedRegistry) Object.defineProperty(globalThis, secretKey, savedRegistry);
});

const context = () => ({ traceId: "1".repeat(32), spanId: "2".repeat(16), traceFlags: 1 });
function exported(attributes: Attributes, options: TraceConfigOptions = {}, ctx = context()): any {
  const raw: any = { _spanContext: ctx, spanContext: () => ctx, name: "call", attributes, kind: 0, startTime: [1, 0], endTime: [2, 0], _duration: [1, 0],
    ended: true, droppedAttributesCount: 0, droppedEventsCount: 0, droppedLinksCount: 0, status: { code: 1 }, resource: { attributes: {} },
    instrumentationScope: { name: "s" }, events: [], links: [] };
  return privacyFilter(options).span(raw);
}
const row = (i: number) => ({ id: i, name: `name ${i}`, city: "Paris", amount: i * 3, open: true });
const rows = (count: number) => JSON.stringify(Array.from({ length: count }, (_, i) => row(i)));
const messages = (count: number) => JSON.stringify(Array.from({ length: count }, (_, i) => ({ role: i % 2 ? "assistant" : "user", content: `message ${i}` })));
const usual = { "gen_ai.request.model": "m", "gen_ai.usage.input_tokens": 3, "output.value": "fine" };
const SECRET = "synthetic-violet-pear-7741";

test.each([
  ["a tool result of 2,000 rows", rows(2_000)],
  ["a conversation of 3,000 messages", messages(3_000)],
  ["5,000 texts to embed", JSON.stringify(Array.from({ length: 5_000 }, (_, i) => `text ${i}`))],
  ["a tool result in a message", JSON.stringify([{ role: "tool", content: rows(2_000) }])],
])("%s is kept whole", (_name, value) => {
  expect(exported({ ...usual, "input.value": value }).attributes).toEqual({ ...usual, "input.value": value });
});

test("the same long conversation in three attributes is kept whole", () => {
  const value = messages(2_000), attributes = { ...usual, "input.value": value, "raw.input": value, "gen_ai.input.messages": value };
  expect(exported(attributes).attributes).toEqual(attributes);
});

test.each([
  ["rows", rows(6_000)],
  ["numbers", JSON.stringify(Array.from({ length: 30_000 }, (_, i) => i))],
  ["rows in a message", JSON.stringify([{ role: "tool", content: rows(6_000) }])],
  ["rows in a sentence", `The rows: ${rows(6_000)} That was all.`],
])("a value with too many parts is replaced alone: %s", (_name, value) => {
  const { attributes, name, status } = exported({ ...usual, "input.value": value });
  expect(attributes).toEqual({ ...usual, "input.value": REDACTED_VALUE });
  expect([name, status]).toEqual(["call", { code: 1 }]);
});

// The value itself is not exported; what it names must not be readable elsewhere in the span.
test.each([
  ["at the end of the rows", `[${rows(6_000).slice(1, -1)},{"api_key":"${SECRET}"}]`],
  ["in JSON text inside it", JSON.stringify([...JSON.parse(rows(6_000)), { content: JSON.stringify({ headers: { authorization: `Bearer ${SECRET}` } }) }])],
  ["in an address inside it", JSON.stringify([...JSON.parse(rows(6_000)), { url: `https://files.test/a?api_key=${SECRET}` }])],
  ["in more than 4,096 members", JSON.stringify({ ...Object.fromEntries(Array.from({ length: 17_000 }, (_, i) => [`f${i}`, i])), password: SECRET })],
])("a credential named %s is hidden in the other values", (_name, value) => {
  const { attributes } = exported({ ...usual, "input.value": value, note: `connected with ${SECRET} to it` });
  expect(attributes["input.value"]).toBe(REDACTED_VALUE);
  expect(attributes.note).toMatch(/^connected with \S+ to it$/);
  expect(JSON.stringify(attributes)).not.toContain(SECRET);
  expect(getRegisteredSecrets()).toContain(SECRET);
});

test.each(["hideInputs", "hideInputText", "hideInputMessages", "hideOutputs", "hideOutputText", "hideOutputMessages", "hideInputImages"] as const)("%s hides large values as small ones", flag => {
  for (const key of ["input.value", "raw.input", "gen_ai.input.messages", "output.value", "raw.output", "gen_ai.output.messages"]) {
    const small = exported({ note: "kept", [key]: messages(2) }, { [flag]: true }).attributes;
    for (const count of [3_000, 9_000]) {
      const large = exported({ note: "kept", [key]: messages(count) }, { [flag]: true }).attributes;
      expect(large.note).toBe("kept");
      expect(Object.keys(large)).toEqual(Object.keys(small));
      if (!String(small[key]).includes("message 1")) expect(String(large[key])).not.toContain("message 1");
    }
  }
});

test("hideEmbeddingVectors replaces a large list of vectors alone", () => {
  const vectors = JSON.stringify({ data: Array.from({ length: 20 }, () => ({ embedding: Array.from({ length: 1_536 }, () => 0.314159) })) });
  const { attributes } = exported({ ...usual, "output.value": vectors }, { hideEmbeddingVectors: true });
  expect(attributes).toMatchObject({ "gen_ai.request.model": "m", "gen_ai.usage.input_tokens": 3 });
  expect(attributes["output.value"]).not.toContain("0.314159");
});

test("a response with very many token probabilities is replaced alone", () => {
  const token = (i: number) => ({ token: `t${i}`, logprob: -0.1, bytes: [1, 2, 3], top_logprobs: Array.from({ length: 5 }, () => ({ token: "x", logprob: -1, bytes: [1] })) });
  const body = JSON.stringify({ id: "r", choices: [{ index: 0, message: { role: "assistant", content: "hi" }, logprobs: { content: Array.from({ length: 1_000 }, (_, i) => token(i)) } }] });
  const ctx = context(), attributes = { ...usual, "raw.output": body };
  rememberProviderResponse(ctx, { "raw.output": body }, "openai.chat");
  expect(exported(attributes, {}, ctx).attributes).toEqual({ ...usual, "raw.output": REDACTED_VALUE });
});

test("a span whose values cannot be read for credentials is still exported without content", () => {
  const value = JSON.stringify(Array.from({ length: 300_000 }, () => 1));
  const { attributes, name } = exported({ ...usual, "input.value": value, note: "private note" });
  expect(attributes).toEqual({});
  expect(name).toBe("<unknown: host-truncated>");
});
