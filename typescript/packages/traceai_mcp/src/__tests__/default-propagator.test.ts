import {
  context,
  propagation,
  ROOT_CONTEXT,
  trace,
  TraceFlags,
} from "@opentelemetry/api";
import { AsyncLocalStorageContextManager } from "@opentelemetry/context-async-hooks";
import { MCPInstrumentation, MCPTransport } from "../mcp";

const traceId = "11111111111111111111111111111111";
const spanId = "2222222222222222";
const traceparent = `00-${traceId}-${spanId}-01`;
const instrumentation = new MCPInstrumentation({
  instrumentationConfig: { enabled: false },
});

beforeEach(() => {
  context.setGlobalContextManager(
    new AsyncLocalStorageContextManager().enable(),
  );
});
afterEach(() => {
  instrumentation.disable();
  context.disable();
  propagation.disable();
});

/** Sends one request under a span and receives one that carries `meta`. */
async function exchange(meta: Record<string, string>) {
  const sent: { params: { _meta: Record<string, string> } }[] = [];
  let received: string | undefined;
  const transport = {
    async start() {},
    async send(message: (typeof sent)[number]) {
      sent.push(message);
    },
    async close() {},
    onmessage() {
      received = trace.getSpanContext(context.active())?.traceId;
    },
  };
  instrumentation.instrumentTransport(transport as unknown as MCPTransport);
  const request = { jsonrpc: "2.0", id: 1, method: "tools/list" };
  const parent = trace.setSpanContext(ROOT_CONTEXT, {
    traceId,
    spanId,
    traceFlags: TraceFlags.SAMPLED,
  });
  await context.with(parent, () => transport.send(request as never));
  Reflect.apply(transport.onmessage, transport, [
    { ...request, params: { _meta: meta } },
  ]);
  return { sent: sent[0].params._meta, received };
}

it("carries W3C trace context in MCP requests when the application has no propagator", async () => {
  expect(await exchange({ traceparent })).toEqual({
    sent: { traceparent },
    received: traceId,
  });
  expect(propagation.fields()).toEqual([]);
});

it.each([
  ["its own format", ["b3"], { b3: "app" }],
  ["nothing", [], {}],
])(
  "uses only the propagator that the application registered, which sends %s",
  async (_name, fields: string[], sent) => {
    propagation.setGlobalPropagator({
      fields: () => fields,
      inject: (_context, carrier) => {
        Object.assign(carrier, sent);
      },
      extract: (active) => active,
    });
    expect(await exchange({ traceparent })).toEqual({
      sent,
      received: undefined,
    });
  },
);
