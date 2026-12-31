import { afterEach, beforeEach, describe, expect, test } from "@jest/globals";
import { SimpleSpanProcessor, type ReadableSpan } from "@opentelemetry/sdk-trace-base";
import { FITracer, withExportPrivacy } from "../index";
import { ProjectType } from "../fi_types";
import { register } from "../otel";
import { exportAttribute } from "../privacy-runtime";
import { registerSecret } from "../secrets";

// A text with JSON in it that holds a registered secret of the application: the secret is replaced and the words of the text stay.
// The values are made up; keys are joined from parts.
const R = "<redacted>", OWN = "shopServiceKey0077", AWS = "AK" + "IAQ7RT2MNB4KLP8XYZ", SIGNATURE = "5f1c0a9be27d4c6688aa0f3b1e7d92c4";
const LINK = `https://b.s3.example/q4.pdf?X-Amz-Credential=${AWS}%2F20261231%2Fs3&X-Amz-Expires=900&X-Amz-Signature=${SIGNATURE}`;
const LINK_OUT = `https://b.s3.example/q4.pdf?X-Amz-Credential=${R}&X-Amz-Expires=900&X-Amz-Signature=${R}`;
const STACK = "\n    at login (/srv/app/src/token.js:10:5)\n    at main (/srv/app/index.js:3:1)", STACK_OUT = `\n    at login (/srv/app/src/token.js:"${R}"\n    at main (/srv/app/index.js:3:1)`;
const pretty = (value: unknown) => JSON.stringify(value, null, 2);

const texts: [name: string, text: string, exported: string][] = [
  ["pretty JSON", `Command finished:\n${pretty({ stdout: `connected with ${OWN}, 210 rows`, code: 0 })}\nThe customer wants the summary by Friday.`,
    `Command finished:\n{"stdout":"connected with ${R}, 210 rows","code":0}\nThe customer wants the summary by Friday.`],
  ["JSON with blanks", `The search answered {"note": "called with ${OWN}", "hits": 3} after 2 s.`, `The search answered {"note":"called with ${R}","hits":3} after 2 s.`],
  ["a signed link of the application's own key", `Report created.\n${pretty({ url: LINK, pages: 12 })}\nThe link is valid for 15 minutes.`,
    `Report created.\n{"url":"${LINK_OUT}","pages":12}\nThe link is valid for 15 minutes.`],
  ["the own key and a signed link", `Uploaded with ${AWS}: {"url": "${LINK}", "ok": true} and mailed.`, `Uploaded with ${R}: {"url":"${LINK_OUT}","ok":true} and mailed.`],
  ["one secret and a password line", `Loaded {"note": "uses ${OWN}", "pool": 10} from disk.\npassword: swordfish77\nregion: eu-west-1`,
    `Loaded {"note":"uses ${R}","pool":10} from disk.\npassword: "${R}"\nregion: eu-west-1`],
  ["an error with a stack", `Request failed {"detail": "key ${OWN} was refused", "status": 401}${STACK}`, `Request failed {"detail":"key ${R} was refused","status":401}${STACK_OUT}`],
  ["JSON lines", `{"id": 1, "title": "Report 1"}\n{"id": 2, "url": "${LINK}"}\n{"id": 3, "note": "with ${OWN}"}`,
    `{"id":1,"title":"Report 1"}\n{"id":2,"url":"${LINK_OUT}"}\n{"id":3,"note":"with ${R}"}`],
  ["JSON in a string of JSON", `Chat [{"role": "tool", "content": ${JSON.stringify(pretty({ id: true, api_key: OWN }))}}] sent for Müller`,
    `Chat [{"role":"tool","content":${JSON.stringify(JSON.stringify({ id: true, api_key: R }))}}] sent for Müller`],
];

const spans: ReadableSpan[] = [];
const exporter = { export: (batch: ReadableSpan[], done: (result: { code: number }) => void) => { spans.push(...batch); done({ code: 0 }); }, shutdown: async () => undefined, forceFlush: async () => undefined };
const saved = { ...process.env };
beforeEach(() => {
  spans.length = 0;
  for (const name of Object.keys(process.env)) if (/^(?:FI_|OTEL_)/.test(name)) delete process.env[name];
  registerSecret(OWN);
  registerSecret(AWS);
});
afterEach(() => { process.env = { ...saved }; });

async function sent(text: string, through: "FITracer" | "provider"): Promise<Record<string, unknown>> {
  const provider = register({ projectName: "texts", projectType: ProjectType.OBSERVE, setGlobalTracerProvider: false, spanProcessors: [new SimpleSpanProcessor(withExportPrivacy(exporter as never))] });
  const native = provider.getTracer("shop"), tracer = through === "FITracer" ? new FITracer({ tracer: native }) : native;
  const span = tracer.startSpan("job " + text, { attributes: { "input.value": text } });
  span.setAttribute("app.note", text);
  span.addEvent("retry", { note: text });
  span.recordException({ name: "Error", message: text, stack: "Error: " + text });
  span.setStatus({ code: 2, message: text });
  span.end();
  await provider.forceFlush();
  await provider.shutdown();
  const [out] = spans, [retry, exception] = out.events;
  return {
    name: out.name.replace(/^job /, ""), start: out.attributes["input.value"], later: out.attributes["app.note"], event: retry.attributes!.note, status: out.status.message,
    message: exception.attributes!["exception.message"], stack: String(exception.attributes!["exception.stacktrace"]).replace(/^Error: /, ""),
  };
}
// JSON is written again without blanks where a part of it is replaced; JSON that holds nothing to replace keeps its blanks.
const compact = (text: string) => text.replace(/": /g, '":').replace(/, "/g, ',"');

describe.each(["FITracer", "provider"] as const)("texts with JSON and a registered secret, spans of the %s", through => {
  test.each(texts)("%s", async (_, text, exported) => {
    const places = await sent(text, through), one = compact(exported);
    // A status keeps the text before a stack.
    const expected = { name: one, start: one, later: one, event: one, status: one.split("\n    at ")[0], message: one, stack: one };
    expect(Object.fromEntries(Object.entries(places).map(([place, value]) => [place, compact(String(value))]))).toEqual(expected);
  });
});

// A number under a credential name that an earlier span held: only the number is replaced where the rows stand in a text.
describe("rows in a text with a number seen before", () => {
  const rows = (id: number, more: Record<string, unknown>) => [{ session_id: id, event: "page_view", ...more }, { session_id: id, event: "purchase", ...more }];
  const answer = (id: unknown, more: Record<string, unknown>) => `The query returned 2 rows:\n${pretty(rows(id as number, more))}\nThe visitor bought one item.`;
  test.each([
    ["next to a secret that shares a word with the rows", 1703980812, {}, "weekly_page_view_key_77"],
    ["next to a number that shares four digits", 1803980913, { created: 1803981900 }, undefined],
  ])("%s", async (_, id, more, secret) => {
    if (secret) registerSecret(secret);
    await sent(JSON.stringify({ session_id: id, limit: 20 }), "FITracer");
    spans.length = 0;
    const text = compact(answer(R, more));
    const places = await sent(answer(id, more), "FITracer");
    expect(Object.fromEntries(Object.entries(places).map(([place, value]) => [place, compact(String(value))]))).toEqual({ name: text, start: text, later: text, event: text, status: text, message: text, stack: text });
  });

  const N = 1703980812, S = String(N), OTHER = "weekly-report-key-77", row = { session_id: N, title: "weekly report" }, out = { session_id: R, title: "weekly report" };
  const list = `{"session_id":[${N}, 1688, ${N}],"title":"weekly report"}`, listOut = `{"session_id":"${R}","title":"weekly report"}`;
  test.each<[name: string, text: string, exported: string]>([
    ["every form of a number", `Rows {"a": -${N}, "b": ${N}e3, "c": ${N}.25, "d": 77${N}, "e": [${N}, 5], "title": "weekly report"} end`, `Rows {"a":"-${R}","b":"${R}e3","c":"${R}.25","d":"77${R}","e":["${R}", 5],"title":"weekly report"} end`],
    ["the number in a sentence too", `Rows ${JSON.stringify({ ...row, note: `report of ${N}, all: ${N}, end` })} end`, `Rows ${JSON.stringify({ ...out, note: `report of ${R}, all: ${R}, end` })} end`],
    ["JSON lines", `${JSON.stringify(row)}\n${JSON.stringify(row)}`, `${JSON.stringify(out)}\n${JSON.stringify(out)}`],
    ["a message list in a text", `Chat ${JSON.stringify([{ role: "tool", content: `Rows ${JSON.stringify(row)} end` }])} sent`, `Chat ${JSON.stringify([{ role: "tool", content: `Rows ${JSON.stringify(out)} end` }])} sent`],
    ["a JSON string in a text", `Said ${JSON.stringify(list)} then`, `Said ${JSON.stringify(listOut)} then`],
    ["a JSON string", JSON.stringify(list), JSON.stringify(listOut)],
    ["a JSON string with a text", JSON.stringify(`Rows ${list} end`), JSON.stringify(`Rows ${listOut} end`)],
  ])("%s", (_, text, exported) => {
    expect(compact(exportAttribute(text, [S, OTHER]) as string)).toBe(compact(exported));
  });
});

describe("one text at a time", () => {
  // Quotes and blanks that JSON brings are no part of a secret, so another secret of JSON does not decide which part of this one stays.
  test.each([["a quote", '"'], ["a backslash", "\\"], ["a line end", "\n"]])("a secret with %s and a part of it, in JSON inside a string of JSON", (_, joint) => {
    const user = "svc-user-01", secret = `${user}:Kes77trel${joint}blueX9q`, account = JSON.stringify({ type: "service_account", value: "AeKgwgJZJH" });
    const text = (value: string, rest: object) => `Chat ${JSON.stringify([{ role: "tool", content: pretty({ note: `uses ${value} now`, ...rest }) }])} sent`;
    for (const rest of [{ ok: true }, { session_id: 1703980812 }]) {
      const out = exportAttribute(text(secret, rest), [secret, user, account, "1703980812"]) as string;
      expect(out).not.toMatch(/Kes7|trel|blue|eX9q/);
      expect(out.replace(/\\n|\s/g, "")).toBe(text(R, "ok" in rest ? rest : { session_id: R }).replace(/\\n|\s/g, ""));
    }
  });


  test.each([
    ["a JSON string that holds JSON", JSON.stringify(pretty({ ok: null, private_key: OWN })), [OWN], JSON.stringify(JSON.stringify({ ok: null, private_key: R }))],
    ["a secret with a bracket", `called with {"q": "a big {size ${OWN}} b", "n": 1} now`, [`${OWN}}`], `called with {"q":"a big ${R} b","n":1} now`],
    ["a secret that is JSON itself", `- \`--db_password={"id":"a1","value":"${OWN}"}\`\n\n{"note": "for ${AWS}", "n": 1} done`, [`{"id":"a1","value":"${OWN}"}`, AWS], `- \`--db_password=${R}\n\n{"note": "for ${R}", "n": 1} done`],
  ])("%s", (_, text, secrets, exported) => {
    expect(exportAttribute(text, secrets)).toBe(exported);
  });

  test("a long run of backslashes is read in linear time", () => {
    const run = "\\".repeat(200_000), started = performance.now();
    const out = exportAttribute(`Loaded ${run} with ${OWN}.\npassword: swordfish77\nregion: eu-west-1`, [OWN]) as string;
    expect(performance.now() - started).toBeLessThan(5_000);
    expect(out).toBe(`Loaded ${run} with ${R}.\npassword: "${R}"\nregion: eu-west-1`);
  });

  // Two secrets of which the end of one begins the other, as JSON writes them: nothing of the two stays, and the words around them do.
  const [A, B, C] = ["Zq7Kestrel", "77blueXw", "9Lr4Harbor"];
  const hex = (text: string) => `"${[...text].map(c => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`).join("")}"`;
  const frames: [string, (string: string) => string][] = [
    ["pretty JSON", string => `Done.\n{\n  "note": ${string},\n  "ok": true\n}\nNext words here.`],
    ["the name of a member", string => `Done: {${string}: "x", "ok": true} Next words here.`],
    ["JSON lines", string => `{"id": 1}\n{"note": ${string}, "id": 2}\nNext words here.`],
    ["JSON and a password line", string => `Done: {"note": ${string}, "ok": true} Next words here.\npassword: swordfish77`],
  ];
  test.each(frames)("two secrets that overlap in %s", (_, frame) => {
    for (const joint of ["", '"', "\\", "\n", "é", "/", "}"]) for (const write of [JSON.stringify, hex]) {
      const out = exportAttribute(frame(write(A + joint + B + joint + C)), [A + joint + B, B + joint + C]) as string;
      for (const piece of [A, B, C]) for (let i = 0; i + 4 <= piece.length; i++) expect(out).not.toContain(piece.slice(i, i + 4));
      expect(out).toContain("Next words here.");
      expect(out).toMatch(/"(?:ok|id)": ?(?:true|2)/);
    }
  });
});
