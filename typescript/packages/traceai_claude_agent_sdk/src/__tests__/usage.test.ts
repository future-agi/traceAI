/**
 * R1 / R2: usage and cost are promoted exactly once.
 *
 * fi-collector promotes gen_ai.usage.*, llm.token_count.*, gen_ai.cost.total and
 * llm.cost.total into hot columns on ANY span, and Observe sums them over every
 * span of a trace and per session.id. So the promoted keys on a conversation
 * span must equal the spend new in that query() call:
 *
 * - tokens come from the latest result's `modelUsage` summed over models; cost
 *   from `total_cost_usd`. Both are running totals for the session (sdk.d.ts:5679,
 *   5687). `result.usage` is main-loop only and per turn (sdk.d.ts:5683).
 * - a resumed, continued or forked session starts from the totals of the last
 *   `cost-state` line in its transcript (the parent's for a fork), so the
 *   promoted value is cumulative minus those, in every process.
 * - when they are not known (no transcript, or another run of the session at
 *   the same time) nothing is promoted; the cumulative values go on
 *   claude_agent.cumulative.* and claude_agent.usage.baseline_unknown=true.
 */
import { appendFileSync, mkdirSync, mkdtempSync, realpathSync, rmSync, truncateSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";
import type { SDKMessage } from "@anthropic-ai/claude-agent-sdk";
import { ReadableSpan } from "@opentelemetry/sdk-trace-base";
import { wrapQuery } from "../index";
import { SessionStart } from "../sessionStart";
import { makeFakeQuery } from "./fixtures/fakeQuery";
import {
  MODEL,
  PROMPT,
  TURN_COST_USD,
  assistant,
  backgroundedSubagentJourney,
  init,
  mcpErrorJourney,
  modelUsage,
  resultError,
  resultSuccess,
  simpleToolJourney,
  streamingInputJourney,
  subagentJourney,
  taskNotification,
  taskStarted,
  text,
  toolResult,
  toolUse,
  turnUsage,
} from "./fixtures/messages";
import { byName, drain, memoryProvider, one } from "./helpers";

const PROMOTED = /^(gen_ai\.usage\.|llm\.token_count\.)|^(gen_ai\.cost\.total|llm\.cost\.total)$/;
const USAGE_KEYS = /^(gen_ai\.usage\.|llm\.token_count\.|claude_agent\.cumulative\.|claude_agent\.cost\.|claude_agent\.usage\.)|^(gen_ai\.cost\.total|llm\.cost\.total)$/;

function promoted(span: ReadableSpan): Record<string, unknown> {
  return Object.fromEntries(Object.entries(span.attributes).filter(([key]) => PROMOTED.test(key)));
}

function usageKeys(span: ReadableSpan): string[] {
  return Object.keys(span.attributes).filter((key) => USAGE_KEYS.test(key));
}

type FakeQuery = ReturnType<typeof makeFakeQuery>["query"];

interface Totals {
  cost: number;
  input: number;
  output: number;
  cacheRead?: number;
  cacheCreation?: number;
}

/** One query against session `sessionId` whose result carries running totals `totals`. */
function sessionQuery(sessionId: string, totals: Totals | null, extra: Partial<Parameters<typeof resultSuccess>[1]> = {}) {
  const usageFields = totals
    ? {
        total_cost_usd: totals.cost,
        usage: turnUsage(20, 8),
        modelUsage: {
          [MODEL]: modelUsage(totals.input, totals.output, totals.cost, totals.cacheRead ?? 0, totals.cacheCreation ?? 0),
        },
      }
    : {};
  return [
    init({ session_id: sessionId }),
    assistant("msg_a", [text("Answer.")], null, { session_id: sessionId }),
    resultSuccess("Answer.", { num_turns: 1, session_id: sessionId, ...usageFields, ...extra }),
  ] as SDKMessage[];
}

let configDir: string;

function transcript(sessionId: string, project = realpathSync(process.cwd()).replace(/[^a-zA-Z0-9]/g, "-")): string {
  const folder = join(configDir, "projects", project);
  mkdirSync(folder, { recursive: true });
  return join(folder, `${sessionId}.jsonl`);
}

/** What Claude Code adds to a session's transcript when a run ends. */
function writeState(sessionId: string, totals: Totals, project?: string): void {
  const said = { type: "user", message: { content: 'about "cost-state" lines' } };
  const state = {
    type: "cost-state",
    sessionId,
    totalCostUSD: totals.cost,
    modelUsage: {
      [MODEL]: modelUsage(totals.input, totals.output, totals.cost, totals.cacheRead ?? 0, totals.cacheCreation ?? 0),
    },
  };
  appendFileSync(transcript(sessionId, project), `${JSON.stringify(said)}\n${JSON.stringify(state)}\n`);
}

/** One query. Like the CLI, it leaves the totals of its last result in the transcript, unless it is killed. */
async function runQuery(messages: SDKMessage[], options: Record<string, unknown> = {}, killed = false) {
  const { provider, exporter } = memoryProvider();
  await drain(wrapQuery(makeFakeQuery(messages).query, { tracerProvider: provider })({ prompt: PROMPT, options }));
  const last = messages[messages.length - 1];
  if (!killed && last.type === "result" && Object.keys(last.modelUsage ?? {}).length > 0) {
    const state = { type: "cost-state", totalCostUSD: last.total_cost_usd, modelUsage: last.modelUsage };
    appendFileSync(transcript(last.session_id), `${JSON.stringify(state)}\n`);
  }
  const spans = exporter.getFinishedSpans();
  return { spans, conversation: one(spans, "claude_agent.conversation") };
}

let counter = 0;
function newSessionId(): string {
  counter += 1;
  return `aaaaaaaa-bbbb-4ccc-8ddd-${counter.toString(16).padStart(12, "0")}`;
}

const savedConfigDir = process.env.CLAUDE_CONFIG_DIR;

beforeEach(() => {
  configDir = mkdtempSync(join(tmpdir(), "claude-config-"));
  process.env.CLAUDE_CONFIG_DIR = configDir;
});

afterEach(() => {
  rmSync(configDir, { recursive: true, force: true });
  if (savedConfigDir === undefined) delete process.env.CLAUDE_CONFIG_DIR;
  else process.env.CLAUDE_CONFIG_DIR = savedConfigDir;
});

describe("R2: tokens come from modelUsage, cost from total_cost_usd", () => {
  it("streaming input: the conversation carries the latest running totals, not the last turn's usage", async () => {
    const { conversation } = await runQuery(streamingInputJourney());
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
    expect(conversation.attributes["gen_ai.usage.output_tokens"]).toBe(16);
    expect(conversation.attributes["gen_ai.usage.total_tokens"]).toBe(56);
    expect(conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(2 * TURN_COST_USD, 12);
    expect(conversation.attributes["claude_agent.cost.total_usd"]).toBeCloseTo(2 * TURN_COST_USD, 12);
    expect(conversation.attributes["claude_agent.cumulative.input_tokens"]).toBe(40);
    expect(conversation.attributes["claude_agent.cumulative.output_tokens"]).toBe(16);
    expect(conversation.attributes["claude_agent.cumulative.cost_usd"]).toBeCloseTo(2 * TURN_COST_USD, 12);
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it("subagent journey: sums modelUsage over every model when it exceeds the main-loop usage", async () => {
    const journey = subagentJourney();
    const result = journey[journey.length - 1] as Extract<SDKMessage, { type: "result" }>;
    // usage (main loop only) says 120 in / 45 out; modelUsage adds the subagent's haiku calls.
    result.modelUsage = {
      [MODEL]: modelUsage(120, 45, 0.01, 11, 7),
      "claude-haiku-4-5": modelUsage(300, 80, 0.0023, 5, 3),
    };
    result.total_cost_usd = 0.0123;
    const { conversation } = await runQuery(journey);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(420);
    expect(conversation.attributes["gen_ai.usage.output_tokens"]).toBe(125);
    expect(conversation.attributes["gen_ai.usage.total_tokens"]).toBe(545);
    expect(conversation.attributes["gen_ai.usage.cache_read_tokens"]).toBe(16);
    expect(conversation.attributes["gen_ai.usage.cache_creation_tokens"]).toBe(10);
    expect(conversation.attributes["gen_ai.cost.total"]).toBe(0.0123);
  });

  it("turn, tool and subagent spans carry no usage or cost keys", async () => {
    const all: ReadableSpan[] = [];
    for (const journey of [
      simpleToolJourney(),
      subagentJourney(),
      backgroundedSubagentJourney(),
      mcpErrorJourney(),
      streamingInputJourney(),
    ]) {
      all.push(...(await runQuery(journey)).spans);
    }
    const others = all.filter((span) => span.name !== "claude_agent.conversation");
    expect(new Set(others.map((s) => s.attributes["claude_agent.span_kind"]))).toEqual(
      new Set(["assistant_turn", "tool_execution", "mcp_tool", "subagent"]),
    );
    for (const span of others) {
      expect([span.name, usageKeys(span)]).toEqual([span.name, []]);
    }
    for (const conversation of byName(all, "claude_agent.conversation")) {
      expect(Object.keys(promoted(conversation)).length).toBeGreaterThan(0);
    }
  });

  it.each([
    ["no usage or cost", undefined, undefined],
    ["zeros only, as after a crash", 0, {}],
  ])("a result with %s writes no count or cost, and says that they are not known", async (_, cost, modelUsage) => {
    const journey = simpleToolJourney();
    const result = journey[journey.length - 1] as Record<string, unknown>;
    delete result.usage;
    result.modelUsage = modelUsage;
    result.total_cost_usd = cost;
    const { spans } = await runQuery(journey);
    for (const span of spans) {
      const expected = span.name === "claude_agent.conversation" ? ["claude_agent.usage.unknown"] : [];
      expect([span.name, usageKeys(span)]).toEqual([span.name, expected]);
    }
  });

  it("does not fall back to result.usage when modelUsage is missing", async () => {
    const journey = simpleToolJourney();
    delete (journey[journey.length - 1] as Record<string, unknown>).modelUsage;
    const { conversation } = await runQuery(journey);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBeUndefined();
    expect(conversation.attributes["gen_ai.cost.total"]).toBe(0.0123);
  });
});

describe("R1: resumed, continued and forked sessions are counted once", () => {
  const FIRST: Totals = { cost: TURN_COST_USD, input: 20, output: 8 };
  const BOTH: Totals = { cost: 2 * TURN_COST_USD, input: 40, output: 16 };
  const ALL_THREE: Totals = { cost: 3 * TURN_COST_USD, input: 60, output: 24 };

  function expectPromotedSumsTo(conversations: ReadableSpan[], final: Totals) {
    const sum = (key: string) => conversations.reduce((acc, span) => acc + ((span.attributes[key] as number) ?? 0), 0);
    expect(sum("gen_ai.cost.total")).toBeCloseTo(final.cost, 12);
    expect(sum("gen_ai.usage.input_tokens")).toBe(final.input);
    expect(sum("gen_ai.usage.output_tokens")).toBe(final.output);
    expect(sum("gen_ai.usage.total_tokens")).toBe(final.input + final.output);
  }

  it("resume: promotes cumulative minus the session's last totals (the reviewer's 0.00018 / 0.00036 repro)", async () => {
    const id = newSessionId();
    const q1 = await runQuery(sessionQuery(id, FIRST));
    const q2 = await runQuery(sessionQuery(id, BOTH), { resume: id });
    expect(q2.conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(TURN_COST_USD, 12);
    expect(q2.conversation.attributes["claude_agent.cost.total_usd"]).toBeCloseTo(TURN_COST_USD, 12);
    expect(q2.conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
    expect(q2.conversation.attributes["gen_ai.usage.output_tokens"]).toBe(8);
    expect(q2.conversation.attributes["claude_agent.cumulative.cost_usd"]).toBeCloseTo(2 * TURN_COST_USD, 12);
    expect(q2.conversation.attributes["claude_agent.cumulative.input_tokens"]).toBe(40);
    expect(q2.conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
    expect(q2.conversation.attributes["claude_agent.session.is_new"]).toBe(false);
    expectPromotedSumsTo([q1.conversation, q2.conversation], BOTH);
  });

  it("resume: cache tokens are deltas too", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, { ...FIRST, cacheRead: 100, cacheCreation: 50 }));
    const q2 = await runQuery(sessionQuery(id, { ...BOTH, cacheRead: 250, cacheCreation: 50 }), { resume: id });
    expect(q2.conversation.attributes["gen_ai.usage.cache_read_tokens"]).toBe(150);
    expect(q2.conversation.attributes["gen_ai.usage.cache_creation_tokens"]).toBe(0);
    expect(q2.conversation.attributes["claude_agent.cumulative.cache_read_tokens"]).toBe(250);
    expect(q2.conversation.attributes["claude_agent.cumulative.cache_creation_tokens"]).toBe(50);
  });

  it("continue: handled like resume (same session id from init) and labelled not new", async () => {
    const id = newSessionId();
    const q1 = await runQuery(sessionQuery(id, FIRST));
    const q2 = await runQuery(sessionQuery(id, BOTH), { continue: true });
    expect(q2.conversation.attributes["claude_agent.session.is_new"]).toBe(false);
    expect(q2.conversation.attributes["claude_agent.session.is_resumed"]).toBe(true);
    expect(q2.conversation.attributes["claude_agent.is_resumed"]).toBe(true);
    expect(q2.conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(TURN_COST_USD, 12);
    expectPromotedSumsTo([q1.conversation, q2.conversation], BOTH);
  });

  it("fork: the new session starts from the parent's last totals", async () => {
    const parent = newSessionId();
    const fork = newSessionId();
    const q1 = await runQuery(sessionQuery(parent, FIRST));
    const q2 = await runQuery(sessionQuery(parent, BOTH), { resume: parent });
    const q3 = await runQuery(sessionQuery(fork, ALL_THREE), { resume: parent, forkSession: true });
    expect(q3.conversation.attributes["session.id"]).toBe(fork);
    expect(q3.conversation.attributes["claude_agent.session.fork_from"]).toBe(parent);
    expect(q3.conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(TURN_COST_USD, 12);
    expectPromotedSumsTo([q1.conversation, q2.conversation, q3.conversation], ALL_THREE);
  });

  it("a session that another process went on with starts from that process's totals", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, FIRST));
    writeState(id, { cost: 0.01, input: 1000, output: 400 }); // another worker
    const { conversation } = await runQuery(sessionQuery(id, { cost: 0.011, input: 1100, output: 440 }), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(100);
    expect(conversation.attributes["gen_ai.usage.output_tokens"]).toBe(40);
    expect(conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(0.001, 12);
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it("a killed query is not part of the next one's start", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, FIRST));
    const killed = await runQuery(sessionQuery(id, { cost: 0.001, input: 90, output: 30 }), { resume: id }, true);
    expect(killed.conversation.attributes["gen_ai.usage.input_tokens"]).toBe(70);
    const next = await runQuery(sessionQuery(id, { cost: 0.0004, input: 50, output: 20 }), { resume: id });
    expect(next.conversation.attributes["gen_ai.usage.input_tokens"]).toBe(30);
  });

  it.each([
    ["resume", (id: string) => ({ resume: id })],
    ["continue", () => ({ continue: true })],
  ])("%s: another run of the session that ends meanwhile makes the start unknown", async (_name, opts) => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, FIRST));
    const { provider, exporter } = memoryProvider();
    const fake = makeFakeQuery(sessionQuery(id, { cost: 0.001, input: 90, output: 30 })).query;
    const stream = wrapQuery(fake, { tracerProvider: provider })({ prompt: PROMPT, options: opts(id) });
    writeState(id, { cost: 0.0005, input: 60, output: 20 });
    await drain(stream);
    const conversation = one(exporter.getFinishedSpans(), "claude_agent.conversation");
    expect(promoted(conversation)).toEqual({});
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
  });

  it.each([
    ["a damaged transcript", (id: string) => (appendFileSync(transcript(id), '{"type":"cost-state", "tot\n'), { resume: id })],
    ["a session store that was not asked", (id: string) => ({ resume: id, sessionStore: {} })],
    ["another config folder", (id: string) => ({ resume: id, env: { CLAUDE_CONFIG_DIR: join(configDir, "other") } })],
    ["an id that is a path", (id: string) => ({ resume: `../${id}` })],
    ["--resume in extraArgs with an unknown id", () => ({ extraArgs: { resume: "elsewhere" } })],
  ])("%s: the start is not known", async (_name, opts) => {
    const id = newSessionId();
    writeState(id, { cost: 0.0005, input: 60, output: 20 });
    const options = opts(id) as Record<string, unknown>;
    const { conversation } = await runQuery(sessionQuery(id, { cost: 0.001, input: 90, output: 30 }), options, true);
    expect(promoted(conversation)).toEqual({});
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
  });

  it("a transcript in two projects is taken from the working directory", async () => {
    const id = newSessionId();
    writeState(id, { cost: 0.0005, input: 60, output: 20 });
    writeState(id, { cost: 0.0006, input: 65, output: 21 }, "-another-project");
    const { conversation } = await runQuery(sessionQuery(id, { cost: 0.001, input: 90, output: 30 }), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(30);
  });

  it.each([
    ["resume", (id: string) => ({ resume: id })],
    ["continue", () => ({ continue: true })],
    ["resume + forkSession", (id: string) => ({ resume: id, forkSession: true })],
    ["continue + forkSession", () => ({ continue: true, forkSession: true })],
  ])("%s with no known baseline: no promoted keys, cumulative on claude_agent.cumulative.*", async (_name, opts) => {
    const id = newSessionId(); // no transcript on this machine
    const { conversation } = await runQuery(sessionQuery(id, BOTH), opts(id));
    expect(promoted(conversation)).toEqual({});
    expect(conversation.attributes["claude_agent.cost.total_usd"]).toBeUndefined();
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
    expect(conversation.attributes["claude_agent.cumulative.cost_usd"]).toBeCloseTo(2 * TURN_COST_USD, 12);
    expect(conversation.attributes["claude_agent.cumulative.input_tokens"]).toBe(40);
    expect(conversation.attributes["claude_agent.cumulative.output_tokens"]).toBe(16);
    expect(conversation.attributes["claude_agent.cumulative.cache_read_tokens"]).toBe(0);
    expect(conversation.attributes["claude_agent.cumulative.cache_creation_tokens"]).toBe(0);
    // The run left its totals in the transcript, so the next one has a start.
    const next = await runQuery(sessionQuery(id, ALL_THREE), { resume: id });
    expect(next.conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(TURN_COST_USD, 12);
  });

  it("a new session with Options.sessionId starts from zero even if the id has a transcript", async () => {
    const id = newSessionId();
    writeState(id, { cost: 1, input: 1000, output: 1000 });
    const { conversation } = await runQuery(sessionQuery(id, FIRST), { sessionId: id });
    expect(conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(TURN_COST_USD, 12);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
  });

  it("a resume whose totals are below the baseline marks the baseline unknown", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, BOTH));
    const { conversation } = await runQuery(sessionQuery(id, { ...BOTH, input: 30, output: 12 }), { resume: id });
    expect(promoted(conversation)).toEqual({});
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
  });

  it("totals that hold the turn itself only started from zero", async () => {
    const id = newSessionId(); // no transcript on this machine
    const { conversation } = await runQuery(sessionQuery(id, FIRST), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it("N3: an unknown baseline covers only the first result; later results in the query promote their delta", async () => {
    const id = newSessionId(); // resumed, with no transcript on this machine
    const journey: SDKMessage[] = [
      init({ session_id: id }),
      assistant("msg_u1", [text("one")], null, { session_id: id }),
      resultSuccess("one", { session_id: id, total_cost_usd: 0.001, modelUsage: { [MODEL]: modelUsage(100, 40, 0.001) } }),
      assistant("msg_u2", [text("two")], null, { session_id: id }),
      resultSuccess("two", { session_id: id, total_cost_usd: 0.0014, modelUsage: { [MODEL]: modelUsage(130, 52, 0.0014) } }),
    ];
    const { conversation } = await runQuery(journey, { resume: id });
    expect(conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(0.0004, 12);
    expect(conversation.attributes["claude_agent.cost.total_usd"]).toBeCloseTo(0.0004, 12);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(30);
    expect(conversation.attributes["gen_ai.usage.output_tokens"]).toBe(12);
    expect(conversation.attributes["gen_ai.usage.total_tokens"]).toBe(42);
    // Still flagged: the spend before the first result is not in the promoted keys.
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
    expect(conversation.attributes["claude_agent.cumulative.cost_usd"]).toBeCloseTo(0.0014, 12);
    // The next resume in this process starts from the latest totals.
    const next = await runQuery(sessionQuery(id, { cost: 0.002, input: 160, output: 64 }), { resume: id });
    expect(next.conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(0.0006, 12);
    expect(next.conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it.each([
    ["resume", false],
    ["fork", true],
  ] as const)(
    "N4: %s with resumeSessionAt starts from the last totals too, as the CLI does",
    async (_mode, forkSession) => {
      const id = newSessionId();
      await runQuery(sessionQuery(id, { cost: 0.001, input: 100, output: 40 }));
      const target = forkSession ? newSessionId() : id;
      const { conversation } = await runQuery(sessionQuery(target, { cost: 0.0015, input: 150, output: 60 }), {
        resume: id,
        resumeSessionAt: "msg-uuid-earlier",
        ...(forkSession ? { forkSession: true } : {}),
      });
      expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(50);
      expect(conversation.attributes["gen_ai.usage.output_tokens"]).toBe(20);
      expect(conversation.attributes["claude_agent.cost.total_usd"]).toBeCloseTo(0.0005, 12);
      expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
    },
  );

  it("a mid-query /clear (running total drops) counts the spend before and after it", async () => {
    const id = newSessionId();
    const journey: SDKMessage[] = [
      init({ session_id: id }),
      assistant("msg_c1", [text("one")], null, { session_id: id }),
      resultSuccess("one", { session_id: id, total_cost_usd: 0.0003, modelUsage: { [MODEL]: modelUsage(30, 10, 0.0003) } }),
      assistant("msg_c2", [text("two")], null, { session_id: id }),
      resultSuccess("two", { session_id: id, total_cost_usd: 0.0001, modelUsage: { [MODEL]: modelUsage(10, 4, 0.0001) } }),
    ];
    const { conversation } = await runQuery(journey);
    expect(conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(0.0004, 12);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
    expect(conversation.attributes["gen_ai.usage.output_tokens"]).toBe(14);
    expect(conversation.attributes["claude_agent.cumulative.cost_usd"]).toBeCloseTo(0.0001, 12);
  });

  it("a mid-query /clear whose result repeats the total: the total goes on, and is counted once", async () => {
    const [id, cleared] = [newSessionId(), newSessionId()];
    const { conversation } = await runQuery([
      ...sessionQuery(id, { cost: 0.0003, input: 30, output: 10 }),
      ...sessionQuery(cleared, { cost: 0.0003, input: 30, output: 10 }, { usage: turnUsage(0, 0) }),
      ...sessionQuery(cleared, { cost: 0.0011, input: 110, output: 35 }),
    ]);
    expect(conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(0.0011, 12);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(110);
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it("another session without the result of /clear: its start is not known", async () => {
    const [id, cleared] = [newSessionId(), newSessionId()];
    const { conversation } = await runQuery([
      ...sessionQuery(id, { cost: 0.0003, input: 30, output: 10 }),
      ...sessionQuery(cleared, { cost: 0.0011, input: 110, output: 35 }),
    ]);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(30);
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
  });

  it.each([{}, { forkSession: true }])("a /clear at the start of a resumed query (%j) starts from zero", async (extra) => {
    const [id, cleared] = [newSessionId(), newSessionId()];
    writeState(id, { cost: 0.0005, input: 60, output: 20 });
    const { conversation } = await runQuery(
      [
        ...sessionQuery(cleared, null, { total_cost_usd: 0, modelUsage: {}, usage: turnUsage(0, 0) }),
        ...sessionQuery(cleared, { cost: 0.0011, input: 110, output: 35 }),
      ],
      { resume: id, ...extra },
    );
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(110);
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it("a mid-query /clear followed by more spend counts all of the second session", async () => {
    const [id, cleared] = [newSessionId(), newSessionId()];
    const journey: SDKMessage[] = [
      init({ session_id: id }),
      assistant("msg_d1", [text("one")], null, { session_id: id }),
      resultSuccess("one", { session_id: id, total_cost_usd: 0.0003, modelUsage: { [MODEL]: modelUsage(30, 10, 0.0003) } }),
      init({ session_id: cleared }),
      resultSuccess("", { session_id: cleared, total_cost_usd: 0, modelUsage: {}, usage: turnUsage(0, 0) }),
      assistant("msg_d2", [text("two")], null, { session_id: cleared }),
      resultSuccess("two", { session_id: cleared, total_cost_usd: 0.0008, modelUsage: { [MODEL]: modelUsage(80, 25, 0.0008) } }),
    ];
    const { conversation } = await runQuery(journey);
    expect(conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(0.0011, 12);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(110);
    expect(conversation.attributes["gen_ai.usage.output_tokens"]).toBe(35);
  });

  it("a zeroed crash result neither counts nor resets the session baseline", async () => {
    const id = newSessionId();
    const q1 = await runQuery(sessionQuery(id, FIRST));
    const crash: SDKMessage[] = [
      init({ session_id: id }),
      resultError({
        subtype: "error_during_execution",
        session_id: id,
        total_cost_usd: 0,
        modelUsage: {},
        usage: turnUsage(0, 0),
        errors: ["startup failed"],
      }),
    ];
    const q2 = await runQuery(crash, { resume: id });
    expect(usageKeys(q2.conversation)).toEqual([]);
    const q3 = await runQuery(sessionQuery(id, BOTH), { resume: id });
    expect(q3.conversation.attributes["gen_ai.cost.total"]).toBeCloseTo(TURN_COST_USD, 12);
    expectPromotedSumsTo([q1.conversation, q3.conversation], BOTH);
  });

  it("an aborted query with no result promotes nothing", async () => {
    const id = newSessionId();
    const { conversation } = await runQuery(sessionQuery(id, BOTH).slice(0, 2));
    // The model answered, and its spend was never reported.
    expect(usageKeys(conversation)).toEqual(["claude_agent.usage.unknown"]);
    expect(conversation.attributes["claude_agent.usage.unknown"]).toBe(true);
  });

  it("a query that stops while the answer is streamed is marked", async () => {
    const id = newSessionId();
    const event = (type: string) =>
      ({ type: "stream_event", event: { type }, parent_tool_use_id: null, session_id: id }) as unknown as SDKMessage;
    // After a result, so that only the event tells that the model is at work again.
    for (const [type, expected] of [["message_start", true], ["ping", undefined]] as const) {
      const { conversation } = await runQuery([...sessionQuery(id, BOTH), event(type)]);
      expect(conversation.attributes["claude_agent.usage.unknown"]).toBe(expected);
    }
  });

  it("an answer whose result adds nothing keeps the mark, also when a later turn is counted", async () => {
    const id = newSessionId();
    const first = sessionQuery(id, { cost: 0.0003, input: 30, output: 10 });
    const later = sessionQuery(id, { cost: 0.0005, input: 50, output: 18 });
    const { conversation } = await runQuery([...first, ...first, ...later]);
    expect(conversation.attributes["claude_agent.usage.unknown"]).toBe(true);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(50);
    expect((await runQuery([...first, ...later])).conversation.attributes["claude_agent.usage.unknown"]).toBeUndefined();
  });

  it("a query is marked when it stops before the model answered, not when it stops after its result", async () => {
    const id = newSessionId();
    for (const [messages, expected] of [
      [[], true],
      [sessionQuery(id, BOTH).slice(0, 1), true],
      [sessionQuery(id, BOTH), undefined],
      // Streaming input: the CLI took another prompt.
      [[...sessionQuery(id, BOTH), init({ session_id: id })], true],
    ] as const) {
      const { conversation } = await runQuery(messages as SDKMessage[], {}, true);
      expect(conversation.attributes["claude_agent.usage.unknown"]).toBe(expected);
    }
  });

  it("a query that fails before its first message is not marked", async () => {
    const { provider, exporter } = memoryProvider();
    // eslint-disable-next-line require-yield
    const query = async function* () {
      throw new Error("no Claude Code");
    };
    const traced = wrapQuery(query as unknown as FakeQuery, { tracerProvider: provider });
    await expect(drain(traced({ prompt: PROMPT }))).rejects.toThrow();
    const conversation = one(exporter.getFinishedSpans(), "claude_agent.conversation");
    expect(conversation.attributes["claude_agent.usage.unknown"]).toBeUndefined();
  });
});

describe("a stopped query is counted with the next one of its session in the same process", () => {
  const ONE: Totals = { cost: TURN_COST_USD, input: 20, output: 8 };
  const times = (n: number): Totals => ({ cost: n * ONE.cost, input: n * ONE.input, output: n * ONE.output });

  function writeEntries(id: string, ...entries: object[]): void {
    appendFileSync(transcript(id), entries.map((entry) => `${JSON.stringify(entry)}\n`).join(""));
  }

  /** What a run writes when it takes a prompt. */
  function writePrompt(id: string, promptId: string, at = Date.now()): void {
    const timestamp = new Date(at).toISOString();
    const attachment = { type: "attachment", uuid: `${promptId}+`, parentUuid: promptId };
    writeEntries(id, { type: "user", uuid: promptId, promptId, timestamp }, attachment);
  }

  /** The entry of an answer has the id of its message and hangs on the prompt. */
  function writeAnswer(id: string, promptId: string, uuid: string): void {
    writeEntries(id, { type: "assistant", uuid, parentUuid: `${promptId}+`, message: { model: MODEL } });
  }

  /** A whole run of another process. */
  function otherRun(id: string, totals: Totals, at?: number): void {
    writePrompt(id, "other", at);
    writeAnswer(id, "other", "other-answer");
    writeState(id, totals);
  }

  /** A query that ends with the last of `messages` and has no result for its last prompt. */
  async function stoppedQuery(
    id: string,
    options: object,
    messages: () => Iterable<SDKMessage>,
    prompt: unknown = PROMPT,
  ): Promise<ReadableSpan> {
    const { provider, exporter } = memoryProvider();
    const query = async function* () {
      yield* messages();
    };
    const traced = wrapQuery(query as unknown as FakeQuery, { tracerProvider: provider });
    await drain(traced({ prompt: prompt as string, options }));
    const conversation = one(exporter.getFinishedSpans(), "claude_agent.conversation");
    expect(conversation.attributes["claude_agent.usage.unknown"]).toBe(true);
    return conversation;
  }

  /** What Claude Code does with a prompt until it is stopped: while the model is asked, or after its answer. */
  function* takes(id: string, promptId: string, totals: Totals, answer?: string): Generator<SDKMessage> {
    writePrompt(id, promptId);
    yield init({ session_id: id });
    if (answer) {
      writeAnswer(id, promptId, answer);
      yield assistant("msg_s", [text("Working.")], null, { session_id: id, uuid: answer as never });
    }
    writeState(id, totals);
  }

  /** A chat with one counted message and `stopped` stopped ones; what is counted for the message after them. */
  async function chatWith(stopped: number, between: (id: string) => void, resume = true, prompt?: unknown) {
    const id = newSessionId();
    if (resume) {
      await runQuery(sessionQuery(id, ONE));
    }
    for (let n = 1; n <= stopped; n += 1) {
      const options = resume || n > 1 ? { resume: id } : {};
      await stoppedQuery(id, options, () => takes(id, `p${n}`, times((resume ? 1 : 0) + n)), prompt);
    }
    between(id);
    const total = times((resume ? 1 : 0) + stopped + 1);
    return (await runQuery(sessionQuery(id, total), { resume: id })).conversation;
  }

  it.each([
    ["one stopped query", 1, true, 40],
    ["two in a row", 2, true, 60],
    ["the first query of a session", 1, false, 40],
  ])("%s", async (_name, stopped, resume, input) => {
    const conversation = await chatWith(stopped, () => undefined, resume);
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(input);
    expect(conversation.attributes["claude_agent.usage.unknown"]).toBeUndefined();
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it("not when another run was added to the session, which its own process counts", async () => {
    const conversation = await chatWith(1, (id) => otherRun(id, times(2)));
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
  });

  it("not when another run left its totals only", async () => {
    const conversation = await chatWith(1, (id) => writeState(id, times(2)));
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
  });

  it("not when another run ends while the next query runs: the start is not known", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, ONE));
    await stoppedQuery(id, { resume: id }, () => takes(id, "p1", times(2), "answer-1"));
    const { provider, exporter } = memoryProvider();
    const next = wrapQuery(makeFakeQuery(sessionQuery(id, times(3))).query, { tracerProvider: provider });
    const stream = next({ prompt: PROMPT, options: { resume: id } });
    otherRun(id, times(4));
    await drain(stream);
    const conversation = one(exporter.getFinishedSpans(), "claude_agent.conversation");
    expect(promoted(conversation)).toEqual({});
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
  });

  it("the answers of subagents do not matter", async () => {
    const conversation = await chatWith(1, (id) =>
      writeEntries(id, { type: "assistant", uuid: "sub", parentUuid: "elsewhere", isSidechain: true, message: { model: MODEL } }),
    );
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
  });

  it("streamed input: like a text", async () => {
    const conversation = await chatWith(1, () => undefined, true, (async function* () {})());
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
  });

  it("streamed input: what came after the last result", async () => {
    const id = newSessionId();
    const stopped = await stoppedQuery(id, {}, function* () {
      writePrompt(id, "p1");
      yield* sessionQuery(id, ONE);
      yield* takes(id, "p2", times(2), "answer-2");
    });
    expect(stopped.attributes["gen_ai.usage.input_tokens"]).toBe(20);
    const { conversation } = await runQuery(sessionQuery(id, times(3)), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
  });

  it.each([
    ["ran after it", 1000, true],
    ["ran at the same time, and Claude Code did not say that it took this prompt", 0, false],
  ])("not when only another process, which %s, left something", async (_name, later, taken) => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, ONE));
    await stoppedQuery(id, { resume: id }, function* () {
      if (taken) yield init({ session_id: id });
      otherRun(id, times(2), Date.now() + later);
    });
    const { conversation } = await runQuery(sessionQuery(id, times(3)), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
  });

  it("not when the answer that the query saw is not there, only what another process left at the same time", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, ONE));
    await stoppedQuery(id, { resume: id }, function* () {
      otherRun(id, times(2));
      yield init({ session_id: id });
      yield assistant("msg_s", [text("Working.")], null, { session_id: id });
    });
    const { conversation } = await runQuery(sessionQuery(id, times(3)), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
  });

  it("not when an answer belongs to a run that began before", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, ONE));
    writePrompt(id, "earlier");
    await stoppedQuery(id, { resume: id }, () => takes(id, "p1", times(2), "answer-1"));
    writeAnswer(id, "earlier", "answer-elsewhere");
    const { conversation } = await runQuery(sessionQuery(id, times(3)), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
  });

  it("when Claude Code takes the prompt after the application stopped the query", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, ONE));
    const abortController = new AbortController();
    await stoppedQuery(id, { resume: id, abortController }, function* () {
      abortController.abort();
      yield* takes(id, "p1", times(2), "answer-1");
    });
    const { conversation } = await runQuery(sessionQuery(id, times(3)), { resume: id });
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
  });

  it("when the stopped query writes its totals after the next one began", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, ONE));
    const run = takes(id, "p1", times(2), "answer-1");
    await stoppedQuery(id, { resume: id }, () => [run.next().value, run.next().value]);
    const { provider, exporter } = memoryProvider();
    const next = wrapQuery(makeFakeQuery(sessionQuery(id, times(3))).query, { tracerProvider: provider });
    const stream = next({ prompt: PROMPT, options: { resume: id } });
    run.next(); // The stopped one writes its totals.
    writePrompt(id, "p2");
    await drain(stream);
    const conversation = one(exporter.getFinishedSpans(), "claude_agent.conversation");
    expect(conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
    expect(conversation.attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
  });

  it("only once, also when the session is forked", async () => {
    const id = newSessionId();
    await runQuery(sessionQuery(id, ONE));
    await stoppedQuery(id, { resume: id }, () => takes(id, "p1", times(2)));
    const fork = await runQuery(sessionQuery(newSessionId(), times(3)), { resume: id, forkSession: true });
    const next = await runQuery(sessionQuery(id, times(3)), { resume: id });
    expect(fork.conversation.attributes["gen_ai.usage.input_tokens"]).toBe(40);
    expect(next.conversation.attributes["gen_ai.usage.input_tokens"]).toBe(20);
  });

  describe("what Claude Code uses after a result", () => {
    type Attributes = ReadableSpan["attributes"];

    /** One query that the application ends at result number `results`, or lets run to its end. */
    async function ask(options: object, messages: () => Iterable<SDKMessage>, results = 0, prompt = PROMPT): Promise<Attributes> {
      const { provider, exporter } = memoryProvider();
      const query = async function* () {
        yield* messages();
      };
      let seen = 0;
      const traced = wrapQuery(query as unknown as FakeQuery, { tracerProvider: provider });
      for await (const message of traced({ prompt, options })) {
        if (message.type === "result" && ++seen === results) break;
      }
      return one(exporter.getFinishedSpans(), "claude_agent.conversation").attributes;
    }

    function result(id: string, totals: Totals, turn = 1): SDKMessage {
      const modelTotals = { [MODEL]: modelUsage(totals.input, totals.output, totals.cost) };
      const usage = turnUsage(turn * ONE.input, turn * ONE.output);
      return resultSuccess("", { session_id: id, total_cost_usd: totals.cost, usage, modelUsage: modelTotals });
    }

    /** A turn that starts the agent `task` in the background and answers. */
    function* startsAgent(id: string, promptId: string, totals: Totals, task: string): Generator<SDKMessage> {
      const session_id = id;
      const input = { description: "d", prompt: "p", subagent_type: "general-purpose", run_in_background: true };
      writePrompt(id, promptId);
      yield init({ session_id });
      writeAnswer(id, promptId, `${promptId}-answer`);
      const call = [toolUse(`tool-${task}`, "Agent", input), text("It runs.")];
      yield assistant(`msg_${promptId}`, call, null, { session_id, uuid: `${promptId}-answer` as never });
      yield taskStarted(`tool-${task}`, { session_id, task_id: task, is_backgrounded: true });
      yield { ...toolResult(`tool-${task}`, "running in the background"), session_id };
      yield result(id, totals);
    }

    /** The prompt that Claude Code writes when a background task tells something. */
    function writeNotice(id: string, uuid: string, task: string, rest: string): void {
      const content = `<task-notification>\n<task-id>${task}</task-id>\n${rest}\n</task-notification>`;
      const timestamp = new Date().toISOString();
      const origin = { kind: "task-notification" };
      writeEntries(id, { type: "user", uuid, promptId: uuid, timestamp, origin, message: { content } });
    }

    /** What the next query starts with: a turn without a model call that tells that `task` was stopped. */
    function* toldOf(id: string, task: string, totals: Totals): Generator<SDKMessage> {
      writeNotice(id, `n-${task}`, task, "<status>stopped</status>\n<summary>It did not finish</summary>");
      yield { ...taskNotification(`tool-${task}`, "stopped"), task_id: task, session_id: id };
      yield init({ session_id: id });
      yield result(id, totals, 0);
    }

    function* answers(id: string, promptId: string, totals: Totals): Generator<SDKMessage> {
      yield init({ session_id: id });
      writeAnswer(id, promptId, `${promptId}-answer`);
      yield assistant(`msg_${promptId}`, [text("Yes.")], null, { session_id: id, uuid: `${promptId}-answer` as never });
      yield result(id, totals);
    }

    /** The transcript of a fork begins with a copy of the other one. */
    function writeCopy(id: string): void {
      writePrompt(id, "copied", Date.now() - 60_000);
      writeAnswer(id, "copied", "copied-answer");
    }

    describe.each([
      ["a session", false],
      ["a fork", true],
    ])("%s", (_name, fork) => {
      it.each([
        ["written before the next query", true, false],
        ["written after the next query began", false, false],
        ["and the next prompt is in the transcript already", false, true],
      ])("a background agent is counted once, with the next query: totals %s", async (_when, before, early) => {
        const [parent, id] = [newSessionId(), newSessionId()];
        if (fork) await runQuery(sessionQuery(parent, ONE));
        const base = fork ? 1 : 0;
        const first = await ask(
          fork ? { resume: parent, forkSession: true } : { sessionId: id },
          function* () {
            if (fork) writeCopy(id);
            yield* startsAgent(id, "p1", times(base + 1), "agent");
          },
          1,
        );
        expect(first["gen_ai.usage.input_tokens"]).toBe(20);
        expect(first["claude_agent.usage.unknown"]).toBe(true);

        const ended = times(base + 3); // The agent used two more until Claude Code ended.
        if (before) writeState(id, ended);
        const second = await ask({ resume: id }, function* () {
          if (!before) writeState(id, ended);
          const told = toldOf(id, "agent", ended);
          yield told.next().value as SDKMessage;
          if (early) writePrompt(id, "p2");
          yield* told;
          if (!early) writePrompt(id, "p2");
          yield* answers(id, "p2", times(base + 4));
        });
        expect(second["gen_ai.usage.input_tokens"]).toBe(60);
        expect(second["gen_ai.cost.total"]).toBeCloseTo(3 * ONE.cost, 12);
        expect(second["claude_agent.usage.baseline_unknown"]).toBe(false);
        expect(second["claude_agent.usage.unknown"]).toBeUndefined();
      });
    });

    it("an event of a monitor after the result is counted once, also when the next query is told that the monitor ended", async () => {
      const id = newSessionId();
      await ask({ sessionId: id }, () => startsAgent(id, "p1", ONE, "monitor"), 1);
      const second = await ask({ resume: id }, function* () {
        // Claude Code answers an event, and ends after the next query began.
        writeNotice(id, "event", "monitor", "<summary>Monitor event</summary>\n<event>ready: <status>up</status></event>");
        writeEntries(id, { type: "assistant", uuid: "event-answer", parentUuid: "event", message: { model: MODEL } });
        writeState(id, times(2));
        yield* toldOf(id, "monitor", times(2));
        writePrompt(id, "p2");
        yield* answers(id, "p2", times(3));
      });
      expect(second["gen_ai.usage.input_tokens"]).toBe(40);
      expect(second["claude_agent.usage.baseline_unknown"]).toBe(false);
    });

    it("a query that ends at the result about the agent before it: its own prompt is counted with the one after", async () => {
      const id = newSessionId();
      await ask({ sessionId: id }, () => startsAgent(id, "p1", ONE, "agent"), 1);
      const second = await ask(
        { resume: id },
        function* () {
          writeState(id, times(2));
          yield* toldOf(id, "agent", times(2));
        },
        1,
        "the second question",
      );
      expect(second["gen_ai.usage.input_tokens"]).toBe(20);
      expect(second["claude_agent.usage.unknown"]).toBe(true);
      // Claude Code took the prompt all the same.
      const timestamp = new Date(Date.now() + 5).toISOString();
      const content = [{ type: "text", text: "the second question" }];
      writeEntries(id, { type: "user", uuid: "p2", promptId: "p2", timestamp, message: { content } });
      writeEntries(id, { type: "assistant", uuid: "p2-answer", parentUuid: "p2", message: { model: MODEL } });
      writeState(id, times(4));
      await new Promise((resolve) => setTimeout(resolve, 10));
      const third = await ask({ resume: id }, function* () {
        writePrompt(id, "p3");
        yield* answers(id, "p3", times(5));
      });
      expect(third["gen_ai.usage.input_tokens"]).toBe(60);
    });

    /** What Claude Code says when a background task starts or ends: all that run. */
    function running(id: string, ...tasks: { ambient?: boolean }[]): SDKMessage {
      const all = tasks.map((task, i) => ({ task_id: `t${i}`, task_type: "local_bash", description: "make", ...task }));
      return { type: "system", subtype: "background_tasks_changed", tasks: all, session_id: id } as unknown as SDKMessage;
    }

    it.each([
      ["goes on", [[{}]], true],
      ["goes on and another one ended", [[{}, {}], [{}]], true],
      ["ended before", [[{}], []], undefined],
      ["is housekeeping of Claude Code", [[{ ambient: true }]], undefined],
    ])("a query that is ended at its result, when a background task %s", async (_name, changes, unknown) => {
      const id = newSessionId();
      const attributes = await ask(
        { sessionId: id },
        function* () {
          yield init({ session_id: id });
          for (const tasks of changes) yield running(id, ...tasks);
          yield assistant("m", [text("It runs.")], null, { session_id: id });
          yield result(id, ONE);
        },
        1,
      );
      expect(attributes["gen_ai.usage.input_tokens"]).toBe(20);
      expect(attributes["claude_agent.usage.unknown"]).toBe(unknown);
    });

    it.each([
      ["is ended there: Claude Code goes on with another turn", true, true],
      ["goes on to its end: there was no other turn", false, undefined],
    ])("a query that is told after its result that a background task ended, and %s", async (_name, stop, unknown) => {
      const id = newSessionId();
      const { provider, exporter } = memoryProvider();
      const messages = [
        ...sessionQuery(id, ONE).slice(0, 2),
        running(id, {}),
        result(id, ONE),
        running(id),
        { ...taskNotification("tool-shell"), session_id: id },
      ];
      const traced = wrapQuery(makeFakeQuery(messages).query, { tracerProvider: provider });
      for await (const message of traced({ prompt: PROMPT, options: { sessionId: id } })) {
        if (stop && message.type === "system" && message.subtype === "task_notification") break;
      }
      const { attributes } = one(exporter.getFinishedSpans(), "claude_agent.conversation");
      expect(attributes["claude_agent.usage.unknown"]).toBe(unknown);
    });

    it("a query is not marked when its own agent ends between two steps and the last turn has no answer", async () => {
      const id = newSessionId();
      const attributes = await ask({ sessionId: id }, function* () {
        const started = [...startsAgent(id, "p1", ONE, "agent")];
        yield* started.slice(0, -1);
        yield assistant("m2", [toolUse("tool-shell", "Bash", { command: "make" })], null, { session_id: id });
        yield { ...toolResult("tool-shell", "ok"), session_id: id };
        yield { ...taskNotification("tool-agent"), task_id: "agent", session_id: id };
        yield result(id, times(3)); // The maximum number of turns.
      });
      expect(attributes["gen_ai.usage.input_tokens"]).toBe(60);
      expect(attributes["claude_agent.usage.unknown"]).toBeUndefined();
    });

    it("the next query begins at the result, before the totals are written", async () => {
      const id = newSessionId();
      await runQuery(sessionQuery(id, ONE));
      const options = { resume: id };
      const nextOf = async (totals: Totals, turn: () => Iterable<SDKMessage>) => {
        await ask(options, () => startsAgent(id, "p1", times(2), "agent"), 1);
        const { provider, exporter } = memoryProvider();
        const query = async function* () {
          yield* turn();
          yield result(id, totals);
        };
        await drain(wrapQuery(query as unknown as FakeQuery, { tracerProvider: provider })({ prompt: PROMPT, options }));
        return one(exporter.getFinishedSpans(), "claude_agent.conversation").attributes;
      };
      const own = [init({ session_id: id }), assistant("m", [text("Yes.")], null, { session_id: id, uuid: "p2-answer" as never })];
      // The totals came after its prompt, so Claude Code went on from those of the first query.
      const next = await nextOf(times(6), function* () {
        writePrompt(id, "p2");
        yield own[0];
        writeState(id, times(2));
        writeAnswer(id, "p2", "p2-answer");
        yield own[1];
      });
      expect(next["gen_ai.usage.input_tokens"]).toBe(100);
      expect(next["claude_agent.usage.baseline_unknown"]).toBe(false);
    });

    describe("in another process", () => {
      const quiet = (id: string, totals: Totals) => [init({ session_id: id }), result(id, totals, 0)];

      /** The session as another process left it, and what this one writes for a message without a model call. */
      async function whenOthersEnd(during: (id: string) => void) {
        const id = newSessionId();
        writeState(id, ONE);
        return ask({ resume: id }, function* () {
          during(id);
          yield* quiet(id, times(2));
          writePrompt(id, "p2");
          yield* answers(id, "p2", times(3));
        });
      }

      it.each([
        ["its totals", (id: string) => writeState(id, times(2))],
        ["its totals, and then came this prompt", (id: string) => (writeState(id, times(2)), writePrompt(id, "p1"))],
        ["a whole run", (id: string) => otherRun(id, times(2))],
        ["a whole run, and then came this prompt", (id: string) => (otherRun(id, times(2)), writePrompt(id, "p1"))],
      ])("a first message without a model call does not count what another run left meanwhile: %s", async (_name, during) => {
        const attributes = await whenOthersEnd(during);
        expect(attributes["claude_agent.usage.baseline_unknown"]).toBe(true);
        expect(attributes["gen_ai.usage.input_tokens"]).toBe(20);
      });

      it("a command that uses the model is counted, also when Claude Code has ended already", async () => {
        const attributes = await whenOthersEnd((id) => {
          writePrompt(id, "p1");
          writeState(id, times(2));
        });
        expect(attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
        expect(attributes["gen_ai.usage.input_tokens"]).toBe(40);
      });
    });
  });
});

describe("sessions in a session store", () => {
  const TURN = { cost: TURN_COST_USD, input: 20, output: 8 };

  /** The methods need their object, as those of a class with private fields do. */
  class Store {
    #entries: unknown[] = [];
    #loads = 0;
    get loads() {
      return this.#loads;
    }
    async append(_key: unknown, entries: unknown[]) {
      this.#entries.push(...entries);
    }
    async load(key: { sessionId: string; subpath?: string }) {
      this.#loads += 1;
      return key.subpath === undefined ? [...this.#entries] : null;
    }
  }

  /** A query that loads the session as the SDK does, and appends what the CLI wrote. */
  async function ask(
    store: Pick<Store, "append" | "load">,
    id: string,
    turns: number,
    resume: boolean,
    stop = false,
    optionsOf = (options: object) => options,
  ) {
    const total = { cost: turns * TURN.cost, input: turns * TURN.input, output: turns * TURN.output };
    const messages = stop ? [init({ session_id: id })] : sessionQuery(id, total);
    const { provider, exporter } = memoryProvider();
    const seen: Record<string, unknown>[] = [];
    const query = async function* (params: { options: { sessionStore: Store; resume?: string; model?: string } }) {
      seen.push(params.options as never);
      const { sessionStore, resume: from, model } = params.options;
      expect(model).toBe("sonnet");
      // The SDK looks whether the store has an optional method.
      expect("listSessions" in sessionStore).toBe(false);
      expect((sessionStore as { listSessions?: unknown }).listSessions).toBeUndefined();
      if (from) {
        await sessionStore.load({ sessionId: from, subpath: "subagents/a" });
        await sessionStore.load({ sessionId: from });
      }
      const timestamp = new Date().toISOString();
      yield* messages;
      const last = sessionQuery(id, total)[2] as { total_cost_usd: number; modelUsage: unknown };
      await sessionStore.append({}, [
        { type: "user", uuid: `u${turns}`, promptId: `p${turns}`, timestamp },
        { type: "cost-state", totalCostUSD: last.total_cost_usd, modelUsage: last.modelUsage },
      ]);
    };
    const options = optionsOf({ sessionStore: store, model: "sonnet", ...(resume ? { resume: id } : {}) });
    const traced = wrapQuery(query as unknown as FakeQuery, { tracerProvider: provider });
    await drain(traced({ prompt: PROMPT, options: options as never }));
    expect((options as { sessionStore: unknown }).sessionStore).toBe(store);
    expect(Object.keys(seen[0])).toEqual(Object.keys(options));
    return one(exporter.getFinishedSpans(), "claude_agent.conversation").attributes;
  }

  function deepFreeze<T extends object>(value: T): T {
    for (const inner of Object.values(value)) if (inner && typeof inner === "object") deepFreeze(inner);
    return Object.freeze(value);
  }

  /** The same store in the forms that an application can give it. */
  const FORMS: Record<string, (store: Store) => Pick<Store, "append" | "load">> = {
    "a frozen object": (store) => Object.freeze({ append: store.append.bind(store), load: store.load.bind(store) }),
    "a frozen object of a class": (store) => Object.freeze(store),
    "an object that freezes itself": (store) =>
      new (class {
        append = store.append.bind(store);
        load = store.load.bind(store);
        constructor() {
          Object.freeze(this);
        }
      })(),
    "an object with getters": (store) => ({
      get append() {
        return store.append.bind(store);
      },
      get load() {
        return store.load.bind(store);
      },
    }),
    "an object with hidden methods": (store) =>
      Object.defineProperties({} as Store, {
        append: { value: store.append.bind(store) },
        load: { value: store.load.bind(store) },
      }),
    "an object that inherits its methods": (store) =>
      Object.create(Object.freeze({ append: store.append.bind(store), load: store.load.bind(store) })),
  };

  it.each(Object.keys(FORMS))("%s works as it does without tracing", async (form) => {
    const [store, id] = [FORMS[form](new Store()), newSessionId()];
    for (let turns = 1; turns <= 3; turns += 1) {
      expect((await ask(store, id, turns, turns > 1))["gen_ai.usage.input_tokens"]).toBe(20);
    }
  });

  class Configured {
    #model = "sonnet";
    get model() {
      return this.#model;
    }
  }

  it.each<[string, (options: { model?: string }) => object]>([
    ["frozen with all that is in them", deepFreeze],
    ["with inherited values", ({ model, ...rest }) => Object.assign(Object.create({ model }), rest)],
    ["of a class with getters", ({ model: _model, ...rest }) => Object.assign(new Configured(), rest)],
  ])("options %s reach the SDK", async (_name, optionsOf) => {
    const inner = new Store();
    const [store, id] = [{ append: inner.append.bind(inner), load: inner.load.bind(inner) }, newSessionId()];
    for (let turns = 1; turns <= 2; turns += 1) {
      expect((await ask(store, id, turns, turns > 1, false, optionsOf))["gen_ai.usage.input_tokens"]).toBe(20);
    }
  });

  it("a store that has nothing: the start is in the transcript on this machine, as for Claude Code", async () => {
    const id = newSessionId();
    writeState(id, { cost: 0.0005, input: 60, output: 20 });
    const store = { append: async () => undefined, load: async () => null } as never;
    expect((await ask(store, id, 4, true))["gen_ai.usage.input_tokens"]).toBe(20);
  });

  it("counts each query from what the SDK loaded, without loading again", async () => {
    const [store, id] = [new Store(), newSessionId()];
    for (let turns = 1; turns <= 3; turns += 1) {
      const attributes = await ask(store, id, turns, turns > 1);
      expect(attributes["gen_ai.usage.input_tokens"]).toBe(20);
      expect(attributes["claude_agent.usage.baseline_unknown"]).toBe(false);
    }
    expect(store.loads).toBe(4);
  });

  it("counts a stopped query with the next one", async () => {
    const [store, id] = [new Store(), newSessionId()];
    await ask(store, id, 1, false);
    expect((await ask(store, id, 2, true, true))["claude_agent.usage.unknown"]).toBe(true);
    expect((await ask(store, id, 3, true))["gen_ai.usage.input_tokens"]).toBe(40);
  });

  it.each([
    ["the SDK reads them", 3],
    ["the SDK does not read them", 2],
  ])("the totals of the query before come into the store's own list after load(), and %s", async (_name, turns) => {
    const id = newSessionId();
    const state = (n: number) => ({
      type: "cost-state",
      totalCostUSD: n * TURN.cost,
      modelUsage: { [MODEL]: modelUsage(n * TURN.input, n * TURN.output, n * TURN.cost) },
    });
    const entries: unknown[] = [state(1)];
    const store = { append: async () => undefined, load: async (_key: { sessionId: string }) => entries };
    const askAfter = async (total: number, loaded: () => void) => {
      const { provider, exporter } = memoryProvider();
      const messages = sessionQuery(id, { cost: total * TURN.cost, input: total * TURN.input, output: total * TURN.output });
      let timestamp = "";
      const query = async function* (params: { options: { sessionStore: typeof store } }) {
        await params.options.sessionStore.load({ sessionId: id });
        loaded();
        timestamp = new Date().toISOString();
        yield* messages;
      };
      const options = { sessionStore: store, resume: id } as never;
      await drain(wrapQuery(query as unknown as FakeQuery, { tracerProvider: provider })({ prompt: PROMPT, options }));
      const answer = messages[1] as { uuid: string };
      entries.push({ type: "user", uuid: `u${total}`, promptId: `p${total}`, timestamp });
      entries.push({ type: "assistant", uuid: answer.uuid, parentUuid: `u${total}`, message: { model: MODEL } });
      return one(exporter.getFinishedSpans(), "claude_agent.conversation").attributes;
    };
    // The entries of the first query are in the store when it has ended, but not its totals.
    expect((await askAfter(2, () => undefined))["gen_ai.usage.input_tokens"]).toBe(20);
    const next = await askAfter(turns, () => entries.push(state(2)));
    expect(next["gen_ai.usage.input_tokens"]).toBe(20);
    expect(next["claude_agent.usage.baseline_unknown"]).toBe(false);
  });
});

describe("SessionStart", () => {
  it("is not a resume without resume or continue, and reads nothing", () => {
    expect(new SessionStart().resumed).toBe(false);
    expect(new SessionStart({ sessionId: "a", forkSession: true }).resumed).toBe(false);
  });

  it("a session without a cost-state line starts from zero", () => {
    const id = newSessionId();
    appendFileSync(transcript(id), '{"type":"user"}\n');
    expect(new SessionStart({ resume: id }).totals(id, {})?.inputTokens).toBe(0);
  });

  it("continue with no session of this id before starts from zero", () => {
    appendFileSync(transcript(newSessionId()), '{"type":"user"}\n');
    expect(new SessionStart({ continue: true }).totals(newSessionId(), {})?.costUsd).toBe(0);
  });

  it("continue with a session from another folder that has totals: the start is not known", () => {
    const id = newSessionId();
    appendFileSync(transcript(newSessionId()), '{"type":"user"}\n');
    writeState(id, { cost: 0.0005, input: 60, output: 20 }, "-another-project");
    expect(new SessionStart({ continue: true }).totals(id, { costUsd: 0.001 })).toBeNull();
  });

  it("a transcript that was replaced: the start is not known", () => {
    const id = newSessionId();
    writeState(id, { cost: 0.0005, input: 60, output: 20 });
    const start = new SessionStart({ resume: id });
    truncateSync(transcript(id), 0);
    expect(start.totals(id, { costUsd: 0.001 })).toBeNull();
  });

  it("reads a long transcript from its end", () => {
    const id = newSessionId();
    writeState(id, { cost: 0.0005, input: 60, output: 20 });
    const line = `${JSON.stringify({ type: "user", message: "é".repeat(500_000) })}\n`;
    appendFileSync(transcript(id), line.repeat(3));
    expect(new SessionStart({ resume: id }).totals(id, {})?.inputTokens).toBe(60);
  });
});
