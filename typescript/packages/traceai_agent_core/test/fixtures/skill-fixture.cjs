const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createHash } = require('node:crypto');
const vectors = require('./ownership_v1.json').vectors;
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const receiptPath = '.futureagi/skills/ownership.json', lockPath = '.futureagi-skills.lock.json';
function temp(t) {
  const p = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'skill-event-')));
  t.after(() => fs.rmSync(p, { recursive: true, force: true }));
  return p;
}
function put(root, file, bytes) {
  const target = path.join(root, file);
  fs.mkdirSync(path.dirname(target), { recursive: true }); fs.writeFileSync(target, bytes, { mode: 0o600 });
}
function install(root, v = vectors[0]) {
  if (v.receipt != null) put(root, receiptPath, v.receipt);
  if (v.lock != null) put(root, lockPath, v.lock);
  for (const [file, bytes] of Object.entries(v.files)) put(root, file, Buffer.from(bytes, 'base64'));
  const host = v.receipt ? JSON.parse(v.receipt).profile : 'claude-code';
  const file = `${host === 'codex' ? '.agents' : '.claude'}/skills/${v.skill}/SKILL.md`;
  return { host, cwd: root, toolOk: true, toolName: host === 'codex' ? 'exec_command' : 'Read',
    rawInput: host === 'codex' ? { cmd: `cat ${file}` } : { file_path: file } };
}
function receipt(root, v) {
  put(root, receiptPath, JSON.stringify(v));
  put(root, lockPath, JSON.stringify({ origin: v.skills[0].identity.origin, schema: 1,
    skills: v.skills.map(({identity: i}) => ({digest: i.digest, label: i.requested.label ?? null, name: i.name,
      version: i.version, version_id: i.version_id})), skipped: [] }));
}
function inventory(skill, files) {
  skill.files = Object.keys(files).sort().map(path => ({path, sha256: hash(files[path]), size_bytes: files[path].length}));
  skill.identity.digest = 'sha256:' + hash(JSON.stringify(skill.files.map(f => [f.path, f.sha256]))
    .replace(/[\x7f-￿]/g, c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0')));
}
function env(host, fi) {
  for (const [k,v] of Object.entries({TRACEAI_SKILL_LOADS: host, FI_SKILLS_TRACING: fi})) {
    if (v === undefined) delete process.env[k]; else process.env[k] = v;
  }
}
async function receiver(t, agent = 'claude', capture = false, agentName) {
  const core = require('../../dist/src/index.js');
  const spans = [], http = require('node:http');
  const server = http.createServer(async (req, res) => {
    const chunks = []; for await (const chunk of req) chunks.push(chunk);
    for (const rs of JSON.parse(Buffer.concat(chunks)).resourceSpans)
      for (const ss of rs.scopeSpans) for (const span of ss.spans) spans.push({ ...span, scope: ss.scope.name, resource: rs.resource });
    res.setHeader('Content-Type', 'application/json'); res.end('{}');
  });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  t.after(() => new Promise(r => { server.closeAllConnections(); server.close(r); }));
  const config = await core.resolveConfig({ home: temp(t), agent, env: {
    FI_AGENT_ENABLED: 'true', FI_AGENT_CAPTURE_CONTENT: String(capture), FI_API_KEY: 'synthetic-api', FI_SECRET_KEY: 'synthetic-secret',
    FI_OTLP_ENDPOINT: `http://127.0.0.1:${server.address().port}/traces`, TRACEAI_AGENT_NAME: agentName,
  } });
  return { spans, tracer: () => core.createTurnTracer({config}) };
}
const attr = s => Object.fromEntries(s.attributes.map(({key,value}) => [key,value]));
module.exports = { env, vectors, hash, receiptPath, lockPath, temp, put, install, receipt, inventory, receiver, attr };
