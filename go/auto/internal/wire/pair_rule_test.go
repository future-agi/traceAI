package wire

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

// pairRuleCase is one export through the privacy walk, as the shared fixture test runs it; the expected values come from the
// shared executable reference (spec/auto-instrumentation/generate_privacy_fixtures.py).
type pairRuleCase struct {
	name, value, path, expected string
	framed                      bool
	secrets                     []string
}

// textRuleOn turns the credential pair rule and the vocabulary words on for one test.
func textRuleOn(t *testing.T) {
	t.Helper()
	t.Cleanup(SetTextRule(true))
}

func runPairRuleCases(t *testing.T, cases []pairRuleCase) {
	t.Helper()
	textRuleOn(t)
	runExportCases(t, cases)
}

// runExportCases runs the cases in the current state of the text rule.
func runExportCases(t *testing.T, cases []pairRuleCase) {
	t.Helper()
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			var value, expected any
			if err := json.Unmarshal([]byte(c.value), &value); err != nil {
				t.Fatal(err)
			}
			if err := json.Unmarshal([]byte(c.expected), &expected); err != nil {
				t.Fatal(err)
			}
			got := privacyExportWalk(value, c.path, c.secrets, newPrivacyBudget(), 0, mediaHint{}, nil, c.framed)
			if !reflect.DeepEqual(got, expected) {
				t.Fatalf("got %s; want %s", dump(got), dump(expected))
			}
			again := privacyExportWalk(got, c.path, c.secrets, newPrivacyBudget(), 0, mediaHint{}, nil, c.framed)
			if !reflect.DeepEqual(again, got) {
				t.Fatalf("not idempotent: %s -> %s", dump(got), dump(again))
			}
		})
	}
}

// Rule group 1: every credential-named pair is replaced to the true end of its value, known secrets go first, and re-dumped JSON of a structured string is not read again.
func TestPairRuleTrueEnd(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "order", value: `"token=s3cr3tv4lue,user=bob end"`, path: "", framed: false, expected: `"token=<redacted>"`, secrets: []string{"s3cr3tv4lue,user=bob"}},
		{name: "prose", value: `"note password=hunter two, x=1"`, path: "", framed: false, expected: `"note password=<redacted>, x=1"`},
		{name: "colon", value: `"auth_token: abc def\nnext: 1"`, path: "", framed: false, expected: `"auth_token: <redacted>\nnext: 1"`},
		{name: "dashes", value: `"run --password hunter2 --verbose"`, path: "", framed: false, expected: `"run --password <redacted> --verbose"`},
		{name: "structured", value: `"{\"note\": \"password=abc\", \"x\": \"y\"}"`, path: "", framed: true, expected: `"{\"note\":\"password=<redacted>\",\"x\":\"y\"}"`},
		{name: "placeholder", value: `"password=<redacted>tail more"`, path: "", framed: false, expected: `"password=<redacted>"`},
	})
}

// Rule group 2: a whole URL value is read by the pair rule too, skipping only the spans the catalog replaced.
func TestPairRuleWholeURL(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "whole-url", value: `"https://h.invalid/p?q=x;password=abc&z=1"`, path: "", framed: true, expected: `"https://h.invalid/p?q=x;password=<redacted>"`},
		{name: "whole-url-userinfo", value: `"https://user:pw@h.invalid/p?a=1"`, path: "", framed: true, expected: `"https://<redacted>@h.invalid/p?a=1"`},
	})
}

// Rule group 3: credential-named pairs after '#', after a second '?' and in a path segment ('=' or %3D) are catalog pairs.
func TestPairRuleURLCatalog(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "fragment", value: `"https://h.invalid/p?a=1#password=xyz&b=2"`, path: "", framed: true, expected: `"https://h.invalid/p?a=1#password=<redacted>&b=2"`},
		{name: "second-q", value: `"https://h.invalid/p?q=a?password=xyz"`, path: "", framed: true, expected: `"https://h.invalid/p?q=a?password=<redacted>"`},
		{name: "path", value: `"https://h.invalid/a/password=xyz/b"`, path: "", framed: true, expected: `"https://h.invalid/a/password=<redacted>/b"`},
		{name: "path-3d", value: `"https://h.invalid/a/password%3Dxyz/b"`, path: "", framed: true, expected: `"https://h.invalid/a/password%3D<redacted>/b"`},
		{name: "prose-url", value: `"see https://h.invalid/a/password=xyz/b next"`, path: "", framed: false, expected: `"see https://h.invalid/a/password=<redacted>"`},
	})
}

// Rule group 4: the catalog vocabulary words are credential names at every site, whole or as a segment.
func TestPairRuleVocabulary(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "query", value: `"https://h.invalid/p?pwd=xyz&b=1"`, path: "", framed: true, expected: `"https://h.invalid/p?pwd=<redacted>&b=1"`},
		{name: "key", value: `{"db_pin": "1234", "x": "1"}`, path: "", framed: true, expected: `{"db_pin": "<redacted>", "x": "1"}`},
		{name: "prose", value: `"login passcode=9876 ok"`, path: "", framed: false, expected: `"login passcode=<redacted>"`},
		{name: "camel", value: `{"dbPass": "v"}`, path: "", framed: true, expected: `{"dbPass": "<redacted>"}`},
	})
}

// Rule group 5: a quoted credential name's value ends by the quoted-name ruling: a string at its closing quote, a scalar before a member boundary, anything else at its true end.
func TestPairRuleJSONQuotedNames(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "a", value: `"r {\"password\": \"abc def\", \"x\": 1}"`, path: "", framed: true, expected: `"r {\"password\": \"<redacted>\", \"x\": 1}"`},
		{name: "a-escaped", value: `"r {\\\"password\\\": \\\"abc def\\\", \\\"x\\\": 1}"`, path: "", framed: true, expected: `"r {\\\"password\\\": \\\"<redacted>\\\", \\\"x\\\": 1}"`},
		{name: "b", value: `"r {\"password\": 12345, \"x\": 1}"`, path: "", framed: true, expected: `"r {\"password\": \"<redacted>\", \"x\": 1}"`},
		{name: "c", value: `"r {\"password\": {\"a\": 1}, \"x\": 1}"`, path: "", framed: true, expected: `"r {\"password\": \"<redacted>\""`},
		{name: "c-prose", value: `"r {\"password\": abc def, \"x\": 1}"`, path: "", framed: true, expected: `"r {\"password\": \"<redacted>\""`},
	})
}

// Rule group 6: map keys go through the export text rules; keys that collide after scrubbing keep one key whose value is the placeholder.
func TestPairRuleMapKeys(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "keys", value: `{"see password=abc": "v", "see password=xyz": "w"}`, path: "", framed: true, expected: `{"see password=<redacted>": "<redacted>"}`},
		{name: "key-url", value: `{"https://h.invalid/?api_key=abc": "v"}`, path: "", framed: true, expected: `{"https://h.invalid/?api_key=<redacted>": "<redacted>"}`},
	})
}

// Rule group 7: a path, key or pair name of more than limits.max_depth components exports the whole value as the placeholder.
func TestPairRuleNameDepth(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "path", value: `{"a": "x"}`, path: "p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p.p", framed: true, expected: `"<redacted>"`},
		{name: "key", value: `{"k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k.k": "x"}`, path: "", framed: true, expected: `"<redacted>"`},
		{name: "name", value: `"x n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n.n=v"`, path: "", framed: false, expected: `"<redacted>"`},
	})
}

// Rule group 8: a name past its window, or after a '?' holding more than eight '?', is undecided and its pair is replaced.
func TestPairRuleBoundedNames(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "name", value: `"xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=value"`, path: "", framed: false, expected: `"xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=<redacted>"`},
		{name: "question", value: `"https://h.invalid/p?q=??????????a=b"`, path: "", framed: true, expected: `"https://h.invalid/p?q=??????????a=<redacted>"`},
		{name: "quoted", value: `"\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\": \"v\""`, path: "", framed: false, expected: `"\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\": \"<redacted>\""`},
	})
}

// Rule group 1: a structured string is re-dumped as the shared reference re-dumps it (compact, each object's members in their
// original order, non-ASCII characters as they are, the reference's escapes and number spellings); the pair rule reads its leaves.
func TestPairRuleStructuredRedump(t *testing.T) {
	runPairRuleCases(t, []pairRuleCase{
		{name: "member-order-and-numbers", value: "\"{\\\"z\\\": \\\"password=abc def\\\", \\\"a\\\": 1.0, \\\"b\\\": [1e21, 1.5e-07, -0, 12345678901234567890, 2.50]}\"", framed: true, expected: "\"{\\\"z\\\":\\\"password=<redacted>\\\",\\\"a\\\":1.0,\\\"b\\\":[1e+21,1.5e-07,0,12345678901234567890,2.5]}\""},
		{name: "escapes-and-non-ascii", value: "\"{\\\"m\\\": \\\"keep\\\\u2028line\\\\u0001\\\\b\\\\f\\\\u00e9 <&>\\\", \\\"z\\\": \\\"token=abc\\\"}\"", framed: true, expected: "\"{\\\"m\\\":\\\"keep\u2028line\\\\u0001\\\\b\\\\f\u00e9 <&>\\\",\\\"z\\\":\\\"token=<redacted>\\\"}\""},
	})
}

// A query value with an invalid UTF-8 byte before a second '?' and a credential pair is cut at the right byte.
func TestPairRuleSecondQuestionInvalidUTF8(t *testing.T) {
	textRuleOn(t)
	for _, value := range []string{"http://a/b?x=\xff?token=", "http://a/b?x=\xff\xfe?token=abc&y=1", "https://a/#x=\xff?pwd=abc"} {
		got, _ := PrivacyValueWithMasker(map[string]any{"k": value}, "", nil, nil).(map[string]any)
		text, _ := got["k"].(string)
		if !strings.Contains(text, CredentialRedacted) || strings.Contains(text, "abc") {
			t.Fatalf("%q -> %q", value, text)
		}
	}
}

// A JSON value followed by more text is no structured string (json.loads rejects it): the text is prose and goes through the
// pair rule.
func TestPairRuleJSONValueFollowedByText(t *testing.T) {
	var cases []pairRuleCase
	for _, framed := range []bool{true, false} {
		cases = append(cases,
			pairRuleCase{name: "empty object then pair", value: `"{} password=TAILV tail"`, expected: `"{} password=<redacted>"`, framed: framed},
			pairRuleCase{name: "array then colon pair", value: `"[1] token: TAILV"`, expected: `"[1] token: <redacted>"`, framed: framed},
			pairRuleCase{name: "object then prose pair", value: `"{\"a\":1} trailing password=TAILV"`, expected: `"{\"a\":1} trailing password=<redacted>"`, framed: framed},
			pairRuleCase{name: "string member then pair", value: `"{\"a\":\"x\"} password=TAILV"`, expected: `"{\"a\":\"x\"} password=<redacted>"`, framed: framed},
			pairRuleCase{name: "object then name with colon", value: `"{}api_keydata:TAILVTAILV"`, expected: `"{}api_keydata:<redacted>"`, framed: framed},
		)
	}
	runPairRuleCases(t, cases)
}

// The value shapes read whitespace as str.isspace does (U+001C-U+001F, U+0085, U+00A0, U+2028 included) and, under the i flag,
// the case variants re.I matches (U+017F, U+0130, U+0131, U+212A).
func TestPairRuleValueShapesUnicode(t *testing.T) {
	var cases []pairRuleCase
	for _, framed := range []bool{true, false} {
		cases = append(cases,
			pairRuleCase{name: "no-break space after the scheme", value: `"Bearer\u00a0abcdefghTAILV"`, expected: `"<redacted>"`, framed: framed},
			pairRuleCase{name: "line separator after the scheme", value: `"x Bearer\u2028abcdefghTAILV y"`, expected: `"x <redacted> y"`, framed: framed},
			pairRuleCase{name: "file separator in the gap", value: `"-Bearer \u001cQUJDtokenTAILV"`, expected: `"-<redacted>"`, framed: framed},
			pairRuleCase{name: "kelvin sign and dotless i in the token", value: `"Bearer \u212a\u0131tokenTAILXQUJD"`, expected: `"<redacted>"`, framed: framed},
			pairRuleCase{name: "dotted capital I ends the token", value: `"Bearer xxxxxxxx\u0130\u00e9\u00e9\u00e9"`, expected: `"<redacted>\u00e9\u00e9\u00e9"`, framed: framed},
			pairRuleCase{name: "long s in the scheme", value: `"Ba\u017fic abcdefgh12345678"`, expected: `"<redacted>"`, framed: framed},
			pairRuleCase{name: "upper case scheme and file separator", value: `"BEARER\u001cabcdefghTAILV"`, expected: `"<redacted>"`, framed: framed},
			pairRuleCase{name: "next line after the scheme", value: `"note Bearer\u0085abcdefghTAILV"`, expected: `"note <redacted>"`, framed: framed},
		)
	}
	runPairRuleCases(t, cases)
}

// Word boundaries in the value shapes are Python 3 re's (Unicode \w), not RE2's ASCII \b, and no data URI starts after a
// character the reference's [A-Za-z0-9+.\-_:] matches under re.I (long s, dotless i).
func TestPairRuleValueShapesUnicodeWordBoundary(t *testing.T) {
	var cases []pairRuleCase
	for _, framed := range []bool{true, false} {
		cases = append(cases,
			pairRuleCase{name: "CJK letter before the scheme", value: `"日本Bearer abcdefghTAILV"`, expected: `"日本Bearer abcdefghTAILV"`, framed: framed},
			pairRuleCase{name: "CJK letter before the scheme then a key block", value: `"x 日本bearer -----BEGIN PRIVATE KEY-----TAILV"`, expected: `"x 日本bearer <redacted>"`, framed: framed},
			pairRuleCase{name: "accented letter before a token", value: `"éeyJaaaaaaaa.aaaaaaaa.aaaaaaaa"`, expected: `"éeyJaaaaaaaa.aaaaaaaa.aaaaaaaa"`, framed: framed},
			pairRuleCase{name: "accented letter after an access key", value: `"AKIAABCDEFGHIJKLMNOPé"`, expected: `"AKIAABCDEFGHIJKLMNOPé"`, framed: framed},
			pairRuleCase{name: "combining mark before a provider key", value: `"́sk-abcdefghijklmnopqrstTAILV"`, expected: `"́<redacted>"`, framed: framed},
			pairRuleCase{name: "long s before data", value: `"ſdata:image/png;base64,QUJD -----BEGIN PRIVATE KEY-----TAILV"`, expected: `"ſdata:image/png;base64,QUJD <redacted>"`, framed: framed},
			pairRuleCase{name: "dotless i before data", value: `"ıdata:,x password=TAILV"`, expected: `"ıdata:,x password=<redacted>"`, framed: framed},
		)
	}
	runPairRuleCases(t, cases)
}

// Known secrets are replaced longest first, before value shapes and the pair rule; once the pair rule has run, each run of
// overlapping registered-secret occurrences is ONE placeholder, so no character of an overlapping secret is left. A run that a
// pair rule replacement holds whole stays inside that replacement.
func TestPairRuleOverlappingKnownSecretsOneRun(t *testing.T) {
	overlapping := []string{"SECRETAAAABBBB", "AAAABBBBCCCC"}
	var cases []pairRuleCase
	for _, framed := range []bool{true, false} {
		cases = append(cases,
			pairRuleCase{name: "prose before a pair", value: `"note SECRETAAAABBBBCCCC password=TAILV"`, expected: `"note <redacted> password=<redacted>"`, framed: framed, secrets: overlapping},
			pairRuleCase{name: "after a credential name", value: `"token SECRETAAAABBBBCCCC tail"`, expected: `"token <redacted> tail"`, framed: framed, secrets: overlapping},
			pairRuleCase{name: "whole URL", value: `"https://h.invalid/x?a=SECRETAAAABBBBCCCC&token=TAILV"`, expected: `"https://h.invalid/x?a=<redacted>&token=<redacted>"`, framed: framed, secrets: overlapping},
			pairRuleCase{name: "credential pair value", value: `"api_key=AAAABBBBCCCCSECRET more"`, expected: `"api_key=<redacted>"`, framed: framed, secrets: []string{"AAAABBBBCCCC", "BBBBCCCCSECRET"}},
		)
	}
	runPairRuleCases(t, cases)
}

// The private key shape runs to its END line or to the end of the text, where Python's $ also holds before a final newline: the
// newline stays.
func TestPairRuleKeyBlockEndsBeforeFinalNewline(t *testing.T) {
	var cases []pairRuleCase
	for _, framed := range []bool{true, false} {
		cases = append(cases,
			pairRuleCase{name: "open block then final newline", value: `"x -----BEGIN PRIVATE KEY-----TAILV\n"`, expected: `"x <redacted>\n"`, framed: framed},
			pairRuleCase{name: "closed block then final newline", value: `"-----BEGIN PRIVATE KEY-----\nTAILV\n-----END PRIVATE KEY-----\n"`, expected: `"<redacted>\n"`, framed: framed},
		)
	}
	runPairRuleCases(t, cases)
}

// The JSON unicode escapes of '=' and ':' in each hex case, built from one backslash so that no escape is written in the source.
const (
	testBackslash  = "\\"
	testEscEquals  = testBackslash + "u003d"
	testEscEQUALS  = testBackslash + "u003D"
	testEscColon   = testBackslash + "u003a"
	testEscCOLON   = testBackslash + "u003A"
	testEscapedQut = testBackslash + `"`
)

const escapedRowPrefix = "pair-rule-escaped-sep-"

// Read the authored rows rather than keeping a second set of language overrides here.
func escapedSeparatorRows(t *testing.T) map[string]privacyFixture {
	t.Helper()
	rows := make(map[string]privacyFixture)
	for _, f := range readPrivacyFixtures(t) {
		if label, ok := strings.CutPrefix(f.Name, escapedRowPrefix); ok {
			rows[label] = f
		}
	}
	if len(rows) != 30 {
		t.Fatalf("want 15 prose/json pairs; got %d cases (regenerate and sync the bundle)", len(rows))
	}
	return rows
}

func TestPairRuleEscapedSeparator(t *testing.T) {
	var cases []pairRuleCase
	for label, f := range escapedSeparatorRows(t) {
		control := strings.HasPrefix(label, "control-")
		if control != reflect.DeepEqual(f.Input.Value, f.Expected) || !control && strings.Contains(dump(f.Expected), "TAIL") {
			t.Fatalf("%s is not authored as a control or a redaction", f.Name)
		}
		cases = append(cases, pairRuleCase{name: f.Name, value: dump(f.Input.Value), expected: dump(f.goExpected()), path: f.Input.Path, framed: f.Input.Site != "free_text_urls"})
	}
	runPairRuleCases(t, cases)
}

// Pin the bytes before and after emit independently of the fixture overrides.
// In a document only the piece tail disappears, not the enclosing JSON syntax.
func TestPairRuleEscapedSeparatorBaseFloor(t *testing.T) {
	textRuleOn(t)
	rows := escapedSeparatorRows(t)
	q, r := testEscapedQut, CredentialRedacted
	equals := "cfg " + q + "password=" + r
	colon := "log " + q + "note token:" + r
	name := "log " + q + "password" + q + testEscEquals
	fragment := "x " + q + "pre " + q + " token=" + r
	doc := `{"m":"cfg ` + strings.Repeat(testBackslash, 3) + `"password=` + r
	const tail = `" TAILV`
	for _, c := range []struct{ label, base, clean string }{
		{"quoted-equals", equals + tail, equals},
		{"quoted-equals-upper", equals + tail, equals},
		{"quoted-colon", colon + tail, colon},
		{"quoted-colon-upper", colon + tail, colon},
		{"quoted-name", name + "TAILV then more", name + r},
		{"fragment", fragment + q + `TAILV end"`, fragment},
		{"json-in-json", doc + q + ` TAILV"}`, doc + `"}`},
	} {
		t.Run(c.label, func(t *testing.T) {
			for _, site := range []string{"prose", "json"} {
				t.Run(site, func(t *testing.T) {
					f, ok := rows[c.label+"-"+site]
					if !ok {
						t.Fatal("missing fixture")
					}
					var base, want any = c.base, c.clean
					if site == "json" {
						base, want = map[string]any{"message": c.base}, map[string]any{"message": c.clean}
					}
					if override, ok := f.ExpectedByLanguage["go"]; !ok || !reflect.DeepEqual(override, want) {
						t.Errorf("Go fixture expectation: got %s; want %s", dump(override), dump(want))
					}
					framed := f.Input.Site != "free_text_urls"
					if got := privacyWalk(f.Input.Value, f.Input.Path, nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed); !reflect.DeepEqual(got, base) {
						t.Errorf("before emit: got %s; BASE %s", dump(got), dump(base))
					}
					got := privacyExportWalk(f.Input.Value, f.Input.Path, nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed)
					if !reflect.DeepEqual(got, want) {
						t.Errorf("after emit: got %s; want %s", dump(got), dump(want))
					}
				})
			}
		})
	}
}

// Reconcile the decoded piece at emit, not by walking the document a second
// time: keep the next pair, non-credential names, JSON keys and number spellings.
func TestEmitDecodedPieceBoundaries(t *testing.T) {
	textRuleOn(t)
	const r = CredentialRedacted
	control := `log "model=` + r + `" outside`
	const member = `"token=<redacted>\" key"`
	doc := `[{"n":NaN,"big":1e999,` + member + `:"token:` + r
	for _, c := range []struct{ base, want string }{
		{control, control},
		{`log "token=` + r + `" tail, model=keep`, `log "token=` + r + `, model=keep`},
		{doc + `\" tail"}]`, doc + `"}]`},
	} {
		if got := ExportString(c.base); got != c.want {
			t.Errorf("emit(%q) = %q; want %q", c.base, got, c.want)
		}
	}
}

// A captured fragment passes through both BASE walks before emit. In
// particular the capture step must not change which quotes the second
// decoder pairs up. Check the value on the outgoing side of both walks.
func TestPrivacyEscapedSeparatorTwoPasses(t *testing.T) {
	textRuleOn(t)
	type twoPassCase struct{ name, in string }
	cases := []twoPassCase{
		{
			"rf cut json, value after the escaped quote",
			`{"note": "cfg \" token` + testBackslash + testEscEquals + testEscapedQut + `SECRETVALUE` + testEscapedQut + ` end`,
		},
		{
			"rf cut json, name right after the escaped quote",
			`{"cmd": "run \"token` + testBackslash + testEscEquals + testEscapedQut + `SECRETVALUE end`,
		},
		{
			"cut json, value after the escaped quote",
			`{"note": "cfg \" token` + testEscEquals + testEscapedQut + `SECRETVALUE\" end`,
		},
		{
			"cut json, name right after the escaped quote",
			`{"cmd": "run \"token` + testEscEquals + testEscapedQut + `SECRETVALUE end`,
		},
	}
	for label, row := range escapedSeparatorRows(t) {
		if name, ok := strings.CutSuffix(label, "-prose"); ok && !strings.HasPrefix(name, "control-") {
			cases = append(cases, twoPassCase{name, row.Input.Value.(string)})
		}
	}
	for _, c := range cases {
		check := func(t *testing.T, outgoing string) {
			t.Helper()
			got := ExportString(outgoing)
			if strings.Contains(got, "SECRETVALUE") || strings.Contains(got, "TAIL") {
				t.Fatalf("wire export exposes a fragment: %q", got)
			}
			if again := ExportString(PrivacyAttributeStringWithMasker("note", got, nil)); again != got {
				t.Fatalf("another export changed the wire output: %q -> %q", got, again)
			}
		}
		t.Run(c.name+"/attribute", func(t *testing.T) {
			first := PrivacyAttributeString("note", c.in, nil)
			check(t, PrivacyAttributeStringWithMasker("note", first, nil))
		})
		t.Run(c.name+"/attributes", func(t *testing.T) {
			first := PrivacyValue(map[string]any{"note": c.in}, "", nil, nil).(map[string]any)["note"].(string)
			second := PrivacyValueWithMasker(map[string]any{"note": first}, "", nil, nil).(map[string]any)["note"].(string)
			check(t, second)
		})
	}
}

// The escaped separator is a run of one or more backslashes, u and 003d, 003D, 003a or 003A; its width covers the run.
func TestEscapedSeparatorWidth(t *testing.T) {
	for _, c := range []struct {
		text      string
		at, width int
	}{
		{"a" + testEscEquals + "b", 1, 6},
		{"a" + testEscEQUALS + "b", 1, 6},
		{"a" + testEscColon + "b", 1, 6},
		{"a" + testEscCOLON + "b", 1, 6},
		{"a" + testBackslash + testEscEquals, 1, 7},
		{"a" + testBackslash + testBackslash + testEscEquals, 1, 8},
		{"a" + testEscEquals, 0, 0},
		{"a" + testBackslash + "u003b", 1, 0},
		{"a" + testBackslash + "U003d", 1, 0},
		{"a" + testBackslash + "u003", 1, 0},
		{"a" + testBackslash + "u0030", 1, 0},
		{"u003d", 0, 0},
	} {
		if got := escapedSeparatorWidth([]rune(c.text), c.at); got != c.width {
			t.Errorf("%q at %d: got %d; want %d", c.text, c.at, got, c.width)
		}
	}
}

// A sweep that swallows a quote must not change the piece decoder's pairing:
// it runs only after the decoder has hidden the escaped URL's user information.
func TestPrivacyEscapedSeparatorAfterPieceDecoder(t *testing.T) {
	textRuleOn(t)
	in := `"a token` + testEscEquals + ` abc", b=1, "https:\/\/u:PWVALUE@h.invalid"`
	for _, framed := range []bool{true, false} {
		base := privacyWalk(in, "", nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed).(string)
		if strings.Contains(base, "PWVALUE") {
			t.Fatalf("framed %v: base walk exports the user information: %q", framed, base)
		}
		got := privacyExportWalk(in, "", nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed).(string)
		if strings.Contains(got, "PWVALUE") || strings.Contains(got, "abc") {
			t.Fatalf("framed %v: exports a value the base walk hides: %q", framed, got)
		}
		if got != ExportString(base) {
			t.Fatalf("framed %v: did not emit the decoder's result", framed)
		}
	}
}

// When no leaf changes during the base pass, the raw JSON preserves both the word boundary after the AWS key ID
// and the spelling of a registered secret that spans two members. After those matches, the sweep hides the escaped
// pair's value within its JSON string. The result is valid JSON and a second pass leaves it unchanged.
func TestPrivacyEscapedSeparatorAfterSecretsAndShapes(t *testing.T) {
	textRuleOn(t)
	escaped := testBackslash + testBackslash + "u003d"
	secret := `SEC12345", "y": "RET67890`
	for _, c := range []struct {
		name, in string
		secrets  []string
		hidden   []string
	}{
		{
			"aws key id next to a backslash",
			`{"a": "AKIAIOSFODNN7EXAMPLE` + testBackslash + `u00e9", "b": "log password` + escaped + `TAILV"}`,
			nil,
			[]string{"AKIAIOSFODNN7EXAMPLE", "TAILV"},
		},
		{
			"secret across two members",
			`{"b": "log password` + escaped + `X", "x": "SEC12345", "y": "RET67890"}`,
			[]string{secret},
			[]string{"SEC12345", "RET67890", escaped + "X"},
		},
	} {
		t.Run(c.name, func(t *testing.T) {
			first := ExportString(PrivacyAttributeString("note", c.in, c.secrets))
			for _, part := range c.hidden {
				if strings.Contains(first, part) {
					t.Fatalf("exports %q: %q", part, first)
				}
			}
			if !json.Valid([]byte(first)) {
				t.Fatalf("not valid JSON: %q", first)
			}
			if second := ExportString(PrivacyAttributeString("note", first, c.secrets)); second != first {
				t.Fatalf("second pass changed the text: %q -> %q", first, second)
			}
		})
	}
}

// When no BASE leaf changes, keep the raw document spelling; sweep its
// strings at emit rather than triggering a JSON re-dump during the walk.
func TestPrivacyEscapedSeparatorInnerLeaf(t *testing.T) {
	textRuleOn(t)
	escaped := testBackslash + testBackslash + "u003d"
	spaced := `{"b": "log password` + escaped + `X", "n": "keep"}`
	for _, framed := range []bool{true, false} {
		want := `{"b": "log password` + escaped + CredentialRedacted + `", "n": "keep"}`
		got := privacyExportWalk(spaced, "", nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed).(string)
		if got != want {
			t.Fatalf("framed %v: got %q; want %q", framed, got, want)
		}
		if again := privacyExportWalk(got, "", nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed).(string); again != got {
			t.Fatalf("framed %v: not idempotent: %q -> %q", framed, got, again)
		}
	}
}

// The sweep has no stop at the placeholder. A value after an escaped separator that starts with or runs
// into the placeholder (from a known secret or a value shape) is replaced to its end, the placeholder with it, as the reference
// does. An omission marker is never written over or split: a value that starts at one writes nothing, and one that reaches one
// stops right before it.
func TestEscapedPairsPlaceholderAndMarkers(t *testing.T) {
	textRuleOn(t)
	r := CredentialRedacted
	marker := "<omitted: 12 base64 chars>"
	for _, c := range []struct{ in, want string }{
		{"log password" + testEscEquals + r + " tail", "log password" + testEscEquals + r},
		{"log password" + testEscEquals + r, "log password" + testEscEquals + r},
		{"log password" + testEscEquals + " " + r + " SECRETTAIL more", "log password" + testEscEquals + " " + r},
		{"password" + testEscEquals + " " + marker, "password" + testEscEquals + " " + marker},
		{"password" + testEscEquals + " abc " + marker + " tail", "password" + testEscEquals + " " + r + marker + " tail"},
	} {
		got := escapedPairs(c.in, false)
		if got != c.want {
			t.Errorf("escapedPairs(%q) = %q; want %q", c.in, got, c.want)
		}
		if again := escapedPairs(got, false); again != got {
			t.Errorf("not idempotent: %q -> %q", got, again)
		}
	}
	// Through a real export: the sk- value shape writes the placeholder first, then the final sweep reads past it.
	in := "log password" + testEscEquals + " sk-" + strings.Repeat("a", 24) + " SECRETTAIL more"
	want := "log password" + testEscEquals + " " + r
	first := ExportString(PrivacyString(in, nil))
	if first != want {
		t.Fatalf("export: got %q; want %q", first, want)
	}
	if second := ExportString(PrivacyString(first, nil)); second != first {
		t.Fatalf("second pass changed the text: %q -> %q", first, second)
	}
}

// The document sweep: a value stops at the close quote of the JSON string it lies in, an object key is never written, a marker
// that starts a value is kept, and the output is valid JSON with the same keys; a second sweep changes nothing.
func TestEscapedPairsDocument(t *testing.T) {
	textRuleOn(t)
	escaped := testBackslash + testBackslash + "u003d"
	for _, c := range []struct{ name, in, want string }{
		{"member", `{"m":"log password` + escaped + `TAILV","n":"keep"}`, `{"m":"log password` + escaped + CredentialRedacted + `","n":"keep"}`},
		{"key", `{"a":"x","password` + escaped + `K":1}`, `{"a":"x","password` + escaped + `K":1}`},
		{"marker", `{"m":"password` + escaped + `<omitted: 12 base64 chars>"}`, `{"m":"password` + escaped + `<omitted: 12 base64 chars>"}`},
	} {
		got := escapedPairs(c.in, true)
		if got != c.want {
			t.Errorf("%s: got %q; want %q", c.name, got, c.want)
		}
		var in, out map[string]any
		if json.Unmarshal([]byte(got), &out) != nil || json.Unmarshal([]byte(c.in), &in) != nil || len(in) != len(out) {
			t.Errorf("%s: not valid JSON with the same keys: %q", c.name, got)
		}
		for key := range in {
			if _, ok := out[key]; !ok {
				t.Errorf("%s: key %q lost: %q", c.name, key, got)
			}
		}
		if again := escapedPairs(got, true); again != got {
			t.Errorf("%s: not idempotent: %q -> %q", c.name, got, again)
		}
	}
}
