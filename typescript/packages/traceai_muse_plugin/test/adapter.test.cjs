const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { createMuseAdapter } = require("../dist/index.js");

test("the installed hooks keep every spelling of the hide switches", async (t) => {
  const home = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), "muse-install-")));
  t.after(() => fs.rm(home, { recursive: true, force: true }));
  const muse = path.join(home, "muse");
  await fs.writeFile(
    muse,
    `#!${process.execPath}
const [, action, source] = process.argv.slice(2);
if (action === "inspect") console.log('{"error":{"code":"unknown-plugin"}}');
else if (action === "install") console.log(JSON.stringify({ record: { source: { path: source }, package_sha256: "0" } }));
`,
    { mode: 0o700 },
  );
  const configDir = path.join(home, "config");
  const context = {
    projectDir: home,
    scope: "user",
    config: {
      paths: {
        user: path.join(home, "muse-home", "futureagi.json"),
        configDir,
        stateDir: path.join(home, "state", "futureagi", "agents"),
      },
    },
  };
  t.after(() => { delete process.env.FI_HIDE_INPUTS; });
  const hook = path.join(configDir, "muse-plugin", "hooks", "stop.cjs");
  for (const [value, hidden] of [["true", true], ["True", true], ["yes", true], ["maybe", true], ["No", false], ["", false]]) {
    process.env.FI_HIDE_INPUTS = value;
    await createMuseAdapter(muse).install(context);
    const binding = JSON.parse(/main\((\{.*?\})\)/.exec(await fs.readFile(hook, "utf8"))[1]);
    assert.equal(binding.hideInputs, hidden, value);
    assert.equal(binding.hideOutputs, false, value);
  }
});
