// SKILL-LOAD-EMITTER §3.2.6: a host skill.load exported through the real agent-core
// provider and OTLP/HTTP JSON, with content capture off and on.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const c = require('../dist/src/index.js');
const { vectors, env, temp, install, receiver, attr } = require('./fixtures/skill-fixture.cjs');

// §1.2: the only keys a skill.load may carry.
const ALLOWED = new Set([
  'fi.skill.id', 'fi.skill.version_id', 'fi.skill.digest', 'fi.skill.name', 'fi.skill.version',
  'fi.skill.requested_label', 'fi.skill.requested_version', 'fi.skill.load.via', 'fi.skill.load.evidence',
  'fi.skill.load.cached', 'fi.skill.load.root_file', 'fi.skill.files', 'fi.skill.bytes',
  'fi.skill.via_context.version_id', 'error.type', 'gen_ai.agent.name',
  'fi.context.id', 'fi.context.version_id', 'fi.context.binding_id', 'fi.context.name',
]);
const FORBIDDEN = ['fi.span.kind', 'session.id', 'fi.agent.fidelity', 'fi.agent.timing', 'fi.agent.outcome',
  'tool.name', 'tool_call.id', 'input.value', 'output.value'];
const kind = value => Object.keys(value)[0];
// OTLP JSON nanoseconds may be a string or a number; millisecond precision is enough here.
const atMillis = (nanos, ms) => assert.ok(Math.abs(Number(nanos) / 1e6 - ms) < 1, `${nanos} vs ${ms}`);

function recognised(t, v) {
  env('on');
  const root = temp(t), input = install(root, v);
  return { root, input, record: c.recognizeSkillRead(input) };
}
// One receiver keeps the destination, so the namespace and therefore span ids are stable across tracers.
async function exportOne(t, { capture, record, root, agent = 'claude', checkpoint, extraChild = false, r,
  toolCall = { name: 'Read', input: '{"file_path":".claude/skills/refund/SKILL.md"}' } }) {
  r ??= await receiver(t, agent, capture);
  const start = r.spans.length;
  const tracer = r.tracer();
  const atMs = Date.now() - 60000;
  const turn = tracer.startTurn({ sessionId: 'session-1', turnId: 'turn-1', input: `read a skill under ${root}`, checkpoint });
  const tool = turn.child({ id: 'toolu_1', kind: 'tool', name: toolCall.name, toolCallId: 'toolu_1', input: toolCall.input });
  tool.end({ output: 'skill text' });
  turn.emitSkillLoad({ id: 'skill:toolu_1', parent: tool, atMs, record });
  if (extraChild) turn.child({ id: 'toolu_2', kind: 'tool', name: 'Bash' }).end();
  turn.end();
  await tracer.flush(); await tracer.shutdown();
  return { spans: r.spans.slice(start), atMs, r };
}

for (const capture of [false, true]) {
  test(`success load: typed identity, scope futureagi.skills, status unset (capture ${capture})`, async t => {
    const v = vectors[0], { root, record } = recognised(t, v);
    assert.equal(record.ok, true);
    const { spans, atMs } = await exportOne(t, { capture, record, root });
    const loads = spans.filter(s => s.name === 'skill.load');
    assert.equal(loads.length, 1);
    const [load] = loads, a = attr(load), i = v.expected.identity;
    assert.equal(load.scope, 'futureagi.skills');
    assert.equal(load.kind, 1); // SPAN_KIND_INTERNAL
    assert.ok(!load.status || !load.status.code, 'status must be unset on success, never OK');
    // Identity byte-equal to the receipt, with OTLP types that pick the right ClickHouse column.
    assert.deepEqual(a['fi.skill.id'], { stringValue: i.skill_id });
    assert.deepEqual(a['fi.skill.version_id'], { stringValue: i.version_id });
    assert.deepEqual(a['fi.skill.digest'], { stringValue: i.digest });
    assert.deepEqual(a['fi.skill.name'], { stringValue: 'refund' });
    assert.deepEqual(a['fi.skill.requested_label'], { stringValue: 'production' });
    assert.deepEqual(a['fi.skill.load.via'], { stringValue: 'host.claude-code' });
    assert.deepEqual(a['fi.skill.load.evidence'], { stringValue: 'agent_read' });
    assert.deepEqual(a['gen_ai.agent.name'], { stringValue: 'claude-code' });
    for (const [key, n] of [['fi.skill.version', 3], ['fi.skill.files', 2], ['fi.skill.bytes', 105]]) {
      assert.equal(kind(a[key]), 'intValue', key); assert.equal(Number(a[key].intValue), n, key);
    }
    assert.deepEqual(a['fi.skill.load.cached'], { boolValue: true });
    assert.deepEqual(a['fi.skill.load.root_file'], { boolValue: true });
    assert.equal(a['fi.skill.requested_version'], undefined);
    assert.equal(a['error.type'], undefined);
    for (const key of Object.keys(a)) assert.ok(ALLOWED.has(key), key);
    for (const key of FORBIDDEN) assert.equal(a[key], undefined, key);
    // Parent is the TOOL span; start and end are the tool's end time.
    const tool = spans.find(s => s.name === 'Read');
    assert.equal(load.parentSpanId, tool.spanId);
    assert.equal(load.traceId, tool.traceId);
    assert.equal(String(load.startTimeUnixNano), String(load.endTimeUnixNano));
    atMillis(load.startTimeUnixNano, atMs);
    assert.deepEqual(load.resource.attributes.find(x => x.key === 'service.name').value, { stringValue: 'futureagi-agent-claude' });
    // Never a path or file content on the load span, capture on or off.
    const text = JSON.stringify(load);
    assert.ok(!text.includes(root) && !text.includes('.claude/') && !text.includes('SKILL.md') && !text.includes('policy'));
    if (!capture) assert.ok(!JSON.stringify(spans).includes(root));
    // The capture-on leg really has capture on: the turn span carries its input.
    else assert.ok(attr(spans.find(s => s.name === 'claude'))['input.value'], 'capture on: input.value on the turn span');
  });

  test(`failure load: ERROR, local_modification, no identity (capture ${capture})`, async t => {
    const v = vectors.find(x => x.name === 'changed-supporting-file'), { root, record } = recognised(t, v);
    assert.equal(record.ok, false);
    const { spans, atMs } = await exportOne(t, { capture, record, root });
    const loads = spans.filter(s => s.name === 'skill.load');
    assert.equal(loads.length, 1);
    const [load] = loads, a = attr(load);
    assert.equal(load.scope, 'futureagi.skills');
    assert.equal(load.status.code, 2); // STATUS_CODE_ERROR
    assert.deepEqual(Object.keys(a).sort(), ['error.type', 'fi.skill.load.via', 'fi.skill.name', 'fi.skill.requested_label', 'gen_ai.agent.name']);
    assert.deepEqual(a['error.type'], { stringValue: 'local_modification' });
    assert.deepEqual(a['fi.skill.name'], { stringValue: 'refund' });
    assert.deepEqual(a['fi.skill.load.via'], { stringValue: 'host.claude-code' });
    atMillis(load.startTimeUnixNano, atMs);
    assert.equal(String(load.startTimeUnixNano), String(load.endTimeUnixNano));
    assert.ok(!JSON.stringify(load).includes(root));
    // A failed load contributes nothing to the scope lists.
    for (const s of spans) assert.equal(attr(s)['fi.skills.version_ids'], undefined);
  });
}

for (const capture of [false, true]) {
  test(`codex version-selected load: requested_version intValue 3, no requested_label, via host.codex (capture ${capture})`, async t => {
    const v = vectors.find(x => x.name === 'codex-match'), { root, input, record } = recognised(t, v);
    assert.equal(input.host, 'codex');
    assert.equal(record.ok, true);
    const { spans, atMs } = await exportOne(t, { capture, record, root, agent: 'codex',
      toolCall: { name: 'exec_command', input: JSON.stringify(input.rawInput) } });
    const loads = spans.filter(s => s.name === 'skill.load');
    assert.equal(loads.length, 1);
    const [load] = loads, a = attr(load), i = v.expected.identity;
    assert.equal(load.scope, 'futureagi.skills');
    assert.equal(load.kind, 1); // SPAN_KIND_INTERNAL
    assert.ok(!load.status || !load.status.code, 'status must be unset on success, never OK');
    assert.deepEqual(a['fi.skill.id'], { stringValue: i.skill_id });
    assert.deepEqual(a['fi.skill.version_id'], { stringValue: i.version_id });
    assert.deepEqual(a['fi.skill.digest'], { stringValue: i.digest });
    assert.deepEqual(a['fi.skill.name'], { stringValue: 'refund' });
    // The selector is a version: an OTLP intValue, and no label key at all.
    assert.equal(kind(a['fi.skill.requested_version']), 'intValue');
    assert.equal(Number(a['fi.skill.requested_version'].intValue), 3);
    assert.equal(a['fi.skill.requested_label'], undefined);
    assert.deepEqual(a['fi.skill.load.via'], { stringValue: 'host.codex' });
    assert.deepEqual(a['fi.skill.load.evidence'], { stringValue: 'agent_read' });
    assert.deepEqual(a['gen_ai.agent.name'], { stringValue: 'codex' });
    for (const [key, n] of [['fi.skill.version', 3], ['fi.skill.files', 2], ['fi.skill.bytes', 105]]) {
      assert.equal(kind(a[key]), 'intValue', key); assert.equal(Number(a[key].intValue), n, key);
    }
    assert.equal(a['error.type'], undefined);
    for (const key of Object.keys(a)) assert.ok(ALLOWED.has(key), key);
    for (const key of FORBIDDEN) assert.equal(a[key], undefined, key);
    const tool = spans.find(s => s.name === 'exec_command');
    assert.equal(load.parentSpanId, tool.spanId);
    assert.equal(load.traceId, tool.traceId);
    assert.equal(String(load.startTimeUnixNano), String(load.endTimeUnixNano));
    atMillis(load.startTimeUnixNano, atMs);
    assert.deepEqual(load.resource.attributes.find(x => x.key === 'service.name').value, { stringValue: 'futureagi-agent-codex' });
    const text = JSON.stringify(load);
    assert.ok(!text.includes(root) && !text.includes('.agents/') && !text.includes('SKILL.md') && !text.includes('policy'));
    if (!capture) assert.ok(!JSON.stringify(spans).includes(root));
    else assert.ok(attr(spans.find(s => s.name === 'codex'))['input.value'], 'capture on: input.value on the turn span');
  });
}

// admitRecord builds a fresh allowlist projection: an otherwise valid record that carries an
// extra key is still emitted, without that key. Capture on as well, so a capture-off scrub
// cannot be what removes it.
for (const capture of [false, true]) {
  test(`an extra key on a valid record is projected away; the load is still emitted (capture ${capture})`, async t => {
    const v = vectors[0], { root, record } = recognised(t, v);
    assert.equal(record.ok, true);
    const sentinel = 'extra-key-sentinel-3f9c1e';
    const extra = { ok: true, attrs: { ...record.attrs, 'input.value': sentinel } };
    const { spans } = await exportOne(t, { capture, record: extra, root });
    const loads = spans.filter(s => s.name === 'skill.load');
    assert.equal(loads.length, 1);
    const a = attr(loads[0]), i = v.expected.identity;
    assert.equal(a['input.value'], undefined);
    assert.deepEqual(a['fi.skill.id'], { stringValue: i.skill_id });
    assert.deepEqual(a['fi.skill.version_id'], { stringValue: i.version_id });
    assert.deepEqual(a['fi.skill.digest'], { stringValue: i.digest });
    for (const key of Object.keys(a)) assert.ok(ALLOWED.has(key), key);
    assert.ok(!JSON.stringify(spans).includes(sentinel), 'the extra value appears on no span');
  });
}

test('the span id is deterministic; a checkpointed load is not re-exported but still scopes later children', async t => {
  const { root, record } = recognised(t, vectors[0]);
  const first = await exportOne(t, { capture: false, record, root, extraChild: true });
  const [load] = first.spans.filter(s => s.name === 'skill.load');
  // Children started after the load carry the scope lists; the tool started before does not.
  const version = vectors[0].expected.identity.version_id;
  const after = attr(first.spans.find(s => s.name === 'Bash'));
  assert.deepEqual(after['fi.skills.version_ids'], { arrayValue: { values: [{ stringValue: version }] } });
  assert.deepEqual(after['fi.skills.refs'], { arrayValue: { values: [{ stringValue: 'refund@v3' }] } });
  assert.equal(attr(first.spans.find(s => s.name === 'Read'))['fi.skills.version_ids'], undefined);

  const again = await exportOne(t, { capture: false, record, root, r: first.r });
  assert.equal(again.spans.find(s => s.name === 'skill.load').spanId, load.spanId);

  // Replay as a later Stop would: both the tool and the load are already in the checkpoint.
  const replay = await exportOne(t, { capture: false, record, root, extraChild: true, r: first.r,
    checkpoint: [c.contentHash('toolu_1'), c.contentHash('skill:toolu_1')] });
  assert.equal(replay.spans.filter(s => s.name === 'skill.load').length, 0);
  assert.equal(replay.spans.filter(s => s.name === 'Read').length, 0);
  const later = attr(replay.spans.find(s => s.name === 'Bash'));
  assert.deepEqual(later['fi.skills.version_ids'], { arrayValue: { values: [{ stringValue: version }] } });
});

test('at most 32 load spans per turn; beyond that the turn span is marked truncated', async t => {
  env('on');
  const r = await receiver(t, 'claude', false);
  const tracer = r.tracer();
  const turn = tracer.startTurn({ sessionId: 'cap', turnId: 'turn' });
  const tool = turn.child({ id: 'tool', kind: 'tool', name: 'Read' });
  tool.end();
  for (let i = 0; i < 40; i++) turn.emitSkillLoad({ id: `skill:${i}`, parent: tool, atMs: Date.now(),
    record: { ok: false, name: `skill-${i}`, requested: { version: 1 }, errorType: 'local_modification' } });
  turn.end();
  await tracer.flush(); await tracer.shutdown();
  assert.equal(r.spans.filter(s => s.name === 'skill.load').length, 32);
  assert.deepEqual(attr(r.spans.find(s => s.name === 'claude'))['fi.skills.truncated'], { boolValue: true });
});

test('loads de-duplicate per turn and need a tool parent from the same turn', async t => {
  const { record } = recognised(t, vectors[0]);
  // Each gate case has its own version id and its own turn, so per-turn de-duplication
  // can never be what hides a load the gate should have refused.
  const withVersion = vid => ({ ok: true, attrs: { ...record.attrs, 'fi.skill.version_id': vid } });
  const agentRecord = withVersion('00000000-0000-4000-8000-0000000000a1');
  const noneRecord = withVersion('00000000-0000-4000-8000-0000000000a2');
  const badRecord = { ok: true, attrs: { ...withVersion('00000000-0000-4000-8000-0000000000a3').attrs, 'fi.skill.id': 'X', 'input.value': '/etc' } };
  async function loadsIn(turnId, emit) {
    const r = await receiver(t, 'claude', false);
    const tracer = r.tracer();
    const turn = tracer.startTurn({ sessionId: 'dedup', turnId });
    const a = turn.child({ id: 'tool-a', kind: 'tool', name: 'Read' }), b = turn.child({ id: 'tool-b', kind: 'tool', name: 'Read' });
    const agent = turn.child({ id: 'agent-a', kind: 'agent', name: 'task' });
    a.end(); b.end(); agent.end();
    emit(turn, { a, b, agent });
    turn.end();
    await tracer.flush(); await tracer.shutdown();
    return r.spans.filter(s => s.name === 'skill.load');
  }
  // Positive control: a valid TOOL-parented record emits exactly one load, and the same
  // version under a second tool in the same turn is de-duplicated.
  const control = await loadsIn('turn-control', (turn, { a, b }) => {
    turn.emitSkillLoad({ id: 'skill:tool-a', parent: a, atMs: Date.now(), record });
    turn.emitSkillLoad({ id: 'skill:tool-b', parent: b, atMs: Date.now(), record }); // same version: once per turn
  });
  assert.equal(control.length, 1);
  // The gate-case records are otherwise valid: under a TOOL parent each emits one load.
  for (const [n, rec] of [[1, agentRecord], [2, noneRecord]]) {
    const ok = await loadsIn(`turn-valid-${n}`, (turn, { a }) => turn.emitSkillLoad({ id: 'skill:tool-a', parent: a, atMs: Date.now(), record: rec }));
    assert.equal(ok.length, 1, `control ${n}`);
  }
  // An AGENT parent emits nothing.
  assert.equal((await loadsIn('turn-agent', (turn, { agent }) =>
    turn.emitSkillLoad({ id: 'skill:agent-a', parent: agent, atMs: Date.now(), record: agentRecord }))).length, 0, 'agent parent');
  // A parent that is not a child of this turn emits nothing.
  assert.equal((await loadsIn('turn-none', turn =>
    turn.emitSkillLoad({ id: 'skill:none', parent: { end() {} }, atMs: Date.now(), record: noneRecord }))).length, 0, 'unknown parent');
  // A record with a bad id and an extra key is rejected, even under a TOOL parent.
  assert.equal((await loadsIn('turn-bad', (turn, { a }) =>
    turn.emitSkillLoad({ id: 'skill:bad', parent: a, atMs: Date.now(), record: badRecord }))).length, 0, 'rejected record');
});
