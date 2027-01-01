// SKILL-LOAD-EMITTER §3.2.3 cost, counted rather than timed. The cold-process budgets
// (cache hit p95 <= 20 ms; cache miss on a 200-file, 2 MiB skill p95 <= 60 ms) are about
// the owned-file hashing recognition does. Wall-clock timing on shared runners is not a
// gate, so this required test counts that work through an internal counter instead:
// a cache hit stats every owned file and hashes none; a miss hashes exactly the files whose
// stat changed (or every file when there is no cache entry). The wall-clock bench is
// test/skills-timing.bench.cjs, run only by .github/workflows/agent-hosts-typescript-scheduled.yml.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { recognizeSkillRead: read } = require('../dist/src/index.js');
// Internal seam: not re-exported from the package index and not in the exports map.
const { skillWork } = require('../dist/src/skill-work.js');
const { vectors, env, temp, put, receipt, inventory } = require('./fixtures/skill-fixture.cjs');

function counted(input) {
  const checked = skillWork.checked, hashed = skillWork.hashed;
  const result = read(input);
  return { ok: result?.ok ?? null, checked: skillWork.checked - checked, hashed: skillWork.hashed - hashed };
}

test('§3.2.3 cost: a cache hit hashes no owned file; a miss hashes exactly the changed files (200 files, 2 MiB)', t => {
  env('on');
  const root = temp(t), tree = path.join(root, '.claude/skills/refund');
  const r = JSON.parse(vectors[0].receipt), files = { 'SKILL.md': Buffer.from('---\nname: refund\n---\nFollow the policy.\n') };
  for (let i = 1; i < 200; i++) files[`reference/part-${String(i).padStart(3, '0')}.md`] = Buffer.alloc(10000, 97 + (i % 26));
  const total = Object.values(files).reduce((n, b) => n + b.length, 0);
  assert.ok(total > 1.9e6 && total <= 2 * 1024 * 1024, String(total));
  for (const [p, b] of Object.entries(files)) put(tree, p, b);
  inventory(r.skills[0], files); receipt(root, r);
  // Cached entries are trusted only when older than the 2 s untrusted mtime window.
  const old = new Date(Date.now() - 60000);
  for (const p of Object.keys(files)) fs.utimesSync(path.join(tree, p), old, old);
  const input = { host: 'claude-code', cwd: root, toolOk: true, toolName: 'Read', rawInput: { file_path: '.claude/skills/refund/SKILL.md' } };

  // No cache at all, and an empty cache: every owned file is read and hashed once.
  assert.deepEqual(counted(input), { ok: true, checked: 200, hashed: 200 });
  const cache = { entries: [] };
  assert.deepEqual(counted({ ...input, cache }), { ok: true, checked: 200, hashed: 200 });
  assert.equal(cache.entries.length, 1);
  assert.equal(cache.entries[0].files.length, 200);

  // Cache hit, after the JSON round trip hosts persist it through: stat only, no hashing.
  const persisted = JSON.parse(JSON.stringify(cache));
  assert.deepEqual(counted({ ...input, cache: persisted }), { ok: true, checked: 200, hashed: 0 });
  assert.deepEqual(counted({ ...input, cache: persisted }), { ok: true, checked: 200, hashed: 0 });

  // Miss on three files: same bytes, changed stat. Exactly those three are re-hashed,
  // and the refreshed entry is a full hit on the next event.
  const changed = ['SKILL.md', 'reference/part-007.md', 'reference/part-150.md'];
  const older = new Date(Date.now() - 120000);
  for (const p of changed) fs.utimesSync(path.join(tree, p), older, older);
  assert.deepEqual(counted({ ...input, cache: persisted }), { ok: true, checked: 200, hashed: changed.length });
  assert.deepEqual(counted({ ...input, cache: persisted }), { ok: true, checked: 200, hashed: 0 });

  // A file inside the untrusted mtime window is re-hashed on every event and never cached.
  // A future mtime stays untrusted however long this run takes.
  const recent = new Date(Date.now() + 60000);
  fs.utimesSync(path.join(tree, 'reference/part-050.md'), recent, recent);
  for (let i = 0; i < 2; i++) assert.deepEqual(counted({ ...input, cache: persisted }), { ok: true, checked: 200, hashed: 1 });
  assert.equal(persisted.entries[0].files.length, 199);
});
