const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { recognizeSkillRead: read } = require('../dist/src/index.js');
const { vectors, env, hash, temp, put, install, receipt, inventory, receiptPath, lockPath } = require('./fixtures/skill-fixture.cjs');
env('on');

const local = (v, name = v.skill) => ({
  ok: false, name, requested: JSON.parse(v.receipt).skills[0].identity.requested, errorType: 'local_modification',
});

test('SDK ownership vectors have the pinned bytes', () => {
  // Vendored from futureagi-sdk dev b43d1c73b1a2b3e695468655443a94fb8daba039:
  // python/tests/telemetry/vectors/ownership_v1.json. A change on either side must re-vendor
  // the file and this pin together; the SDK and this recognizer are checked against the same bytes.
  assert.equal(hash(fs.readFileSync(path.join(__dirname, 'fixtures/ownership_v1.json'))),
    '1551a481a3e029d93336b6ce15aa8b3fd2a010bd1b091a89e57fd52f18f40a70');
  assert.equal(require('./fixtures/ownership_v1.json').schema, 1);
  assert.ok(vectors.length >= 12);
  for (const outcome of ['identity', 'local_modification', 'none'])
    assert.ok(vectors.some(v => v.expected.outcome === outcome), outcome);
});

// Every vector, written into a fresh temp project, through the real recognizer.
for (const v of vectors) test(`vector ${v.name}: ${v.expected.outcome}`, t => {
  const result = read(install(temp(t), v));
  if (v.expected.outcome === 'none') return assert.equal(result, null);
  if (v.expected.outcome === 'local_modification') return assert.deepEqual(result, local(v));
  assert.equal(v.expected.outcome, 'identity');
  const i = v.expected.identity;
  assert.deepEqual(result, {ok: true, attrs: {
    'fi.skill.id': i.skill_id, 'fi.skill.version_id': i.version_id, 'fi.skill.digest': i.digest,
    'fi.skill.name': i.name, 'fi.skill.version': i.version, 'fi.skill.files': i.files, 'fi.skill.bytes': i.bytes,
    ...(i.requested.label ? {'fi.skill.requested_label': i.requested.label} : {'fi.skill.requested_version': i.requested.version}),
    'fi.skill.load.via': `host.${JSON.parse(v.receipt).profile}`, 'fi.skill.load.evidence': 'agent_read',
    'fi.skill.load.cached': true, 'fi.skill.load.root_file': true,
  }});
});

test('no path or file content appears in a recognised record', t => {
  const root = temp(t), v = vectors[0], result = read(install(root, v));
  const text = JSON.stringify(result);
  assert.ok(!text.includes(root) && !text.includes('.claude/') && !text.includes('SKILL.md') && !text.includes('/'));
  for (const bytes of Object.values(v.files)) assert.ok(!text.includes(Buffer.from(bytes, 'base64').toString().trim().split('\n').at(-1)));
});

test('walk-up finds the nearest receipt only, bounded by 32 levels; profile, result and listed path', t => {
  const root = temp(t), input = install(root), cwd = path.join(root, 'a/b'); fs.mkdirSync(cwd, { recursive: true });
  const req = { ...input, cwd, rawInput: {file_path: '../../.claude/skills/refund/reference/policy.md'} };
  assert.equal(read(req).attrs['fi.skill.load.root_file'], false);
  assert.equal(read({...req, rawInput: {file_path: path.join(root, '.claude/skills/refund/SKILL.md')}}).attrs['fi.skill.load.root_file'], true);
  assert.equal(read({...req, toolOk:false}), null);
  assert.equal(read({...req, toolName:'Write'}), null);
  assert.equal(read({...req, cwd: 'relative/cwd'}), null);
  assert.equal(read({...input, toolName:'Skill', rawInput:{skill:'refund'}}).attrs['fi.skill.load.root_file'], true);
  assert.equal(read({...input, toolName:'Skill', rawInput:{skill:'Refund'}}), null);
  // A file directly under the skills directory is inside no skill (its name is not a skill slug).
  put(root, '.claude/skills/notes.md', 'not a skill');
  assert.equal(read({...input, rawInput:{file_path:'.claude/skills/notes.md'}}), null);
  const deep = path.join(root, 'd/'.repeat(32)); fs.mkdirSync(deep, {recursive:true});
  assert.equal(read({...input, cwd: deep, rawInput: {file_path:path.join(root,input.rawInput.file_path)}}), null);
  const shallow = path.join(root, 'd/'.repeat(31));
  assert.equal(read({...input, cwd: shallow, rawInput: {file_path:path.join(root,input.rawInput.file_path)}}).ok, true);
  put(path.dirname(cwd), receiptPath, '{}'); assert.equal(read(req), null);
  // The receipt's profile decides the skills directory: a Codex read of .agents/skills is not owned here.
  put(root, '.agents/skills/refund/SKILL.md', 'not this profile');
  assert.equal(read({...input, host:'codex',toolName:'exec_command',rawInput:{cmd:'cat .agents/skills/refund/SKILL.md'}}), null);
});

test('a read that names no owned skill file emits nothing', t => {
  const root = temp(t), input = install(root);
  assert.equal(read(input).ok, true); // the owned SKILL.md is recognised in this project
  // An existing skill directory the receipt does not own.
  put(root, '.claude/skills/notes/SKILL.md', 'not owned');
  assert.equal(read({...input, rawInput:{file_path:'.claude/skills/notes/SKILL.md'}}), null);
  // The Skill tool naming a skill the receipt does not own.
  assert.equal(read({...input, toolName:'Skill', rawInput:{skill:'billing'}}), null);
  // A file under an owned skill that the receipt does not list: the read itself is not of
  // an owned file, so it emits nothing ...
  put(root, '.claude/skills/refund/x.md', 'unlisted');
  assert.equal(read({...input, rawInput:{file_path:'.claude/skills/refund/x.md'}}), null);
  // ... while the extra file makes the installed bundle a local modification for owned reads.
  assert.deepEqual(read(input), local(vectors[0]));
});

test('symlinks: an escaping read or linked metadata emits nothing; a link inside the skill is a difference', t => {
  const root = temp(t), outside = temp(t), backup = temp(t), input = install(root); install(outside);
  // Replace one path with a link to the identical bytes in another project; keep the original aside.
  const swap = (file, check) => {
    const target = path.join(root,file), saved = path.join(backup, 'saved');
    fs.renameSync(target,saved); fs.symlinkSync(path.join(outside,file),target);
    try { check(); } finally { fs.unlinkSync(target); fs.renameSync(saved,target); }
  };
  for (const file of [input.rawInput.file_path, '.claude/skills/refund', lockPath, receiptPath, '.futureagi'])
    swap(file, () => assert.equal(read(input), null, file));
  assert.equal(read(input).ok, true);
  // A supporting directory or file replaced by a link (even to identical bytes) is not the installed tree.
  for (const file of ['.claude/skills/refund/reference', '.claude/skills/refund/reference/policy.md'])
    swap(file, () => assert.deepEqual(read(input), local(vectors[0]), file));
  assert.equal(read(input).ok, true);
  // A hard link is a difference too (the SDK reads single-link regular files only).
  const policy = path.join(root, '.claude/skills/refund/reference/policy.md');
  fs.linkSync(policy, path.join(outside, 'policy-hardlink'));
  assert.deepEqual(read(input), local(vectors[0]));
  fs.unlinkSync(path.join(outside, 'policy-hardlink'));
  assert.equal(read(input).ok, true);
});

test('case/Unicode-colliding siblings: a difference on the skill path, refused on the receipt path (SDK path_collision)', t => {
  const root = temp(t), input = install(root);
  // A case-insensitive file system cannot hold both names, so there is nothing to compare.
  put(root, 'case-probe/a', '');
  if (fs.existsSync(path.join(root, 'case-probe/A'))) return t.skip('case-insensitive file system');
  fs.rmSync(path.join(root, 'case-probe'), { recursive: true });
  assert.equal(read(input).ok, true);
  // SafeProject.parent / files_under raise inside verify_installed's try: local_modification,
  // no identity. U+212A (Kelvin sign) is NFC "K", so it folds to "k" as the SDK's collision_key does.
  for (const sibling of ['.claude/skills/Refund', '.Claude', '.claude/Skills', '.claude/sKills',
    '.claude/skills/refund/Reference']) {
    fs.mkdirSync(path.join(root, sibling));
    try { assert.deepEqual(read(input), local(vectors[0]), sibling); }
    finally { fs.rmdirSync(path.join(root, sibling)); }
  }
  assert.equal(read(input).ok, true);
  // The same collision on the receipt or lock path is raised outside that try: nothing is emitted.
  for (const sibling of ['.FutureAGI', '.futureagi/Skills', '.futureagi/skills/Ownership.json', '.FutureAGI-skills.lock.json']) {
    put(root, sibling.endsWith('.json') ? sibling : `${sibling}/x`, '{}');
    try { assert.equal(read(input), null, sibling); }
    finally { fs.rmSync(path.join(root, sibling), { recursive: true }); }
  }
  assert.equal(read(input).ok, true);
});

test('lock parity is byte-for-byte; receipt bounds: 50 skills, one scope, 1 MiB', t => {
  const root = temp(t), input = install(root);
  put(root, lockPath, vectors[0].lock+'\n'); assert.equal(read(input),null);
  put(root, lockPath, JSON.stringify(JSON.parse(vectors[0].lock), null, 2)); assert.equal(read(input),null);
  for (const n of [50,51]) {
    const r = JSON.parse(vectors[0].receipt);
    for (let i=1;i<n;i++) { const s = structuredClone(r.skills[0]); s.identity.name = 'skill-'+i;
      s.identity.skill_id = 'aa111111-1111-4111-8111-'+String(i).padStart(12,'0'); r.skills.push(s); }
    receipt(root,r); assert.equal(read(input)?.ok ?? false,n===50, `${n} skills`);
    if (n===50) {
      r.skills[49].identity.workspace_id=r.skills[49].identity.skill_id; receipt(root,r); assert.equal(read(input),null);
      delete r.skills[49].identity.workspace_id; receipt(root,r); assert.equal(read(input),null);
    }
  }
  install(root);
  for (const n of [1024*1024,1024*1024+1]) { put(root,receiptPath,vectors[0].receipt.padEnd(n)); assert.equal(read(input)?.ok ?? false,n===1024*1024); }
  install(root);
  const r = JSON.parse(vectors[0].receipt);
  r.skills[0].identity.extra = 'x'; receipt(root, r); assert.equal(read(input), null);
  delete r.skills[0].identity.extra;
  // A UUID with letters, so upper-casing really changes it; lower-case it is a valid id.
  r.skills[0].identity.skill_id = 'AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE';
  receipt(root, r); assert.equal(read(input), null);
});

test('file count, file and bundle bytes are receipt bounds (200 files, 512 KiB, 2 MiB)', t => {
  const root=temp(t), input=install(root), r=JSON.parse(vectors[0].receipt), s=r.skills[0];
  const tree=path.join(root,'.claude/skills/refund'); fs.rmSync(tree,{recursive:true});
  const files={'SKILL.md':Buffer.from('root')};
  for(let i=1;i<200;i++) files['f-'+i]=Buffer.from('data');
  for(const [p,b] of Object.entries(files)) put(tree,p,b);
  inventory(s,files); receipt(root,r); assert.equal(read(input).ok,true);
  assert.equal(read(input).attrs['fi.skill.files'], 200);
  files.more=Buffer.from('more'); inventory(s,files); receipt(root,r); assert.equal(read(input),null);
  delete files.more; inventory(s,files); s.files[0].size_bytes=512*1024+1; receipt(root,r); assert.equal(read(input),null);
  s.files.slice(0,5).forEach(f=>{f.size_bytes=512*1024}); receipt(root,r); assert.equal(read(input),null);
});

test('hash cache: JSON round trip, invalidated on stat change, recent mtimes never trusted, malformed ignored', t => {
  const root=temp(t), input=install(root), cache={entries:[]};
  const file=path.join(root,'.claude/skills/refund/reference/policy.md'), skill=path.join(root,'.claude/skills/refund/SKILL.md');
  const before=fs.readFileSync(file), old=new Date(Date.now()-30000), recent=new Date();
  fs.utimesSync(file,old,old);
  assert.equal(read({...input,cache}).ok,true);
  const persisted=JSON.parse(JSON.stringify(cache));
  assert.equal(persisted.entries.length, 1);
  assert.deepEqual(persisted.entries[0].files.map(f=>f[0]), ['reference/policy.md']); // SKILL.md was just written
  assert.ok(!JSON.stringify(persisted).includes(before.toString().trim()));
  // Same size, older-than-2s mtime, different bytes: the stat tuple changed, so it is re-hashed.
  fs.writeFileSync(file,Buffer.alloc(before.length,97)); fs.utimesSync(file,new Date(+old+5000),new Date(+old+5000));
  assert.deepEqual(read({...input,cache:persisted}), local(vectors[0]));
  // Restored bytes with a recent mtime: verified, but not cached.
  fs.writeFileSync(file,before); fs.utimesSync(file,recent,recent);
  assert.equal(read({...input,cache}).ok,true); assert.deepEqual(cache.entries[0].files, []);
  fs.writeFileSync(file,Buffer.alloc(before.length,98)); fs.utimesSync(file,recent,recent);
  assert.deepEqual(read({...input,cache}), local(vectors[0]));
  fs.writeFileSync(file,before);
  // A hit is used: a forged cached hash for an unchanged stat decides the comparison.
  fs.utimesSync(file,old,old); fs.utimesSync(skill,old,old);
  const warm={entries:[]}; assert.equal(read({...input,cache:warm}).ok,true);
  assert.equal(warm.entries[0].files.length, 2);
  const forged=JSON.parse(JSON.stringify(warm)); for (const f of forged.entries[0].files) f[2]='0'.repeat(64);
  assert.deepEqual(read({...input,cache:forged}), local(vectors[0]));
  // Malformed persisted state is treated as empty and replaced.
  for (const bad of [{entries:'x'}, {entries:[null, 1, {root:1}, {root:root,name:'refund',files:[['a']]}]}, {}]) {
    assert.equal(read({...input,cache:bad}).ok,true);
    assert.equal(bad.entries.length, 1);
  }
  // At most 128 skills are kept, least recently used first out.
  const many={entries:Array.from({length:130},(_,i)=>({root:'/r'+i,name:'s',files:[]}))};
  assert.equal(read({...input,cache:many}).ok,true);
  assert.equal(many.entries.length,128); assert.equal(many.entries.at(-1).root, root);
});

test('Codex accepts only a single structural read operand', t => {
  const root=temp(t), input=install(root,vectors[1]), file='.agents/skills/refund/SKILL.md';
  for (const p of ['cat','head -n 2','tail','nl','less',"sed -n '1,2p'",'cat --']) assert.equal(read({...input,rawInput:{cmd:`${p} ${file}`}}).ok,true, p);
  assert.equal(read({...input,rawInput:{cmd:`cat '${path.join(root,file)}'`}}).ok,true);
  for (const cmd of [`cat ${file} ${file}`,`cat ${file} | head`,`cat ${file}; true`,`cat ${file}*`,`cat ${file}\n`,`echo ${file}`,
    `cat $(pwd)/${file}`,`cat \`pwd\`/${file}`,`cat ../${path.basename(root)}/${file} && true`,`rm ${file}`,`cat -n ${file}`])
    assert.equal(read({...input,rawInput:{cmd}}),null, cmd);
  assert.equal(read({...input,rawInput:{cmd:`cat ${file}`, workdir:'/elsewhere'}}),null);
  assert.equal(read({...input,toolName:'shell',rawInput:{cmd:`cat ${file}`}}),null);
});
