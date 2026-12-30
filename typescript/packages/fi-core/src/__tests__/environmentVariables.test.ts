import { readFileSync } from "fs";
import { join } from "path";
import { privacyFilter } from "../export-privacy";
import { credentialSecrets } from "../privacy-runtime";
import { getRegisteredSecrets, seedSecrets } from "../secrets";

interface Variable { name: string; value: string }
// Shared with the tests of the other agents.
const cases: { secret: Variable[]; not_secret: Variable[] } = JSON.parse(
  readFileSync(join(__dirname, "../../../../../spec/auto-instrumentation/environment-variables.json"), "utf8"));
const KEY = Symbol.for("traceai.secrets");
let saved: PropertyDescriptor | undefined;
beforeEach(() => { saved = Object.getOwnPropertyDescriptor(globalThis, KEY); delete (globalThis as any)[KEY]; });
afterEach(() => { delete (globalThis as any)[KEY]; if (saved) Object.defineProperty(globalThis, KEY, saved); });

const exported = (value: string) => {
  const text = `open ${value} now`;
  return privacyFilter().attributes({ "input.value": text })["input.value"];
};

test.each(cases.secret)("the value of $name is a secret", ({ name, value }) => {
  seedSecrets({ [name]: value });
  expect(getRegisteredSecrets()).toEqual([value]);
  expect(exported(value)).toBe("open <redacted> now");
});

test.each(cases.not_secret)("the value of $name stays readable: $value", ({ name, value }) => {
  seedSecrets({ [name]: value });
  expect(getRegisteredSecrets()).toEqual([]);
  expect(exported(value)).toBe(`open ${value} now`);
});

const folder = "/home/me/my-app";
const text = `at run (${folder}/src/index.ts:4:2)`;
const tool = (content: unknown) => ({ "input.value": JSON.stringify({ messages: [{ role: "tool", content: JSON.stringify(content) }] }) });

test.each([
  ["a result with the folder", { pwd: folder, files: 3 }],
  ["an environment printed as JSON", { HOME: "/home/me", PWD: folder, SHELL: "/bin/bash" }],
  ["a list", { pwd: [folder] }],
  ["a link", { url: `https://example.com/run?pwd=${encodeURIComponent(folder)}` }],
])("%s leaves the folder readable in later text", (_, content) => {
  const filter = privacyFilter();
  const recorded = filter.attributes(tool(content))["input.value"];
  expect(recorded).toContain("<redacted>"); // the field itself is hidden by its name
  expect(recorded).not.toContain(folder);
  expect(filter.attributes({ "input.value": text })).toEqual({ "input.value": text });
  expect(getRegisteredSecrets()).toEqual([]);
});

test.each([
  [{ pwd: "packages/web-app" }, "see packages/web-app/index.ts"],
  [{ pwd: "C:\\work\\my-app" }, "see C:\\work\\my-app\\index.ts"],
  [{ pass_dir: "/srv/passwords" }, "see /srv/passwords/index.ts"],
  [{ SINGLE_PASS_MODE: "streaming" }, "it is streaming now"],
])("%j is no secret in later text", (content, later) => {
  const filter = privacyFilter();
  filter.attributes(tool(content));
  expect(filter.attributes({ "input.value": later })).toEqual({ "input.value": later });
});

test.each([
  { pwd: "synthetic-password" }, { db: { pass: "synthetic-password" } }, { pass: { value: "synthetic-password" } }, { dbPass: "synthetic-password" },
  { pin: 81973264 }, { password: "/synthetic/password" }, { DB_PASS_WORD: "/synthetic/password" }, { secrets: { pwd: "/synthetic/password" } },
  { mode_pass: "synthetic-password" }, { url: "https://example.com/?pwd=synthetic-password" },
])("%j is a secret in later text", content => {
  const filter = privacyFilter();
  filter.attributes(tool(content));
  expect(getRegisteredSecrets()).toHaveLength(1);
  const [secret] = getRegisteredSecrets();
  expect(filter.attributes({ "input.value": `sent ${secret} twice` })).toEqual({ "input.value": "sent <redacted> twice" });
});

test("a key under a name that is no secret is still found", () => {
  const filter = privacyFilter();
  filter.attributes(tool({ SINGLE_PASS_MODE: JSON.stringify({ api_key: "synthetic-provider-key" }), pwd: "/run?token=synthetic-token" }));
  expect([...getRegisteredSecrets()].sort()).toEqual(["synthetic-provider-key", "synthetic-token"]);
});

test("a header with a folder leaves it readable", () => {
  expect(credentialSecrets({ "x-pwd": folder, "x-pass": "synthetic-password", authorization: "/synthetic/password" }))
    .toEqual(["/synthetic/password", "synthetic-password"]);
});

test("paths below the current folder stay readable", () => {
  seedSecrets({ PWD: "/home/me/my-app", OPENAI_API_KEY: "synthetic-provider-key" });
  expect(privacyFilter().attributes({ "input.value": "at run (/home/me/my-app/src/index.ts:4:2) with synthetic-provider-key" }))
    .toEqual({ "input.value": "at run (/home/me/my-app/src/index.ts:4:2) with <redacted>" });
});
