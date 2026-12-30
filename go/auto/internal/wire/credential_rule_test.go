package wire

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// A text with a long key in it stands in parts, so that the file holds no whole key.
type credentialFixture struct {
	ID              int
	Kind, Key       string
	Value, Expected any
	ValueParts      []string `json:"value_parts"`
	ExpectedParts   []string `json:"expected_parts"`
}

// credentialFixtures reads the shared examples of the credential rule and joins the texts that stand in parts.
func credentialFixtures(t *testing.T) []credentialFixture {
	t.Helper()
	var all []credentialFixture
	for _, line := range strings.Split(strings.TrimSuffix(string(specFile(t, "credential-rule-fixtures.jsonl")), "\n"), "\n") {
		var f credentialFixture
		if err := json.Unmarshal([]byte(line), &f); err != nil {
			t.Fatal(err)
		}
		if f.ValueParts != nil {
			f.Value = strings.Join(f.ValueParts, "")
		}
		if f.ExpectedParts != nil {
			f.Expected = strings.Join(f.ExpectedParts, "")
		}
		all = append(all, f)
	}
	if len(all) < 7000 {
		t.Fatalf("read %d examples", len(all))
	}
	return all
}

func specFile(t *testing.T, name string) []byte {
	t.Helper()
	_, file, _, _ := runtime.Caller(0)
	data, err := os.ReadFile(filepath.Join(filepath.Dir(file), "../../../../spec/auto-instrumentation", name))
	if os.IsNotExist(err) {
		t.Skip("spec checkout unavailable in standalone module")
	}
	if err != nil {
		t.Fatal(err)
	}
	return data
}

// sharedRule is the credential rule alone, without media, known secrets and the member step of the published packages.
func sharedRule(value any, key string) any {
	budget := newPrivacyBudget()
	budget.ruleOnly = true
	if text, ok := value.(string); ok && !publishedName(key) && !budget.newNameHides(text, key, budget.userBeside) {
		return applySourceEdits(text, budget.stringEdits(text, key, nil, -1, mediaHint{}, nil, false))
	}
	return privacyWalk(value, key, nil, budget, 0, mediaHint{}, nil, false)
}

// The shared examples of the credential rule: every SDK reads the same file and gives the same bytes.
func TestCredentialRuleFixtures(t *testing.T) {
	examples, failed := credentialFixtures(t), 0
	for _, f := range examples {
		got := sharedRule(f.Value, f.Key)
		if !reflect.DeepEqual(got, f.Expected) {
			if failed++; failed <= 20 {
				t.Errorf("%d %s %s\n in   %s\n got  %s\n want %s", f.ID, f.Kind, f.Key, dump(f.Value), dump(got), dump(f.Expected))
			}
		}
		if again := sharedRule(got, f.Key); !reflect.DeepEqual(again, got) {
			t.Errorf("%d: a second pass changes %s to %s", f.ID, dump(got), dump(again))
		}
	}
	if failed > 0 {
		t.Errorf("%d of %d examples differ", failed, len(examples))
	}
}

func TestCredentialRuleByteIdentity(t *testing.T) {
	if !bytes.Equal(credentialRuleJSON, specFile(t, "credential-rule.json")) {
		t.Error("credential-rule.json differs from the spec; copy the shared file again")
	}
}

type exportCase struct {
	name, in, want string
	secrets        []string
}

// checkExports exports each text as a value and inside a member, twice: a second export changes nothing.
func checkExports(t *testing.T, cases []exportCase) {
	t.Helper()
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			text := c.in
			var member any = map[string]any{"message": c.in}
			for pass := 1; pass <= 2; pass++ {
				if text = PrivacyString(text, c.secrets); text != c.want {
					t.Fatalf("export %d: got %q; want %q", pass, text, c.want)
				}
				if member = PrivacyValue(member, "", nil, c.secrets); !reflect.DeepEqual(member, map[string]any{"message": c.want}) {
					t.Fatalf("member, export %d: got %s; want %q", pass, dump(member), c.want)
				}
			}
		})
	}
}

// What the whole export adds to the shared rule: the member step of the published packages, known secrets and media, all on the
// original text.
func TestCredentialRuleExports(t *testing.T) {
	const r = CredentialRedacted
	checkExports(t, []exportCase{
		{name: "verdict", in: `{"pass": true, "score": 0.9}`, want: `{"pass": true, "score": 0.9}`},
		{name: "verdict in a text", in: `The judge says {"pass": true, "score": 0.9} for case 3.`, want: `The judge says {"pass": true, "score": 0.9} for case 3.`},
		{name: "verdict in cut JSON", in: `{"pass": true, "reason": "The answer is`, want: `{"pass": true, "reason": "The answer is`},
		{name: "blanks and numbers of a document", in: "{ \"score\" : 1.50,\n  \"api_key\" : \"abc\", \"n\": 1E3 }", want: "{ \"score\" : 1.50,\n  \"api_key\" : \"<redacted>\", \"n\": 1E3 }"},
		{name: "repeated names", in: `{"token":"a","token":"b","x":1}`, want: `{"token":"<redacted>","token":"<redacted>","x":1}`},
		{name: "sentence", in: "Password: choose at least 12 characters. Tokens: 512, max_tokens=64.", want: "Password: choose at least 12 characters. Tokens: 512, max_tokens=64."},
		{name: "setting", in: "DB_PASSWORD=Xk9q2mZr7 npm start", want: "DB_PASSWORD=<redacted> npm start"},
		{name: "member of a published name in a text", in: `result: {"token": "word", "session": "9f3c"} done`, want: `result: {"token": "<redacted>", "session": "<redacted>"} done`},
		{name: "a rest of a hidden value", in: "password=" + r + "tail more", want: "password=" + r + " more"},
		{name: "secret and rule", in: "note SECRETAAAABBBBCCCC password=Xk9q2mZr7", want: "note " + r + " password=" + r, secrets: []string{"SECRETAAAABBBB", "AAAABBBBCCCC"}},
		{name: "secret inside a hidden value", in: "api_key=AAAABBBBCCCCSECRET more", want: "api_key=" + r, secrets: []string{"AAAABBBBCCCC", "BBBBCCCCSECRET"}},
		{name: "secret in a URL", in: "https://h.invalid/x?a=SECRETAAAABBBBCCCC&token=T1", want: "https://h.invalid/x?a=" + r + "&token=" + r, secrets: []string{"SECRETAAAABBBB", "AAAABBBBCCCC"}},
		{name: "secret across two members", in: `{"x": "SEC12345", "y": "RET67890"}`, want: `{"x": "` + r + `"}`, secrets: []string{`SEC12345", "y": "RET67890`}},
		{name: "a URL with a no-break space", in: "https://h.invalid/?token=ab\u00a0cd&x=1", want: "https://h.invalid/?token=" + r + "&x=1"},
		{name: "a single round bracket in cut JSON", in: `{"secret": {"a": one), "b": "two"}, "city": "Pune", "note": "the`, want: `{"secret": "` + r + `", "city": "Pune", "note": "the`},
		{name: "lines of JSON", in: "Log:\n" + `{"path":"/cb?token=abc12345&page=2","cookie":"theme=dark; sid=abc123","n":1.50}` + "\r\n\r\n" + `{"message":"login with password=Xk9q2mZr7","city":"Zürich"}`,
			want: "Log:\n" + `{"path":"/cb?token=` + r + `&page=2","cookie":"` + r + `","n":1.50}` + "\r\n\r\n" + `{"message":"login with password=` + r + `","city":"Zürich"}`},
		{name: "nothing but lines of JSON", in: `{"path":"/cb?token=abc12345","cookie":"theme=dark; sid=abc123"}` + "\n" + `{"message":"fast","rows":[1, 2]}`,
			want: `{"path":"/cb?token=` + r + `","cookie":"` + r + `"}` + "\n" + `{"message":"fast","rows":[1, 2]}`},
		{name: "a data URI beside a credential", in: "see data:image/png;base64,QUJDRA== password=Xk9q2mZr7", want: "see <omitted: 8 base64 chars> password=" + r},
	})
}

// The known shapes read every Unicode blank after the scheme and ask for an ASCII letter, digit or underscore before a key, so
// a key right after an accented letter is found.
func TestCredentialShapesUnicode(t *testing.T) {
	const r = CredentialRedacted
	checkExports(t, []exportCase{
		{name: "no-break space", in: "Bearer\u00a0abcdefghTAILV", want: r},
		{name: "line separator", in: "x Bearer\u2028abcdefghTAILV y", want: "x " + r + " y"},
		{name: "file separator", in: "-Bearer \u001cQUJDtokenTAILV", want: "-" + r},
		{name: "next line", in: "note BEARER\u0085abcdefghTAILV", want: "note " + r},
		{name: "after a CJK letter", in: "\u65e5\u672cBearer abcdefghTAILV", want: "\u65e5\u672c" + r},
		{name: "after an accented letter", in: "\u00e9eyJaaaaaaaa.aaaaaaaa.aaaaaaaa", want: "\u00e9" + r},
		{name: "before an accented letter", in: "AKIA" + strings.Repeat("B", 16) + "\u00e9", want: r + "\u00e9"},
		{name: "after a letter", in: "xAKIA" + strings.Repeat("B", 16), want: "xAKIA" + strings.Repeat("B", 16)},
	})
}

// A value under "pass" is learned as a secret of the whole process only when it looks like one.
func TestCredentialRuleLearnedValues(t *testing.T) {
	for _, c := range []struct {
		name, value string
		learned     bool
	}{
		{"pass", "The answer is right.", false},
		{"pass", "true", false},
		{"db_pass", "Xk9q2mZr7", true},
		{"password", "a plain sentence", true},
		{"X-Api-Key", "word", true},
		{"X-Request-Id", "Xk9q2mZr7", false},
	} {
		if got := HeaderCredentialValues(c.name, []string{c.value}); len(got) > 0 != c.learned {
			t.Errorf("%s: %q learned %v; want %v", c.name, c.value, got, c.learned)
		}
	}
	if got := querySecrets("https://h.invalid/?pass=yes&token=a1&db_pass=Xk9q2mZr7&user=bob&page=2"); !reflect.DeepEqual(got, []string{"a1", "Xk9q2mZr7"}) {
		t.Errorf("query values learned: %q", got)
	}
}

// Typed values follow the same names as JSON text: a new name such as pass hides a value that looks like a password, never a
// verdict; a user name beside it says whose it is.
func TestCredentialRuleTypedValues(t *testing.T) {
	const r = CredentialRedacted
	in := map[string]any{
		"verdict": map[string]any{"pass": true, "score": 0.9, "reason": "ok"},
		"login":   map[string]any{"user": "bob", "pass": "sunflowers", "pin": 4821},
		"map":     map[string]any{"pin": 4821, "pass": "The test passed."},
		"db_pass": "Xk9q2mZr7", "token": true, "api_key": []any{"a", "b"},
	}
	want := map[string]any{
		"verdict": map[string]any{"pass": true, "score": 0.9, "reason": "ok"},
		"login":   map[string]any{"user": "bob", "pass": r, "pin": r},
		"map":     map[string]any{"pin": 4821, "pass": "The test passed."},
		"db_pass": r, "token": r, "api_key": r,
	}
	if got := PrivacyValue(in, "", nil, nil); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %s; want %s", dump(got), dump(want))
	}
}

// maybeCredential is a quick look that may only say no to a name that no rule knows.
func TestMaybeCredentialKnowsEveryWord(t *testing.T) {
	var words []string
	for _, pattern := range privacyRules.Credentials.Patterns {
		words = append(words, pattern.Contains)
	}
	for _, set := range []wordSet{credentialWords.newWords, credentialWords.gluedPass, credentialWords.clear, credentialWords.authNames, credentialWords.cookieNames} {
		for word := range set {
			words = append(words, word)
		}
	}
	for _, word := range words {
		for _, name := range []string{word, "x_" + word, strings.ToUpper(word) + "_PROD", word[:2] + "-" + word[2:], "a.b." + word + "s"} {
			if !maybeCredential(name) {
				t.Errorf("%q is not looked at", name)
			}
		}
	}
	for _, name := range []string{"model", "temperature", "content", "a", ""} {
		if maybeCredential(name) || publishedName(name) || newName(name) {
			t.Errorf("%q is taken for a credential name", name)
		}
	}
}

// The shapes of the shared catalog are written by hand in credential_shapes.go. Whatever a catalog shape finds in the shared
// examples is found by hand too, so a shape added to the catalog fails here until it is written.
func TestCredentialShapesCoverTheCatalog(t *testing.T) {
	examples := credentialFixtures(t)
	found := make([]int, len(privacyRules.Credentials.Shapes))
	for i, shape := range privacyRules.Credentials.Shapes {
		flags := ""
		if shape.Flags != "" {
			flags = "(?" + shape.Flags + ")"
		}
		catalog := regexp.MustCompile(flags + shape.Regex)
		for _, f := range examples {
			line := dump(f.Value)
			matches := catalog.FindAllStringIndex(line, -1)
			if len(matches) == 0 {
				continue
			}
			hidden := make([]bool, len(line)+1)
			shapeEdits(line, func(start, end int) {
				for k := start; k < end; k++ {
					hidden[k] = true
				}
			})
			for _, m := range matches {
				if found[i]++; !hidden[m[0]] || !hidden[m[1]-1] {
					t.Errorf("catalog shape %s: not found in %q", shape.Regex, line[m[0]:m[1]])
				}
			}
		}
		if found[i] == 0 {
			t.Errorf("no example holds the catalog shape %s", shape.Regex)
		}
	}
}
