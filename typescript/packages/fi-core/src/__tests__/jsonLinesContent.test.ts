import { describe, expect, test } from "@jest/globals";
import { scrubAttribute } from "../privacy-runtime";

const P = "<redacted>";
const SECRET = "synthetic-value-1";
const KNOWN = "synthetic-registered-value";
const line = (value: unknown): string => JSON.stringify(value);
const lines = (...rows: unknown[]): string => rows.map(line).join("\n");

describe("JSON lines", () => {
  const rows = [
    { id: 1, user: "ann", token: SECRET, ok: true },
    { id: 2, user: "ben", nested: { password: SECRET, note: "kept" } },
    [{ id: 3, api_key: SECRET }],
  ];
  const clean = [
    { id: 1, user: "ann", token: P, ok: true },
    { id: 2, user: "ben", nested: { password: P, note: "kept" } },
    [{ id: 3, api_key: P }],
  ];

  test.each([
    ["line breaks", "\n"],
    ["Windows line breaks", "\r\n"],
    ["blank lines", "\n\n"],
  ])("keep every line and lose only the credential values, with %s", (_name, end) => {
    expect(scrubAttribute(rows.map(line).join(end))).toBe(clean.map(line).join(end));
  });

  test("keep their lines inside the text of a tool result", () => {
    const result = (text: string) => line({ content: [{ type: "text", text }] });
    expect(scrubAttribute(result(lines(...rows)))).toBe(result(lines(...clean)));
  });

  test("keep the escapes that encoders write", () => {
    const text = (value: string) => `{"body":"\\u003cb\\u003e \\u0026 \\u0928\\u092e","token":"${value}"}\n${line({ id: 2 })}`;
    expect(scrubAttribute(text(SECRET))).toBe(text(P));
  });

  test("lose a credential value that is a list or an object, and the text after it", () => {
    for (const value of [[SECRET], { a: SECRET }]) {
      const out = scrubAttribute(lines({ id: 1 }, { token: value }));
      expect(out).toMatch(/^{"id":1}\n/);
      expect(out).not.toContain(SECRET);
    }
  });

  test.each([
    ["as written", line({ a: `x ${KNOWN} y` })],
    ["behind an escape", `{"a":"synthetic\\u002dregistered-value"}`],
    ["in a JSON text inside a string", line({ a: `{"b":"synthetic\\u002dregistered-value"}` })],
  ])("stay replaced as a whole with a registered secret %s", (_name, row) => {
    expect(scrubAttribute(`${row}\n${line(rows[0])}`, [KNOWN])).toBe(P);
  });

  test("stay replaced as a whole with a registered secret that holds JSON framing, also where the text spaces it otherwise", () => {
    expect(scrubAttribute(lines({ id: 1 }, rows[0]), ['1}\n{"id"'])).toBe(P);
    expect(scrubAttribute(lines({ id: 1 }, rows[0]), ['1} {"id"'])).toBe(P);
  });

  test("keep every line when a registered secret does not occur", () => {
    expect(scrubAttribute(lines(...rows), [KNOWN, "unix:path=/run/user/1000/bus", "synthetic value, two"])).toBe(lines(...clean));
  });

  test.each([
    ["a credential name written with escapes", `${line({ id: 1 })}\n{"pass\\u0077ord":"${SECRET}","id":2}`],
    ["a pair in a string whose name is written with escapes", `${line(rows[0])}\n{"body":"\\"pass\\u0077ord\\"=\\"a=x; b=${SECRET}\\""}`],
    ["a name that is repeated in the first line", `{"password":"x","password":"${SECRET}"}\n${line({ id: 2 })}`],
    ["a line that is cut off", `${line(rows[0])}\n{"id":2,"password":"${SECRET}`],
    ["a line of plain text", `${line(rows[0])}\npassword ${SECRET}`],
    ["one object that is cut off", `{"id":2,"password":"${SECRET}`],
    ["an object over several lines that is cut off", `{\n"id":2,\n"password":"${SECRET}"`],
  ])("stay replaced as a whole with %s", (_name, text) => {
    expect(scrubAttribute(text)).toBe(P);
  });
});
