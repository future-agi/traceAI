// SKILL-LOAD-EMITTER §3.2.5 (RC2): gen_ai.agent.name on host loads. Literal defaults
// claude-code and codex (not config.agent), TRACEAI_AGENT_NAME and settings agentName
// when they are valid slugs; service.name stays futureagi-agent-${config.agent}.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const c = require('../dist/src/index.js');
const { vectors, env, temp, install, receiver, attr } = require('./fixtures/skill-fixture.cjs');

const resolve = (t, agent, extra = {}, home = temp(t)) => c.resolveConfig({ agent, home, env: { FI_AGENT_ENABLED: 'false', ...extra } });

test('literal defaults per adapter, independent of config.agent', async t => {
  const claude = await resolve(t, 'claude');
  assert.equal(claude.agent, 'claude');
  assert.equal(claude.agentName, 'claude-code');
  assert.equal((await resolve(t, 'codex')).agentName, 'codex');
  assert.equal((await resolve(t, 'pi')).agentName, undefined);
});

test('TRACEAI_AGENT_NAME is used only when it is a valid slug', async t => {
  assert.equal((await resolve(t, 'claude', { TRACEAI_AGENT_NAME: 'refund-triage' })).agentName, 'refund-triage');
  assert.equal((await resolve(t, 'codex', { TRACEAI_AGENT_NAME: 'a1' })).agentName, 'a1');
  assert.equal((await resolve(t, 'claude', { TRACEAI_AGENT_NAME: 'x'.repeat(64) })).agentName, 'x'.repeat(64));
  for (const bad of ['', 'Refund', 'refund_triage', '-refund', 'refund-', 'refund--triage', 'refund triage', 'x'.repeat(65),
    '../repo', 'my/repo', 'refund\n', 'réfund'])
    for (const agent of ['claude', 'codex'])
      assert.equal((await resolve(t, agent, { TRACEAI_AGENT_NAME: bad })).agentName, agent === 'claude' ? 'claude-code' : 'codex', JSON.stringify(bad));
});

test('the user settings file may name the agent; the environment wins', async t => {
  const home = temp(t), dir = path.join(home, '.claude');
  fs.mkdirSync(dir, { mode: 0o700 });
  fs.writeFileSync(path.join(dir, 'futureagi.json'), JSON.stringify({ schemaVersion: 1, agentName: 'support-bot' }), { mode: 0o600 });
  assert.equal((await resolve(t, 'claude', {}, home)).agentName, 'support-bot');
  assert.equal((await resolve(t, 'claude', { TRACEAI_AGENT_NAME: 'billing-bot' }, home)).agentName, 'billing-bot');
  fs.writeFileSync(path.join(dir, 'futureagi.json'), JSON.stringify({ schemaVersion: 1, agentName: 'Not A Slug' }), { mode: 0o600 });
  assert.equal((await resolve(t, 'claude', {}, home)).agentName, 'claude-code');
});

for (const [agent, vector, name, expected] of [
  ['claude', vectors[0], undefined, 'claude-code'],
  ['claude', vectors[0], 'refund-triage', 'refund-triage'],
  ['claude', vectors[0], 'Bad_Name', 'claude-code'],
  ['codex', vectors[1], undefined, 'codex'],
  ['codex', vectors[1], 'refund-triage', 'refund-triage'],
]) {
  test(`exported gen_ai.agent.name for ${agent} with TRACEAI_AGENT_NAME=${name} is ${expected}, on the load only`, async t => {
    env('on');
    const root = temp(t), record = c.recognizeSkillRead(install(root, vector));
    assert.equal(record.ok, true);
    const r = await receiver(t, agent, true, name);
    const tracer = r.tracer();
    const turn = tracer.startTurn({ sessionId: 'name', turnId: 'turn' });
    const tool = turn.child({ id: 'tool-1', kind: 'tool', name: agent === 'codex' ? 'exec_command' : 'Read' });
    tool.end();
    turn.emitSkillLoad({ id: 'skill:tool-1', parent: tool, atMs: Date.now(), record });
    turn.end();
    await tracer.flush(); await tracer.shutdown();
    const [load] = r.spans.filter(s => s.name === 'skill.load');
    assert.deepEqual(attr(load)['gen_ai.agent.name'], { stringValue: expected });
    // agent-core writes the name on load spans only; the turn and tool spans never carry it.
    for (const s of r.spans.filter(s => s !== load)) assert.equal(attr(s)['gen_ai.agent.name'], undefined, s.name);
    for (const s of r.spans)
      assert.deepEqual(s.resource.attributes.find(x => x.key === 'service.name').value, { stringValue: `futureagi-agent-${agent}` });
  });
}
