// SKILL-LOAD-EMITTER §3.2.5 switch table. The host recognizer is default-off in this
// build. TRACEAI_SKILL_LOADS opts in only when it is exactly "on" (unset, "off",
// "load_only" or anything else: nothing). FI_SKILLS_TRACING keeps the SDK meaning:
// unset or "on" gives loads and fi.skills.* lists, "load_only" gives loads only, and
// "off", "" or anything unrecognised gives nothing.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const c = require('../dist/src/index.js');
const { vectors, env, temp, install, receiver, attr } = require('./fixtures/skill-fixture.cjs');

// [FI_SKILLS_TRACING, TRACEAI_SKILL_LOADS, expected mode]
const ROWS = [
  ['off', 'on', 'off'],
  ['off', 'load_only', 'off'],
  ['load_only', 'on', 'load_only'],
  ['load_only', 'load_only', 'off'],
  [undefined, 'on', 'on'],
  ['', 'on', 'off'],
  ['on', 'on', 'on'],
  [undefined, 'load_only', 'off'],
  ['on', 'load_only', 'off'],
  ['verbose', 'on', 'off'],
  ['ON', 'on', 'off'],
  ['on', undefined, 'off'],
  [undefined, undefined, 'off'],
  [undefined, 'off', 'off'],
  ['load_only', 'off', 'off'],
  [undefined, 'true', 'off'],
  [undefined, '1', 'off'],
  [undefined, 'On', 'off'],
];

test('skillLoadMode reads every row of the switch table', () => {
  for (const [fi, host, expected] of ROWS) {
    const e = {};
    if (fi !== undefined) e.FI_SKILLS_TRACING = fi;
    if (host !== undefined) e.TRACEAI_SKILL_LOADS = host;
    assert.equal(c.skillLoadMode(e), expected, JSON.stringify([fi, host]));
  }
});

for (const [fi, host, expected] of ROWS) {
  test(`FI_SKILLS_TRACING=${fi} TRACEAI_SKILL_LOADS=${host}: ${expected}`, async t => {
    // Recognise once with the switch on, so the emit gate is tested on its own too.
    env('on');
    const root = temp(t), input = install(root, vectors[0]), record = c.recognizeSkillRead(input);
    assert.equal(record.ok, true);
    env(host, fi);
    t.after(() => env('on'));
    const again = c.recognizeSkillRead(input);
    if (expected === 'off') assert.equal(again, null);
    else assert.deepEqual(again, record);

    const r = await receiver(t, 'claude', false);
    const tracer = r.tracer();
    const turn = tracer.startTurn({ sessionId: 'switch', turnId: 'turn' });
    const tool = turn.child({ id: 'toolu_1', kind: 'tool', name: 'Read' });
    tool.end();
    turn.emitSkillLoad({ id: 'skill:toolu_1', parent: tool, atMs: Date.now(), record });
    turn.child({ id: 'toolu_2', kind: 'tool', name: 'Bash' }).end();
    turn.end();
    await tracer.flush(); await tracer.shutdown();

    const loads = r.spans.filter(s => s.name === 'skill.load');
    assert.equal(loads.length, expected === 'off' ? 0 : 1);
    const lists = r.spans.filter(s => Object.keys(attr(s)).some(k => k.startsWith('fi.skills.')));
    if (expected === 'on') {
      // The turn span and the child started after the load carry the scope lists.
      assert.deepEqual(lists.map(s => s.name).sort(), ['Bash', 'claude']);
      const a = attr(lists[0]);
      for (const key of ['fi.skills.version_ids', 'fi.skills.ids', 'fi.skills.refs', 'fi.skills.count', 'fi.skills.truncated'])
        assert.ok(a[key], key);
    } else {
      assert.equal(lists.length, 0, 'no fi.skills.* list outside "on"');
    }
    // Spans other than the load are exported in every mode.
    assert.ok(r.spans.some(s => s.name === 'Bash'));
  });
}

test('the switch is read when the turn starts', async t => {
  env('on');
  const root = temp(t), record = c.recognizeSkillRead(install(root, vectors[0]));
  env(undefined);
  t.after(() => env('on'));
  const r = await receiver(t, 'claude', false);
  const tracer = r.tracer();
  const turn = tracer.startTurn({ sessionId: 'late', turnId: 'turn' });
  env('on'); // turning it on mid-turn does not enable this turn
  const tool = turn.child({ id: 'toolu_1', kind: 'tool', name: 'Read' });
  tool.end();
  turn.emitSkillLoad({ id: 'skill:toolu_1', parent: tool, atMs: Date.now(), record });
  turn.end();
  await tracer.flush(); await tracer.shutdown();
  assert.equal(r.spans.filter(s => s.name === 'skill.load').length, 0);
});

test('hosts other than Claude Code and Codex never emit loads', async t => {
  env('on');
  const root = temp(t), record = c.recognizeSkillRead(install(root, vectors[0]));
  const r = await receiver(t, 'pi', false);
  const tracer = r.tracer();
  const turn = tracer.startTurn({ sessionId: 'pi', turnId: 'turn' });
  const tool = turn.child({ id: 'toolu_1', kind: 'tool', name: 'read' });
  tool.end();
  turn.emitSkillLoad({ id: 'skill:toolu_1', parent: tool, atMs: Date.now(), record });
  turn.end();
  await tracer.flush(); await tracer.shutdown();
  assert.equal(r.spans.filter(s => s.name === 'skill.load').length, 0);
  assert.ok(r.spans.length > 0);
});
