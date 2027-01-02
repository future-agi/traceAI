const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const http = require("node:http");
const { spawn } = require("node:child_process");
const { setTimeout: delay } = require("node:timers/promises");
const core = require("@traceai/agent-core");
const { capture, finishTurn } = require("../dist/capture.js");

const attrs = (span) => Object.fromEntries(span.attributes.map((a) => [a.key, Object.values(a.value)[0]]));

async function fixture(t, terminal = true) {
  const home = await fs.mkdtemp(path.join(os.tmpdir(), "grok-completion-"));
  const spans = [];
  let held;
  const hold = (onRequest) => { held = onRequest; };
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => {
      if (held) return void held();
      for (const resource of JSON.parse(body).resourceSpans)
        for (const scope of resource.scopeSpans) spans.push(...scope.spans);
      res.setHeader("Content-Type", "application/json");
      res.end("{}");
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(async () => {
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
    await fs.rm(home, { recursive: true, force: true });
  });
  const options = { agent: "grok", home, env: {} };
  await core.setup({
    ...options,
    credentials: { apiKey: "synthetic-api", secretKey: "synthetic-secret" },
    projectName: "grok-completion",
    otlpEndpoint: `http://127.0.0.1:${server.address().port}/tracer/v1/traces`,
    configureOnly: true,
  });
  const config = await core.resolveConfig(options);
  const file = path.join(home, ".grok/sessions/session/updates.jsonl");
  await fs.mkdir(path.dirname(file), { recursive: true, mode: 0o700 });
  const started = Date.now();
  const event = (name) => ({
    event: name, sessionId: "session", promptId: "prompt", time: Date.now(),
    outcome: "success", transcriptPath: file,
  });
  const row = (update) => JSON.stringify({
    params: { sessionId: "session", update, _meta: {
      promptId: "prompt", eventId: "generation", streamStartMs: started,
      agentTimestampMs: Date.now(),
    } },
  }) + "\n";
  await fs.writeFile(file, row({ sessionUpdate: "agent_message_chunk", content: { text: "Synthetic answer" } }), { mode: 0o600 });
  await capture(event("UserPromptSubmit"), config);
  if (terminal) await capture(event("Stop"), config);
  assert.equal(spans.length, 0, "Stop returns without prematurely claiming an unfinished turn");
  const complete = () => fs.appendFile(file, row({
    sessionUpdate: "turn_completed", prompt_id: "prompt", stop_reason: "end_turn",
    usage: { inputTokens: 80, outputTokens: 20 },
  }));
  const hook = (budget = 12000, flags = []) => {
    let stop;
    const run = new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [...flags, path.join(__dirname, "../dist/hook.js")], {
      cwd: home, env: { HOME: home, PATH: process.env.PATH },
      stdio: ["pipe", "pipe", "pipe"],
    });
    stop = () => child.kill("SIGKILL");
    const timeout = setTimeout(stop, budget);
    let stdout = "", stderr = "";
    child.stdout.on("data", (chunk) => { stdout += chunk; });
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.once("error", reject);
    child.once("close", (code, signal) => {
      clearTimeout(timeout);
      resolve({ code, signal, stdout, stderr });
    });
    child.stdin.end(JSON.stringify({
      hookEventName: "SessionEnd", sessionId: "session", promptId: "prompt",
      timestamp: new Date().toISOString(), transcriptPath: file,
    }));
    });
    return Object.assign(run, { stop: () => stop() });
  };
  const exported = async () => {
    for (let i = 0; i < 120 && !spans.length; i++) await delay(100);
    return spans.length;
  };
  return { home, config, file, spans, hold, event, complete, hook, exported };
}

/** What the waiting process receives from a hook that Grok stops before it reads the transcript. */
async function stoppedHook(f) {
  let turn;
  await assert.rejects(capture(f.event("SessionEnd"), f.config, (statePath, event) => {
    turn = { statePath, event };
    throw new Error("stopped");
  }), /stopped/);
  return turn;
}

test("a container that ends with the hook still gets the trace", { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  await f.complete();
  assert.deepEqual(await f.hook(), { code: 0, signal: null, stdout: "", stderr: "" });
  assert.equal(f.spans.length, 2, "the hook returns after the export, not before it");
});

test("a hook that Grok stops still exports a completion written six seconds later", { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  const late = delay(6000).then(f.complete);
  assert.deepEqual(await f.hook(1500), { code: null, signal: "SIGKILL", stdout: "", stderr: "" });
  await late;
  assert.equal(await f.exported(), 2, "one root and one generation, despite repeated transcript polls");
  const root = f.spans.find((s) => !s.parentSpanId);
  assert.equal(attrs(root)["fi.agent.outcome"], "success");
  const owners = f.spans.filter((s) => attrs(s)["gen_ai.usage.total_tokens"] !== undefined);
  assert.equal(owners.length, 1);
  assert.equal(attrs(owners[0])["fi.span.kind"], "LLM");
  assert.equal(Number(attrs(owners[0])["gen_ai.usage.total_tokens"]), 100);
  await capture(f.event("SessionEnd"), f.config);
  assert.equal(f.spans.length, 2, "repeated terminal hooks cannot replay the claimed turn");
});

test("a finished turn leaves the next prompt of the same session alone", { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  const { statePath, event } = await stoppedHook(f);
  await capture({ ...f.event("UserPromptSubmit"), promptId: "next", time: event.time + 1 }, f.config);
  await f.complete();
  await finishTurn(statePath, event, f.config, { pid: 1 });
  assert.equal(f.spans.filter((s) => !s.parentSpanId).length, 1);
  assert.deepEqual(JSON.parse(await fs.readFile(statePath, "utf8")).claimed, ["prompt"]);
});

test("a turn that the stopped hook had claimed and not begun to send is still sent, once", { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  await f.complete();
  const { statePath, event } = await stoppedHook(f);
  await core.updateJson(statePath, (state) => ({ ...state, claimed: ["prompt"], working: { prompt: 4242 } }));
  await finishTurn(statePath, event, f.config, { pid: 1, step: "sending" });
  assert.equal(f.spans.length, 0, "another hook still works on it");
  await finishTurn(statePath, event, f.config, { pid: 4242, step: "claimed" });
  assert.equal(f.spans.length, 2);
  await finishTurn(statePath, event, f.config, { pid: 4242, step: "claimed" });
  assert.equal(f.spans.length, 2);
  assert.deepEqual(JSON.parse(await fs.readFile(statePath, "utf8")).working, {});
});

test("a turn that the stopped hook had sent is neither sent again nor counted as lost", { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  await f.complete();
  const { statePath, event } = await stoppedHook(f);
  const claim = (state) => ({ ...state, claimed: ["prompt"], working: { prompt: 4242 } });
  await core.updateJson(statePath, claim);
  await finishTurn(statePath, event, f.config, { pid: 4242, step: "sent" });
  assert.equal(f.spans.length, 0);
  await core.updateJson(statePath, claim);
  await assert.rejects(finishTurn(statePath, event, f.config, { pid: 4242, step: "sending" }), /TIMEOUT/);
  assert.equal(f.spans.length, 0);
});

test("a hook that Grok stops while it prepares the export hands its claimed turn over", { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  await f.complete();
  const state = async () => {
    const dir = path.join(f.config.paths.configDir, "grok-state");
    const [scope] = await fs.readdir(dir);
    const [name] = (await fs.readdir(path.join(dir, scope))).filter((n) => /^[a-f0-9]{32}\.json$/.test(n));
    return JSON.parse(await fs.readFile(path.join(dir, scope, name), "utf8"));
  };
  // The hook stands still after its claim, before the first request.
  const preload = path.join(f.home, "still.cjs");
  await fs.writeFile(preload, `if (!process.argv.includes("--finish-turn")) {
  const file = ${JSON.stringify(require.resolve("@traceai/agent-core"))}, core = require(file);
  const createTurnTracer = () => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0);
  require.cache[file].exports = { ...core, createTurnTracer };
}
`);
  const hook = f.hook(15000, ["--require", preload]);
  for (let i = 0; i < 100 && !(await state()).claimed.length; i++) await delay(50);
  await delay(300);
  assert.equal(f.spans.length, 0);
  hook.stop();
  assert.equal(await f.exported(), 2);
  const { delivery } = await core.inspectStatus({ agent: "grok", home: f.home, env: {} });
  assert.equal(delivery.dropped, 0);
});

test("a hook stopped while it sends is counted once and its turn is not sent again", { timeout: 30000 }, async (t) => {
  const f = await fixture(t);
  await f.complete();
  let requests = 0, requested;
  const first = new Promise((resolve) => { requested = resolve; });
  f.hold(() => { requests++; requested(); });
  const hook = f.hook(20000);
  await first;
  hook.stop();
  assert.equal((await hook).signal, "SIGKILL");
  let status;
  for (let i = 0; i < 100; i++) {
    status = await core.inspectStatus({ agent: "grok", home: f.home, env: {} });
    if (status.delivery.dropped) break;
    await delay(100);
  }
  assert.equal(status.delivery.dropped, 1);
  assert.ok(status.issues.includes("EXPORT_TIMEOUT"));
  assert.equal(requests, 1);
});

for (const [when, sending] of [["while the collector holds the request", true], ["before the turn is claimed", false]])
test(`a turn that runs out of time ${when} counts as dropped with a reason`, { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  if (sending) await f.complete();
  const handed = await stoppedHook(f);
  const requested = path.join(f.home, "requested"), preload = path.join(f.home, "limit.cjs");
  f.hold(() => fs.writeFile(requested, ""));
  // Without a completion record the process waits for it and has not claimed the turn.
  if (!sending) setTimeout(() => fs.writeFile(requested, ""), 700);
  await fs.writeFile(preload, `const real = setTimeout, fs = require("node:fs");
globalThis.setTimeout = (run, ms, ...args) => {
  if (ms !== 60000) return real(run, ms, ...args);
  const poll = setInterval(() => { if (fs.existsSync(${JSON.stringify(requested)})) { clearInterval(poll); run(); } }, 20);
  return poll;
};
`);
  const child = spawn(process.execPath, ["--require", preload, path.join(__dirname, "../dist/hook.js"), "--finish-turn"], {
    cwd: f.home, env: { HOME: f.home, PATH: process.env.PATH }, stdio: ["pipe", "ignore", "ignore"],
  });
  child.stdin.end(JSON.stringify(handed));
  assert.equal(await new Promise((resolve) => child.once("close", resolve)), 0);
  const { delivery, issues } = await core.inspectStatus({ agent: "grok", home: f.home, env: {} });
  assert.equal(delivery.dropped, 1);
  assert.ok(issues.includes("EXPORT_TIMEOUT"));
  assert.deepEqual(JSON.parse(await fs.readFile(handed.statePath, "utf8")).claimed, ["prompt"], "no later hook sends or counts it again");
});

test("missing completion exports incomplete after a bounded wait without invented usage", { timeout: 20000 }, async (t) => {
  const f = await fixture(t);
  assert.deepEqual(await f.hook(), { code: 0, signal: null, stdout: "", stderr: "" });
  assert.equal(await f.exported(), 2, "bounded wait must export rather than hit the process-exit timer");
  const root = f.spans.find((s) => !s.parentSpanId);
  assert.equal(attrs(root)["fi.agent.outcome"], "incomplete");
  assert.equal(attrs(root)["fi.agent.gap"], "MISSING_TURN_COMPLETION");
  assert.ok(f.spans.every((s) => attrs(s)["gen_ai.usage.total_tokens"] === undefined));
  await f.complete();
  await capture(f.event("SessionEnd"), f.config);
  assert.equal(f.spans.length, 2, "an expired claimed turn is never ambiguously re-exported");
});

test("bare shutdown without a prompt terminal stays within Grok's 1.5-second shutdown cap", { timeout: 20000 }, async (t) => {
  const f = await fixture(t, false);
  await f.hook(1500);
  assert.equal(await f.exported(), 2);
  assert.equal(attrs(f.spans.find((s) => !s.parentSpanId))["fi.agent.outcome"], "incomplete");
  assert.ok(f.spans.every((s) => attrs(s)["gen_ai.usage.total_tokens"] === undefined));
});

test("overlapping terminal hooks share one claim after a split late completion record", { timeout: 10000 }, async (t) => {
  const f = await fixture(t);
  const record = JSON.stringify({ params: { sessionId: "session", update: {
    sessionUpdate: "turn_completed", prompt_id: "prompt", stop_reason: "end_turn",
    usage: { inputTokens: 80, outputTokens: 20 },
  } } });
  await fs.appendFile(f.file, record.slice(0, 40));
  const late = delay(300).then(() => fs.appendFile(f.file, record.slice(40) + "\n"));
  await Promise.all([
    capture(f.event("SessionEnd"), f.config),
    capture(f.event("SessionEnd"), f.config),
    capture(f.event("Stop"), f.config),
    late,
  ]);
  assert.equal(f.spans.filter((s) => !s.parentSpanId).length, 1);
  assert.equal(f.spans.length, 2);
  assert.equal(attrs(f.spans.find((s) => !s.parentSpanId))["fi.agent.outcome"], "success");
});
