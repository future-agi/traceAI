package wire

import (
	"strings"
	"testing"
	"time"
)

// The rule is linear in the text. Each adversarial text is exported at 1,600,000 characters and at a sixteenth of it: the
// larger export must finish within the stated bound and grow no faster than linearly (sixteen times the input, at most 40 times
// the time plus a fixed allowance), and the credential in it must be replaced.
const ruleTimingBound = 30 * time.Second

// ruleTimingChars is smaller under the race detector, which makes every read several times slower.
func ruleTimingChars() int {
	if raceEnabled {
		return 200_000
	}
	return 1_600_000
}

func TestCredentialRuleLinearTime(t *testing.T) {
	const key = "Xk9q2mZr7tLw84Qa"
	backslash := `\`
	for _, u := range []struct{ name, unit string }{
		{"question marks", "q=" + strings.Repeat("?", 9) + "token=" + key + "&"},
		{"long names", strings.Repeat("n", 127) + "_token=" + key + ";"},
		{"many equals", "token=a=b=c=d=" + key + " "},
		{"flags on the next line", "--token " + backslash + "\n" + key + " "},
		{"quoted names", `"token"=` + key + ` `},
		{"escaped separators", "token" + backslash + "u003d" + key + " "},
		{"backslash runs", "m" + strings.Repeat(backslash, 40) + "u003dx token" + backslash + "u003a" + key + ", a=1, "},
		{"one line of weak pairs", "password: the user, token: abc, pass: x, key: \"v w\", password=" + key + " "},
		{"open quotes", `password=" token=' key: ` + key + ` `},
		{"cookies on one line", "Cookie: theme=dark password=" + key + " "},
		{"authorization on one line", "Authorization: Digest a b password=" + key + " "},
		{"empty values", "password:\n\npassword: |\n  the text\napi_key=" + key + "\n"},
		{"settings on one line", "X=1 password=" + key + ";pwd=the;"},
		{"user information", "http://a:b/x https://u:" + key + "@h/ x://a:b/"},
		{"hosts", "a.b.example.com:80/x?token=" + key + " "},
		{"one long URL", "/a?token=" + key + "&b;c=d#e"},
		{"tags", "<a b='c'><password>" + key + "</password><entry key='x'>"},
		{"quotes in prose", `he said "no" and 'yes', password: "` + key + `", `},
		{"key headers", "-----BEGIN X PRIVATE KEY-----a: b password=" + key + " "},
		{"half a JWT", "eyJ-eyJabcdefgh. password=" + key + " "},
		{"curl", "curl -u password=" + key + " "},
		{"escaped quotes", backslash + `"password` + backslash + `": ` + backslash + `"` + key + backslash + `" `},
	} {
		t.Run(u.name, func(t *testing.T) {
			sized := func(n int) string { return strings.Repeat(u.unit, n/len(u.unit)+1)[:n] }
			export := func(value string) (string, time.Duration) {
				start := time.Now()
				budget := newPrivacyBudget()
				budget.nodes, budget.bytes = 1<<30, 1<<30
				got := privacyWalk(value, "", nil, budget, 0, mediaHint{}, nil, false).(string)
				return got, time.Since(start)
			}
			small, large := ruleTimingChars()/16, ruleTimingChars()
			_, smallTime := export(sized(small))
			got, largeTime := export(sized(large))
			if got == CredentialRedacted {
				t.Fatal("the text was hidden whole: its reads exceed the work limit of the rule")
			}
			if strings.Contains(got, key) {
				t.Fatalf("a credential is left: %q", truncate(got[strings.Index(got, key)-min(60, strings.Index(got, key)):]))
			}
			if largeTime > ruleTimingBound || largeTime > 40*smallTime+time.Second {
				t.Fatalf("not linear: %v for %d characters, %v for %d", smallTime, small, largeTime, large)
			}
			t.Logf("%d chars %v; %d chars %v", small, smallTime, large, largeTime)
		})
	}
}

// A text that needs far more reads than its length allows is hidden whole instead of being read without a bound.
func TestCredentialRuleWorkLimit(t *testing.T) {
	open := strings.Repeat("token: [ password={ ", ruleTimingChars()/20)
	start := time.Now()
	if got := PrivacyString(open, nil); got != CredentialRedacted {
		t.Fatalf("%d open brackets: got %q", len(open)/10, truncate(got))
	}
	if took := time.Since(start); took > ruleTimingBound {
		t.Fatalf("took %v", took)
	}
}
