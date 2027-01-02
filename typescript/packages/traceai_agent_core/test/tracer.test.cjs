const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
const http = require("node:http");
const otel = require("@opentelemetry/api");
const c = require("../dist/src/index.js");
async function fixture(t, respond) {
  const home = await fs.mkdtemp(path.join(os.tmpdir(), "fi-tracer-"));
  const requests = [];
  const server = http.createServer((req, res) => {
    const data = [];
    req.on("data", (b) => data.push(b));
    req.on("end", () => {
      const body = JSON.parse(Buffer.concat(data).toString());
      requests.push({ body, headers: req.headers });
      res.setHeader("Content-Type", "application/json");
      if (!body.resourceSpans.length) res.end("{}");
      else if (respond) respond(body, res);
      else res.end("{}");
    });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const endpoint = `http://127.0.0.1:${server.address().port}/tracer/v1/traces`;
  const options = { agent: "pi", home, env: {} };
  await c.setup({
    ...options,
    credentials: { apiKey: "test-api", secretKey: "test-secret" },
    projectName: "traces",
    otlpEndpoint: endpoint,
    configureOnly: true,
  });
  const config = await c.resolveConfig(options);
  t.after(async () => {
    server.closeAllConnections();
    await new Promise((r) => server.close(r));
    await fs.rm(home, { recursive: true, force: true });
  });
  return { home, requests, options, config };
}
function spans(f) {
  return f.requests.flatMap((r) =>
    r.body.resourceSpans.flatMap((rs) =>
      rs.scopeSpans.flatMap((ss) => ss.spans),
    ),
  );
}
function attrs(span) {
  return Object.fromEntries(
    (span.attributes || []).map((a) => [a.key, Object.values(a.value)[0]]),
  );
}
// First in this file on purpose: fi-core's secret registry is process-wide, so this reads it
// before any other test here has exported content.
test("a bracketed marker at a credential-named path is not learned, so later markers are exported as written", async (t) => {
  const registry = () => globalThis[Symbol.for("traceai.secrets")]?.values() ?? [];
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  assert.deepEqual(registry().filter((value) => /\[REDACTED/.test(value)), []);
  // fi-core treats `session`, `key` and `auth_header` as credential names; agent-core's key check does
  // not, so these values reach fi-core as bracketed markers: the configured credential (replaced after
  // redaction), an address with a trailing newline, a JSON-encoded address and query-pair values.
  const inputs = [
    JSON.stringify({ session: "test-secret", visible: "public-sibling-1" }),
    JSON.stringify({ session: "me@example.com\n", visible: "public-sibling-2" }),
    JSON.stringify({ session: JSON.stringify("me@example.com"), visible: "public-sibling-3" }),
    "GET /callback?session=alice@example.com 200",
    "GET /v1/items?key=sk-abcdefgh12345678 200",
    "GET /callback?session=%5BREDACTED_EMAIL%5D 200",
    // Control: agent-core keeps this value and fi-core learns it at a credential-named path.
    JSON.stringify({ auth_header: "synthetic-control-value-0001", visible: "public-sibling-4" }),
  ];
  inputs.forEach((input, i) =>
    tracer.startTurn({ sessionId: "s", turnId: "member-" + i, input }).end(),
  );
  await tracer.flush();
  const later = "note [REDACTED] and [REDACTED_EMAIL] kept";
  tracer.startTurn({ sessionId: "s", turnId: "later", input: later }).end();
  await tracer.shutdown();
  const learned = registry();
  // Discovery ran on this export path.
  assert.ok(learned.includes("synthetic-control-value-0001"));
  assert.deepEqual(learned.filter((value) => /\[REDACTED|%5BREDACTED/i.test(value)), []);
  const exported = spans(f).map((span) => attrs(span)["input.value"]);
  assert.ok(exported.includes(later), JSON.stringify(exported));
  assert.ok(!JSON.stringify(spans(f)).includes("test-secret"));
  for (let i = 1; i <= 4; i++) {
    const text = exported.find(
      (value) => typeof value === "string" && value.includes(`public-sibling-${i}`),
    );
    assert.ok(text, `public-sibling-${i}`);
  }
  // fi-core may also replace the member at export; either way it is never the configured credential.
  const first = JSON.parse(
    exported.find((value) => typeof value === "string" && value.includes("public-sibling-1")),
  );
  assert.ok(["[REDACTED]", "<redacted>"].includes(first.session), first.session);
});
test("a finished span gets its input, output, usage and outcome in one write", async (t) => {
  // fi-core checks everything on a span at every write. A hook has little time before its host stops it.
  const { FITracer } = require("@traceai/fi-core");
  const start = FITracer.prototype.startSpan;
  const writes = [];
  FITracer.prototype.startSpan = function (...args) {
    const span = start.apply(this, args);
    for (const name of ["setAttribute", "setAttributes"]) {
      const write = span[name];
      span[name] = function (...values) {
        writes.push(name);
        return write.apply(this, values);
      };
    }
    return span;
  };
  t.after(() => { FITracer.prototype.startSpan = start; });
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  const turn = tracer.startTurn({ sessionId: "writes", turnId: "writes", input: "question", usagePlan: "request" });
  const child = turn.child({ id: "g", kind: "llm", fidelity: "native-request", timing: "native", input: "prompt" });
  writes.length = 0;
  child.end({
    output: "answer", timeToFirstTokenMs: 5,
    usage: { input: 10, output: 2, cacheRead: 3, reasoning: 1, cacheInInput: true, reasoningInOutput: true, costUsd: 0.5 },
  });
  assert.deepEqual(writes, ["setAttributes"]);
  turn.end({ output: "answer" });
  await tracer.shutdown();
  const generation = attrs(spans(f).find((span) => span.parentSpanId));
  assert.equal(generation["input.value"], "prompt");
  assert.equal(generation["output.value"], "answer");
  assert.equal(Number(generation["gen_ai.usage.input_tokens"]), 10);
  assert.equal(generation["fi.agent.outcome"], "success");
});
test("a JSON list of many redacted paths is exported with its attributes while several secrets are registered", async (t) => {
  const { registerSecret } = require("@traceai/fi-core");
  for (let i = 0; i < 12; i++)
    registerSecret("synthetic-registered-value-" + String(i).padStart(4, "0"));
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  const list = (n) =>
    JSON.stringify(Array.from({ length: n }, (_, i) => "/Users/me/repo/f" + i + ".ts"));
  // After redaction, 2000 items pass the display limit and are cut; 800 items fit whole.
  for (const n of [2000, 800])
    tracer.startTurn({ sessionId: "paths", turnId: "paths-" + n, input: list(n) }).end();
  await tracer.shutdown();
  const exported = spans(f);
  const describe = () =>
    JSON.stringify(
      exported.map((span) => {
        const a = attrs(span), v = a["input.value"];
        return {
          name: span.name,
          attributes: Object.keys(a).length,
          status: span.status,
          input: typeof v === "string" ? { length: v.length, head: v.slice(0, 60), tail: v.slice(-60) } : String(v),
        };
      }),
    );
  // Both spans are exported with the same attributes: neither is cut down by
  // fi-core's node budget, however many secrets are registered.
  assert.equal(exported.length, 2, describe());
  for (const span of exported) {
    assert.ok(attrs(span)["fi.span.kind"], describe());
    assert.notEqual(span.name, "<unknown: host-truncated>", describe());
  }
  const counts = exported.map((span) => Object.keys(attrs(span)).length);
  assert.equal(counts[0], counts[1], describe());
  const values = exported.map((span) => attrs(span)["input.value"]);
  for (const value of values) {
    assert.equal(typeof value, "string", describe());
    assert.ok(!value.includes("/Users/me/"), describe());
  }
  // Both lists stay valid JSON within the 20,000-byte display limit:
  // 800 items fit whole, while 2000 items are truncated readably with a trailing marker.
  const parsed = values.map((value) => JSON.parse(value));
  const whole = parsed.find((list) => list.length === 800);
  assert.deepEqual(whole, Array(800).fill("[REDACTED_LOCATION]"));
  const truncated = parsed.find((list) => list.length !== 800);
  assert.ok(Array.isArray(truncated) && truncated.length > 100, describe());
  assert.deepEqual(truncated.at(-1), { _truncated: true });
  for (const value of values) assert.ok(Buffer.byteLength(value) <= 20000, describe());
});
test("turn surface is an optional bounded attribute, not arbitrary source content", async (t) => {
  const f = await fixture(t), tracer = c.createTurnTracer({config: f.config});
  for (const surface of ["cli", "app", "untrusted-value", undefined])
    tracer.startTurn({sessionId: "surfaces", turnId: String(surface), surface}).end();
  await tracer.flush(); await tracer.shutdown();
  assert.deepEqual(spans(f).map(s => attrs(s)["fi.agent.surface"]), ["cli", "app", undefined, undefined]);
});
for (const mode of ["revoked", "unreadable"])
  test(`delivery policy ${mode} after spans are queued fails closed`, async (t) => {
    const f = await fixture(t);
    let checks = 0;
    const tracer = c.createTurnTracer({
      config: f.config,
      beforeExport: async () => {
        checks++;
        const latest = await c.resolveConfig(f.options);
        return latest.captureContent;
      },
    });
    t.after(() => tracer.discard());
    tracer.startTurn({ sessionId: "privacy", turnId: mode, input: "PRIVATE" }).end();
    await c.writeProtected(
      f.config.paths.user,
      mode === "unreadable"
        ? "invalid-json"
        : JSON.stringify({ schemaVersion: 1, captureContent: false }),
    );
    await tracer.flush();
    await tracer.shutdown();
    assert.equal(checks, 1);
    assert.equal(spans(f).length, 0);
    assert.equal(tracer.state.pending, 0);
    assert.equal(tracer.state.dropped, 1);
    assert.equal(tracer.state.lastError, "EXPORT_POLICY_REVOKED");
  });
test("delivery policy is rechecked before each 413 split and revocation is sticky", async (t) => {
  let allowed = true;
  const f = await fixture(t, (_body, res) => {
    allowed = false;
    res.statusCode = 413;
    res.end("{}");
  });
  let checks = 0;
  const tracer = c.createTurnTracer({
    config: f.config,
    beforeExport: async () => {
      checks++;
      return allowed;
    },
  });
  t.after(() => tracer.discard());
  const turn = tracer.startTurn({ sessionId: "privacy", turnId: "split" });
  turn.child({ id: "tool", kind: "tool", input: "PRIVATE" }).end();
  turn.end();
  await tracer.flush();
  allowed = true;
  tracer.startTurn({ sessionId: "privacy", turnId: "after-revoke" }).end();
  await tracer.shutdown();
  assert.ok(checks >= 2);
  assert.equal(f.requests.filter((r) => r.body.resourceSpans.length).length, 1);
  assert.equal(tracer.state.pending, 0);
  assert.equal(tracer.state.exported, 0);
  assert.ok(tracer.state.dropped >= 2);
});
test("a refused batch stays in the status until a newer turn is delivered", async (t) => {
  let refuse = true;
  const f = await fixture(t, (body, res) =>
    res.end(
      refuse && JSON.stringify(body).includes('"model"')
        ? '{"partialSuccess":{"rejectedSpans":1,"errorMessage":"no"}}'
        : "{}",
    ),
  );
  const start = (id) => {
    const tracer = c.createTurnTracer({ config: f.config });
    return { tracer, turn: tracer.startTurn({ sessionId: "s", turnId: id }) };
  };
  const finish = async ({ tracer, turn }) => {
    turn.end();
    await tracer.shutdown();
    return c.inspectStatus(f.options);
  };
  const older = start("older"),
    refused = start("refused");
  refused.turn.child({ id: "model", kind: "generation", name: "model" }).end();
  await refused.tracer.flush();
  // The root of the same turn, and of a turn that began before the loss, arrive afterwards.
  for (const turn of [refused, older]) {
    const status = await finish(turn);
    assert.ok(status.issues.includes("EXPORT_PARTIAL_REJECTION"));
    assert.equal(status.exitCode, 2);
    assert.equal(status.delivery.lastDropped, 1);
    const { action } = status.diagnostics.find((d) => d.code === "EXPORT_PARTIAL_REJECTION");
    assert.ok(action.startsWith(`Spans not delivered: 1, the last at ${status.delivery.lastDroppedAt}. Future AGI refused them.`));
  }
  refuse = false;
  await new Promise((r) => setTimeout(r, 5));
  const status = await finish(start("newer"));
  assert.ok(!status.issues.some((issue) => issue.startsWith("EXPORT_")));
  assert.equal(status.delivery.lastDropped, undefined);
  assert.equal(status.delivery.lastDroppedAt, undefined);
  assert.equal(status.delivery.dropped, 1);
});
const usage = {
  input: 100,
  output: 20,
  cacheRead: 40,
  reasoning: 8,
  cacheInInput: true,
  reasoningInOutput: true,
  costUsd: 0.01,
};
test("all adapters receive structured credential redaction at the shared OTLP boundary", async (t) => {
  const f = await fixture(t);
  const tracer = c.createTurnTracer({
    config: {
      ...f.config,
      credentials: f.config.credentials,
      identityKey: f.config.identityKey,
      captureContent: true,
    },
  });
  const content = JSON.stringify({
    visible: "public",
    nested: [{ aws_secret_access_key: "SYNTHETIC_SHARED_CREDENTIAL" }],
    encoded: JSON.stringify({
      clientSecretKey: "SYNTHETIC_ENCODED_CREDENTIAL",
    }),
  });
  const turn = tracer.startTurn({
    sessionId: "privacy",
    turnId: "structured",
    input: content,
  });
  turn
    .child({ id: "model", kind: "generation", input: content })
    .end({ output: content });
  turn.end({ output: content });
  await tracer.shutdown();
  const all = spans(f);
  assert.equal(all.length, 2);
  for (const span of all)
    for (const field of ["input.value", "output.value"]) {
      assert.match(attrs(span)[field], /public/);
      assert.match(attrs(span)[field], /\[REDACTED\]|<redacted>/);
    }
  assert.ok(!JSON.stringify(all).includes("SYNTHETIC_SHARED_CREDENTIAL"));
  assert.ok(!JSON.stringify(all).includes("SYNTHETIC_ENCODED_CREDENTIAL"));
});
for (const usagePlan of ["request", "turn"])
  for (const size of [1000, 21000, 1048576, 1048577])
    test(`structured input and output are sanitized before display truncation: ${usagePlan}, ${size} bytes`, async (t) => {
      const f = await fixture(t);
      const tracer = c.createTurnTracer({ config: f.config });
      const marker = "SYNTHETIC_LARGE_CONTENT_CREDENTIAL";
      const payload = {
        clientSecretKey: marker,
        visible: "PUBLIC_CONTENT",
        padding: "",
      };
      payload.padding = "x".repeat(size - JSON.stringify(payload).length);
      const content = JSON.stringify(payload);
      assert.equal(Buffer.byteLength(content), size);
      const turn = tracer.startTurn({
        sessionId: "large-content",
        turnId: `${usagePlan}-${size}`,
        usagePlan,
        input: content,
      });
      turn
        .child({
          id: "generation",
          kind: "generation",
          fidelity: "reconstructed-message",
          input: content,
        })
        .end({ output: content });
      turn.end({ output: content });
      await tracer.shutdown();
      const all = spans(f);
      assert.equal(all.length, 2);
      assert.equal(
        all.filter((s) => attrs(s)["fi.span.kind"] === "LLM").length,
        1,
      );
      assert.ok(!JSON.stringify(all).includes(marker));
      for (const span of all)
        for (const field of ["input.value", "output.value"]) {
          const text = attrs(span)[field];
          if (size > 1048576) assert.equal(text, "[REDACTED_SIZE_LIMIT]");
          else {
            assert.match(text, /PUBLIC_CONTENT/);
            assert.match(text, /\[REDACTED\]|<redacted>/);
            assert.ok(Buffer.byteLength(text) <= 20000);
            assert.doesNotThrow(() => JSON.parse(text));
            if (size > 20000) assert.ok(Buffer.byteLength(text) >= 19000);
          }
        }
    });
test("two prompt roots, same session; requests/tools/subagent parentage; additive usage once; isolated provider", async (t) => {
  const f = await fixture(t),
    globalBefore = otel.trace.getTracerProvider(),
    managerContext = otel.context.active();
  const tracer = c.createTurnTracer({ config: f.config });
  const turn = tracer.startTurn({
    sessionId: "session",
    turnId: "turn-1",
    input: "Read a public file",
    usagePlan: "request",
  });
  turn
    .child({
      id: "r1",
      kind: "llm",
      model: "test-model",
      provider: "mock",
      fidelity: "native-request",
      input: "model input",
    })
    .end({ output: "tool request", usage });
  const tool = turn.child({
    id: "call-1",
    kind: "tool",
    name: "read_file",
    input: "public.txt",
  });
  const child = turn.child({
    id: "sub-1",
    kind: "agent",
    parentId: "call-1",
    name: "subagent",
  });
  child.end({ output: "done" });
  tool.end({ output: "hello" });
  turn
    .child({
      id: "r2",
      kind: "llm",
      model: "test-model",
      fidelity: "native-request",
    })
    .end({ output: "answer", usage: { ...usage, input: 20, output: 10 } });
  turn.child({ id: "compact", kind: "compaction" }).end();
  turn.end({ output: "done", usage: { ...usage, input: 120, output: 30 } });
  tracer
    .startTurn({ sessionId: "session", turnId: "turn-2", input: "next prompt" })
    .end({ outcome: "interrupted" });
  await tracer.flush();
  await tracer.shutdown();
  assert.equal(otel.trace.getTracerProvider(), globalBefore);
  assert.equal(otel.context.active(), managerContext);
  const all = spans(f),
    roots = all.filter((s) => !s.parentSpanId),
    llms = all.filter((s) => attrs(s)["fi.span.kind"] === "LLM");
  assert.equal(roots.length, 2);
  assert.equal(llms.length, 2);
  assert.notEqual(roots[0].traceId, roots[1].traceId);
  assert.equal(attrs(roots[0])["session.id"], attrs(roots[1])["session.id"]);
  assert.equal(attrs(roots[0])["gen_ai.usage.input_tokens"], undefined);
  assert.equal(Number(attrs(roots[0])["fi.agent.summary.input"]), 120);
  assert.equal(
    llms.reduce((n, s) => n + Number(attrs(s)["gen_ai.usage.input_tokens"]), 0),
    120,
  );
  assert.equal(
    all.find((s) => s.name === "subagent").parentSpanId,
    all.find((s) => s.name === "read_file").spanId,
  );
  assert.equal(attrs(roots[1])["fi.agent.outcome"], "interrupted");
  for (const r of f.requests.filter((r) => r.body.resourceSpans.length)) {
    assert.equal(r.headers["x-project-name"], "traces");
    const resource = attrs(r.body.resourceSpans[0].resource);
    assert.equal(resource.project_type, "observe");
    assert.equal(resource.project_name, "traces");
    assert.ok(
      !Object.keys(resource).some(
        (k) => k.startsWith("host.") || k.startsWith("process."),
      ),
    );
  }
});
test("deterministic finalization, final turn flush without next prompt, no synthetic model requests", async (t) => {
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  const turn = tracer.startTurn({ sessionId: "s", turnId: "t" });
  turn
    .child({
      id: "reconstructed",
      kind: "llm",
      fidelity: "reconstructed-message",
    })
    .end({ usage });
  turn.end();
  turn.end();
  tracer.startTurn({ sessionId: "s", turnId: "t" }).end();
  await tracer.flush();
  await tracer.shutdown();
  assert.equal(spans(f).length, 2);
  assert.equal(spans(f).filter((s) => !s.parentSpanId).length, 1);
  assert.equal(
    spans(f).filter((s) => attrs(s)["fi.span.kind"] === "LLM").length,
    0,
  );
  assert.ok(
    spans(f).every((s) => attrs(s)["gen_ai.usage.input_tokens"] === undefined),
  );
});
test("missing child stop produces incomplete diagnostics, never silence-based success", async (t) => {
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  const turn = tracer.startTurn({ sessionId: "s", turnId: "t" });
  turn.child({ id: "tool", kind: "tool" });
  turn.end();
  await tracer.shutdown();
  assert.ok(
    spans(f).every((s) => attrs(s)["fi.agent.outcome"] === "incomplete"),
  );
  assert.equal(
    attrs(spans(f).find((s) => !s.parentSpanId))["fi.agent.gap"],
    "MISSING_CHILD_STOP",
  );
});
test("content opt-out drops inputs/outputs while preserving structure", async (t) => {
  const f = await fixture(t);
  const config = await c.resolveConfig({
    ...f.options,
    env: { FI_AGENT_CAPTURE_CONTENT: "false" },
  });
  const tracer = c.createTurnTracer({ config });
  const turn = tracer.startTurn({
    sessionId: "s",
    turnId: "t",
    input: "PRIVATE PROMPT",
  });
  turn
    .child({ id: "tool", kind: "tool", input: "PRIVATE TOOL" })
    .end({ output: "PRIVATE OUTPUT", outcome: "error" });
  turn.end({ output: "PRIVATE ANSWER" });
  await tracer.shutdown();
  assert.equal(spans(f).length, 2);
  assert.ok(!JSON.stringify(f.requests).includes("PRIVATE"));
});
test("known credentials are redacted and content is capped", async (t) => {
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  tracer
    .startTurn({
      sessionId: "s",
      turnId: "t",
      input: "api_key=sk-dummy-secret-long " + "x".repeat(40000),
    })
    .end();
  await tracer.shutdown();
  const text = attrs(spans(f)[0])["input.value"];
  assert.ok(text.length <= 20000);
  assert.ok(!text.includes("sk-dummy-secret-long"));
});
test("413 splits, partial success never retries accepted members, failures remain metadata-only", async (t) => {
  let requests = 0;
  const f = await fixture(t, (body, res) => {
    requests++;
    const count = body.resourceSpans.flatMap((r) =>
      r.scopeSpans.flatMap((s) => s.spans),
    ).length;
    if (count > 2) {
      res.statusCode = 413;
      res.end("{}");
    } else
      res.end(
        '{"partialSuccess":{"rejectedSpans":"1","errorMessage":"PRIVATE_SERVER_BODY"}}',
      );
  });
  const tracer = c.createTurnTracer({ config: f.config });
  for (let i = 0; i < 4; i++)
    tracer.startTurn({ sessionId: "s", turnId: `t${i}` }).end();
  await tracer.shutdown();
  assert.equal(requests, 3);
  assert.equal(tracer.state.exported, 2);
  assert.equal(tracer.state.dropped, 2);
  const status = await c.inspectStatus(f.options);
  assert.equal(status.delivery.lastError, "PARTIAL_REJECTION");
  assert.ok(!JSON.stringify(status).includes("PRIVATE_SERVER_BODY"));
});
test("bounded queue drops excess and transport failure never throws into agent", async (t) => {
  const f = await fixture(t, (_body, res) => {
    res.statusCode = 429;
    res.end("sensitive text");
  });
  const tracer = c.createTurnTracer({ config: f.config });
  for (let i = 0; i < 300; i++)
    tracer.startTurn({ sessionId: "s", turnId: `turn-${i}` }).end();
  assert.ok(tracer.state.pending <= 256);
  assert.ok(tracer.state.dropped >= 44);
  await tracer.shutdown();
  assert.equal(tracer.state.lastError, "RATE_LIMITED");
  assert.equal(tracer.state.pending, 0);
});
test("queued spans retain their original destination when caller changes configuration", async (t) => {
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  tracer
    .startTurn({
      sessionId: "s",
      turnId: "t",
      input: "test-secret without a label",
    })
    .end();
  f.config.endpoint = "http://127.0.0.1:1/not-the-approved-destination";
  await tracer.shutdown();
  assert.equal(spans(f).length, 1);
  assert.ok(!attrs(spans(f)[0])["input.value"].includes("test-secret"));
});
test("error-detail privacy suppresses error outputs even with content capture enabled", async (t) => {
  const f = await fixture(t),
    config = await c.resolveConfig({
      ...f.options,
      env: { FI_HIDE_ERROR_DETAILS: "true" },
    });
  const tracer = c.createTurnTracer({ config });
  const turn = tracer.startTurn({
    sessionId: "s",
    turnId: "t",
    input: "allowed input",
  });
  turn
    .child({ id: "tool", kind: "tool" })
    .end({ outcome: "error", output: "PRIVATE ERROR BODY" });
  turn.end({ outcome: "error", output: "PRIVATE ERROR BODY" });
  await tracer.shutdown();
  assert.equal(spans(f).length, 2);
  assert.ok(!JSON.stringify(f.requests).includes("PRIVATE ERROR BODY"));
});

test("source-message generations render as LLM with explicitly reconstructed timing and one additive usage owner", async (t) => {
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  const turn = tracer.startTurn({
    sessionId: "cursor-session",
    turnId: "cursor-turn",
    usagePlan: "request",
  });
  turn
    .child({
      id: "first-message",
      kind: "generation",
      fidelity: "reconstructed-message",
      timing: "reconstructed",
      model: "grok-4.7",
    })
    .end({ output: "first" });
  turn
    .child({
      id: "last-message",
      kind: "generation",
      fidelity: "reconstructed-message",
      timing: "reconstructed",
      model: "grok-4.7",
    })
    .end({ output: "last", usage });
  turn
    .child({
      id: "not-a-message",
      kind: "llm",
      fidelity: "reconstructed-message",
    })
    .end();
  turn.end();
  await tracer.shutdown();
  const all = spans(f),
    model = all.filter((s) => attrs(s)["fi.span.kind"] === "LLM");
  assert.equal(model.length, 2);
  assert.ok(
    model.every((s) => attrs(s)["fi.agent.timing"] === "reconstructed"),
  );
  assert.equal(
    all.filter((s) => attrs(s)["gen_ai.usage.input_tokens"] !== undefined)
      .length,
    1,
  );
  assert.equal(Number(attrs(model[1])["gen_ai.usage.input_tokens"]), 100);
  assert.equal(
    attrs(all.find((s) => !s.parentSpanId))["gen_ai.usage.input_tokens"],
    undefined,
  );
});

test("turn usage belongs to the last source generation, or the root if no generation exists", async (t) => {
  const f = await fixture(t),
    tracer = c.createTurnTracer({ config: f.config });
  for (const withModels of [true, false]) {
    const turn = tracer.startTurn({
      sessionId: "round2",
      turnId: String(withModels),
      usagePlan: "turn",
    });
    if (withModels) {
      const first = turn.child({
        id: "first",
        name: "first",
        kind: "generation",
        fidelity: "reconstructed-message",
      });
      const last = turn.child({
        id: "last",
        name: "last",
        kind: "generation",
        fidelity: "reconstructed-message",
      });
      last.end({ output: "final response" });
      first.end();
    } else turn.child({ id: "tool", kind: "tool" }).end();
    turn.end({ usage, gap: withModels ? undefined : "TRANSCRIPT_UNAVAILABLE" });
    turn.end({ usage });
  }
  await tracer.shutdown();
  const all = spans(f),
    bearers = all.filter(
      (s) => attrs(s)["gen_ai.usage.total_tokens"] !== undefined,
    );
  assert.equal(bearers.length, 2);
  assert.equal(
    bearers.reduce(
      (n, s) => n + Number(attrs(s)["gen_ai.usage.total_tokens"]),
      0,
    ),
    240,
  );
  const model = bearers.find((s) => s.parentSpanId),
    root = bearers.find((s) => !s.parentSpanId);
  assert.equal(model.name, "last");
  assert.equal(attrs(model)["output.value"], "final response");
  assert.equal(attrs(root)["fi.agent.gap"], "TRANSCRIPT_UNAVAILABLE");
  assert.ok(
    bearers.every((s) => attrs(s)["fi.usage.contribution"] === "additive"),
  );
});

const sumAttribute = (all, key) => all.reduce((sum, s) => sum + Number(attrs(s)[key] ?? 0), 0);
test("turn-only totals belong to the last source generation exactly once", async (t) => {
  const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
  // Explicit epoch HrTime avoids OTel treating small numbers as performance-clock values.
  const turn = tracer.startTurn({ sessionId: "s", turnId: "turn-only", usagePlan: "turn", startTime: [0, 100000000] });
  const first = turn.child({ id: "source-message-1", startTime: [0, 500000000], kind: "generation", fidelity: "reconstructed-message", timing: "reconstructed" });
  const last = turn.child({ id: "source-message-2", startTime: [1, 500000000], kind: "generation", fidelity: "reconstructed-message", timing: "reconstructed" });
  // Ending out of order must not make an earlier source generation the owner.
  last.end({ output: "answer", endTime: [2, 0], timeToFirstTokenMs: 9 });
  first.end({ usage, endTime: [1, 0] });
  turn.end({ usage: { ...usage, input: 84000, output: 600 }, endTime: [3, 0] });
  turn.end({ usage });
  await tracer.shutdown();
  const all = spans(f), llms = all.filter((s) => attrs(s)["fi.span.kind"] === "LLM");
  assert.equal(llms.length, 2);
  assert.equal(sumAttribute(all, "gen_ai.usage.total_tokens"), 84600);
  assert.equal(sumAttribute(all, "gen_ai.cost.total"), 0.01);
  const owner = llms.find((s) => attrs(s)["gen_ai.usage.total_tokens"] !== undefined);
  assert.equal(attrs(owner)["output.value"], "answer");
  assert.equal(attrs(owner)["fi.usage.scope"], "turn");
  assert.equal(attrs(owner)["fi.usage.contribution"], "additive");
  assert.equal(attrs(owner)["fi.agent.fidelity"], "reconstructed-message");
  assert.equal(Number(owner.endTimeUnixNano), 2000000000);
  const root = all.find((s) => !s.parentSpanId);
  assert.equal(Number(attrs(root)["fi.agent.summary.total"]), 84600);
  assert.equal(attrs(root)["fi.usage.contribution"], "none");
  assert.ok(all.every((s) => attrs(s)["gen_ai.server.time_to_first_token"] === undefined));
  assert.ok(all.every((s) => attrs(s)["gen_ai.usage.cost"] === undefined));
});

test("turn-only totals without a generation stay on the AGENT root", async (t) => {
  const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
  const turn = tracer.startTurn({ sessionId: "s", turnId: "no-generation", usagePlan: "turn" });
  turn.child({ id: "tool-record", kind: "tool", name: "read_file", toolCallId: "actual-call-123" }).end({ usage });
  turn.end({ usage });
  await tracer.shutdown();
  const all = spans(f), root = all.find((s) => !s.parentSpanId), tool = all.find((s) => s.parentSpanId);
  assert.equal(attrs(root)["fi.span.kind"], "AGENT");
  assert.equal(attrs(root)["fi.usage.scope"], "turn");
  assert.equal(Number(attrs(root)["gen_ai.usage.total_tokens"]), 120);
  assert.equal(sumAttribute(all, "gen_ai.usage.total_tokens"), 120);
  assert.equal(sumAttribute(all, "gen_ai.cost.total"), 0.01);
  assert.equal(attrs(tool)["tool.name"], "read_file");
  assert.equal(attrs(tool)["tool_call.id"], "actual-call-123");
  assert.notEqual(attrs(tool)["fi.agent.source_call_id"], "actual-call-123");
});

test("request and attempt plans count native calls once; TTFT is ms; estimated and zero costs survive", async (t) => {
  const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
  for (const plan of ["request", "attempt"]) {
    const turn = tracer.startTurn({ sessionId: "s", turnId: plan, usagePlan: plan });
    turn.child({ id: "r1", kind: "llm", fidelity: "native-request" }).end({ usage: { ...usage, costUsd: 0 }, timeToFirstTokenMs: 125.5 });
    turn.child({ id: "r2", kind: "llm", fidelity: "native-request" }).end({ usage: { ...usage, costSource: "host-price-table", costEstimator: "fixture-v1" }, timeToFirstTokenMs: 0 });
    turn.child({ id: "tool-no-source-id", kind: "tool", name: "shell" }).end({ timeToFirstTokenMs: 4 });
    turn.end({ usage });
  }
  await tracer.shutdown();
  const all = spans(f), models = all.filter((s) => attrs(s)["fi.span.kind"] === "LLM");
  assert.equal(sumAttribute(all, "gen_ai.usage.total_tokens"), 480);
  assert.equal(sumAttribute(all, "gen_ai.cost.total"), 0.02);
  assert.equal(models.filter((s) => Number(attrs(s)["gen_ai.server.time_to_first_token"]) === 125.5).length, 2);
  assert.equal(models.filter((s) => Number(attrs(s)["gen_ai.cost.total"]) === 0).length, 2);
  assert.equal(models.filter((s) => attrs(s)["fi.cost.kind"] === "estimated").length, 2);
  for (const tool of all.filter((s) => attrs(s)["fi.span.kind"] === "TOOL")) {
    assert.equal(attrs(tool)["tool_call.id"], undefined);
    assert.equal(attrs(tool)["gen_ai.server.time_to_first_token"], undefined);
  }
});

test("unknown plan, invalid usage and missing cost never invent billable usage", async (t) => {
  const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
  const unknown = tracer.startTurn({ sessionId: "s", turnId: "unknown", usagePlan: "unknown" });
  unknown.child({ id: "r", kind: "llm", fidelity: "native-request" }).end({ usage });
  unknown.end({ usage });
  const invalid = tracer.startTurn({ sessionId: "s", turnId: "invalid", usagePlan: "turn" });
  invalid.child({ id: "message", kind: "generation", fidelity: "reconstructed-message" }).end();
  invalid.end({ usage: { ...usage, input: -1 } });
  const native = tracer.startTurn({ sessionId: "s", turnId: "native" });
  native.child({ id: "r", kind: "llm", fidelity: "native-request" }).end({ usage: { ...usage, costUsd: undefined }, timeToFirstTokenMs: NaN });
  native.end();
  await tracer.shutdown();
  const all = spans(f);
  assert.equal(sumAttribute(all, "gen_ai.usage.total_tokens"), 120);
  assert.ok(all.every((s) => attrs(s)["gen_ai.cost.total"] === undefined));
  assert.ok(all.some((s) => attrs(s)["fi.cost.kind"] === "unknown"));
  assert.ok(all.some((s) => attrs(s)["fi.agent.gap"] === "UNRESOLVED_USAGE"));
  assert.ok(all.every((s) => attrs(s)["gen_ai.server.time_to_first_token"] === undefined));
});

test("turn usage stays on the final source generation even when its stop is missing", async (t) => {
  const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
  const turn = tracer.startTurn({ sessionId: "s", turnId: "unfinished", usagePlan: "turn" });
  turn.child({ id: "first", name: "first", kind: "generation", fidelity: "reconstructed-message" }).end({ usage });
  turn.child({ id: "last", name: "last", kind: "generation", fidelity: "reconstructed-message" });
  turn.end({ usage });
  await tracer.shutdown();
  const all = spans(f), last = all.find((s) => s.name === "last");
  assert.equal(sumAttribute(all, "gen_ai.usage.total_tokens"), 120);
  assert.equal(Number(attrs(last)["gen_ai.usage.total_tokens"]), 120);
  assert.equal(attrs(last)["fi.agent.outcome"], "incomplete");
  assert.equal(attrs(all.find((s) => s.name === "first"))["fi.usage.contribution"], "none");
  assert.equal(attrs(all.find((s) => !s.parentSpanId))["fi.agent.gap"], "MISSING_CHILD_STOP");
});

test("caller plan mutation cannot double-count overlapping turn totals", async (t) => {
  const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
  const input = { sessionId: "s", turnId: "immutable-plan", usagePlan: "request" };
  const turn = tracer.startTurn(input);
  turn.child({ id: "r", kind: "llm", fidelity: "native-request" }).end({ usage });
  input.usagePlan = "turn";
  turn.end({ usage });
  await tracer.shutdown();
  assert.equal(sumAttribute(spans(f), "gen_ai.usage.total_tokens"), 120);
  assert.equal(sumAttribute(spans(f), "gen_ai.cost.total"), 0.01);
});


for (const newline of ['\n', '\r\n']) for (const scalar of ['|', 'first']) {
  const raw = `service:${newline}  password: ${scalar}${newline}    SYNTHETIC_YAML_CANARY${newline}  public: retained`;
  for (const [name, value] of [ ['raw', raw], ['prefixed', 'tool result: ' + JSON.stringify({content: raw})],
    ['nested', 'tool result: ' + JSON.stringify({content: JSON.stringify({value: raw})})] ]) {
    test(`OTLP strips entire sensitive YAML ${scalar} ${JSON.stringify(newline)} ${name}`, async t => {
      const f = await fixture(t), tracer = c.createTurnTracer({config: f.config});
      const turn = tracer.startTurn({sessionId: 'yaml', turnId: 'yaml', input: value});
      turn.child({id: 'model', kind: 'llm', input: value}).end({output: value, outcome: 'success'});
      turn.end({output: value, outcome: 'success'}); await tracer.shutdown();
      const actual = JSON.stringify(spans(f));
      assert.ok(!actual.includes('SYNTHETIC_YAML_CANARY'), actual);
      if (name === 'raw') assert.ok(actual.includes('retained'), actual);
      else for (const span of spans(f)) for (const field of ['input.value', 'output.value'])
        // The credential line is redacted inside the JSON; the public line beside it survives.
        assert.ok(attrs(span)[field].startsWith('tool result: {') && attrs(span)[field].includes('public: retained'), attrs(span)[field]);
      assert.equal(spans(f).length, 2);
    });
  }
}
for (const newline of ['\n', '\r\n']) for (const ending of ['eof', 'newline', 'mapping', 'folded']) {
  const raw = `service:${newline}  password: first SYNTHETIC_PRIVATE_SUFFIX` +
    (ending === 'eof' ? '' : ending === 'newline' ? newline :
      (ending === 'folded' ? `${newline}    FOLDED_SECRET_SUFFIX` : '') + `${newline}  public: retained`);
  test(`OTLP redacts the complete multiword YAML scalar at ${ending} ${JSON.stringify(newline)}`, async t => {
    const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
    for (const [id, value] of [['raw', raw], ['encoded', 'tool result: ' + JSON.stringify({ content: raw })]]) {
      const turn = tracer.startTurn({ sessionId: 'yaml-inline', turnId: id, input: value });
      turn.child({ id: 'read', name: 'read', kind: 'tool', input: value }).end({ output: value, outcome: 'success' });
      turn.end({ output: value });
    }
    await tracer.shutdown();
    assert.equal(spans(f).length, 4);
    for (const span of spans(f)) {
      assert.doesNotMatch(JSON.stringify(span), /SYNTHETIC_PRIVATE_SUFFIX|FOLDED_SECRET_SUFFIX/);
      assert.match(attrs(span)['input.value'], /REDACTED|<redacted>/);
      assert.match(attrs(span)['output.value'], /REDACTED|<redacted>/);
      if (ending === 'mapping' || ending === 'folded') assert.match(attrs(span)['output.value'],
        /public: retained/);
    }
  });
}
for (const outcome of [undefined, 'success', 'error', 'interrupted', 'incomplete']) {
  test(`opaque tool output never overrides the adapter outcome ${outcome ?? 'default'}`, async t => {
    const f = await fixture(t), tracer = c.createTurnTracer({ config: f.config });
    const turn = tracer.startTurn({ sessionId: 'json-read', turnId: 'read' });
    turn.child({ id: 'read', name: 'read', kind: 'tool' }).end({ output: '{"isError":true,"is_error":true}', outcome });
    turn.end(); await tracer.shutdown();
    const tool = spans(f).find(s => s.name === 'read');
    assert.equal(spans(f).length, 2);
    assert.equal(attrs(tool)['fi.agent.outcome'], outcome ?? 'success');
    assert.equal(tool.status.code ?? 0, outcome === 'error' ? 2 : !outcome || outcome === 'success' ? 1 : 0);
  });
}

for (const scheme of ['postgresql', 'mysql', 'redis', 'mongodb', 'mongodb+srv']) {
  test(`OTLP redacts ${scheme} userinfo on loopback including encoded passwords`, async t => {
    const f = await fixture(t), tracer = c.createTurnTracer({config: f.config});
    const value = `DATABASE_URL=${scheme}://admin:SYNTHETIC_DB_CANARY%40encoded@127.0.0.1:5432/app`;
    const turn = tracer.startTurn({sessionId:'db', turnId:'db', input: JSON.stringify({connection: value})});
    turn.end({output: value}); await tracer.shutdown();
    assert.ok(!JSON.stringify(spans(f)).includes('SYNTHETIC_DB_CANARY'));
    assert.equal(spans(f).length, 1);
  });
}
for (const output of ['{"status":"failed","count":2}', '{"success":false}', '{"type":"error","message":"example"}'])
  test(`ordinary generated JSON is not a native failure: ${output}`, async t => {
    const f = await fixture(t), tracer = c.createTurnTracer({config: f.config});
    const turn = tracer.startTurn({sessionId:'json', turnId:'json'});
    turn.child({id:'model', kind:'llm', fidelity:'native-request'}).end({output, outcome:'success'});
    turn.end({output, outcome:'success'}); await tracer.shutdown();
    assert.equal(spans(f).length, 2);
    for (const span of spans(f)) { assert.equal(attrs(span)['fi.agent.outcome'], 'success'); assert.equal(span.status.code, 1); }
  });
