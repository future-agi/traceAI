const { test } = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");

// Loads the adapters as the next patch release has them, while the hosts below still have this one.
const load = Module._extensions[".js"];
Module._extensions[".js"] = (module, file) => {
  if (!/traceai_(codex_plugin|copilot|openclaw|pi_plugin|oh_my_pi_plugin)\/dist\//.test(file))
    return load(module, file);
  const source = fs.readFileSync(file, "utf8");
  module._compile(
    source.replace(/((?<![A-Z_])VERSION = ["']\d+\.\d+\.)(\d+)/, (_, line, patch) => line + (Number(patch) + 1)),
    file,
  );
};
const core = require("@traceai/agent-core");
const { loadAdapter } = require("../dist/registry.js");

const released = (name) => require(`../node_modules/@traceai/${name}/package.json`).version;
const write = (file, value, mode = 0o600) => {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  fs.writeFileSync(file, typeof value === "string" ? value : JSON.stringify(value), { mode });
};
/** A stand-in for the command of an agent: `state` is what the agent has installed. */
function command(home, name, script) {
  write(
    path.join(home, "bin", name),
    `#!${process.execPath}
const fs = require("node:fs"), args = process.argv.slice(2), file = ${JSON.stringify(path.join(home, name + ".json"))};
const state = JSON.parse(fs.readFileSync(file, "utf8")), print = (v) => console.log(typeof v === "string" ? v : JSON.stringify(v));
const save = () => fs.writeFileSync(file, JSON.stringify(state));
${script}`,
    0o755,
  );
}
const hosts = {
  codex: {
    package: "codex-plugin",
    seed(home, version) {
      const bytes = "// hook", digest = crypto.createHash("sha256").update(bytes).digest("hex");
      const root = path.join(home, ".local/share/futureagi/agents/runtime", version, "codex-" + digest.slice(0, 16));
      write(path.join(root, "plugin/hook.cjs"), bytes);
      write(path.join(home, ".config/futureagi/agents/codex-installation.json"), { root, digest });
    },
    script: `
if (args[0] === "--version") print("codex-cli 0.167.0");
else if (args[0] === "plugin") print({ installed: [{ pluginId: "futureagi-tracing@futureagi-local", enabled: true, version: state.version }] });
else process.stdin.on("data", (data) => {
  if (String(data).includes('"id":1')) print({ id: 1, result: {} });
  if (String(data).includes('"id":2')) print({ id: 2, result: { data: [] } });
}).on("end", () => process.exit(0));`,
  },
  copilot: {
    package: "copilot",
    seed: (home, version) =>
      write(path.join(home, ".config/futureagi/agents/copilot-launcher.json"), { version, mechanism: "native-pipe" }),
    script: `print("GitHub Copilot CLI 1.0.106.");`,
  },
  openclaw: {
    package: "openclaw",
    seed(home) {
      const settings = path.join(home, ".openclaw/openclaw.json"), installed = { otel: { enabled: false } };
      write(settings, { diagnostics: installed });
      write(path.join(home, ".config/futureagi/agents/openclaw-registration.json"), { path: settings, installed });
    },
    script: `
if (args[0] === "--version") print("OpenClaw 2026.10.5");
else if (args[1] !== "inspect") {
  (state.calls ??= []).push(args[1]);
  if (args[1] === "uninstall" && state.answer === "yes") state.version = undefined;
  if (args[1] === "install") state.version = JSON.parse(fs.readFileSync(args[2] + "/package.json", "utf8")).version;
  save();
} else if (args[2] === "diagnostics-otel") print({ plugin: { enabled: true, status: "loaded", version: "2026.10.5", trustedOfficialInstall: true } });
else if (!state.version) process.exit(1);
else print({ plugin: { enabled: true, status: "loaded", version: state.version, packageName: "@traceai/futureagi-openclaw" } });`,
  },
  pi: {
    package: "pi-plugin",
    seed(home, version) {
      write(path.join(home, ".pi/agent/settings.json"), { packages: ["npm:@traceai/pi-plugin@" + version] });
      write(path.join(home, ".pi/agent/npm/node_modules/@traceai/pi-plugin/package.json"), {
        version,
        pi: { extensions: ["./extension.mjs"] },
      });
    },
    script: `
if (args[0] === "--version") print("1.5.0");
else {
  const dir = process.env.PI_CODING_AGENT_DIR, version = args[1].split("@").at(-1);
  fs.writeFileSync(dir + "/settings.json", JSON.stringify({ packages: [args[1]] }));
  fs.writeFileSync(dir + "/npm/node_modules/@traceai/pi-plugin/package.json", JSON.stringify({ version, pi: { extensions: ["./extension.mjs"] } }));
}`,
  },
  "oh-my-pi": {
    package: "oh-my-pi-plugin",
    plugin: (version) => ({ name: "@traceai/oh-my-pi-plugin", version, enabled: true, path: "/omp/plugin", manifest: { extensions: ["./extension.mjs"] } }),
    seed(home, version) {
      const plugin = this.plugin(version);
      write(path.join(home, ".config/futureagi/agents/oh-my-pi-registration.json"), {
        version,
        path: plugin.path,
        hash: core.contentHash(JSON.stringify(plugin)),
      });
    },
    script: `
if (args[0] === "--version") print("omp/18.17.0");
else if (args[0] === "install") { state.version = args[1].split("@").at(-1); save(); }
else print({ npm: [{ name: "@traceai/oh-my-pi-plugin", version: state.version, enabled: true, path: "/omp/plugin", manifest: { extensions: ["./extension.mjs"] } }] });`,
  },
};
function fixture(t, id, version) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "older-plugin-"));
  const before = { ...process.env };
  t.after(() => {
    process.env = before;
    fs.rmSync(home, { recursive: true, force: true });
  });
  process.env = { PATH: `${home}/bin:${before.PATH}`, HOME: home, XDG_DATA_HOME: path.join(home, ".local/share") };
  command(home, { "oh-my-pi": "omp" }[id] ?? id, hosts[id].script);
  const state = path.join(home, `${{ "oh-my-pi": "omp" }[id] ?? id}.json`);
  write(state, { version });
  hosts[id].seed(home, version);
  const adapter = loadAdapter(id);
  return {
    adapter,
    state: (change) => {
      if (change) write(state, { ...JSON.parse(fs.readFileSync(state, "utf8")), ...change });
      return JSON.parse(fs.readFileSync(state, "utf8"));
    },
    status: () => core.inspectStatus({ agent: id, home, adapter }),
    setup: async () =>
      adapter.install({ config: await core.resolveConfig({ agent: id, home }), scope: "user" }),
    update: async () =>
      adapter.update({ config: await core.resolveConfig({ agent: id, home }), scope: "user" }),
    files: () =>
      Object.fromEntries(
        fs.readdirSync(home, { recursive: true })
          .filter((name) => fs.statSync(path.join(home, name)).isFile())
          .map((name) => [name, fs.readFileSync(path.join(home, name), "utf8")]),
      ),
  };
}

test("a plugin fits when npm's caret range takes it to this version", () => {
  for (const [installed, current, fits] of [
    ["0.1.0", "0.1.0", true],
    ["0.1.0", "0.1.7", true],
    ["0.1.8", "0.1.7", false],
    ["0.1.9", "0.2.0", false],
    ["1.2.3", "1.4.0", true],
    ["1.4.1", "1.4.0", false],
    ["1.9.9", "2.0.0", false],
    ["0.1.1-rc.1", "0.1.1-rc.1", true],
    ["0.1.0-rc.1", "0.1.1", false],
    [undefined, "0.1.0", false],
  ])
    assert.equal(core.compatiblePlugin(installed, current), fits, `${installed} with ${current}`);
});

for (const id of Object.keys(hosts)) {
  test(`${id}: an older plugin that fits stays registered and status names the update`, async (t) => {
    const version = released(hosts[id].package);
    const f = fixture(t, id, version);
    const status = await f.status();
    assert.notEqual(f.adapter.version, version);
    assert.equal(status.registration, "REGISTERED", JSON.stringify(status));
    assert.ok(!status.issues.includes("NOT_REGISTERED"));
    // The Copilot launcher is the npm package itself, nothing older keeps running.
    const launcher = id === "copilot";
    assert.equal(status.adapterVersion, launcher ? f.adapter.version : version);
    assert.equal(
      status.update,
      launcher ? undefined : `Version ${f.adapter.version} is available, run fi-agent update ${id}`,
    );
  });
  test(`${id}: a plugin of another release line is not registered`, async (t) => {
    const f = fixture(t, id, "0.0.9");
    const status = await f.status();
    assert.equal(status.registration, "NOT_REGISTERED");
    assert.equal(status.update, undefined);
  });
}

// The Copilot launcher has no plugin that setup could replace.
for (const id of ["codex", "openclaw", "pi", "oh-my-pi"])
  test(`${id}: a repeated setup keeps an older plugin that fits`, async (t) => {
    const f = fixture(t, id, released(hosts[id].package));
    const trust = (await f.status()).trust, before = f.files();
    const result = await f.setup();
    assert.equal(result.registered, true);
    assert.equal(result.pluginVersion, released(hosts[id].package));
    assert.equal(result.trust ?? "unknown", trust, "setup asks for nothing new");
    const after = f.files();
    assert.deepEqual(Object.keys(after), Object.keys(before));
    const content = (text) => { try { return JSON.parse(text); } catch { return text; } };
    for (const name of Object.keys(before))
      assert.deepEqual(content(after[name]), content(before[name]), name);
  });

for (const id of ["pi", "oh-my-pi"])
  test(`${id}: update still replaces an older plugin that fits`, async (t) => {
    const f = fixture(t, id, released(hosts[id].package));
    assert.equal((await f.update()).registered, true);
    const status = await f.status();
    assert.equal(status.adapterVersion, f.adapter.version);
    assert.equal(status.update, undefined);
  });

test("copilot: uninstall removes the registration that an older version wrote", async (t) => {
  const f = fixture(t, "copilot", released("copilot"));
  await f.adapter.uninstallUnconfigured({ agent: "copilot", home: process.env.HOME });
  assert.equal((await f.status()).registration, "NOT_REGISTERED");
});

function terminal(t) {
  const streams = [process.stdin, process.stdout].map((stream) => [stream, stream.isTTY]);
  for (const [stream] of streams) stream.isTTY = true;
  t.after(() => streams.forEach(([stream, value]) => (stream.isTTY = value)));
}
test("openclaw: when the user keeps the older plugin, update stops there and it stays registered", async (t) => {
  terminal(t);
  const f = fixture(t, "openclaw", released("openclaw"));
  const result = await f.update();
  assert.deepEqual(f.state().calls, ["uninstall"]);
  assert.equal(result.registered, true);
  assert.equal(result.trust, "required");
  assert.equal((await f.status()).registration, "REGISTERED");
});
test("openclaw: when the user agrees, update installs and enables the new plugin", async (t) => {
  terminal(t);
  const f = fixture(t, "openclaw", released("openclaw"));
  f.state({ answer: "yes" });
  await f.update();
  assert.deepEqual(f.state().calls, ["uninstall", "install", "enable"]);
});
