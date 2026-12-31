import type { TraceConfig } from "../trace/trace-config/types";
import { redactValue } from "../trace/trace-config/maskingRules";
import fs from "node:fs";
import path from "node:path";
import { SpanStatusCode } from "@opentelemetry/api";
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { privacyFilter } from "../export-privacy";
import { FITracer } from "../trace/trace-config/FITracer";
import {
  __resetOversizedWarningsForTest,
  capBase64Images,
  OVERSIZED_REDACTED_MARKER,
} from "../trace/trace-config/imageCap";
import { mask } from "../trace/trace-config/maskingRules";
import {
  keyCarriesFreeText,
  redactPiiInString,
  redactSecretsInString,
  redactSecretsInValue,
} from "../trace/trace-config/piiRedaction";
import { generateTraceConfig } from "../trace/trace-config/traceConfig";

const SHARED_VECTORS_PATH = path.resolve(
  __dirname,
  "../../../../../spec/fixtures/secret_redaction_vectors.json",
);

function sampleSecrets() {
  return {
    openrouter: "sk-or-v1-" + "a1b2c3d4".repeat(6),
    bearer: "Bearer " + "opaqueTokenValue0123456789abcdefghijklmnop",
    githubClassic: "ghp_" + "a1B2c3D4e5".repeat(4),
    githubPat: "github_pat_" + "AbCdEf0123456789_".repeat(2),
    slack: "xoxb-" + "1234567890" + "-" + "abcdefghijklmno",
    google: "AIza" + "SyA1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q",
  };
}

describe("default-on secret redaction and oversized values", () => {
  const prevPii = process.env.FI_PII_REDACTION;
  const prevSecret = process.env.FI_SECRET_REDACTION;

  afterEach(() => {
    if (prevPii === undefined) delete process.env.FI_PII_REDACTION;
    else process.env.FI_PII_REDACTION = prevPii;
    if (prevSecret === undefined) delete process.env.FI_SECRET_REDACTION;
    else process.env.FI_SECRET_REDACTION = prevSecret;
  });

  it("redacts credentials by default even when FI_PII_REDACTION is unset", () => {
    delete process.env.FI_PII_REDACTION;
    delete process.env.FI_SECRET_REDACTION;

    const secrets = sampleSecrets();
    const payload = `email bob@example.com or=${secrets.openrouter} auth=${secrets.bearer} gh=${secrets.githubClassic} pat=${secrets.githubPat} slack=${secrets.slack} g=${secrets.google}`;

    const exporter = new InMemorySpanExporter();
    const provider = new NodeTracerProvider({
      spanProcessors: [new SimpleSpanProcessor(exporter)],
    });
    const tracer = new FITracer({
      tracer: provider.getTracer("default-secret-redaction"),
    });

    const span = tracer.startSpan("prompt");
    span.setAttribute("input.value", payload);
    span.end();

    const recorded = String(exporter.getFinishedSpans()[0].attributes["input.value"]);
    expect(recorded).toContain("bob@example.com");
    expect(recorded).not.toContain(secrets.openrouter);
    expect(recorded).not.toContain("opaqueTokenValue0123456789abcdefghijklmnop");
    expect(recorded).not.toContain(secrets.githubClassic);
    expect(recorded).not.toContain(secrets.githubPat);
    expect(recorded).not.toContain(secrets.slack);
    expect(recorded).not.toContain(secrets.google);
  });

  it("allows opting out of secret redaction via FI_SECRET_REDACTION=false", () => {
    delete process.env.FI_PII_REDACTION;
    process.env.FI_SECRET_REDACTION = "false";
    const cfg = generateTraceConfig();
    expect(cfg.secretRedaction).toBe(false);
    expect(cfg.piiRedaction).toBe(false);
  });

  it("redactSecretsInString/Value masks credentials without altering non-secret PII", () => {
    const secrets = sampleSecrets();
    const text = `alice@example.com 123-45-6789 ${secrets.openrouter} ${secrets.bearer}`;
    const out = redactSecretsInString(text);
    expect(out).toContain("alice@example.com");
    expect(out).toContain("123-45-6789");
    expect(out).not.toContain(secrets.openrouter);
    expect(out).not.toContain("opaqueTokenValue0123456789abcdefghijklmnop");

    const nested = redactSecretsInValue({ items: [text] });
    expect(nested.items[0]).not.toContain(secrets.openrouter);
  });

  it.each([
    ["text", (text: string) => text],
    ["JSON", (text: string) => JSON.stringify({ document: text })],
    ["base64", (text: string) => Buffer.from(text).toString("base64")],
  ])("keeps no part of a %s value over 1 MiB", (_kind, encode) => {
    delete process.env.FI_PII_REDACTION;
    delete process.env.FI_SECRET_REDACTION;

    const value = encode("Plain document paragraph line for long context testing.\n".repeat(40000));
    expect(value.length).toBeGreaterThan(2_000_000);

    const exporter = new InMemorySpanExporter();
    const provider = new NodeTracerProvider({
      spanProcessors: [new SimpleSpanProcessor(exporter)],
    });
    const tracer = new FITracer({
      tracer: provider.getTracer("oversized-text"),
    });

    const span = tracer.startSpan("huge-text");
    span.setAttribute("input.value", value);
    span.recordException(new Error(value));
    span.setStatus({ code: SpanStatusCode.ERROR, message: value });
    span.end();

    const [recorded] = exporter.getFinishedSpans();
    const exported = privacyFilter().span(recorded);
    for (const { attributes, events, status } of [recorded, exported]) {
      expect(attributes["input.value"]).toBe(OVERSIZED_REDACTED_MARKER);
      expect(status.message).toBe(OVERSIZED_REDACTED_MARKER);
      expect(events[0].attributes?.["exception.message"]).toBe(OVERSIZED_REDACTED_MARKER);
      expect(events[0].attributes?.["exception.stacktrace"]).toBe(OVERSIZED_REDACTED_MARKER);
    }
  });

  it("matches shared cross-SDK secret redaction vectors and key exemptions", () => {
    const fixture = JSON.parse(fs.readFileSync(SHARED_VECTORS_PATH, "utf8")) as {
      vectors: Array<{ name: string; parts: string[]; expected_redacted: string }>;
      exempt_correlation_keys: string[];
      non_exempt_keys: string[];
    };

    for (const vec of fixture.vectors) {
      const token = vec.parts.join("");
      expect(redactSecretsInString(`tok=${token}`)).toBe(`tok=${vec.expected_redacted}`);
      expect(redactPiiInString(`tok=${token}`)).toBe(`tok=${vec.expected_redacted}`);
    }

    const cfgPii = generateTraceConfig({ piiRedaction: true, secretRedaction: true });
    const openrouter = fixture.vectors[0].parts.join("");
    for (const key of fixture.exempt_correlation_keys) {
      expect(keyCarriesFreeText(key)).toBe(false);
      expect(mask({ config: cfgPii, key, value: "alice@example.com" })).toBe(
        "alice@example.com",
      );
      expect(String(mask({ config: cfgPii, key, value: `sess-${openrouter}` }))).not.toContain(
        openrouter,
      );
    }
    for (const key of fixture.non_exempt_keys) {
      expect(keyCarriesFreeText(key)).toBe(true);
      expect(mask({ config: cfgPii, key, value: "alice@example.com" })).toBe(
        "<EMAIL_ADDRESS>",
      );
    }
  });

  it("leaves names, links and paths that start like a key unchanged", () => {
    const { unchanged_texts: texts } = JSON.parse(fs.readFileSync(SHARED_VECTORS_PATH, "utf8")) as {
      unchanged_texts: Array<string | string[]>;
    };
    expect(texts.length).toBeGreaterThan(20);
    for (const stored of texts) {
      const text = [stored].flat().join(""); // a text that key scanners stop at is stored in parts
      for (const value of [
        text,
        `See ${text}, then continue.`,
        JSON.stringify({ link: text, next: `line\n${text}` }),
      ]) {
        expect(redactSecretsInString(value)).toBe(value);
      }
    }
  });

  it("finds a model provider key in the places errors put it", () => {
    const { vectors } = JSON.parse(fs.readFileSync(SHARED_VECTORS_PATH, "utf8")) as {
      vectors: Array<{ name: string; parts: string[] }>;
    };
    const names = /^(groq|xai|hugging_face|replicate|cerebras|fireworks|perplexity|together|voyage)_/;
    const keys = vectors.filter(({ name }) => names.test(name)).map(({ parts }) => parts.join(""));
    expect(keys).toHaveLength(9);
    for (const key of keys) {
      for (const text of [
        `Incorrect API key provided: ${key}.`,
        `Invalid key '${key}' (401)`,
        JSON.stringify({ error: `bad key\n${key}` }),
        `https://api.example.com/v1?api_key=${key}&x=1`,
        `export PROVIDER_KEY=${key}`,
      ]) {
        expect(redactSecretsInString(text)).toBe(text.replace(key, "<API_KEY>"));
      }
    }
  });

  it("emits default-visible console.warn on oversized image, unscannable, and text paths", () => {
    const warnSpy = jest.spyOn(console, "warn").mockImplementation(() => {});
    try {
      __resetOversizedWarningsForTest();
      // 1) Image starting past the 1,024-char header window is caught and emits console.warn.
      const lateImage =
        "plain intro text ".repeat(200) +
        "data:image/png;base64," +
        "A".repeat(1_100_000);
      expect(lateImage.indexOf("data:image/")).toBeGreaterThan(1024);
      expect(capBase64Images(lateImage, 64)).toBe("[image-redacted]");
      expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining("image payload"));

      // 2) Unscannable oversized binary/control payload gets the same marker, and a console.warn that names no image.
      warnSpy.mockClear();
      __resetOversizedWarningsForTest();
      const unscannable = "\x00\x01\x02binary-blob" + "B".repeat(1_100_000);
      expect(capBase64Images(unscannable, 64)).toBe(OVERSIZED_REDACTED_MARKER);
      expect(OVERSIZED_REDACTED_MARKER).toBe("[image-redacted]");
      expect(warnSpy).toHaveBeenCalledTimes(1);
      expect(warnSpy).toHaveBeenCalledWith(
        expect.stringContaining("could not be safely scanned"),
      );

      // 3) Plain oversized text emits console.warn by default even without an OTel diag logger.
      warnSpy.mockClear();
      __resetOversizedWarningsForTest();
      const plain = "Readable plain text line.\n".repeat(50_000);
      expect(capBase64Images(plain, 64)).toBe(OVERSIZED_REDACTED_MARKER);
      expect(capBase64Images(plain, 64)).toBe(OVERSIZED_REDACTED_MARKER);
      expect(warnSpy).toHaveBeenCalledTimes(1);
      expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining(`(${plain.length} bytes)`));
    } finally {
      warnSpy.mockRestore();
    }
  });
});


describe("TraceConfig backwards compatibility (optional secretRedaction)", () => {
  it("accepts a TraceConfig literal omitting secretRedaction and still defaults secret redaction on", () => {
    const legacyConfig: TraceConfig = {
      hideInputs: false,
      hideOutputs: false,
      hideInputMessages: false,
      hideOutputMessages: false,
      hideInputImages: false,
      hideInputText: false,
      hideOutputText: false,
      hideEmbeddingVectors: false,
      base64ImageMaxLength: 32000,
      piiRedaction: false,
      hideErrorDetails: false,
    };
    const out = redactValue(
      legacyConfig,
      "Bearer sk-proj-abcdefghijklmnopqrstuvwxyz123456",
      "custom.note",
    );
    expect(String(out)).not.toContain("sk-proj-abcdefghijklmnopqrstuvwxyz123456");
  });
});
