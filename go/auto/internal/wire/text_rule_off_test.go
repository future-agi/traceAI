package wire

import (
	"reflect"
	"regexp"
	"strings"
	"testing"
	"time"
)

// Credential handling inside texts while the text rule is off, as in go/auto v0.2.1. The key-shaped values are assembled at run
// time so this file holds no key-shaped literal.

// exportText is one attribute value through the walk and the export view.
func exportText(s string) string { return ExportString(PrivacyAttributeString("input.value", s, nil)) }

func checkTexts(t *testing.T, texts [][2]string) {
	t.Helper()
	for _, c := range texts {
		got := exportText(c[0])
		if got != c[1] {
			t.Errorf("%q:\n got %q\nwant %q", c[0], got, c[1])
		}
		if again := exportText(got); again != got {
			t.Errorf("a second export changed %q to %q", got, again)
		}
	}
}

func TestTextRuleOffKeepsOrdinaryText(t *testing.T) {
	var texts [][2]string
	for _, s := range []string{
		"Answer key: 1-B, 2-A, 3-D, 4-C. Key takeaways: plan, test, repeat.",
		"map[Accept:[*/*] Cookie:[theme=dark; lang=en]] status=200",
		`invalid key: "colour", did you mean "color"?`,
		"/home/ann/src",
		"packages/core",
		"/data/session_date=2026-01-01/part-0.parquet",
		"wrote /data/session_date=2026-01-01/part-0.parquet and /warehouse/key=7/b.csv",
		"s3://bucket/session_date=2026-01-01/part-0.parquet",
		`{"file": "/data/session_date=2026-01-01/part-0.parquet", "rows": 12}`,
		`{"file": "/data/session_date=2026-01-01/part-0.par`,
		"Insights: 4 of 5 customers come back",
		"session = Session(engine)",
		"password_policy: {min_length: 12, require_digit: true}",
		"Rubric: pass = names both causes, fail = names none",
		"kex: algorithm: curve25519-sha256",
		"The answer is right.",
		`password: "{{ db_password }}"`,
		"author: Ann Example",
		"Retry-After: 30",
		"key: user_profile_page",
		"Token: самая маленькая часть текста",
		"密码 password: 忘记",
		"Password: oubliée",
		"[link](https://docs.example.com:8443/files/report-2026-12-30.pdf)",
		"client = OpenAI(api_key=api_key_value)",
		"env:\n  - name: DB_PASSWORD\n    valueFrom:\n      secretKeyRef:\n        name: db\n        key: password",
		"Cookie: temp=180C, time=12min",
		"Cookie: flour=200g, sugar=90g, butter=120g",
		"db_pass=12 db_fail=0",
		"http_pass=120 http_fail=3 skipped=4",
		"basic_pass=199 premium_pass=349",
		"Use either --api-key or --profile",
		"Pass: 38 of 45, 84 % accuracy",
		"Set-Cookie: name=value sends a cookie to the browser. The browser returns it with each request.",
		`fill(selector="input[name=password]", value="")`,
		`const API_KEY = "x-api-key";`,
		"password=as before",
		"hash password=182ms verify=179ms",
		"Password: Yes / No",
		`ansible -m user -a "name=ann password_lock=yes update_password=always"`,
		"password: &str) -> bool {",
		"resource \"aws_db_instance\" \"db\" {\n  username = \"app\"\n  password = random_password.db.result\n}",
		"tool serve --private-key ./certs/server.key --cert ./certs/server.pem",
		"Session: EMDR, 50 minutes, no side effects",
		"session: intervals 6x800m@3:15/km",
		"Leaked passwords: 24000",
		"https://maps.example.com/?pin=52.5163,13.3777&access=free",
		`<Input name="password" showPassword={visible} />`,
		"intent scores: reset_password=0.91 track_order=0.04 refund=0.05",
		"reset_password: 1204",
		"id_token: RFC7519 describes the format",
		"Bearer of good news, basic idea",
		"https://example.com/a/b?page=2&sort=name#section-3",
		"/a/b.html?page=2 and ?page=3",
		"see http://localhost:8080/health, then retry",
		"多个 https://example.com/a?page=2　之后",
		`{"id":1,"a":"x"}`,
		"{\"id\":1,\"a\":\"x\"}\n{\"id\":2,\"a\":\"y\"}",
		`{"score":7,"reason":"The answer names both cities.","pass":0}`,
		"{\n  \"pass\": \"10 visits\",\n  \"day\": \"Mon\"\n}",
		`{"test": "hearing", "pass": "left ear only", "note": "retest in 2 weeks"}`,
		`{"suites": [{"name": "a", "login": {"pass": 12}}, {"name": "b", "login": {"pass": 9}}]}`,
		`{"query": "password: Settings"}`,
		`{"usage": {"prompt_tokens": 12, "completion_tokens": 7}, "x": NaN}`,
		`{"cut": "a text that stops he`,
	} {
		texts = append(texts, [2]string{s, s})
	}
	checkTexts(t, texts)
}

func TestTextRuleOffTakesOutCredentials(t *testing.T) {
	provider := "sk-" + strings.Repeat("Ab1_", 6)
	access := "AKIA" + strings.Repeat("A1B2", 4)
	jwt := "eyJ" + strings.Repeat("abcd", 3) + "." + strings.Repeat("efgh", 3) + "." + strings.Repeat("ijkl", 3)
	bearer := "Bearer " + strings.Repeat("Zx9", 4)
	pem := "-----BEGIN " + "PRIVATE KEY-----\nMIIB" + strings.Repeat("Q", 12) + "\n-----END " + "PRIVATE KEY-----"
	openPEM := "-----BEGIN " + "PRIVATE KEY-----\nMIIB" + strings.Repeat("Q", 12)
	const r = CredentialRedacted
	texts := [][2]string{
		// JSON members, in whole and in cut JSON, in JSON lines and inside other text.
		{`{"password": "admin"}`, `{"password":"<redacted>"}`},
		{`{"headers": {"authorization": "abc123"}}`, `{"headers":{"authorization":"<redacted>"}}`},
		{`{"headers": {"Authorization": "Token 9c1f7e55ab"}, "url": "https://x"}`, `{"headers":{"Authorization":"<redacted>"},"url":"https://x"}`},
		{`{"a":{"b":[{"dbPassword":"abc123"}]}}`, `{"a":{"b":[{"dbPassword":"<redacted>"}]}}`},
		{`{"session_id":"s-1","user":"ann"}`, `{"session_id":"<redacted>","user":"ann"}`},
		{`{"x":NaN,"password":"S3KRET"}`, `{"x":NaN,"password":"<redacted>"}`},
		{`{"arguments": "{\"token\": \"venikif64\"}"}`, `{"arguments":"{\"token\":\"<redacted>\"}"}`},
		{`{"user":"bob","private_key":"9f3c71d08be24a56c1f7e0d9b8a3426f","n":[1,`, `{"user":"bob","private_key":"<redacted>","n":[1,`},
		{`{"a": 1, "token": "venikif`, `{"a": 1, "token": "<redacted>"`},
		{`{"token": "rukuniduz" /* old */, "a": 1}`, `{"token": "<redacted>" /* old */, "a": 1}`},
		{`{"log": "{\"args\": \"{\\\"password\\\": \\\"kolefarir\\\"`, `{"log": "{\"args\": \"{\\\"password\\\": \\\"<redacted>\\\"\""`},
		{`request body: {"username":"ann","password":"orangetiger"}`, `request body: {"username":"ann","password":"<redacted>"}`},
		{`reply {"token": "wJq9rXUtnFEM"} end`, `reply {"token": "<redacted>"} end`},
		{`"auth": {"user": "bob", "pass": "dubenud72"},`, `"auth": "<redacted>",`},
		{`"Cookie": "sid=basivib16"`, `"Cookie": "<redacted>"`},
		{`requests.get(url, headers={"Token": "dulasav44"})`, `requests.get(url, headers={"Token": "<redacted>"})`},
		{`DOCKER_AUTH_CONFIG={"auths":{"registry.example.com":{"auth":"YW5uOmtlc3RyZWw3Nw=="}}}`, `DOCKER_AUTH_CONFIG={"auths":"<redacted>"}`},
		{"{\"id\":1,\"user\":\"ann\",\"token\":\"tok1a2b3c\",\"ok\":true}\n{\"id\":2,\"user\":\"ben\"}\n{\"id\":3,\"note\":\"line three\"}\n",
			"{\"id\":1,\"user\":\"ann\",\"token\":\"<redacted>\",\"ok\":true}\n{\"id\":2,\"user\":\"ben\"}\n{\"id\":3,\"note\":\"line three\"}\n"},
		{"{\"id\":1,\"password\":\"a\\\"b tok1a2b3c\"}\r\n{\"id\":2,\"password\":\"x', \\\\ tok1a2b3c\"}", "{\"id\":1,\"password\":\"<redacted>\"}\r\n{\"id\":2,\"password\":\"<redacted>\"}"},
		{"{\"id\":1,\"token\":\"tok1a2b3c\"}\nnot json at all\n{\"id\":2}", "{\"id\":1,\"token\":\"<redacted>\"}\nnot json at all\n{\"id\":2}"},
		{"Result:\n{\"id\":1,\"token\":\"tok1a2b3c\"}\ndone, 1 row", "Result:\n{\"id\":1,\"token\":\"<redacted>\"}\ndone, 1 row"},
		{"```json\n{\"id\":1,\"token\":\"tok1a2b3c\"}\n```", "```json\n{\"id\":1,\"token\":\"<redacted>\"}\n```"},
		{"{\"id\":1}\n{\"credentials\":{\"user\":\"u\",\"key\":\"tok1a2b3c\"}}\n{\"a\":\"last\"}", "{\"id\":1}\n{\"credentials\":\"<redacted>\"}\n{\"a\":\"last\"}"},
		{"{\"ts\":1,\"path\":\"/cb?token=abc12345\",\"cookie\":\"theme=dark\"}\n{\"ts\":2}", "{\"ts\":1,\"path\":\"/cb?token=<redacted>\",\"cookie\":\"<redacted>\"}\n{\"ts\":2}"},

		// URLs: user information and query values.
		{"https://api.example.com/v1?apiKey=abc123&model=x", "https://api.example.com/v1?apiKey=<redacted>&model=x"},
		{"https://x.example.com/cb?code=1&access_token=abc", "https://x.example.com/cb?code=1&access_token=<redacted>"},
		{"open https://x.example.com/a?ref=2&token=ZQvalue7k2m9x4&page=2 now", "open https://x.example.com/a?ref=2&token=<redacted>&page=2 now"},
		{"url = 'https://x.example.com/a?token=ZQvalue7k2m9x4&page=2'", "url = 'https://x.example.com/a?token=<redacted>&page=2'"},
		{"https://x.example.com/a?token=ab'bugabef45", "https://x.example.com/a?token=<redacted>"},
		{"https://s.example.com/f?sig=a%2Fb%3D&se=2026", "https://s.example.com/f?sig=<redacted>&se=<redacted>"},
		{"https://example.com/?token=&model=keep", "https://example.com/?token=<redacted>&model=keep"},
		{"GET /cb?api_key=venikif64 200", "GET /cb?api_key=<redacted> 200"},
		{"https://bob:nenegudiv@x.example.com/a", "https://<redacted>@x.example.com/a"},
		{"https://nenegudiv:@x.example.com/a", "https://<redacted>@x.example.com/a"},
		{"https://:nenegudiv@x.example.com/a", "https://<redacted>@x.example.com/a"},
		{"https://bob:nene@gudiv@x.example.com/a", "https://<redacted>@x.example.com/a"},
		{`{"url": "https:\/\/bob:nenegudiv@x.example.com\/a"}`, `{"url":"https://<redacted>@x.example.com/a"}`},
		{"/api_key=ref=https://bob:nenegudiv@x.example.com/", "/api_key=ref=https://<redacted>@x.example.com/"},
		{"https://x.example.com/token=https://bob:nenegudiv@y.example.com/", "https://x.example.com/token=<redacted>//<redacted>@y.example.com/"},
		{"https://bob:nenegudiv@x.example.com/token=venikif64/b", "https://<redacted>@x.example.com/token=<redacted>/b"},
		{"见 https://x.example.com/a?token=venikif64　之后", "见 https://x.example.com/a?token=<redacted>"},

		// URLs: named values in the path, after a second '?' and after the '#'.
		{"https://x.example.com/cb#access_token=venikif64&state=2", "https://x.example.com/cb#access_token=<redacted>&state=2"},
		{"see https://x.example.com/cb#id_token=venikif64 next", "see https://x.example.com/cb#id_token=<redacted> next"},
		{"https://x.example.com/token=venikif64/b?page=2", "https://x.example.com/token=<redacted>/b?page=2"},
		{"https://x.example.com/a;password%3Dvenikif64/b", "https://x.example.com/a;password%3D<redacted>/b"},
		{"https://x.example.com/a?next=/b?token=venikif64&page=2", "https://x.example.com/a?next=/b?token=<redacted>&page=2"},
		{"https://x.example.com/cb#token=" + bearer + " next", "https://x.example.com/cb#token=<redacted> next"},
		{"https://x.example.com/cb#key=" + openPEM, "https://x.example.com/cb#key=<redacted>"},
		{"https://x.example.com/a?b=1?key=" + pem + " next", "https://x.example.com/a?b=1?key=<redacted> next"},

		// Key shapes, whatever stands next to them.
		{"note " + provider + " end", "note <redacted> end"},
		{"note " + access + ", end", "note <redacted>, end"},
		{"note " + jwt + " end", "note <redacted> end"},
		{"Authorization: " + bearer, "Authorization: <redacted>"},
		{"BASIC Ym9iOnRhbGFkaXA=", r},
		{"note " + pem + " end", "note <redacted> end"},
		{"note " + openPEM, "note <redacted>"},
		{`{"note": "` + provider + `", "n": 1}`, `{"note":"<redacted>","n":1}`},
		{"https://example.com/?note=" + provider, "https://example.com/?note=<redacted>"},
		{"用" + provider + " 登录", "用<redacted> 登录"},
		{"は" + access + "カ", "は<redacted>カ"},
		{"ключ" + jwt + " дальше", "ключ<redacted> дальше"},
		{"é" + bearer + "é", "é<redacted>é"},
		{`{"note": "请用` + bearer + `登录"}`, `{"note":"请用<redacted>登录"}`},

		// A data URI goes out with a credential line that is directly behind it.
		{"see data:text/plain;base64,QUJD\npassword=venikif64 end", "see <omitted: 23 base64 chars> end"},
		{"see data:image/png;base64,iVBORw0KGgo=\npage=2", "see <omitted: 12 base64 chars>\npage=2"},
	}
	checkTexts(t, texts)
	for _, c := range texts {
		for _, part := range []string{"venikif", "nenegudiv", "tok1a2b3c", "ZQvalue", "Zx9Zx9", "Ab1_", "A1B2", "MIIB", "ijkl"} {
			if got := exportText(c[0]); strings.Contains(got, part) {
				t.Errorf("%q holds a part of the credential: %q", c[0], got)
			}
		}
	}
}

// A registered secret goes out whole, also where a member, a pair or a key shape holds only a part of it.
func TestTextRuleOffRegisteredSecrets(t *testing.T) {
	const r = CredentialRedacted
	provider := "sk-" + strings.Repeat("Ab1_", 6)
	for _, c := range []struct{ secret, text, want string }{
		{`pa"ss word77`, `{"token": "pa"ss word77"`, `{"token": "<redacted>""`},
		{`pa"ss word77`, `{"token": "pa"ss\u0020word77", "a": 1`, `{"token": "<redacted>"", "a": 1`},
		{`pa"ss word/77`, `The value pa"ss word/77 is mine, escaped pa\"ss word\/77 too.`, `The value <redacted> is mine, escaped <redacted> too.`},
		{`pa"ss word/77`, `The value pa"ss word/77 is mine, "note": "keep" too.`, `The value <redacted> is mine, "note": "keep" too.`},
		{"correct horse battery", "https://x.example.com/cb#token=correct horse battery next", "https://x.example.com/cb#token=<redacted> next"},
		{"correct horse battery", "https://x.example.com/cb?token=correct horse battery next", "https://x.example.com/cb?token=<redacted> next"},
		{"ab/cd+ef==gh99", `see https://x.example.com/cb#token=ab\/cd+ef==gh99 next`, "see https://x.example.com/cb#token=<redacted> next"},
		{"ab/cd+ef==gh99", `{"note": "ab\/cd+ef==gh99", "n": [1`, `{"note": "<redacted>", "n": [1`},
		{"Ab1_Ab1_", "note " + provider + " end", "note " + r + " end"},
		{"pässwört1234", `{"note": "p\u00e4ssw\u00f6rt1234"}`, `{"note":"<redacted>"}`},
	} {
		mask := func(s string) string { return strings.ReplaceAll(s, c.secret, r) }
		got := PrivacyEmitter{Registered: []string{c.secret}}.String(PrivacyAttributeStringWithMasker("input.value", c.text, mask, c.secret))
		if got != c.want {
			t.Errorf("%q with %q:\n got %q\nwant %q", c.text, c.secret, got, c.want)
		}
	}
}

// textRuleFixtures are the shared fixtures whose expected value the text rule writes: named pairs in text (also behind a URL,
// where a value runs on to the end of the text) and the vocabulary words. They run in TestPrivacyFixtures with the rule on.
var textRuleFixtures = regexp.MustCompile(`^(?:pair-rule-|secret-ending-at-|escaped-spelling-joined-|url-prefixed-prose-|url-query-trailing-|fragment-preserved-|apostrophe-|signed-[0-9]+-(?:plain|upper|encoded)$|(?:empty-query-secret|already-redacted-query|relative-query-reference|multiple-url-fragments|mime-query-media-and-credentials-text)$)`)

// Every other shared fixture holds with the rule off too, and no fixture shows its synthetic credential.
func TestPrivacyFixturesTextRuleOff(t *testing.T) {
	const synthetic = "SYNTHETIC_PRIVATE_"
	export := func(f privacyFixture, value any) any {
		in := f.Input
		return privacyExportWalk(value, in.Path, in.Secrets, newPrivacyBudget(), 0, mediaHint{}, indexHints(in.Siblings, "", nil), in.Site != "free_text_urls")
	}
	equal := 0
	for _, fixture := range readPrivacyFixtures(t) {
		got, want := export(fixture, fixture.Input.Value), fixture.goExpected()
		if reflect.DeepEqual(got, want) {
			equal++
		} else if !textRuleFixtures.MatchString(fixture.Name) {
			t.Errorf("%s: got %s; want %s", fixture.Name, dump(got), dump(want))
		}
		if strings.Contains(dump(got), synthetic) && !strings.Contains(dump(want), synthetic) {
			t.Errorf("%s: %s", fixture.Name, dump(got))
		}
		if again := export(fixture, got); !reflect.DeepEqual(got, again) {
			t.Errorf("%s: not idempotent: %s -> %s", fixture.Name, dump(got), dump(again))
		}
	}
	if equal < 6500 {
		t.Fatalf("only %d fixtures hold", equal)
	}
}

// The switch is read at call time: each state behaves the same before and after the other one was used.
func TestTextRuleSwitchesInOneProcess(t *testing.T) {
	texts := []string{
		"note password=TAILV, x=1", `{"db_pin": "1234", "n": 1}`, "https://h.invalid/p?pwd=TAILV&b=1", "用sk-" + strings.Repeat("Ab1_", 6),
		"see https://x.example.com/a?token=venikif64&page=2 next", "log password" + testEscEquals + "TAILV then more",
	}
	read := func() (out []string) {
		for _, s := range texts {
			out = append(out, exportText(s))
		}
		return out
	}
	off := read()
	restore := SetTextRule(true)
	on := read()
	restore()
	if again := read(); !reflect.DeepEqual(off, again) {
		t.Fatalf("off, then on, then off: %q, then %q", off, again)
	}
	for i := range texts {
		if off[i] == on[i] {
			t.Errorf("the switch does not reach %q", texts[i])
		}
	}
	t.Cleanup(SetTextRule(true))
	if again := read(); !reflect.DeepEqual(on, again) {
		t.Fatalf("on a second time: %q, then %q", on, again)
	}
}

// Time grows with the text and not faster: sixteen times the text, at most 40 times the time plus a fixed allowance.
func TestTextRuleOffLinearTime(t *testing.T) {
	const size = 320_000
	for name, unit := range map[string]string{
		"members":        `{"token": "a", "n": 1, `,
		"open-members":   `token":"`,
		"addresses":      "https://a:b@h/x=1?q=1#token=v ",
		"one-address":    "https://a:b@",
		"question-marks": "?q=1",
		"path-values":    "/token=a;b=2",
		"key-headers":    "-----BEGIN " + "PGP PRIVATE KEY BLOCK-----\n",
		"data":           "data:,x\npassword=v ",
		"backslashes":    `\u003d\/\"`,
	} {
		t.Run(name, func(t *testing.T) {
			export := func(n int) time.Duration {
				text := strings.Repeat(unit, n/len(unit))
				budget := newPrivacyBudget()
				budget.nodes, budget.bytes = 1<<30, 1<<30
				start := time.Now()
				privacyExportWalk(text, "", nil, budget, 0, mediaHint{}, nil, false)
				return time.Since(start)
			}
			small, large := export(size/16), export(size)
			if large > 40*small+time.Second {
				t.Fatalf("not linear: %d characters took %v, %d took %v", size/16, small, size, large)
			}
			t.Logf("%d chars %v; %d chars %v", size/16, small, size, large)
		})
	}
}
