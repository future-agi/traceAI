import { afterEach, describe, expect, test } from "@jest/globals";
import * as runtime from "../privacy-runtime";
import { exportAttribute, exportText, exportValue } from "../privacy-runtime";
import { textRule } from "../privacy-text-rule";

// Credential handling inside texts is as in @traceai/fi-core 1.4.2. The values are made up; keys are joined from parts.
const R = "<redacted>", Q = '"<redacted>"';
const SK = "sk-" + "proj-Zx81kQm4Lr7Tb2Vw9Yc3Hd6Nf5Gs0Jp", SK2 = "sk-" + "q8W2e4R6t1Y3u5I7o9P0a2S4", AWS = "AKIA" + "Q3EXAMPLE7KLMNO4";
const JWT = ["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiI0MjE3In0", "Qm9ndXNTaWduYXR1cmVWYWx1ZTEyMw"].join("."), TOKEN = "q8W2e4R6t1Y3u5I7", BEARER = "Bearer " + TOKEN;
const KEY_LINES = ["-----BEGIN " + "PRIVATE KEY-----", "MIIEvQIBADANBgkq", "-----END " + "PRIVATE KEY-----"], KEY_BLOCK = KEY_LINES.join("\n");

afterEach(() => { textRule.on = false; });

const ordinary: string[] = [
  "Please read https://example.com/a/b.html and tell me what you think",
  "https://example.com/docs#keys-and-values",
  "The server answered with Link: <https://api.example.com/a?page=2>; rel=\"next\"",
  "curl -H 'Content-Type: application/json' https://api.example.com/v1/a",
  "git clone git@github.com:acme/shop.git && cd shop",
  "git://host:repo@v1.2.3",
  "npm:pkg://scope:name@1.2.3",
  "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0",
  "<Key>exports/2026/9f86d081884c7d659a2feaa0c55ad015</Key>",
  "Key finding: BRCA1c.68_69delAG!Het2",
  "Tokens: user1@example.com#A2b3C4",
  "tokens: prompt=812 completion=64 total=876",
  "2026-12-30T10:15:06Z INFO  tokens: prompt=812 completion=64 total=876",
  "token_count=512 cached_tokens=128 cost=0.0031",
  "service_pass=14 service_fault=3",
  "Score card\n- service_pass: 1450\n- service_fail: 12\n- email_pass=88\n- user_pass=partly",
  "| test | pass | fail |\n|---|---|---|\n| login | 12 | 0 |\n| signup | 9 | 1 |\n\npass: 21, fail: 1, pass rate: 95.5%",
  "Speaker 1: Did you pass? Speaker 2: Pass! Score: 81. Pass mark: 60.",
  "Ski pass: 45 euros a day",
  "Basic pass: 1990 yen",
  "Le pass : gratuit",
  "Hairpin: turn left, then climb 300 m",
  "Pin: brass 3x40, press fit H7/m6",
  "K-wire pin: 1.6 mm, removed after 6 weeks",
  "tool drop_marker -> {'pin': 'blue', 'lat': 48.85, 'lng': 2.35}",
  "book_yoga(pass=\"10 visits\", day=\"Mon\")",
  "expect(result.pass).toBe(true);",
  "assert result.pass_ is True",
  "for (const [key, value] of Object.entries(o)) {}",
  "type Session struct {\n\tToken  string `json:\"token\"`\n\tSecret []byte `json:\"-\"`\n\tKey    [32]byte\n}",
  "user_pass = '%s:%s' % (user, pw)",
  "self.pwd = pwd",
  "export PWD=packages/core",
  "pwd: C:\\Users\\ann\\project",
  "  --password VALUE",
  "  --private-key PATH",
  "Unknown option --password given",
  "Missing --api-key argument",
  "pass the parameters: --key-file key.pem --token-ttl 3600 --no-auth --password-stdin",
  "API_KEY=",
  "\"password\"=>\"[FILTERED]\"",
  "POST /password: 200",
  "sshd: Failed password for invalid user bob",
  "Accepted password for ann from 10.0.0.5 port 50122 ssh2",
  "Password manager comparison: 1Password vs Bitwarden vs KeePass. Password strength: weak/medium/strong.",
  "- [x] password field\n- [ ] token refresh\n- [ ] session timeout: 30 min",
  "Password\uff1a\u8bf7\u8f93\u5165\u516b\u4f4d\u4ee5\u4e0a",
  "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
  "{\"db_pass\": 12, \"db_fail\": 0}",
  "{\"db\": {\"pass\": 12, \"fail\": 0}, \"ui\": {\"pass\": 30, \"fail\": 1}}",
  "{\"pass\":true,\"pass_reason\":\"all 3 facts match\",\"tokens\":41}",
  "{\"basic_pass\": 199, \"premium_pass\": 349, \"vip_pass\": 599}",
  "{\"pin\": \"52.5163,13.3777\", \"label\": \"Brandenburg Gate\"}",
  "```json\n{\"login\": {\"pass\": 12, \"fail\": 0}}\n```",
  "{\"id\":1,\"msg\":\"request 1 was handled\"}\n{\"id\":2,\"msg\":\"request 2 was handled\"}\n{\"id\":2,\"msg\":\"done\"}",
  "true", "13", "0.5", "no",
];

const hidden: [text: string, exported: string][] = [
  // Settings, YAML, headers, calls.
  ["auth_token=abc123", `auth_token=${Q}`],
  ["a=1 session=q7Xk2LmP9vRt4WzB8nYc b=2", `a=1 session=${Q} b=2`],
  ["API_KEY_PROD=didapik43", `API_KEY_PROD=${Q}`],
  ["DB_PASSWORD=password\nX=1", `DB_PASSWORD=${Q}\nX=1`],
  ["my.cnf\n[client]\npassword=q7Xk2LmP9vRt4WzB8nYc\n", `my.cnf\n[client]\npassword=${Q}\n`],
  ["spring.datasource.password=Winter2026!\nspring.datasource.username=shop", `spring.datasource.password=${Q}\nspring.datasource.username=shop`],
  ["Server=db;Database=shop;User Id=sa;Password=Kestrel#77;Encrypt=true", `Server=db;Database=shop;User Id=sa;Password=${Q};Encrypt=true`],
  ["access_token: \"Tr0ub4dor&3\"", `access_token: ${Q}`],
  ["password: 'qwerty'", `password: ${Q}`],
  ["app:\n  db_password: Zm9vYmFyMTIzNDU2Nzg5MGFiY2RlZg==\n  port: 80", `app:\n  db_password: ${Q}\n  port: 80`],
  ["{Host:db User:bob Password:tidevamiv Port:5432}", `{Host:db User:bob Password:${Q} Port:5432}`],
  ["my client_secret: q7Xk2LmP9vRt4WzB8nYc", `my client_secret: ${Q}`],
  ["Auth token: madizan59", `Auth token: ${Q}`],
  ["X-Figma-Token: kosonit12", `X-Figma-Token: ${Q}`],
  ["Set-Cookie: sid=8sd7f6g5h4j3k2l1; Path=/; HttpOnly", `Set-Cookie: ${Q}`],
  ["POST /v1 HTTP/1.1\r\nHost: x\r\nAuthorization: Digest username=\"bob\", realm=\"shop\", response=\"9f3c71d08be24a56c1f7e0d9b8a3426f\"\r\nAccept: */*", `POST /v1 HTTP/1.1\r\nHost: x\r\nAuthorization: ${Q}\r\nAccept: */*`],
  ["connect(host=\"db\", X-Api-Key=\"abc123\", port=5432)", `connect(host="db", X-Api-Key=${Q}, port=5432)`],
  ["Settings(api_key='putisik23', secret='sizevosen')", `Settings(api_key=${Q}, secret=${Q})`],
  ["mysqldump --user=root --password=kestrel77 shop > dump.sql", `mysqldump --user=root --password=${Q} shop > dump.sql`],
  ["kubectl create secret generic db --from-literal=password=kestrel77", `kubectl create secret generic db --from-literal=password=${Q}`],
  // JSON, alone, in other text, held in a string, and Python's own spelling.
  ["{\"a\":{\"b\":[{\"access_token\":\"abc123\"}]}}", `{"a":{"b":[{"access_token":${Q}}]}}`],
  ["{\"username\": \"ann\", \"password\": \"orangetiger\", \"remember\": true}", `{"username":"ann","password":${Q},"remember":true}`],
  ["{\"config\": \"{\\\"password\\\": \\\"kestrel77\\\"}\"}", "{\"config\":\"{\\\"password\\\":\\\"<redacted>\\\"}\"}"],
  ["[\"{\\\"token\\\": \\\"risurinim\\\"}\"]", "[\"{\\\"token\\\":\\\"<redacted>\\\"}\"]"],
  ["{\"headers\": {\"Authorization\": \"Token 9c1f7e55ab\"}, \"url\": \"https://x\"}", `{"headers":{"Authorization":${Q}},"url":"https://x"}`],
  ["{'user': 'bob', 'access_token': 'q7Xk2LmP9vRt4WzB8nYc'}", `{'user': 'bob', 'access_token': ${Q}}`],
  ["{'token': 'vonosarad', 'n': 1}", `{'token': ${Q}, 'n': 1}`],
  ["The reply was {\"user\": \"bob\", \"apiKey\": \"swordfish\"} and then it stopped", `The reply was {"user":"bob","apiKey":${Q}} and then it stopped`],
  ["{\"id\":1,\"session\":\"q7Xk2LmP9v\"}\n{\"id\":2,\"session\":\"zutabedil77\"}\n{\"id\":3,\"msg\":\"done\"}", `{"id":1,"session":${Q}}\n{"id":2,"session":${Q}}\n{"id":3,"msg":"done"}`],
  // An object under a credential name is one value, also in a string held in a text, and a private key in it that has no end line.
  [`\f"${JSON.stringify({ auth: { apiKey: "geravemos314", note: KEY_LINES[0] + "\nabc", n: 1 } }).replace(/[\\"]/g, "\\$&")}"`, "\f\"{\\\"auth\\\":\\\"<redacted>\\\"}\""],
  // Addresses.
  ["https://api.example.com/v1?accessToken=swordfish&model=x", `https://api.example.com/v1?accessToken=${R}&model=x`],
  ["https://x.example.com/a?user%5Btoken%5D=gukarepek", `https://x.example.com/a?user%5Btoken%5D=${R}`],
  ["https://x.example.com/a?a=1&amp;api_key=panezodub&amp;b=2", `https://x.example.com/a?a=1&amp;api_key=${R}&amp;b=2`],
  ["HTTPS://bob:vabiladon@x.example.com/a", `HTTPS://${R}@x.example.com/a`],
  ["https://ann:kestrel@intranet.example.com/report", `https://${R}@intranet.example.com/report`],
  ["x.example.com/v1?token=lepamot48", `x.example.com/v1?token=${Q}`],
  [`https://x.example.com/a/${JWT}/b`, `https://x.example.com/a/${R}/b`],
  [`https://x.example.com/${AWS}/a?token=ZQvalue7k2m9x4&page=2`, `https://x.example.com/${R}/a?token=${R}&page=2`],
  [`https://bob:${SK}@x.example.com/a?token=ZQvalue7k2m9x4&page=2`, `https://${R}@x.example.com/a?token=${R}&page=2`],
  [`open https://x.example.com/a?ref=${BEARER}&token=ZQvalue7k2m9x4&page=2 now`, `open https://x.example.com/a?ref=${R}&token=${Q} now`],
  [`{"url": "https://x.example.com/a?ref=${JWT}&token=ZQvalue7k2m9x4&page=2", "ok": true}`, `{"url":"https://x.example.com/a?ref=${R}&token=${R}&page=2","ok":true}`],
  ["https://x.example.com/cb?n=1#access_token=ZQvalue7k2m9x4", `https://x.example.com/cb?n=1#access_token=${R}`],
  ["https://x.example.com/token=ZQvalue7k2m9x4/b?n=1", `https://x.example.com/token=${R}/b?n=1`],
  // An address without a host, right after a bracket.
  ["go [/x?a=1&token=ZQvalue7k2m9x4]", `go [/x?a=1&token=${R}]`],
  ["map[path:[/cb?token=ZQvalue7k2m9x4] n:1]", `map[path:[/cb?token=${R}] n:1]`],
  ["{?token=ZQvalue7k2m9x4&n=1}", `{?token=${R}&n=1}`],
  // A value that the end of an address would cut.
  [`see https://x.example.com/cb#token=${BEARER} end`, `see https://x.example.com/cb#token=${R} end`],
  [`see https://x.example.com/cb#key=${KEY_BLOCK} end`, `see https://x.example.com/cb#key=${R} end`],
  [`see https://x.example.com/cb#token=Bearer ${JWT} end`, `see https://x.example.com/cb#token=${R} end`],
  [`id ${AWS}https://x.example.com/a`, `id ${R}https://x.example.com/a`],
  // Keys by their form, next to letters of any script.
  [`key: ${SK2}`, `key: ${Q}`],
  [`\u7528${SK}\u767b\u5f55`, `\u7528${R}\u767b\u5f55`],
  [`\u306f${AWS}\u7528`, `\u306f${R}\u7528`],
  [`\u00df${BEARER}\n`, `\u00df${R}\n`],
  [`\u044f${JWT}\u3002`, `\u044f${R}\u3002`],
  [`\u3000Bearer\u3000${TOKEN}`, `\u3000${R}`],
  [`x Bearer\ufeff${TOKEN} y`, `x ${R} y`],
  [`{"note": "\u0639basic Ym9iOmh1bnRlcjI=\u0639", "ok": true}`, `{"note":"\u0639${R}\u0639","ok":true}`],
  [`before\n${KEY_BLOCK}\nafter`, `before\n${R}\nafter`],
  [`lines: ${JSON.stringify(KEY_LINES)} end`, `lines: ["${R}"] end`],
  [`private_key: ${KEY_BLOCK}\nuser: ann`, `private_key: ${Q}\nuser: ann`],
];

describe("credentials inside texts", () => {
  test.each(ordinary.map(text => [text]))("ordinary text stays as it is: %j", text => {
    expect(exportText(text)).toBe(text);
    expect(exportAttribute(text)).toBe(text);
    expect(exportValue({ content: text })).toEqual({ content: text });
  });

  test.each(hidden)("%j", (text, exported) => {
    expect(exportAttribute(text)).toBe(exported);
    expect(exportValue(text)).toBe(exported);
  });

  test.each([31, 40, 64, 300])("JSON %i levels deep beside other text is replaced where it holds a credential name", depth => {
    for (const json of ["[".repeat(depth) + '{"token":"ZQvalue7k2m9x4"}' + "]".repeat(depth), '{"a":'.repeat(depth) + '{"token":"ZQvalue7k2m9x4"}' + "}".repeat(depth)]) {
      expect(exportText(`Log: ${json} done`)).toBe(`Log: ${Q} done`);
      expect(exportText(`Log: ${json.replace("token", "\\u0074oken")} done`)).toBe(`Log: ${Q} done`);
      expect(exportText(`Log: ${json.replace("token", "city")} done`)).toBe(`Log: ${json.replace("token", "city")} done`);
    }
  });
});

describe("registered secrets inside texts", () => {
  test.each([
    // A secret that takes out a name, a separator or a part of a key leaves nothing of the value.
    ["set my api_key=77a88b41c9 now", ["my api_key=77"], `set ${R} now`],
    ["see https://x.example.com/a?ref=aa11&token=bb22cc33&b=1 now", ["aa11&token=bb22"], `see https://x.example.com/a?ref=${R}&b=1 now`],
    [`use ${SK} here`, ["use sk-proj"], `${R} here`],
    // Two that overlap, and one that is written with escapes.
    ["a abcdefgh12345678 b", ["abcdefgh1234", "gh12345678"], `a ${R} b`],
    ["cfg api_key=SEC\\\"RET99xyz next", ["ey=SEC\"RET99xyz"], `cfg api_k${R} next`],
    [`{"n": 31415926, "note": "x"} end`, ["31415926"], `{"n": ${Q}, "note": "x"} end`],
    // The numbers beside a repeated name keep their digits, and a placeholder of the text stays one placeholder.
    [`401 {"n":"3141\\u0035926","n":7,"safe":10000000000000001} retry`, ["31415926"], `401 {"n":7,"safe":10000000000000001} retry`],
    [`prefix ${R} suffix`, [`prefix ${R.slice(0, 5)}`, `${R.slice(3)} suffix`], `prefix ${R} suffix`],
  ])("%j with %j", (text, secrets, exported) => {
    expect(exportAttribute(text, secrets)).toBe(exported);
    expect(exportText(text, secrets)).toBe(exported);
  });
});

describe("the switch", () => {
  const texts = [...ordinary, ...hidden.map(([text]) => text)], read = () => texts.map(text => exportAttribute(text));

  test("both states read the same whatever was read before", () => {
    const off = read();
    textRule.on = true;
    const on = read();
    textRule.on = false;
    expect(read()).toEqual(off);
    textRule.on = true;
    expect(read()).toEqual(on);
    expect(exportAttribute("auth_token=abc123")).toBe(`auth_token=${R}`);
  });

  test("it is off, and the package does not export it", () => {
    expect(textRule.on).toBe(false);
    expect(Object.keys(runtime)).not.toContain("textRule");
    expect(JSON.stringify(require("../../package.json").exports)).not.toContain("text-rule");
  });
});
