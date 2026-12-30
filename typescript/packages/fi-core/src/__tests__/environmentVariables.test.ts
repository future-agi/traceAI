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
const spanContext = { traceId: "1".repeat(32), spanId: "2".repeat(16), traceFlags: 1 };
/** How one filter exports the text of two spans, one after the other. */
const inOrder = (first: string, later: string) => {
  const filter = privacyFilter();
  return [first, later].map(value => filter.span({ spanContext: () => spanContext, name: "call", kind: 2, attributes: { "input.value": value },
    startTime: [1, 0], endTime: [2, 0], duration: [1, 0], ended: true, status: { code: 1 }, resource: { attributes: {} },
    instrumentationScope: { name: "test" }, events: [], links: [] } as any).attributes["input.value"]);
};
const tool = (content: unknown) => JSON.stringify({ messages: [{ role: "tool", content: JSON.stringify(content) }] });

test.each([
  ["a result with the folder", { pwd: folder, files: 3 }],
  ["an environment printed as JSON", { HOME: "/home/me", PWD: folder, SHELL: "/bin/bash" }],
  ["a list", { pwd: [folder] }],
  ["a link", { url: `https://example.com/run?pwd=${encodeURIComponent(folder)}` }],
])("%s leaves the folder readable in later text", (_, content) => {
  const [recorded, later] = inOrder(tool(content), text);
  expect(recorded).toContain("<redacted>"); // the field itself is hidden by its name
  expect(recorded).not.toContain(folder);
  expect(later).toBe(text);
  expect(getRegisteredSecrets()).toEqual([]);
});

test.each([
  [{ pwd: "packages/web-app" }, "see packages/web-app/index.ts"],
  [{ pwd: "C:\\work\\my-app" }, "see C:\\work\\my-app\\index.ts"],
  [{ pass_dir: "/srv/passwords" }, "see /srv/passwords/index.ts"],
  [{ SINGLE_PASS_MODE: "streaming" }, "it is streaming now"],
])("%j is no secret in later text", (content, later) => {
  expect(inOrder(tool(content), later)[1]).toBe(later);
});

test.each([
  [{ pwd: "synthetic-password" }, "synthetic-password"],
  [{ db: { pass: "synthetic-password" } }, "synthetic-password"],
  [{ pass: { value: "synthetic-password" } }, "synthetic-password"],
  [{ dbPass: "synthetic-password" }, "synthetic-password"],
  [{ pass: "synthetic/password" }, "synthetic/password"],
  [{ pin: 81973264 }, "81973264"],
  [{ url: "https://example.com/?pwd=synthetic-password" }, "synthetic-password"],
  // Another word of the name says so: a path, too.
  [{ password: "/synthetic/password" }, "/synthetic/password"],
  [{ DB_PASS_WORD: "/synthetic/password" }, "/synthetic/password"],
  [{ secrets: { pwd: "/synthetic/password" } }, "/synthetic/password"],
])("%j is a secret in later text", (content, secret) => {
  expect(inOrder(tool(content), `sent ${secret} twice`)[1]).toBe("sent <redacted> twice");
  expect(getRegisteredSecrets()).toEqual([secret]);
});

test("a key inside a value that is no secret is still found", () => {
  inOrder(tool({ SINGLE_PASS_MODE: JSON.stringify({ api_key: "synthetic-provider-key" }), pwd: "/run?token=synthetic-token" }), "");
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
