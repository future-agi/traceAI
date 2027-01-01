const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");
const { grokAdapter: released } = require("../dist/adapter.js");

/** The adapter as a later patch release has it. */
function later(patches) {
  const file = require.resolve("../dist/adapter.js");
  const module_ = new Module(file, module);
  module_.filename = file;
  module_.paths = module.paths;
  module_._compile(
    fs
      .readFileSync(file, "utf8")
      .replace(/(exports\.VERSION = "\d+\.\d+\.)(\d+)/, (_, line, patch) => line + (Number(patch) + patches)),
    file,
  );
  return module_.exports.grokAdapter;
}
// Like the real commands: every copy has the same name, and uninstall removes one of them.
const GROK = `#!${process.execPath}
const fs = require("node:fs"), args = process.argv.slice(3), file = process.env.GROK_STATE;
const state = JSON.parse(fs.readFileSync(file, "utf8")), name = "futureagi-grok";
state.calls.push(args.join(" "));
if (args[0] === "--version") console.log("grok 1.0.77");
else if (args[0] === "inspect") console.log(state.copies.length ? name + " (user, enabled)\\nfile  plugin: " + name : "");
else if (args[1] === "list") console.log(JSON.stringify(state.copies.map((source) => ({ name, status: "installed", source }))));
else if (args[1] === "uninstall") state.copies.splice(state.removes === "newest" ? -1 : 0, 1);
else if (args[3] === "--trust") {
  if (state.refuses === args[2] || state.copies.includes(args[2])) process.exitCode = 1;
  else state.copies.push(args[2]);
}
fs.writeFileSync(file, JSON.stringify(state));
`;
const NPM = `#!${process.execPath}
const fs = require("node:fs"), root = process.argv[process.argv.indexOf("--prefix") + 1] + "/node_modules/@traceai/grok-plugin/dist";
fs.mkdirSync(root, { recursive: true, mode: 0o700 });
fs.writeFileSync(root + "/hook.js", "// hook", { mode: 0o600 });
`;
async function fixture(t, change = {}) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "grok-update-"));
  const env = { ...process.env };
  const streams = [process.stdin, process.stderr].map((stream) => [stream, stream.isTTY]);
  t.after(() => {
    process.env = env;
    streams.forEach(([stream, value]) => (stream.isTTY = value));
    fs.rmSync(home, { recursive: true, force: true });
  });
  const state = path.join(home, "grok.json");
  fs.mkdirSync(path.join(home, "bin"));
  fs.writeFileSync(path.join(home, "bin/grok"), GROK, { mode: 0o755 });
  fs.writeFileSync(path.join(home, "bin/npm"), NPM, { mode: 0o755 });
  fs.writeFileSync(state, JSON.stringify({ copies: [], calls: [], ...change }));
  process.env = { PATH: `${home}/bin:${env.PATH}`, HOME: home, XDG_DATA_HOME: path.join(home, "data"), GROK_STATE: state };
  const context = {
    scope: "user",
    config: { paths: { configDir: path.join(home, "agents"), user: path.join(home, ".grok/futureagi.json") } },
  };
  const root = (adapter) => path.join(home, "agents/plugins", `grok-${adapter.version}`);
  const read = () => JSON.parse(fs.readFileSync(state, "utf8"));
  const run = async (adapter, answer) => {
    const { createInterface } = require("node:readline/promises");
    for (const [stream] of streams) stream.isTTY = answer !== undefined;
    if (answer !== undefined)
      require("node:readline/promises").createInterface = () => ({ question: async () => answer, close() {} });
    try {
      return await adapter.install(context);
    } finally {
      require("node:readline/promises").createInterface = createInterface;
    }
  };
  assert.equal((await run(released, "y")).registered, true);
  return {
    context,
    root,
    run,
    copies: () => read().copies,
    change: (value) => fs.writeFileSync(state, JSON.stringify({ ...read(), ...value })),
  };
}

for (const removes of ["oldest", "newest"])
  test(`an approved update leaves only the new copy, when Grok removes the ${removes} one`, async (t) => {
    const f = await fixture(t, { removes }), next = later(1);
    const result = await f.run(next, "y");
    assert.deepEqual(f.copies(), [f.root(next)]);
    assert.equal(result.registered, true);
    assert.equal(result.duplicate, false);
    assert.equal(result.trust, "confirmed");
    assert.equal(result.pluginVersion, next.version);
  });

test("without an approval the old copy stays, works and can be replaced later", async (t) => {
  const f = await fixture(t), next = later(1), afterNext = later(2);
  for (const answer of ["n", undefined]) {
    const result = await f.run(next, answer);
    assert.deepEqual(f.copies(), [f.root(released)]);
    assert.equal(result.trust, "required");
    assert.match(result.detail, /run fi-agent update grok in a terminal/);
    const status = await next.inspect(f.context);
    assert.equal(status.registered, true);
    assert.equal(status.trust, "confirmed");
    assert.equal(status.pluginVersion, released.version);
  }
  assert.equal((await f.run(afterNext, "y")).registered, true);
  assert.deepEqual(f.copies(), [f.root(afterNext)]);
});

test("a copy that the user added with Grok's own command replaces the old one without a question", async (t) => {
  const f = await fixture(t), next = later(1);
  await f.run(next);
  f.change({ copies: [f.root(released), f.root(next)] });
  assert.equal((await f.run(next)).registered, true);
  assert.deepEqual(f.copies(), [f.root(next)]);
});

test("a copy from another place is never removed", async (t) => {
  const f = await fixture(t), next = later(1);
  f.change({ copies: [f.root(released), "/elsewhere/futureagi-grok"] });
  assert.equal((await f.run(next, "y")).duplicate, true);
  assert.deepEqual(f.copies(), [f.root(released), "/elsewhere/futureagi-grok", f.root(next)]);
});

test("the old copy comes back when Grok refuses the new one", async (t) => {
  const f = await fixture(t), next = later(1);
  f.change({ refuses: f.root(next) });
  await assert.rejects(f.run(next, "y"));
  assert.deepEqual(f.copies(), [f.root(released)]);
  assert.equal((await next.inspect(f.context)).registered, true);
});

test("uninstall removes an old copy that still runs", async (t) => {
  const f = await fixture(t), next = later(1);
  await f.run(next, "n");
  assert.equal((await next.uninstall(f.context)).registered, false);
  assert.deepEqual(f.copies(), []);
});
