package wire

import (
	"strings"
	"testing"
	"time"
)

// Rule group 9: the pair rule is linear on the hot path. Each adversarial input (many '?', '=', long names, flags and quoted
// names) is exported at 100,000 and at 1,600,000 characters. The larger export must finish within the stated bound and grow no
// faster than linearly (sixteen times the input, at most 40 times the time plus a fixed allowance), and every input must have
// its credential pairs replaced.
const (
	pairRuleTimingChars = 1_600_000
	pairRuleTimingBound = 30 * time.Second
)

// Measure the value readers' allowed ranges, not elapsed time. On these
// inputs an unbounded reader would get the whole remaining suffix at each
// call. Assert the bound before calling it, so a regression fails promptly.
func TestSweepScanBounds(t *testing.T) {
	textRuleOn(t)
	const copies = 16_000
	prefix := "token" + testEscEquals
	doc := "token" + testBackslash + testEscEquals
	for _, tc := range []struct {
		name, text, want string
		document         bool
		calls, window    int
	}{
		{"marker", strings.Repeat(prefix+"<omitted ", copies), strings.Repeat(prefix+"<omitted ", copies), false, 0, 0},
		{"marker after value", strings.Repeat(prefix+"X<omitted ", copies), strings.Repeat(prefix+CredentialRedacted+"<omitted ", copies), false, copies, 1},
		{"document marker", `{"m":"` + strings.Repeat(doc+"<omitted ", copies) + `"}`, `{"m":"` + strings.Repeat(doc+"<omitted ", copies) + `"}`, true, 0, 0},
		{"short JSON strings", `[` + strings.Repeat(`"`+doc+`x",`, copies) + `0]`, `[` + strings.Repeat(`"`+doc+CredentialRedacted+`",`, copies) + `0]`, true, copies, 1},
		{"decoded pieces", `[` + strings.Repeat(`"token=<redacted>\"x",`, copies) + `0]`, `[` + strings.Repeat(`"token=<redacted>",`, copies) + `0]`, true, copies, len(CredentialRedacted) + 3},
	} {
		t.Run(tc.name, func(t *testing.T) {
			p := newPairScan(tc.text, nil)
			calls := 0
			got := p.sweep(tc.document, true, func(start int, header bool) int {
				calls++
				if calls > tc.calls || p.limit != start+tc.window {
					t.Fatalf("reader %d given [%d,%d)", calls, start, p.limit)
				}
				return p.sweepValueEnd(start, header)
			})
			if calls != tc.calls || got != tc.want {
				t.Fatalf("wrong output or reader count: got %d calls; want %d", calls, tc.calls)
			}
		})
	}
}

func TestPairRuleLinearTime(t *testing.T) {
	textRuleOn(t)
	units := []struct{ name, unit string }{
		{"question-marks", "q=" + strings.Repeat("?", 9) + "token=v&"},
		{"long-names", strings.Repeat("n", 127) + "_token=v;"},
		{"many-equals", "token=a=b=c=d=e "},
		{"flags-next-line", "--token\nv "},
		{"word-separators", "--token a=b:c%3Dd "},
		{"quoted-equals", `"token"=v `},
		{"encoded-escapes", "--token\n" + strings.Repeat("%41", 40) + "=v "},
		// A JSON-escaped '=' (one backslash, then u003d) read only by the final emit.
		{"escaped-equals", "token" + "\\" + "u003d" + "v "},
		// A long backslash run before an escaped '=' after a one-letter name (no pair), then a pair whose value ends at ", a=1".
		{"escaped-backslash-runs", "m" + strings.Repeat("\\", 40) + "u003dx token" + "\\" + "u003a" + "v, a=1, "},
	}
	export := func(value string) (string, time.Duration) {
		start := time.Now()
		budget := newPrivacyBudget()
		budget.nodes, budget.bytes = 1<<30, 1<<30
		got := privacyExportWalk(value, "", nil, budget, 0, mediaHint{}, nil, false).(string)
		return got, time.Since(start)
	}
	for _, u := range units {
		t.Run(u.name, func(t *testing.T) {
			sized := func(n int) string { return strings.Repeat(u.unit, n/len(u.unit)+1)[:n] }
			small, large := sized(pairRuleTimingChars/16), sized(pairRuleTimingChars)
			_, smallTime := export(small)
			got, largeTime := export(large)
			if got == large || !strings.Contains(got, CredentialRedacted) {
				t.Fatalf("no credential pair replaced in %d characters", len(large))
			}
			if largeTime > pairRuleTimingBound {
				t.Fatalf("%d characters took %v, over the %v bound", len(large), largeTime, pairRuleTimingBound)
			}
			if largeTime > 40*smallTime+time.Second {
				t.Fatalf("not linear: %d characters took %v, %d took %v", len(small), smallTime, len(large), largeTime)
			}
			t.Logf("%d chars %v; %d chars %v", len(small), smallTime, len(large), largeTime)
		})
	}
}
