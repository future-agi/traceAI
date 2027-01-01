const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
const { execFileSync } = require("node:child_process");
const { createHash } = require("node:crypto");
const {
  supportedGooseVersion,
  interpreterPath,
  pruneRuntimes,
} = require("../dist/install.js");
test("compatible stable Goose 1.x versions are accepted without exact patch pinning", () => {
  for (const v of ["1.54.0", "1.54.1", "1.55.0", "1.100.12"])
    assert.equal(supportedGooseVersion(v), true, v);
  for (const v of ["1.53.9", "2.0.0", "1.54.0-beta", "bad", undefined])
    assert.equal(supportedGooseVersion(v), false, v);
});
test("nonterminal hooks do not initialize the OTel exporter", () => {
  execFileSync(process.execPath, [
    "-e",
    `require(${JSON.stringify(require.resolve("../dist/hook.js"))}); if (Object.keys(require.cache).some(p => p.includes('@opentelemetry'))) throw Error('eager OTel import');`,
  ]);
});
test("status shows the version of the installed hook and names a newer one", async (t) => {
  const core = require("@traceai/agent-core");
  const { gooseAdapter, VERSION } = require("../dist/index.js");
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "goose-version-"));
  const original = { ...process.env };
  const server = require("node:http").createServer((req, res) => {
    req.resume();
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end("{}");
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(async () => {
    process.env = original;
    await new Promise((resolve) => server.close(resolve));
    await fs.rm(root, { recursive: true, force: true });
  });
  await fs.writeFile(path.join(root, "goose"), '#!/bin/sh\necho " 1.54.0"\n', { mode: 0o755 });
  Object.assign(process.env, {
    PATH: root + path.delimiter + process.env.PATH,
    GOOSE_PATH_ROOT: path.join(root, "home"),
    FI_AGENT_CONFIG_DIR: path.join(root, "fi"),
    XDG_STATE_HOME: path.join(root, "state"),
    OTEL_TRACES_EXPORTER: "none",
  });
  const options = { agent: "goose", adapter: gooseAdapter };
  await core.setup({
    ...options,
    projectName: "version",
    credentials: { apiKey: "fixture-api", secretKey: "fixture-secret" },
    otlpEndpoint: `http://127.0.0.1:${server.address().port}/traces`,
    configureOnly: true,
  });
  const config = await core.resolveConfig(options);
  await gooseAdapter.install({ config, scope: "user" });
  const current = await core.inspectStatus(options);
  assert.equal(current.registration, "REGISTERED");
  assert.equal(current.adapterVersion, VERSION);
  assert.equal(current.update, undefined);
  // The hook of an earlier version lies in a folder of its own.
  const file = path.join(config.paths.configDir, "goose-plugin.json");
  const { runtime } = await core.readJson(file);
  const older = runtime.replace(`goose-${VERSION}-`, "goose-0.0.9-");
  await fs.rename(path.dirname(runtime), path.dirname(older));
  await core.updateJson(file, (old) => ({ ...old, runtime: older }));
  const before = await core.inspectStatus(options);
  assert.equal(before.adapterVersion, "0.0.9");
  assert.equal(before.update, `Version ${VERSION} is available, run fi-agent update goose`);
});

test("pin an existing interpreter symlink and prune only intact owned runtimes", async (t) => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "goose-runtime-"));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const stable = path.join(root, "stable");
  await fs.mkdir(stable);
  await fs.symlink(process.execPath, path.join(stable, "node"));
  assert.equal(
    await interpreterPath(process.execPath, stable),
    path.join(stable, "node"),
  );
  assert.equal(
    await interpreterPath(
      process.execPath,
      path.dirname(await fs.realpath(process.execPath)) + ":" + stable,
    ),
    path.join(stable, "node"),
  );
  assert.equal(
    await interpreterPath(process.execPath, "/missing"),
    process.execPath,
  );
  async function runtime(text, modified = false) {
    const hash = createHash("sha256").update(text).digest("hex");
    const dir = path.join(root, "runtime", "goose-0.1.0-" + hash.slice(0, 16));
    await fs.mkdir(dir, { recursive: true, mode: 0o700 });
    const file = path.join(dir, "hook.cjs");
    await fs.writeFile(file, modified ? "changed" : text, { mode: 0o600 });
    return file;
  }
  const old = await runtime("x".repeat(2 * 1024 * 1024));
  const keep = await runtime("current");
  const changed = await runtime("old-but-edited", true);
  await pruneRuntimes(root, keep);
  await assert.rejects(fs.stat(old), { code: "ENOENT" });
  await fs.stat(keep);
  await fs.stat(changed);
  await pruneRuntimes(root);
  await assert.rejects(fs.stat(keep), { code: "ENOENT" });
  await fs.stat(changed);
});
