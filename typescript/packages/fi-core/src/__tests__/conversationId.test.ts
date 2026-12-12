import { Attributes, context, ROOT_CONTEXT } from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { BasicTracerProvider, InMemorySpanExporter, ReadableSpan, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { FITracer } from "../trace/trace-config/FITracer";
import { setAttributes, setSession } from "../trace/contextAttributes";
import { privacyFilter } from "../export-privacy";
import type { TraceConfigOptions } from "../trace/trace-config/types";

// A span started by the FI tracer that carries a session id also carries it as
// gen_ai.conversation.id, unless the span sets that key itself.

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
  test("a context session sets both keys", async () => {
    const span = await record(start, setSession(ROOT_CONTEXT, { sessionId: "s-1" }));
    expect(span.attributes[SESSION]).toBe("s-1");
    expect(span.attributes[CONVERSATION]).toBe("s-1");
  });

  test("a span session attribute wins over the context session for both keys", async () => {
    const span = await record(start, setSession(ROOT_CONTEXT, { sessionId: "s-1" }), { [SESSION]: "s-2" });
    expect(span.attributes[SESSION]).toBe("s-2");
    expect(span.attributes[CONVERSATION]).toBe("s-2");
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

  test("context attributes that override the session set both keys", async () => {
    const span = await record(start, setAttributes(setSession(ROOT_CONTEXT, { sessionId: "a" }), { [SESSION]: "b" }));
    expect(span.attributes[SESSION]).toBe("b");
    expect(span.attributes[CONVERSATION]).toBe("b");
  });

  test("a span without a session has neither key", async () => {
    const span = await record(start, ROOT_CONTEXT, { label: "plain" });
    expect(span.attributes).not.toHaveProperty(SESSION);
    expect(span.attributes).not.toHaveProperty(CONVERSATION);
    expect(span.attributes.label).toBe("plain");
  });

  test("an empty or non-string session id sets no conversation id", async () => {
    for (const value of ["", 42]) {
      const span = await record(start, ROOT_CONTEXT, { [SESSION]: value });
      expect(span.attributes).not.toHaveProperty(CONVERSATION);
    }
  });

  test("an undefined span session id sets no conversation id", async () => {
    const span = await record(start, setSession(ROOT_CONTEXT, { sessionId: "s-1" }), { [SESSION]: undefined });
    expect(span.attributes).not.toHaveProperty(SESSION);
    expect(span.attributes).not.toHaveProperty(CONVERSATION);
  });

  test("the exported span carries both keys with the same value", async () => {
    const span = await record(start, setSession(ROOT_CONTEXT, { sessionId: "s-1" }));
    const exported = privacyFilter().span(span);
    expect(exported.attributes[SESSION]).toBe("s-1");
    expect(exported.attributes[CONVERSATION]).toBe("s-1");
    expect(privacyFilter().span(exported).attributes[CONVERSATION]).toBe("s-1");
  });

  test("with PII redaction both keys show the same redacted value", async () => {
    const span = await record(start, setSession(ROOT_CONTEXT, { sessionId: "person@example.com" }), undefined, { piiRedaction: true });
    expect(span.attributes[SESSION]).toBe("<EMAIL_ADDRESS>");
    expect(span.attributes[CONVERSATION]).toBe("<EMAIL_ADDRESS>");
    const exported = privacyFilter({ piiRedaction: true }).span(span);
    expect(exported.attributes[SESSION]).toBe("<EMAIL_ADDRESS>");
    expect(exported.attributes[CONVERSATION]).toBe(exported.attributes[SESSION]);
    expect(JSON.stringify(exported.attributes)).not.toContain("person@example.com");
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
  expect(span.attributes[CONVERSATION]).toBe("s-3");
  expect(attributes).toEqual({ [SESSION]: "s-3" });
});

// A copy of an FI span with a cloned context is not an FI span: session.id keeps
// the credential name rule there, and a conversation id with the same value
// exports as session.id does.
function cloned(native: ReadableSpan, attributes: Attributes): any {
  return { _spanContext: { ...native.spanContext() }, name: "application", kind: 2, startTime: [1, 0], endTime: [2, 0], _duration: [1, 0], attributes,
    status: { code: 1 }, resource: { attributes: {} }, instrumentationScope: { name: "application" }, events: [], links: [] };
}

describe("a span not made by an FI tracer", () => {
  test.each([
    ["plain", "conversation-plain-correlation", { piiRedaction: false }],
    ["PII redaction", "person@example.com", { piiRedaction: true }],
  ] as const)("exports an equal conversation id as its session.id (%s)", async (_label, id, options) => {
    const native = await record(starts[1][1], setSession(ROOT_CONTEXT, { sessionId: id }), undefined, options);
    const fi = privacyFilter(options).span(native);
    const other = cloned(native, { [SESSION]: id, [CONVERSATION]: id, "control.label": "public-control" });
    const first = privacyFilter(options).span(other);
    for (const clean of [first, privacyFilter(options).span(first)]) {
      expect(clean.attributes[SESSION]).toBe("<redacted>");
      expect(clean.attributes[CONVERSATION]).toBe(clean.attributes[SESSION]);
      expect(clean.attributes["control.label"]).toBe("public-control");
      expect(JSON.stringify(clean.attributes)).not.toContain(id);
    }
    // The FI span itself keeps both keys as grouping keys.
    expect(fi.attributes[CONVERSATION]).toBe(fi.attributes[SESSION]);
    expect(fi.attributes[SESSION]).toBe(options.piiRedaction ? "<EMAIL_ADDRESS>" : id);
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
});
