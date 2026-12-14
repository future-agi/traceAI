// SKILL-LOAD-EMITTER §3.2.3 cold budget, measured in wall-clock time. Not part of
// `pnpm test` (the name does not match test/*.test.cjs): timing on shared CI runners is
// not a gate. The required suite counts the same work deterministically
// (test/skills-bench.test.cjs). This bench runs only in the scheduled, non-required
// .github/workflows/agent-hosts-typescript-scheduled.yml, serially (`pnpm run test:bench`,
// --test-concurrency=1).
//
// Both hosts start a fresh node process per hook event, so each event here is a fresh
// process that takes the same event lease and persists its private state as the Claude
// Code hook does (acquireWriteLock on `${state}.event`, readJson, updateJson). The cost
// measured is the time added by recognition (including reading and writing the persisted
// hash cache) against the same event with recognition off, like with like: p95 of each
// mode minus p95 of off. Budgets: cache hit p95 <= 20 ms; cache miss on a 200-file,
// 2 MiB skill p95 <= 60 ms.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { vectors, temp, put, receipt, inventory } = require('./fixtures/skill-fixture.cjs');

const DIST = path.join(__dirname, '../dist/src');
const EVENTS = 40;
const CHILD = `
const [dist, state, request, mode] = process.argv.slice(1);
const c = require(dist + '/index.js');
const { acquireWriteLock } = require(dist + '/file-lock.js');
(async () => {
  const input = JSON.parse(request);
  process.env.TRACEAI_SKILL_LOADS = mode === 'off' ? 'off' : 'on';
  delete process.env.FI_SKILLS_TRACING;
  const started = performance.now();
  const lease = await acquireWriteLock(state + '.event', { lockWaitMs: 3000 });
  let ok = null;
  try {
    const saved = (await c.readJson(state, true, 1024 * 1024)) ?? {};
    const cache = mode === 'miss' || !saved.skillCache ? { entries: [] } : saved.skillCache;
    if (mode !== 'off') ok = c.recognizeSkillRead({ ...input, cache })?.ok ?? null;
    await lease.assertHeld();
    await c.updateJson(state, () => ({ ...saved, events: (saved.events ?? 0) + 1,
      ...(mode === 'off' ? {} : { skillCache: cache }) }), { maxBytes: 1024 * 1024 });
  } finally { await lease.release(); }
  process.stdout.write(JSON.stringify({ ms: performance.now() - started, ok }));
})().catch(e => process.stdout.write(JSON.stringify({ error: String(e && e.message) })));
`;

function event(state, input, mode) {
  const out = JSON.parse(execFileSync(process.execPath, ['-e', CHILD, DIST, state, JSON.stringify(input), mode],
    { encoding: 'utf8', timeout: 30000 }));
  assert.equal(out.error, undefined, out.error);
  assert.equal(out.ok, mode === 'off' ? null : true, mode);
  return out.ms;
}
// Nearest-rank percentile.
const percentile = (values, p) => {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.ceil(p * sorted.length) - 1)];
};

test('cold-process recognition stays within the §3.2.3 budgets (200 files, 2 MiB)', t => {
  const root = temp(t), state = temp(t), tree = path.join(root, '.claude/skills/refund');
  const r = JSON.parse(vectors[0].receipt), files = { 'SKILL.md': Buffer.from('---\nname: refund\n---\nFollow the policy.\n') };
  for (let i = 1; i < 200; i++) files[`reference/part-${String(i).padStart(3, '0')}.md`] = Buffer.alloc(10000, 97 + (i % 26));
  const total = Object.values(files).reduce((n, b) => n + b.length, 0);
  assert.ok(total > 1.9e6 && total <= 2 * 1024 * 1024, String(total));
  for (const [p, b] of Object.entries(files)) put(tree, p, b);
  inventory(r.skills[0], files); receipt(root, r);
  // Hit-case entries must be older than the 2 s untrusted mtime window.
  const old = new Date(Date.now() - 60000);
  for (const p of Object.keys(files)) fs.utimesSync(path.join(tree, p), old, old);
  const input = { host: 'claude-code', cwd: root, toolOk: true, toolName: 'Read', rawInput: { file_path: '.claude/skills/refund/SKILL.md' } };

  const paths = mode => path.join(state, `${mode}.json`);
  event(paths('off'), input, 'off'); event(paths('hit'), input, 'hit'); event(paths('miss'), input, 'miss'); // warm-up, fills the hit cache
  const samples = { off: [], hit: [], miss: [] };
  for (let i = 0; i < EVENTS; i++) for (const mode of ['off', 'hit', 'miss']) samples[mode].push(event(paths(mode), input, mode));
  const cache = JSON.parse(fs.readFileSync(paths('hit'), 'utf8')).skillCache;
  assert.equal(cache.entries.length, 1);
  assert.equal(cache.entries[0].files.length, 200);

  // Like with like: the same percentile of each mode against the same percentile of off.
  const added = (mode, p) => percentile(samples[mode], p) - percentile(samples.off, p);
  t.diagnostic(`off p50 ${percentile(samples.off, 0.5).toFixed(1)} ms, p95 ${percentile(samples.off, 0.95).toFixed(1)} ms; ` +
    `added p50: hit ${added('hit', 0.5).toFixed(1)} ms, miss ${added('miss', 0.5).toFixed(1)} ms; ` +
    `added p95: hit ${added('hit', 0.95).toFixed(1)} ms, miss ${added('miss', 0.95).toFixed(1)} ms`);
  assert.ok(added('hit', 0.95) <= 20, `cache hit added p95 ${added('hit', 0.95).toFixed(1)} ms > 20 ms`);
  assert.ok(added('miss', 0.95) <= 60, `cache miss added p95 ${added('miss', 0.95).toFixed(1)} ms > 60 ms`);
});
