import { trace } from "@opentelemetry/api";
import { resourceFromAttributes } from "@opentelemetry/resources";
import {
  BasicTracerProvider,
  InMemorySpanExporter,
  SimpleSpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import { privacyFilter } from "../export-privacy";
import { registerSecret } from "../secrets";

const savedEnv = { ...process.env };

beforeEach(() => {
  for (const key of Object.keys(process.env)) {
    if (/^(?:FI_|OTEL_)/.test(key)) delete process.env[key];
  }
});

afterEach(() => {
  process.env = { ...savedEnv };
});

test("sequential export across two FI boundaries preserves redacted attribute under attributeValueLengthLimit", async () => {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({
    resource: resourceFromAttributes({ "service.name": "svc" }),
    spanLimits: { attributeValueLengthLimit: 27 },
    spanProcessors: [new SimpleSpanProcessor(exporter)],
  });
  expect(trace.setGlobalTracerProvider(provider)).toBe(true);
  registerSecret("Set-Cook");

  try {
    const rawValue = "Set-Cookie\t: a=1; b=TAILV7";
    expect(rawValue).toHaveLength(26);

    provider
      .getTracer("svc")
      .startSpan("agent.step", { attributes: { "input.value": rawValue } })
      .end();
    await provider.forceFlush();

    const finished = exporter.getFinishedSpans();
    expect(finished).toHaveLength(1);
    const rawSpan = finished[0];

    const first = privacyFilter().span(rawSpan);
    const expected = "<redacted>ie\t: <redacted>";
    expect(expected).toHaveLength(25);
    expect(first.name).toBe("agent.step");
    expect(first.attributes["input.value"]).toBe(expected);
    expect(first.attributes["traceai.capture.host_data_unknown"]).toBeUndefined();
    const firstJson = JSON.stringify(first);
    expect(firstJson).not.toContain("Set-Cook");
    expect(firstJson).not.toContain("TAILV7");
    expect(firstJson).not.toContain("a=1");

    const second = privacyFilter().span(first);
    expect(second.name).toBe("agent.step");
    expect(second.attributes["input.value"]).toBe(expected);
    expect(second.attributes["traceai.capture.host_data_unknown"]).toBeUndefined();
    const secondJson = JSON.stringify(second);
    expect(secondJson).not.toContain("Set-Cook");
    expect(secondJson).not.toContain("TAILV7");
    expect(secondJson).not.toContain("a=1");
  } finally {
    trace.disable();
    await provider.shutdown();
  }
});

test("control: export marks host-truncated when attribute reaches attributeValueLengthLimit", async () => {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({
    resource: resourceFromAttributes({ "service.name": "svc" }),
    spanLimits: { attributeValueLengthLimit: 27 },
    spanProcessors: [new SimpleSpanProcessor(exporter)],
  });
  expect(trace.setGlobalTracerProvider(provider)).toBe(true);
  registerSecret("Set-Cook");

  try {
    const overLimitValue = "Set-Cookie\t: a=1; b=TAILV7_EXTRA";
    expect(overLimitValue.length).toBeGreaterThan(27);

    provider
      .getTracer("svc")
      .startSpan("agent.step", { attributes: { "input.value": overLimitValue } })
      .end();
    await provider.forceFlush();

    const finished = exporter.getFinishedSpans();
    expect(finished).toHaveLength(1);
    const rawSpan = finished[0];
    expect(String(rawSpan.attributes["input.value"])).toHaveLength(27);

    const first = privacyFilter().span(rawSpan);
    expect(first.name).toBe("<unknown: host-truncated>");
    expect(first.attributes["input.value"]).toBe("<unknown: host-truncated>");
    expect(first.attributes["traceai.capture.host_data_unknown"]).toBe(true);

    const serialized = JSON.stringify(first);
    expect(serialized).not.toContain("Set-Cook");
    expect(serialized).not.toContain("TAILV7");
  } finally {
    trace.disable();
    await provider.shutdown();
  }
});

test("control: second boundary marks host-truncated when first-boundary output reaches attributeValueLengthLimit", async () => {
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({
    resource: resourceFromAttributes({ "service.name": "svc" }),
    spanLimits: { attributeValueLengthLimit: 25 },
    spanProcessors: [new SimpleSpanProcessor(exporter)],
  });
  expect(trace.setGlobalTracerProvider(provider)).toBe(true);
  registerSecret("Set-Cook");

  try {
    const rawValue = "Set-Cookie\t: a=1; b=TAIL";
    expect(rawValue).toHaveLength(24);

    provider
      .getTracer("svc")
      .startSpan("agent.step", { attributes: { "input.value": rawValue } })
      .end();
    await provider.forceFlush();

    const finished = exporter.getFinishedSpans();
    expect(finished).toHaveLength(1);
    const rawSpan = finished[0];

    const first = privacyFilter().span(rawSpan);
    const expected = "<redacted>ie\t: <redacted>";
    expect(expected).toHaveLength(25);
    expect(first.name).toBe("agent.step");
    expect(first.attributes["input.value"]).toBe(expected);
    expect(first.attributes["traceai.capture.host_data_unknown"]).toBeUndefined();

    const second = privacyFilter().span(first);
    expect(second.name).toBe("<unknown: host-truncated>");
    expect(second.attributes["input.value"]).toBe("<unknown: host-truncated>");
    expect(second.attributes["traceai.capture.host_data_unknown"]).toBe(true);

    const serialized = JSON.stringify(second);
    expect(serialized).not.toContain("Set-Cook");
    expect(serialized).not.toContain("TAIL");
    expect(serialized).not.toContain("a=1");
  } finally {
    trace.disable();
    await provider.shutdown();
  }
});
