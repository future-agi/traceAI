const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { DatabaseSync } = require("node:sqlite");
const core = require("@traceai/agent-core");
const { exportTurn } = require("../dist/transcript.js");

const attrs = (span) => Object.fromEntries(span.attributes.map((a) => [a.key, Object.values(a.value)[0]]));
const now = Math.floor(Date.now() / 1000);
let id = 0;
const row = (role, parts, meta = {}) => ({
  id: ++id, message_id: `message-${id}`, role, created_timestamp: now,
  content_json: JSON.stringify(parts), metadata_json: JSON.stringify({ userVisible: true, ...meta }),
});
const user = (text) => row("user", [{ type: "text", text }]);
const model = (part, input) => row("assistant", [part], {
  inference: { provider: "openai", requestedModel: "test-model" }, usage: { inputTokens: input, outputTokens: 1 },
});
const say = (text, input) => model({ type: "text", text }, input);
const call = (callId, name, input) =>
  model({ type: "toolRequest", id: callId, toolCall: { status: "success", value: { name, arguments: {} } } }, input);
const answer = (callId, text, extra = {}) => row("user", [{
  type: "toolResponse", id: callId,
  toolResult: { status: "success", value: { isError: false, content: [{ type: "text", text }], ...extra } },
}]);
const delegated = (callId, text, session) => answer(callId, text, { _meta: { subagent_session_id: session } });

async function fixture(t, sessions) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "goose-sub-"));
  const received = [];
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (b) => chunks.push(b));
    req.on("end", () => { received.push(JSON.parse(Buffer.concat(chunks))); res.setHeader("Content-Type", "application/json"); res.end("{}"); });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const old = process.env.GOOSE_PATH_ROOT;
  process.env.GOOSE_PATH_ROOT = path.join(root, "goose");
  const folder = path.join(root, "goose", "data", "sessions");
  await fs.mkdir(folder, { recursive: true, mode: 0o700 });
  const db = new DatabaseSync(path.join(folder, "sessions.db"));
  db.exec("CREATE TABLE sessions(id TEXT, session_type TEXT); CREATE TABLE messages(id INTEGER, session_id TEXT, message_id TEXT, role TEXT, content_json TEXT, metadata_json TEXT, created_timestamp INTEGER)");
  for (const [session, { type = "sub_agent", rows }] of Object.entries(sessions)) {
    db.prepare("INSERT INTO sessions VALUES(?,?)").run(session, type);
    for (const r of rows)
      db.prepare("INSERT INTO messages VALUES(?,?,?,?,?,?,?)").run(r.id, session, r.message_id, r.role, r.content_json, r.metadata_json, r.created_timestamp);
  }
  db.close();
  t.after(async () => {
    if (old === undefined) delete process.env.GOOSE_PATH_ROOT; else process.env.GOOSE_PATH_ROOT = old;
    server.closeAllConnections();
    await new Promise((r) => server.close(r));
    await fs.rm(root, { recursive: true, force: true });
  });
  const config = (env = {}) => core.resolveConfig({ agent: "goose", home: root, env: {
    FI_API_KEY: "dummy-api", FI_SECRET_KEY: "dummy-secret", FI_AGENT_ENABLED: "true",
    FI_OTLP_ENDPOINT: `http://127.0.0.1:${server.address().port}/traces`,
    FI_AGENT_CONFIG_DIR: path.join(root, "config"), XDG_STATE_HOME: path.join(root, "state"), ...env,
  } });
  /** Exports one turn and returns its spans. */
  return async (rows, { start = now * 1000, env } = {}) => {
    received.length = 0;
    await exportTurn(await config(env), "parent", {
      schemaVersion: 2, baseline: [], completed: [], turnId: `turn-${start}`, stopped: true, pending: true,
      start, tools: {}, generation: 0, policy: "test",
    }, rows);
    return received.flatMap((b) => b.resourceSpans.flatMap((r) => r.scopeSpans.flatMap((s) => s.spans)));
  };
}

const sessions = () => ({
  "sub-1": { rows: [user("first task"), call("c1", "shell", 20), answer("c1", "broken", { isError: true }),
    call("d2", "delegate", 21), delegated("d2", "second done", "sub-2"), say("first done", 22)] },
  "sub-2": { rows: [user("second task"), say("second done", 30)] },
});
const parent = () => [user("prompt"), call("d1", "delegate", 10), delegated("d1", "first done", "sub-1"), say("final", 11)];

test("model calls of a sub-agent and of its own sub-agent stand below the tool call that started them", async (t) => {
  const run = await fixture(t, sessions());
  const spans = await run(parent());
  const kind = (k) => spans.filter((s) => attrs(s)["fi.span.kind"] === k);
  assert.equal(new Set(spans.map((s) => s.spanId)).size, spans.length);
  assert.equal(new Set(spans.map((s) => s.traceId)).size, 1);
  assert.deepEqual(kind("LLM").map((s) => Number(attrs(s)["gen_ai.usage.input_tokens"])).sort(), [10, 11, 20, 21, 22, 30]);
  const parentOf = (s) => spans.find((p) => p.spanId === s.parentSpanId);
  const call = (tokens) => kind("LLM").find((s) => Number(attrs(s)["gen_ai.usage.input_tokens"]) === tokens);
  const first = parentOf(call(20)), second = parentOf(call(30));
  for (const agent of [first, second]) {
    assert.equal(attrs(agent)["fi.span.kind"], "AGENT");
    assert.equal(attrs(parentOf(agent))["tool.name"], "delegate");
    assert.ok(!("gen_ai.usage.input_tokens" in attrs(agent)));
  }
  assert.equal(parentOf(parentOf(first)), call(10));
  assert.equal(parentOf(parentOf(second)), call(21));
  assert.equal(attrs(call(20))["input.value"], "first task");
  const root = spans.find((s) => !s.parentSpanId);
  assert.equal(attrs(root)["fi.agent.outcome"], "success", "a tool that failed inside a sub-agent is not a failed turn");
  assert.equal(attrs(root)["output.value"], "final");
  assert.ok(!("fi.agent.gap" in attrs(root)));
});

test("a later turn that names the same sub-agent does not count its calls again", async (t) => {
  const run = await fixture(t, sessions());
  const spans = await run(parent(), { start: Date.now() + 5000 });
  assert.deepEqual(spans.map((s) => attrs(s)["gen_ai.usage.input_tokens"]).filter(Boolean).map(Number).sort(), [10, 11]);
});

test("a sub-agent that cannot be read leaves the turn complete and marked", async (t) => {
  const run = await fixture(t, { "sub-1": { type: "user", rows: [say("someone else's session", 99)] } });
  const spans = await run(parent());
  assert.equal(spans.length, 4);
  assert.ok(!JSON.stringify(spans).includes("someone else"));
  assert.match(attrs(spans.find((s) => !s.parentSpanId))["fi.agent.gap"], /SUB_AGENT_MISSING/);
});

test("content settings hold for sub-agents", async (t) => {
  const run = await fixture(t, sessions());
  const spans = await run(parent(), { env: { FI_AGENT_CAPTURE_CONTENT: "false" } });
  assert.equal(spans.filter((s) => attrs(s)["fi.span.kind"] === "LLM").length, 6);
  assert.ok(!/first task|second task|broken|second done/.test(JSON.stringify(spans)));
});
