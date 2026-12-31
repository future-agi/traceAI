import { Attributes, context, ROOT_CONTEXT } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { BasicTracerProvider, InMemorySpanExporter, ReadableSpan, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { FITracer } from "../trace/trace-config/FITracer";
import { setAttributes, setSession } from "../trace/contextAttributes";
import { privacyFilter } from "../export-privacy";
import type { TraceConfigOptions } from "../trace/trace-config/types";

// The session id is recorded as session.id only. gen_ai.conversation.id is there
// when the span or the context attributes set it.

const SESSION = "session.id";
const CONVERSATION = "gen_ai.conversation.id";

const env = { ...process.env };
beforeEach(() => {
  for (const key of Object.keys(process.env)) if (/^(FI_|OTEL_)/.test(key)) delete process.env[key];
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
});
afterEach(() => { context.disable(); process.env = { ...env }; });

type Start = (tracer: FITracer, name: string, attributes: Attributes | undefined, ctx: ReturnType<typeof context.active>) => void;
const starts: [string, Start][] = [
  ["startSpan", (tracer, name, attributes, ctx) => tracer.startSpan(name, { attributes }, ctx).end()],
  ["startActiveSpan", (tracer, name, attributes, ctx) => tracer.startActiveSpan(name, { attributes }, ctx, span => span.end())],
];

async function record(start: Start, ctx: ReturnType<typeof context.active>, attributes?: Attributes, traceConfig: TraceConfigOptions = { piiRedaction: false }): Promise<ReadableSpan> {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  try {
    start(new FITracer({ tracer: provider.getTracer("conversation-test"), traceConfig }), "span", attributes, ctx);
    const spans = exporter.getFinishedSpans();
    expect(spans).toHaveLength(1);
    return spans[0];
  } finally { await provider.shutdown(); }
}

describe.each(starts)("%s", (_name, start) => {
  test("a session, from the context or of the span, is recorded once", async () => {
    const ctx = setSession(ROOT_CONTEXT, { sessionId: "s-1" }), span = await record(start, ctx);
    expect(span.attributes).toEqual({ [SESSION]: "s-1" });
    expect(privacyFilter().span(span).attributes).toEqual({ [SESSION]: "s-1" });
    expect((await record(start, ctx, { [SESSION]: "s-2" })).attributes).toEqual({ [SESSION]: "s-2" });
  });

  test("an explicit conversation id is kept", async () => {
    const span = await record(start, setSession(ROOT_CONTEXT, { sessionId: "s-1" }), { [CONVERSATION]: "c-9" });
    expect(span.attributes[SESSION]).toBe("s-1");
    expect(span.attributes[CONVERSATION]).toBe("c-9");
  });

  test("an explicit conversation id in context attributes is kept", async () => {
    const span = await record(start, setAttributes(setSession(ROOT_CONTEXT, { sessionId: "s-1" }), { [CONVERSATION]: "c-8" }));
    expect(span.attributes[SESSION]).toBe("s-1");
    expect(span.attributes[CONVERSATION]).toBe("c-8");
  });

  test("a span without a session has neither key", async () => {
    const span = await record(start, ROOT_CONTEXT, { label: "plain" });
    expect(span.attributes).not.toHaveProperty(SESSION);
    expect(span.attributes).not.toHaveProperty(CONVERSATION);
    expect(span.attributes.label).toBe("plain");
  });

  test.each([
    ["person@example.com", "<EMAIL_ADDRESS>"],
    ["conversation-7f3a", "conversation-7f3a"],
  ])("with PII redaction both keys carry the same redacted value: %s", async (id, expected) => {
    const span = await record(start, setSession(ROOT_CONTEXT, { sessionId: id }), { [CONVERSATION]: id }, { piiRedaction: true });
    expect(span.attributes[SESSION]).toBe(expected);
    expect(span.attributes[CONVERSATION]).toBe(expected);
    const exported = privacyFilter({ piiRedaction: true }).span(span);
    expect(exported.attributes[SESSION]).toBe(expected);
    expect(exported.attributes[CONVERSATION]).toBe(expected);
  });

  test("a session set later on the span does not add a conversation id", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
    try {
      const span = new FITracer({ tracer: provider.getTracer("conversation-test") }).startSpan("late", {}, ROOT_CONTEXT);
      span.setAttribute(SESSION, "late-session");
      span.end();
      const [finished] = exporter.getFinishedSpans();
      expect(finished.attributes[SESSION]).toBe("late-session");
      expect(finished.attributes).not.toHaveProperty(CONVERSATION);
    } finally { await provider.shutdown(); }
  });
});

test("caller start attributes are not mutated", async () => {
  const attributes = Object.freeze({ [SESSION]: "s-3" });
  const span = await record(starts[0][1], ROOT_CONTEXT, attributes);
  expect(span.attributes[SESSION]).toBe("s-3");
  expect(attributes).toEqual({ [SESSION]: "s-3" });
});

// A copy of an FI span with a cloned context is not an FI span: session.id keeps
// the credential name rule there. A conversation id keeps its value, also when it
// is the same as the session id.
function cloned(native: ReadableSpan, attributes: Attributes): any {
  return { _spanContext: { ...native.spanContext() }, name: "application", kind: 2, startTime: [1, 0], endTime: [2, 0], _duration: [1, 0], attributes,
    status: { code: 1 }, resource: { attributes: {} }, instrumentationScope: { name: "application" }, events: [], links: [] };
}

describe("a span not made by an FI tracer", () => {
  test.each([
    ["plain", "conversation-plain-correlation", "conversation-plain-correlation", { piiRedaction: false }],
    ["PII redaction", "person@example.com", "<EMAIL_ADDRESS>", { piiRedaction: true }],
  ] as const)("keeps a conversation id that is equal to its session.id (%s)", async (_label, id, expected, options) => {
    const native = await record(starts[1][1], setSession(ROOT_CONTEXT, { sessionId: id }), { [CONVERSATION]: id }, options);
    const fi = privacyFilter(options).span(native);
    const other = cloned(native, { [SESSION]: id, [CONVERSATION]: id, "control.label": "public-control" });
    const first = privacyFilter(options).span(other);
    for (const clean of [first, privacyFilter(options).span(first)]) {
      expect(clean.attributes[SESSION]).toBe("<redacted>");
      expect(clean.attributes[CONVERSATION]).toBe(expected);
      expect(clean.attributes["control.label"]).toBe("public-control");
    }
    // The FI span itself keeps both keys as grouping keys.
    expect(fi.attributes[CONVERSATION]).toBe(fi.attributes[SESSION]);
    expect(fi.attributes[SESSION]).toBe(expected);
  });

  test("withheld content gives both keys the same marker", async () => {
    const native = await record(starts[1][1], setSession(ROOT_CONTEXT, { sessionId: "conversation-withheld" }));
    const other = { ...cloned(native, { [SESSION]: "conversation-withheld", [CONVERSATION]: "conversation-withheld" }), droppedAttributesCount: 3 };
    const clean = privacyFilter().span(other);
    expect(clean.attributes[SESSION]).toBe("<redacted>");
    expect(clean.attributes[CONVERSATION]).toBe("<redacted>");
  });

  test("a conversation id with another value keeps its own policy", async () => {
    const native = await record(starts[1][1], setSession(ROOT_CONTEXT, { sessionId: "conversation-own-session" }));
    const other = cloned(native, { [SESSION]: "conversation-own-session", [CONVERSATION]: "conversation-own-value" });
    const clean = privacyFilter().span(other);
    expect(clean.attributes[SESSION]).toBe("<redacted>");
    expect(clean.attributes[CONVERSATION]).toBe("conversation-own-value");
  });

  test("a library's own span on the provider, with one or both ids", async () => {
    const exporter = new InMemorySpanExporter();
    const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
    try {
      for (const attributes of [{ [CONVERSATION]: "conv-1" }, { [SESSION]: "conv-1" }, { [CONVERSATION]: "conv-1", [SESSION]: "conv-1" }]) {
        provider.getTracer("other-library").startSpan("span", { attributes }).end();
      }
      const privacy = privacyFilter();
      expect(exporter.getFinishedSpans().map(span => privacy.span(span).attributes)).toEqual([
        { [CONVERSATION]: "conv-1" },
        { [SESSION]: "<redacted>" },
        { [CONVERSATION]: "conv-1", [SESSION]: "<redacted>" },
      ]);
    } finally { await provider.shutdown(); }
  });
});

describe("a credential in both ids is replaced in both", () => {
  const shaped = ["ghp", "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q7R8"].join("_");
  const known = "violet harbour lantern 4417";

  test.each([
    ["with the shape of a key", shaped, {}],
    ["known from another attribute", known, { "app.api_key": known }],
  ] as [string, string, Attributes][])("%s", async (_label, id, more) => {
    const native = await record(starts[1][1], ROOT_CONTEXT, { [SESSION]: id, [CONVERSATION]: id, ...more });
    const other = cloned(native, { [SESSION]: id, [CONVERSATION]: id, ...more });
    for (const span of [native, other]) {
      const clean = privacyFilter().span(span);
      expect(clean.attributes).toHaveProperty([SESSION]);
      expect(clean.attributes).toHaveProperty([CONVERSATION]);
      expect(JSON.stringify(clean.attributes)).not.toContain(id);
    }
  });
});
