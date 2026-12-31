const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
const core = require("../dist/src/index.js");

const PRIVATE_GROUP = 54321;
function login(
  t,
  uid,
  gid,
  group = `dev:x:${gid}:`,
  passwd = `dev:x:${uid}:${gid}::/home/dev:/bin/sh`,
) {
  t.mock.restoreAll();
  t.mock.method(process, "getuid", () => uid);
  t.mock.method(process, "getgid", () => gid);
  t.mock.method(os, "userInfo", () => ({ username: "dev" }));
  const files = { "/etc/group": group, "/etc/passwd": passwd };
  t.mock.method(require("node:fs"), "readFileSync", (file) => files[file]);
}
const stat = (mode, gid = PRIVATE_GROUP) => ({ mode, gid });

test("group-writable is not shared when the group is the user's private group", (t) => {
  login(t, PRIVATE_GROUP, PRIVATE_GROUP);
  assert.equal(core.sharedWritable(stat(0o775)), false);
  assert.equal(core.sharedWritable(stat(0o664)), false);
  assert.equal(core.sharedWritable(stat(0o755)), false);
  assert.equal(core.sharedWritable(stat(0o777)), true);
  assert.equal(core.sharedWritable(stat(0o775, 100)), true);
});

test("group-writable is shared when another account uses the group or it is not listed", (t) => {
  for (const [group, passwd] of [
    [`dev:x:${PRIVATE_GROUP}:other`, ""],
    [`dev:x:${PRIVATE_GROUP}:dev,other`, ""],
    [`dev:x:${PRIVATE_GROUP}:\nteam:x:${PRIVATE_GROUP}:other`, ""],
    [`dev:x:${PRIVATE_GROUP}:`, `other:x:7:${PRIVATE_GROUP}::/:/bin/sh`],
    ["staff:x:7:", ""],
  ]) {
    login(t, PRIVATE_GROUP, PRIVATE_GROUP, group, passwd);
    assert.equal(core.sharedWritable(stat(0o775)), true, group);
  }
});

test("group-writable is shared when the login group is a common group or root", (t) => {
  login(t, 501, 20);
  assert.equal(core.sharedWritable(stat(0o775, 20)), true);
  login(t, 0, 0);
  assert.equal(core.sharedWritable(stat(0o775, 0)), true);
});

test("a host folder created with umask 002 is readable for a private-group login", async (t) => {
  if (process.platform !== "linux" || !process.getuid()) return t.skip("needs a Linux user");
  const uid = process.getuid();
  if (process.getgid() !== uid || !(await fs.readFile("/etc/group", "utf8")).includes(`:${uid}:`))
    return t.skip("needs a login with a private group");
  const home = await fs.mkdtemp(path.join(os.tmpdir(), "fi-umask-"));
  t.after(() => fs.rm(home, { recursive: true, force: true }));
  const directory = path.join(home, "host");
  await fs.mkdir(directory);
  await fs.chmod(directory, 0o775);
  const file = path.join(directory, "settings.json");
  await fs.writeFile(file, "{}");
  await fs.chmod(file, 0o664);
  await core.safeParents(directory);
  assert.equal(await core.readProtected(file, false), "{}");
  await assert.rejects(core.readProtected(file), /UNSAFE_FILE/);
});
