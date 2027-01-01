package wire

import (
	"strings"
	"testing"
)

func pairRuleString(s string) string {
	return PrivacyPairRuleString("error.message", s, func(s string) string { return s }, nil)
}

// The pair rule as a parameter of one walk: it reads one text whatever the text rule says, and leaves the switch alone.
func TestPrivacyPairRuleString(t *testing.T) {
	if textRule.Load() {
		t.Fatal("the text rule is on")
	}
	for _, c := range [][2]string{
		{"login failed for User(name=ann, password=venikif64)", "login failed for User(name=ann, password=<redacted>"},
		{"connect postgres://app:venikif64@db.example.com/app failed", "connect postgres://<redacted>@db.example.com/app failed"},
		{"db_pass=venikif64, host=db", "db_pass=<redacted>, host=db"},
		{"tool --token venikif64 --verbose", "tool --token <redacted> --verbose"},
		{"password" + testEscEquals + "venikif64", "password" + testEscEquals + "<redacted>"},
		{`{"message": "password=venikif64", "pwd": "venikif64", "n": 1.0}`, `{"message":"password=<redacted>","pwd":"<redacted>","n":1.0}`},
		{`{"a": "{\"pin\": \"venikif64\"}"}`, `{"a":"{\"pin\":\"<redacted>\"}"}`},
		{"x " + strings.Repeat("n.", 40) + "n=venikif64", CredentialRedacted},
		{`{"message": "Try again.", "code": 7}`, `{"message": "Try again.", "code": 7}`},
		{"Your token has expired, please sign in again.", "Your token has expired, please sign in again."},
		{"The password must have 12 characters.", "The password must have 12 characters."},
		{"https://docs.example.com/p?pin=venikif64&view=list#top", "https://docs.example.com/p?pin=<redacted>&view=list#top"},
		{"https://docs.example.com/r/pass=venikif64/view", "https://docs.example.com/r/pass=<redacted>/view"},
		{"max_tokens=4096 is above the limit", "max_tokens=4096 is above the limit"},
		{"", ""},
	} {
		got := pairRuleString(c[0])
		if got != c[1] {
			t.Errorf("%q:\n got %q\nwant %q", c[0], got, c[1])
		}
		if again := pairRuleString(got); again != got {
			t.Errorf("a second read changed %q to %q", got, again)
		}
	}
	const secret = `ab/cd password=ef`
	got := PrivacyPairRuleString("error.message", "value ab/cd password=ef refused", func(s string) string { return strings.ReplaceAll(s, secret, CredentialRedacted) }, nil, secret)
	if strings.Contains(got, "ab/cd") || strings.Contains(got, "ef") && strings.Contains(got, "=ef") {
		t.Errorf("registered secret: %q", got)
	}
	if textRule.Load() {
		t.Fatal("the text rule was turned on")
	}
}

// The parameter gives what the shared pair-rule fixtures expect of a text. One fixture has a pair directly behind a data URI,
// which goes with it here (see dataURIEnd).
func TestPrivacyPairRuleStringReadsTheSharedFixtures(t *testing.T) {
	read := 0
	for _, f := range readPrivacyFixtures(t) {
		value, text := f.Input.Value.(string)
		want, expected := f.goExpected().(string)
		if !text || !expected || !strings.HasPrefix(f.Name, "pair-rule-") || f.Input.Site != "free_text_urls" || f.Input.Path != "" || len(f.Input.Secrets) > 0 {
			continue
		}
		read++
		if f.Name == "pair-rule-1e-k4-pair-line-prose" {
			want = "log <omitted: 19 base64 chars>"
		}
		if got := pairRuleString(value); got != want {
			t.Errorf("%s: %q; want %q", f.Name, got, want)
		}
	}
	if read < 300 {
		t.Fatalf("only %d fixtures read", read)
	}
}
