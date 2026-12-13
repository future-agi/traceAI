// Host integrations record a skill.load with via host.claude-code or host.codex
// and evidence agent_read. fi-core must admit exactly those new values and keep
// refusing everything else, so a malformed value never gains runtime priority.
import type { Attributes } from "@opentelemetry/api";
import { BasicTracerProvider, InMemorySpanExporter, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { SKILL_LOAD_SPAN_NAME, SkillLoadEvidence, SkillLoadVia } from "@traceai/fi-semantic-conventions";
import { privacyFilter } from "../export-privacy";
import { validRuntimeValue } from "../runtime-metadata";
import { FITracer } from "../trace/trace-config/FITracer";

const VIA = "fi.skill.load.via";
const EVIDENCE = "fi.skill.load.evidence";
const uuid = "11111111-1111-4111-8111-111111111111";
const digest = `sha256:${"a".repeat(64)}`;

test("the new host via values and agent_read evidence are admitted", () => {
  expect(validRuntimeValue(VIA, "host.claude-code")).toBe(true);
  expect(validRuntimeValue(VIA, "host.codex")).toBe(true);
  expect(validRuntimeValue(EVIDENCE, "agent_read")).toBe(true);
});

test("every published via and evidence value is admitted", () => {
  for (const value of Object.values(SkillLoadVia)) expect([value, validRuntimeValue(VIA, value)]).toEqual([value, true]);
  for (const value of Object.values(SkillLoadEvidence)) expect([value, validRuntimeValue(EVIDENCE, value)]).toEqual([value, true]);
});

test.each([
  "host.cursor", "host.Codex", "HOST.CODEX", "host.codex ", " host.codex", "host", "host.", "host.claude_code", "claude-code", "",
])("an unlisted via value %p is refused", value => {
  expect(validRuntimeValue(VIA, value)).toBe(false);
});

test.each(["agent-read", "AGENT_READ", "agent_read ", "agentread", "read", "verified", ""])(
  "an unlisted evidence value %p is refused", value => {
    expect(validRuntimeValue(EVIDENCE, value)).toBe(false);
  },
);

test.each([undefined, null, 1, true, ["host.codex"], { value: "host.codex" }])("a non-string via or evidence %p is refused", value => {
  expect(validRuntimeValue(VIA, value)).toBe(false);
  expect(validRuntimeValue(EVIDENCE, value)).toBe(false);
});

test("identity shapes are unchanged: lowercase UUIDs and 71-character digests only", () => {
  expect(validRuntimeValue("fi.skill.version_id", uuid)).toBe(true);
  expect(validRuntimeValue("fi.skill.version_id", "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")).toBe(true);
  expect(validRuntimeValue("fi.skill.version_id", "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE")).toBe(false);
  expect(validRuntimeValue("fi.skill.id", "11111111-1111-4111-8111-11111111111A")).toBe(false);
  expect(validRuntimeValue("fi.skill.digest", digest)).toBe(true);
  expect(validRuntimeValue("fi.skill.digest", digest.slice(0, 70))).toBe(false);
  expect(validRuntimeValue("fi.skill.digest", `${digest}a`)).toBe(false);
  expect(validRuntimeValue("fi.skill.digest", `sha256:${"A".repeat(64)}`)).toBe(false);
});

test.each([false, true])("a host skill.load keeps its identity through export with hidden content=%s", async hide => {
  const attrs: Attributes = {
    "fi.skill.id": uuid, "fi.skill.name": "refund-policy", "fi.skill.version_id": "22222222-2222-4222-8222-222222222222",
    "fi.skill.version": 3, "fi.skill.digest": digest, "fi.skill.requested_label": "production",
    [VIA]: SkillLoadVia.HOST_CLAUDE_CODE, [EVIDENCE]: SkillLoadEvidence.AGENT_READ,
    "fi.skill.load.cached": true, "fi.skill.load.root_file": true, "fi.skill.files": 2, "fi.skill.bytes": 1234,
    "gen_ai.agent.name": "claude-code",
  };
  const exporter = new InMemorySpanExporter();
  const provider = new BasicTracerProvider({ spanProcessors: [new SimpleSpanProcessor(exporter)] });
  const options = { hideInputs: hide, hideOutputs: hide, hideEmbeddingVectors: hide, hideInputImages: hide };
  try {
    const tracer = new FITracer({ tracer: provider.getTracer("host-skill-load"), traceConfig: options });
    tracer.startSpan(SKILL_LOAD_SPAN_NAME, { attributes: attrs }).end();
    const native = exporter.getFinishedSpans()[0];
    expect(native.attributes).toEqual(attrs);
    expect(privacyFilter(options).span(native).attributes).toEqual(attrs);
  } finally { await provider.shutdown(); }
});
