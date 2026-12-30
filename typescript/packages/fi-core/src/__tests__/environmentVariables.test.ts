import { readFileSync } from "fs";
import { join } from "path";
import { privacyFilter } from "../export-privacy";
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

test("paths below the current folder stay readable", () => {
  seedSecrets({ PWD: "/home/me/my-app", OPENAI_API_KEY: "synthetic-provider-key" });
  expect(privacyFilter().attributes({ "input.value": "at run (/home/me/my-app/src/index.ts:4:2) with synthetic-provider-key" }))
    .toEqual({ "input.value": "at run (/home/me/my-app/src/index.ts:4:2) with <redacted>" });
});
