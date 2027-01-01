import { createServer, Server } from "node:http";
import type { AddressInfo } from "node:net";
import { diag, SpanKind, SpanStatusCode, TraceFlags } from "@opentelemetry/api";
import { ExportResult, ExportResultCode } from "@opentelemetry/core";
import { OTLPExporterError } from "@opentelemetry/otlp-exporter-base";
import { defaultResource } from "@opentelemetry/resources";
import type { ReadableSpan } from "@opentelemetry/sdk-trace-base";
import {
  DEFAULT_OTLP_HTTP_MAX_REQUEST_BYTES,
  OTLP_HTTP_MAX_REQUEST_BYTES_ENV,
  OtlpHttpBatchSplitter,
  OVERSIZE_WARNING_INTERVAL_MS,
  isPayloadTooLargeError,
  resolveHttpMaxRequestBytes,
} from "../otlp-http-batch-split";
import { createSpanExporter } from "../otel";

function makeSpan(name: string, payloadBytes = 0, spanIndex = 0): ReadableSpan {
  const spanId = spanIndex.toString(16).padStart(16, "0");
  const traceId = "1".repeat(32);
  const attributes: Record<string, string> = {
    "test.span.index": String(spanIndex),
  };
  if (payloadBytes > 0) {
    attributes["test.payload"] = "x".repeat(payloadBytes);
  }
  return {
    name,
    kind: SpanKind.INTERNAL,
    spanContext: () => ({
      traceId,
      spanId,
      traceFlags: TraceFlags.SAMPLED,
    }),
    startTime: [1700000000, 0],
    endTime: [1700000001, 0],
    status: { code: SpanStatusCode.OK },
    attributes,
    links: [],
    events: [],
    duration: [1, 0],
    ended: true,
    resource: defaultResource(),
    instrumentationScope: { name: "otlp-http-batch-split-test", version: "1.0.0" },
    droppedAttributesCount: 0,
    droppedEventsCount: 0,
    droppedLinksCount: 0,
  };
}

function exportAsync(
  exporter: { export: (spans: ReadableSpan[], cb: (result: ExportResult) => void) => void },
  spans: ReadableSpan[],
): Promise<ExportResult> {
  return new Promise((resolve) => exporter.export(spans, resolve));
}

describe("resolveHttpMaxRequestBytes", () => {
  it("defaults to 15 MiB when unset", () => {
    expect(resolveHttpMaxRequestBytes(undefined, {})).toBe(DEFAULT_OTLP_HTTP_MAX_REQUEST_BYTES);
    expect(DEFAULT_OTLP_HTTP_MAX_REQUEST_BYTES).toBe(15 * 1024 * 1024);
  });

  it("uses explicit positive integer and overrides env", () => {
    expect(
      resolveHttpMaxRequestBytes(4096, { [OTLP_HTTP_MAX_REQUEST_BYTES_ENV]: "8192" }),
    ).toBe(4096);
  });

  it.each([0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY])(
    "throws RangeError for invalid explicit maxRequestBytes (%p)",
    (bad) => {
      expect(() => resolveHttpMaxRequestBytes(bad, {})).toThrow(RangeError);
    },
  );

  it("reads positive integer from FI_OTLP_HTTP_MAX_REQUEST_BYTES", () => {
    expect(
      resolveHttpMaxRequestBytes(undefined, { [OTLP_HTTP_MAX_REQUEST_BYTES_ENV]: " 65536 " }),
    ).toBe(65536);
  });

  it.each(["0", "-100", "abc", "12.5", "100kb"])(
    "warns and falls back to 15 MiB for invalid env value %p",
    (bad) => {
      const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
      try {
        expect(
          resolveHttpMaxRequestBytes(undefined, { [OTLP_HTTP_MAX_REQUEST_BYTES_ENV]: bad }),
        ).toBe(DEFAULT_OTLP_HTTP_MAX_REQUEST_BYTES);
        expect(warnSpy).toHaveBeenCalledTimes(1);
      } finally {
        warnSpy.mockRestore();
      }
    },
  );
});

describe("isPayloadTooLargeError", () => {
  it("detects OTLPExporterError and status-bearing 413 errors", () => {
    expect(isPayloadTooLargeError(new OTLPExporterError("Payload Too Large", 413))).toBe(true);
    expect(isPayloadTooLargeError({ code: 413 })).toBe(true);
    expect(isPayloadTooLargeError({ statusCode: 413 })).toBe(true);
    expect(isPayloadTooLargeError({ status: 413 })).toBe(true);
  });

  it("returns false for non-413 errors and primitives", () => {
    expect(isPayloadTooLargeError(new OTLPExporterError("Bad Request", 400))).toBe(false);
    expect(isPayloadTooLargeError(new OTLPExporterError("Unauthorized", 401))).toBe(false);
    expect(isPayloadTooLargeError(new OTLPExporterError("Too Many Requests", 429))).toBe(false);
    expect(isPayloadTooLargeError(new Error("boom"))).toBe(false);
    expect(isPayloadTooLargeError(undefined)).toBe(false);
    expect(isPayloadTooLargeError(null)).toBe(false);
  });
});

describe("OtlpHttpBatchSplitter", () => {
  // Deterministic linear-size serializer: 100 bytes per span payload + 50 bytes envelope.
  const linearSerialize = (spans: ReadableSpan[]): Uint8Array => {
    const bytes = spans.reduce(
      (sum, span) => sum + String(span.attributes["test.payload"] ?? "").length + 100,
      50,
    );
    return new Uint8Array(bytes);
  };

  it("sends a batch within maxRequestBytes in one request", async () => {
    const splitter = new OtlpHttpBatchSplitter({
      maxRequestBytes: 1000,
      serialize: linearSerialize,
    });
    const spans = [makeSpan("s1", 100, 1), makeSpan("s2", 100, 2)];
    const sent: string[][] = [];

    const result = await splitter.exportBatch(
      spans,
      (chunk, cb) => {
        sent.push(chunk.map((s) => s.name));
        cb({ code: ExportResultCode.SUCCESS });
      },
      () => false,
    );

    expect(result.code).toBe(ExportResultCode.SUCCESS);
    expect(sent).toEqual([["s1", "s2"]]);
    expect(splitter.oversizeSpansDropped).toBe(0);
  });

  it("splits an oversized batch at span boundaries in original span order", async () => {
    const splitter = new OtlpHttpBatchSplitter({
      maxRequestBytes: 500,
      serialize: linearSerialize,
    });
    // Each span alone is 50 + 100 + 150 = 300 bytes; two together are 50 + 500 = 550 > 500.
    const spans = [
      makeSpan("s1", 150, 1),
      makeSpan("s2", 150, 2),
      makeSpan("s3", 150, 3),
    ];
    const sent: string[][] = [];

    const result = await splitter.exportBatch(
      spans,
      (chunk, cb) => {
        sent.push(chunk.map((s) => s.name));
        cb({ code: ExportResultCode.SUCCESS });
      },
      () => false,
    );

    expect(result.code).toBe(ExportResultCode.SUCCESS);
    expect(sent).toEqual([["s1"], ["s2"], ["s3"]]);
    expect(splitter.oversizeSpansDropped).toBe(0);
  });

  it("drops single oversized spans with a counts-only warning, sends the rest, and fails the export", async () => {
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    try {
      const splitter = new OtlpHttpBatchSplitter({
        maxRequestBytes: 500,
        serialize: linearSerialize,
      });
      const spans = [
        makeSpan("keep-1", 50, 1),
        makeSpan("secret-span-name-do-not-log", 600, 2),
        makeSpan("keep-2", 50, 3),
      ];
      const sent: string[][] = [];

      const result = await splitter.exportBatch(
        spans,
        (chunk, cb) => {
          sent.push(chunk.map((s) => s.name));
          cb({ code: ExportResultCode.SUCCESS });
        },
        () => false,
      );

      expect(result.code).toBe(ExportResultCode.FAILED);
      expect(sent).toEqual([["keep-1", "keep-2"]]);
      expect(splitter.oversizeSpansDropped).toBe(1);
      expect(warnSpy).toHaveBeenCalledTimes(1);
      const warningText = String(warnSpy.mock.calls[0][0]);
      expect(warningText).toContain("Dropped 1 of 3 spans");
      expect(warningText).not.toContain("secret-span-name-do-not-log");
    } finally {
      warnSpy.mockRestore();
    }
  });

  it("rate-limits oversize span warnings to once per minute while counting every drop", async () => {
    let clock = 1_000_000;
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    try {
      const splitter = new OtlpHttpBatchSplitter({
        maxRequestBytes: 300,
        serialize: linearSerialize,
        now: () => clock,
      });
      const big = makeSpan("big", 500, 1);
      const noopSend = (_chunk: ReadableSpan[], cb: (r: ExportResult) => void) =>
        cb({ code: ExportResultCode.SUCCESS });

      await splitter.exportBatch([big], noopSend, () => false);
      clock += 5_000;
      await splitter.exportBatch([big], noopSend, () => false);
      expect(splitter.oversizeSpansDropped).toBe(2);
      expect(warnSpy).toHaveBeenCalledTimes(1);

      clock += OVERSIZE_WARNING_INTERVAL_MS;
      await splitter.exportBatch([big], noopSend, () => false);
      expect(splitter.oversizeSpansDropped).toBe(3);
      expect(warnSpy).toHaveBeenCalledTimes(2);
      expect(String(warnSpy.mock.calls[1][0])).toContain("1 more dropped since the last warning");
    } finally {
      warnSpy.mockRestore();
    }
  });

  it("splits recursively on reactive HTTP 413 and succeeds in span order", async () => {
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    try {
      const splitter = new OtlpHttpBatchSplitter({
        maxRequestBytes: 100_000,
        serialize: linearSerialize,
      });
      const spans = [
        makeSpan("a", 50, 1),
        makeSpan("b", 50, 2),
        makeSpan("c", 50, 3),
        makeSpan("d", 50, 4),
      ];
      const attempts: string[][] = [];
      const delivered: string[] = [];

      const result = await splitter.exportBatch(
        spans,
        (chunk, cb) => {
          attempts.push(chunk.map((s) => s.name));
          if (chunk.length > 1) {
            cb({
              code: ExportResultCode.FAILED,
              error: new OTLPExporterError("Payload Too Large", 413),
            });
            return;
          }
          delivered.push(...chunk.map((s) => s.name));
          cb({ code: ExportResultCode.SUCCESS });
        },
        () => false,
      );

      expect(result.code).toBe(ExportResultCode.SUCCESS);
      expect(delivered).toEqual(["a", "b", "c", "d"]);
      expect(attempts).toEqual([
        ["a", "b", "c", "d"],
        ["a", "b"],
        ["a"],
        ["b"],
        ["c", "d"],
        ["c"],
        ["d"],
      ]);
      expect(splitter.oversizeSpansDropped).toBe(0);
    } finally {
      warnSpy.mockRestore();
    }
  });

  it("drops a single span on HTTP 413 with a warning without retrying", async () => {
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    try {
      const splitter = new OtlpHttpBatchSplitter({
        maxRequestBytes: 100_000,
        serialize: linearSerialize,
      });
      const spans = [makeSpan("ok-1", 50, 1), makeSpan("too-big-for-collector", 50, 2)];
      let bigAttempts = 0;
      const delivered: string[] = [];

      const result = await splitter.exportBatch(
        spans,
        (chunk, cb) => {
          if (chunk.some((s) => s.name === "too-big-for-collector")) {
            if (chunk.length === 1) bigAttempts += 1;
            cb({
              code: ExportResultCode.FAILED,
              error: new OTLPExporterError("Payload Too Large", 413),
            });
            return;
          }
          delivered.push(...chunk.map((s) => s.name));
          cb({ code: ExportResultCode.SUCCESS });
        },
        () => false,
      );

      expect(result.code).toBe(ExportResultCode.FAILED);
      expect(delivered).toEqual(["ok-1"]);
      expect(bigAttempts).toBe(1);
      expect(splitter.oversizeSpansDropped).toBe(1);
      expect(
        warnSpy.mock.calls.some((call) => String(call[0]).includes("HTTP 413")),
      ).toBe(true);
    } finally {
      warnSpy.mockRestore();
    }
  });

  it("respects maxSplitDepth and stops cleanly when depth is exhausted", async () => {
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    try {
      const splitter = new OtlpHttpBatchSplitter({
        maxRequestBytes: 100_000,
        maxSplitDepth: 1,
        serialize: linearSerialize,
      });
      const spans = [
        makeSpan("s1", 50, 1),
        makeSpan("s2", 50, 2),
        makeSpan("s3", 50, 3),
        makeSpan("s4", 50, 4),
      ];
      const attempts: string[][] = [];

      const result = await splitter.exportBatch(
        spans,
        (chunk, cb) => {
          attempts.push(chunk.map((s) => s.name));
          cb({
            code: ExportResultCode.FAILED,
            error: new OTLPExporterError("Payload Too Large", 413),
          });
        },
        () => false,
      );

      expect(result.code).toBe(ExportResultCode.FAILED);
      // Depth 0 splits [s1..s4] into [s1,s2] and [s3,s4] (depth 1); depth 1 cannot split further, so stops on [s1,s2].
      expect(attempts).toEqual([
        ["s1", "s2", "s3", "s4"],
        ["s1", "s2"],
      ]);
    } finally {
      warnSpy.mockRestore();
    }
  });

  it("stops immediately on non-413 failure without sending remaining chunks", async () => {
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    try {
      const splitter = new OtlpHttpBatchSplitter({
        maxRequestBytes: 400,
        serialize: linearSerialize,
      });
      const spans = [makeSpan("s1", 150, 1), makeSpan("s2", 150, 2), makeSpan("s3", 150, 3)];
      const sent: string[][] = [];

      const result = await splitter.exportBatch(
        spans,
        (chunk, cb) => {
          sent.push(chunk.map((s) => s.name));
          cb({
            code: ExportResultCode.FAILED,
            error: new OTLPExporterError("Internal Server Error", 500),
          });
        },
        () => false,
      );

      expect(result.code).toBe(ExportResultCode.FAILED);
      expect(sent).toEqual([["s1"]]);
    } finally {
      warnSpy.mockRestore();
    }
  });

  it("refuses export after shutdown without sending or counting drops", async () => {
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    try {
      const splitter = new OtlpHttpBatchSplitter({
        maxRequestBytes: 100,
        serialize: linearSerialize,
      });
      let calls = 0;
      const result = await splitter.exportBatch(
        [makeSpan("huge", 500, 1)],
        (_chunk, cb) => {
          calls += 1;
          cb({ code: ExportResultCode.SUCCESS });
        },
        () => true,
      );

      expect(result.code).toBe(ExportResultCode.FAILED);
      expect(calls).toBe(0);
      expect(splitter.oversizeSpansDropped).toBe(0);
    } finally {
      warnSpy.mockRestore();
    }
  });
});

describe("createSpanExporter OTLP/HTTP byte-bounded and 413 splitting", () => {
  const ENV_NAMES = [
    "FI_API_KEY",
    "FI_SECRET_KEY",
    "FI_BASE_URL",
    "FI_TRACES_URL",
    "FI_COLLECTOR_ENDPOINT",
    OTLP_HTTP_MAX_REQUEST_BYTES_ENV,
  ];
  let saved: Record<string, string | undefined>;

  beforeEach(() => {
    saved = Object.fromEntries(ENV_NAMES.map((k) => [k, process.env[k]]));
    for (const k of ENV_NAMES) delete process.env[k];
  });

  afterEach(() => {
    for (const k of ENV_NAMES) {
      if (saved[k] === undefined) delete process.env[k];
      else process.env[k] = saved[k];
    }
  });

  async function startCollector(maxAcceptedBytes: number): Promise<{
    url: string;
    bodies: Buffer[];
    statuses: number[];
    close: () => Promise<void>;
  }> {
    const bodies: Buffer[] = [];
    const statuses: number[] = [];
    const server: Server = createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (c) => chunks.push(Buffer.isBuffer(c) ? c : Buffer.from(c)));
      req.on("end", () => {
        const body = Buffer.concat(chunks);
        bodies.push(body);
        if (body.byteLength > maxAcceptedBytes) {
          statuses.push(413);
          res.statusCode = 413;
          res.setHeader("content-type", "application/json");
          res.end(JSON.stringify({ message: "payload too large" }));
          return;
        }
        statuses.push(200);
        res.statusCode = 200;
        res.setHeader("content-type", "application/json");
        res.end("{}");
      });
    });
    await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
    const port = (server.address() as AddressInfo).port;
    return {
      url: `http://127.0.0.1:${port}/tracer/v1/traces`,
      bodies,
      statuses,
      close: () => {
        server.closeAllConnections();
        return new Promise<void>((done) => server.close(() => done()));
      },
    };
  }

  it("proactively splits batches over maxRequestBytes before sending to collector", async () => {
    const collector = await startCollector(100_000);
    const exporter = createSpanExporter({
      endpoint: collector.url,
      headers: { "x-api-key": "synthetic-key", "x-secret-key": "synthetic-secret" },
      maxRequestBytes: 3_500,
    });
    try {
      const spans = [
        makeSpan("span-1", 1_500, 1),
        makeSpan("span-2", 1_500, 2),
        makeSpan("span-3", 1_500, 3),
      ];
      const result = await exportAsync(exporter, spans);
      expect(result.code).toBe(ExportResultCode.SUCCESS);
      expect(collector.bodies.length).toBeGreaterThanOrEqual(2);
      for (const body of collector.bodies) {
        expect(body.byteLength).toBeLessThanOrEqual(3_500);
      }
      expect(collector.statuses.every((s) => s === 200)).toBe(true);
    } finally {
      await exporter.shutdown();
      await collector.close();
    }
  });

  it("reactively splits when collector responds with HTTP 413 below maxRequestBytes", async () => {
    const warnSpy = jest.spyOn(diag, "warn").mockImplementation(() => {});
    const collector = await startCollector(3_500);
    const exporter = createSpanExporter({
      endpoint: collector.url,
      headers: { "x-api-key": "synthetic-key", "x-secret-key": "synthetic-secret" },
      maxRequestBytes: 50_000,
    });
    try {
      const spans = [
        makeSpan("span-a", 1_500, 1),
        makeSpan("span-b", 1_500, 2),
      ];
      const result = await exportAsync(exporter, spans);
      expect(result.code).toBe(ExportResultCode.SUCCESS);
      expect(collector.statuses).toEqual([413, 200, 200]);
    } finally {
      warnSpy.mockRestore();
      await exporter.shutdown();
      await collector.close();
    }
  });

  it("rejects invalid maxRequestBytes at construction", () => {
    expect(() =>
      createSpanExporter({
        endpoint: "http://127.0.0.1:4318/tracer/v1/traces",
        headers: { "x-api-key": "synthetic-key", "x-secret-key": "synthetic-secret" },
        maxRequestBytes: 0,
      }),
    ).toThrow(RangeError);
  });
});
