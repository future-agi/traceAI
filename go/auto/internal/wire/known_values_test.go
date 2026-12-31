package wire

import (
	"fmt"
	"math/rand"
	"reflect"
	"strings"
	"testing"
)

// The reference: one search per value and position, as short as the rules can be written.

func meets(start, end int, held [][2]int) bool {
	for _, h := range held {
		if h[0] < end && start < h[1] {
			return true
		}
	}
	return false
}

func placeholders(text string) (held [][2]int) {
	for _, at := range placeholderStarts(text) {
		held = append(held, [2]int{at, at + len(CredentialRedacted)})
	}
	return held
}

func singleViewMatches(v spellingView, values []string, escaped bool) (matches [][2]int) {
	for k := range len(v.text) {
		for _, value := range values {
			end := k + len(value)
			if !strings.HasPrefix(v.text[k:], value) || meets(k, end, v.blocked) || k > 0 && v.source[k] == v.source[k-1] || v.source[end] == v.source[end-1] {
				continue
			}
			if !escaped || v.source[end]-v.source[k] > len(value) {
				matches = append(matches, [2]int{k, end})
			}
		}
	}
	return matches
}

func singleOccurrences(text string, values []string, view spellingView) []overlapRun {
	var spans []secretSpan
	for at := range len(text) {
		for _, value := range values {
			if strings.HasPrefix(text[at:], value) && !meets(at, at+len(value), placeholders(text)) {
				spans = append(spans, secretSpan{at, at + len(value), true})
			}
		}
	}
	for _, m := range singleViewMatches(view, values, true) {
		spans = append(spans, secretSpan{view.source[m[0]], view.source[m[1]], false})
	}
	return groupSpans(spans)
}

func singleRawRuns(text string, values []string) (runs [][2]int) {
	taken := placeholders(text)
	for _, value := range values {
		for at := range len(text) {
			if end := at + len(value); strings.HasPrefix(text[at:], value) && !meets(at, end, taken) {
				taken, runs = append(taken, [2]int{at, end}), append(runs, [2]int{at, end})
			}
		}
	}
	return runs
}

// Only whether a run holds more than one occurrence is read (overlapRuns), so only that is compared.
func severalOnly(runs []overlapRun) []overlapRun {
	for i := range runs {
		runs[i].count = min(runs[i].count, 2)
	}
	return runs
}

// One pass over a text gives what a search for each value gives: overlapping values, one inside another, a value that overlaps
// itself, escaped spellings, characters cut in the middle, and the markers in and around them.
func TestKnownValuesFindWhatSingleSearchesFind(t *testing.T) {
	r := rand.New(rand.NewSource(1))
	pieces := []string{"a", "a", "a", "b", "b", "ab", `"`, `\`, `\"`, `\u0061`, `\u0062`, `\u00e9`, "\u00e9", "\xc3", "\xa9", `\ud83d\ude00`, "\U0001F600", `\ud83d`, "/", `\/`, "<", ">", "<red", CredentialRedacted, "<omitted: media>"}
	build := func(n int) string {
		var b strings.Builder
		for range n {
			b.WriteString(pieces[r.Intn(len(pieces))])
		}
		return b.String()
	}
	found := map[string]int{}
	for range 30000 {
		values := make([]string, 1+r.Intn(10))
		for i := range values {
			values[i] = build(1 + r.Intn(5))
			if r.Intn(3) == 0 {
				values[i] = strings.Repeat(values[i], 9)
			}
		}
		text := build(r.Intn(30))
		if r.Intn(2) == 0 {
			text += values[r.Intn(len(values))] + build(r.Intn(10)) + values[r.Intn(len(values))]
		}
		known, view := IndexKnownValues(values), newSpellingView(text)
		check := func(name string, got, want any) {
			t.Helper()
			if reflect.ValueOf(got).Len() == 0 && reflect.ValueOf(want).Len() == 0 {
				return
			}
			found[name]++
			if !reflect.DeepEqual(got, want) {
				t.Fatalf("%s of %q in %q:\n got %v\nwant %v", name, values, text, got, want)
			}
		}
		var in []string
		for _, value := range known.values {
			if strings.Contains(text, value) {
				in = append(in, value)
			}
		}
		check("values", known.in(text), in)
		check("occurrences", severalOnly(secretOccurrences(text, known, &view)), severalOnly(singleOccurrences(text, known.values, view)))
		runs, single := rawSecretRuns(text, known), singleRawRuns(text, known.values)
		check("raw runs", runEdits(runs), runEdits(sortedRuns(single)))
		for _, escaped := range []bool{false, true} {
			var want [][2]int
			for _, m := range singleViewMatches(view, known.values, escaped) {
				if n := len(want); n > 0 && m[0] < want[n-1][1] {
					want[n-1][1] = max(want[n-1][1], m[1])
				} else {
					want = append(want, m)
				}
			}
			for i, m := range want {
				want[i] = [2]int{view.source[m[0]], view.source[m[1]]}
			}
			check(fmt.Sprint("spellings, escaped only: ", escaped), view.secretRuns(known, escaped), want)
		}
	}
	for _, name := range []string{"values", "occurrences", "raw runs", "spellings, escaped only: false", "spellings, escaped only: true"} {
		if found[name] < 1000 {
			t.Errorf("only %d texts had %s", found[name], name)
		}
	}
}

func sortedRuns(runs [][2]int) [][2]int {
	for i := range runs {
		for j := i; j > 0 && runs[j][0] < runs[j-1][0]; j-- {
			runs[j], runs[j-1] = runs[j-1], runs[j]
		}
	}
	return runs
}

// The work on a text follows what stands in it, not how many values are known: the values that begin like the text are not
// tried one by one, and of the values at one position two are read.
func TestKnownValuesWorkFollowsTheText(t *testing.T) {
	var values []string
	for i := range 1024 {
		values = append(values, fmt.Sprintf("SYNTHETIC-token-%04d", i))
	}
	known := IndexKnownValues(values)
	visits := 0
	count := func(int, int) { visits++ }
	known.each(strings.Repeat("SYNTHETIC-token- and SYNTHETIC-token-00 are no values. ", 1000), count)
	if visits != 0 {
		t.Errorf("%d visits in a text without a value", visits)
	}
	text := strings.Repeat("x "+values[7]+" y "+values[900]+" ", 10)
	known.each(text, count)
	if got := known.in(text); visits != 20 || !reflect.DeepEqual(got, []string{values[7], values[900]}) {
		t.Errorf("%d visits, values %q", visits, got)
	}
	// 1,024 values that lie one inside another, in a text where each of them stands at almost every position.
	for i := range values {
		values[i] = strings.Repeat("a", 8+i)
	}
	known, text = IndexKnownValues(values), strings.Repeat("a", 5000)
	view := newSpellingView(text)
	visits = 0
	view.secretMatches(known, false, count)
	if runs := secretOccurrences(text, known, nil); visits > 2*len(text) || len(runs) != 1 || runs[0].count > 2*len(text) {
		t.Errorf("%d visits, %d runs", visits, len(runs))
	}
}
