package wire

import (
	"encoding/json"
	"strings"
	"unicode/utf16"
	"unicode/utf8"
)

// All edits address the unchanged input in bytes. Streams are produced in
// source order, including the sweep, whose scanner itself counts runes.
type sourceEdit struct {
	start, end int
	text       string
}

func mergeSourceEdits(a, b []sourceEdit) []sourceEdit {
	if len(b) == 0 {
		return a
	}
	if len(a) == 0 {
		return b
	}
	out := make([]sourceEdit, 0, len(a)+len(b))
	for len(a)+len(b) != 0 {
		var e sourceEdit
		if len(b) == 0 || len(a) > 0 && a[0].start <= b[0].start {
			e, a = a[0], a[1:]
		} else {
			e, b = b[0], b[1:]
		}
		if n := len(out); n > 0 && e.start < out[n-1].end {
			last := &out[n-1]
			last.end = max(last.end, e.end)
			if last.text != e.text {
				last.text = CredentialRedacted
			}
		} else {
			out = append(out, e)
		}
	}
	return out
}

func applySourceEdits(s string, edits []sourceEdit) string {
	if len(edits) == 0 {
		return s
	}
	var out strings.Builder
	copied := 0
	for _, e := range edits {
		out.WriteString(s[copied:e.start])
		out.WriteString(e.text)
		copied = e.end
	}
	out.WriteString(s[copied:])
	return out.String()
}

// source maps UTF-8 byte boundaries in text back to the original spelling.
// Interior bytes of an escaped scalar point to its start; the next scalar's
// first byte (or the sentinel at EOF) points just beyond the whole escape.
type spellingView struct {
	text    string
	source  []int
	blocked [][2]int // invalid escapes and literal markers, in view coordinates
}

func unicodeEscape(s string) rune {
	if len(s) < 6 || s[:2] != `\u` {
		return -1
	}
	return hexValue([]rune(s[2:6]), 0)
}

// readSpelling consumes one escape, or the invalid escape's own boundary.
// Unlike unmarshalling a JSON string, a lone surrogate never becomes U+FFFD.
func readSpelling(s string) (rune, int, bool) {
	if len(s) < 2 {
		return 0, 1, false
	}
	switch s[1] {
	case '"', '\\', '/':
		return rune(s[1]), 2, true
	case 'b':
		return '\b', 2, true
	case 'f':
		return '\f', 2, true
	case 'n':
		return '\n', 2, true
	case 'r':
		return '\r', 2, true
	case 't':
		return '\t', 2, true
	case 'u':
		u := unicodeEscape(s)
		if u >= 0 {
			if !utf16.IsSurrogate(u) {
				return u, 6, true
			}
			if r := utf16.DecodeRune(u, unicodeEscape(s[6:])); r != utf8.RuneError {
				return r, 12, true
			}
			return 0, 6, false
		}
	}
	return 0, 1, false
}

func newSpellingView(s string) spellingView { return scanSpellingView(s, readSpelling) }

func scanSpellingView(s string, read func(string) (rune, int, bool)) spellingView {
	v := spellingView{source: make([]int, 0, len(s)+1)}
	var b strings.Builder
	b.Grow(len(s))
	for i := 0; i < len(s); {
		n := 1
		switch s[i] {
		case '\\':
			r, width, valid := read(s[i:min(i+12, len(s))])
			n = width
			if valid {
				for j, _ := b.WriteRune(r); j > 0; j-- {
					v.source = append(v.source, i)
				}
				i += n
				continue
			}
			v.blocked = append(v.blocked, [2]int{b.Len(), b.Len() + n})
		case '<':
			if m := markerEnd(s[i:]); m != 0 {
				n = m
				v.blocked = append(v.blocked, [2]int{b.Len(), b.Len() + n})
			}
		}
		b.WriteString(s[i : i+n])
		for j := i; j < i+n; j++ {
			v.source = append(v.source, j)
		}
		i += n
	}
	v.text = b.String()
	v.source = append(v.source, len(s))
	return v
}

// secrets is the already-admitted snapshot. Coverage is a union by position,
// not a list of occurrences to sort. Restart one byte past a hit for overlaps.
func (v spellingView) secretEdits(secrets *KnownValues) []sourceEdit {
	var edits []sourceEdit
	for _, run := range v.secretRuns(secrets, false) {
		edits = append(edits, sourceEdit{run[0], run[1], CredentialRedacted})
	}
	return edits
}

// secretRuns is the union of the secret matches of the view (secretMatches), as sorted source spans: overlapping matches
// coalesce into one span, and matches that only touch stay apart.
func (v spellingView) secretRuns(secrets *KnownValues, escaped bool) [][2]int {
	var reach []int
	v.secretMatches(secrets, escaped, func(first, last int) {
		if reach == nil {
			reach = make([]int, len(v.text))
		}
		reach[first] = max(reach[first], last)
	})
	var runs [][2]int
	for k := 0; k < len(reach); k++ {
		end := reach[k]
		if end == 0 {
			continue
		}
		from := k
		for k++; k < end; k++ {
			end = max(end, reach[k])
		}
		runs = append(runs, [2]int{v.source[from], v.source[end]})
		k--
	}
	return runs
}

// secretMatches visits the matches [first, last) of the view (view byte positions) of the secrets, at every position: a
// match never holds a boundary (an invalid escape or a marker) or a byte of an escaped scalar it does not hold whole. With
// escaped, only a match whose source holds at least one escape (its source is longer than the match) is visited. Of the
// matches that start at one position the two longest are visited: the shorter ones lie inside them, so the runs of overlapping
// matches, and which of them hold more than one match, are those of all matches.
func (v spellingView) secretMatches(secrets *KnownValues, escaped bool, visit func(first, last int)) {
	match := func(first, last int) {
		secrets.each(v.text[first:last], func(start, at int) {
			k := first + start
			// A process registry entry is a Go string, possibly not UTF-8.
			// A byte substring of an escaped scalar is not that scalar.
			if k > 0 && v.source[k] == v.source[k-1] {
				return
			}
			for visited := 0; at >= 0 && visited < 2; at = int(secrets.within[at]) {
				end := k + len(secrets.sorted[at])
				if v.source[end] == v.source[end-1] {
					continue
				}
				if escaped && v.source[end]-v.source[k] == end-k {
					return // no escape in this match, and so none in a shorter one
				}
				visit(k, end)
				visited++
			}
		})
	}
	start := 0
	for _, bound := range v.blocked {
		match(start, bound[0])
		start = bound[1]
	}
	match(start, len(v.text))
}

// Only userinfo and query values have owners on this read. In particular a
// path pair, fragment pair or value shape in decoded prose acquires no owner.
// words is as in urlRule.
func spellingURL(token string, words bool, put func(start, end int, text string)) {
	base, question, query, _, _ := splitURL(token)
	if start, end, ok := userinfoSpan(base); ok {
		put(start, end, CredentialRedacted)
	}
	if question == "" {
		return
	}
	pairs := queryPairs(query)
	hints := queryHints(pairs)
	offset := len(base) + 1
	for _, pair := range pairs {
		start := offset + len(pair.rawName) + len(pair.equals)
		end := start + len(pair.rawValue)
		offset = end + 1
		if start == end {
			continue
		}
		if clean, ok := pair.replacement(hints, urlRule{pairs: true, words: words}); ok {
			put(start, end, clean)
		} else if cut := secondQuestionCut(pair.rawValue, words); cut >= 0 && start+cut < end {
			put(start+cut, end, CredentialRedacted)
		}
	}
}

func (b *privacyBudget) spellingEdits(s string, secrets *KnownValues) []sourceEdit {
	if !strings.Contains(s, `\`) {
		return nil
	}
	b.chargeSpellings(len(s))
	v := newSpellingView(s)
	var urls []sourceEdit
	bound := 0
	privacyTokens(v.text, true, true, func(start, end int, url bool) {
		if !url || v.source[end]-v.source[start] == end-start {
			return
		}
		spellingURL(v.text[start:end], b.pairRule(), func(first, last int, replacement string) {
			first, last = start+first, start+last
			for bound < len(v.blocked) && v.blocked[bound][0] < last {
				k := v.blocked[bound][0]
				if k >= first && strings.HasPrefix(v.text[k:], "<omitted:") {
					last = k
					break
				}
				bound++
			}
			if last > first {
				urls = append(urls, sourceEdit{v.source[first], v.source[last], replacement})
			}
		})
	})
	return mergeSourceEdits(v.secretEdits(secrets), urls)
}

func (b *privacyBudget) chargeSpellings(size int) {
	b.bytes -= size
	if b.bytes < 0 || b.takeEmitText != nil && !b.takeEmitText(size) {
		panic(spellingBudgetExceeded{})
	}
}

type spellingBudgetExceeded struct{}

// A native value and a parsed document use the same tree and collision walk.
// In a document names records the original -> clean keys for ordered JSON
// emission. Only its logical strings get spelling edits; its sweep comes later.
func (b *privacyBudget) emitTree(value any, secrets *KnownValues, depth int, names map[string]string) (any, bool) {
	b.emitNodes--
	if depth > privacyRules.Limits.Depth || b.emitNodes < 0 {
		panic(spellingBudgetExceeded{})
	}
	switch x := value.(type) {
	case string:
		var clean string
		switch {
		case names == nil:
			clean = b.emitText(x, secrets, false)
		case !strings.Contains(x, `\`):
			return x, false
		case pairDocument(x):
			clean = b.spellingDocument(x, secrets, depth+1)
		default:
			clean = applySourceEdits(x, b.spellingEdits(x, secrets))
		}
		return clean, clean != x
	case []string:
		if len(x) > b.emitNodes {
			panic(spellingBudgetExceeded{})
		}
		out := make([]string, len(x))
		changed := false
		for i, item := range x {
			clean, change := b.emitTree(item, secrets, depth+1, names)
			out[i], changed = clean.(string), changed || change
		}
		return out, changed
	case []any:
		if len(x) > b.emitNodes {
			panic(spellingBudgetExceeded{})
		}
		out := make([]any, len(x))
		changed := false
		for i, item := range x {
			clean, change := b.emitTree(item, secrets, depth+1, names)
			out[i], changed = clean, changed || change
		}
		return out, changed
	case map[string]any:
		if len(x) > b.emitNodes {
			panic(spellingBudgetExceeded{})
		}
		out := make(map[string]any, len(x))
		changed := false
		for k, item := range x {
			name, seen := names[k]
			if names == nil {
				name = b.emitText(k, secrets, true)
			} else if !seen {
				name = applySourceEdits(k, b.spellingEdits(k, secrets))
				names[k] = name
			}
			clean, change := b.emitTree(item, secrets, depth+1, names)
			if _, collision := out[name]; collision {
				clean = CredentialRedacted
			}
			out[name], changed = clean, changed || change || name != k
		}
		return out, changed
	case nil, bool, int, int64, float64, json.Number:
		return value, false
	default:
		// Only detached catalog values have an emission rule.
		return CredentialRedacted, true
	}
}
