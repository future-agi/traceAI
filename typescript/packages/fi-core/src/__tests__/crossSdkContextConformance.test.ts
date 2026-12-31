import fs from "node:fs";
import path from "node:path";
import { context } from "@opentelemetry/api";
import {
  InMemorySpanExporter,
  SimpleSpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { privacyFilter } from "../export-privacy";
import { SpanProcessorRegistry } from "../spanProcessorRegistry";
import {
  setMetadata,
  setSession,
  setTags,
  setUser,
} from "../trace/contextAttributes";
import { FITracer } from "../trace/trace-config/FITracer";

const FIXTURE_PATH = path.resolve(
  __dirname,
  "../../../../../spec/fixtures/context_tags_conformance.json",
);

function assertCanonicalAttributes(
  attrs: Record<string, unknown>,
  expected: {
    "session.id": string;
    "user.id": string;
    "tag.tags_parsed": string[];
    metadata_parsed: Record<string, unknown>;
  },
) {
  expect(attrs["session.id"]).toBe(expected["session.id"]);
  // The session is recorded as session.id only; the fixture also lists the copy that Python makes.
  expect(attrs).not.toHaveProperty(["gen_ai.conversation.id"]);
  expect(attrs["user.id"]).toBe(expected["user.id"]);

  const rawTags = attrs["tag.tags"];
  const parsedTags =
    typeof rawTags === "string"
      ? JSON.parse(rawTags)
      : Array.isArray(rawTags)
        ? rawTags
        : [];
  expect(parsedTags).toEqual(expected["tag.tags_parsed"]);

  const rawMeta = attrs["metadata"];
  const parsedMeta = typeof rawMeta === "string" ? JSON.parse(rawMeta) : rawMeta;
  expect(parsedMeta).toEqual(expected.metadata_parsed);
}

describe("cross-SDK context and tag.tags conformance (OpenAI & Anthropic)", () => {
  it("matches the shared Python/TS fixture on FITracer spans (OpenAI), also after export privacy, and leaves native OTel spans (Anthropic) as made", () => {
    const fixture = JSON.parse(fs.readFileSync(FIXTURE_PATH, "utf8"));
    const inp = fixture.input;
    const expected = fixture.expected_attributes;

    const exporter = new InMemorySpanExporter();
    const registry = new SpanProcessorRegistry([new SimpleSpanProcessor(exporter)]);
    const provider = new NodeTracerProvider({ spanProcessors: [registry] });
    const fiTracer = new FITracer({ tracer: provider.getTracer("openai-conformance") });
    const nativeTracer = provider.getTracer("anthropic-native-conformance");
    const privacy = privacyFilter({});

    let ctx = setSession(context.active(), { sessionId: inp.session_id });
    ctx = setUser(ctx, { userId: inp.user_id });
    ctx = setTags(ctx, inp.tags);
    ctx = setMetadata(ctx, inp.metadata);

    // OpenAI-style FITracer span
    const openaiSpan = fiTracer.startSpan(
      "openai.chat.completions.create",
      {
        attributes: { "gen_ai.system": "openai", "gen_ai.operation.name": "chat" },
      },
      ctx,
    );
    openaiSpan.end();

    // Anthropic-style native OTel span
    const nativeAttributes = { "gen_ai.system": "anthropic", "gen_ai.operation.name": "chat" };
    const anthropicSpan = nativeTracer.startSpan("anthropic.messages.create", { attributes: nativeAttributes }, ctx);
    anthropicSpan.end();

    const spans = exporter.getFinishedSpans();
    expect(spans).toHaveLength(2);
    const byName = Object.fromEntries(spans.map((s) => [s.name, s]));

    // Verify the raw span AND the privacy-scrubbed exported span preserve session.id
    // (never turned into "<redacted>") alongside user.id, tag.tags.
    const openai = byName["openai.chat.completions.create"];
    for (const { attributes } of [openai, privacy.span(openai)]) assertCanonicalAttributes(attributes, expected);
    expect(byName["anthropic.messages.create"].attributes).toEqual(nativeAttributes);

    // Security regression guard: an arbitrary third-party native span that sets its OWN
    // session.id outside FI context still keeps the credential-name rule on export.
    const thirdPartySpan = nativeTracer.startSpan("third_party.op", {
      attributes: { "session.id": "third-party-raw-session" },
    });
    thirdPartySpan.end();
    const thirdPartyExported = privacy.span(
      exporter.getFinishedSpans().find((s) => s.name === "third_party.op")!,
    );
    expect(thirdPartyExported.attributes["session.id"]).toBe("<redacted>");
  });
});
