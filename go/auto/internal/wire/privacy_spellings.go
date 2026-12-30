package wire

import (
	"strings"
	"unicode/utf16"
	"unicode/utf8"
)

// A sourceEdit replaces a span of the unchanged input, in bytes.
type sourceEdit struct {
	start, end int
	text       string
}

// applySourceEdits writes sorted, disjoint edits.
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

// pySpace is the reference's whitespace (Python str.isspace): never unicode.IsSpace, which differs on U+001C-U+001F.
func pySpace(c rune) bool {
	switch {
	case c >= '\t' && c <= '\r', c >= 0x1c && c <= 0x20, c == 0x85, c == 0xa0, c == 0x1680, c >= 0x2000 && c <= 0x200a,
		c == 0x2028, c == 0x2029, c == 0x202f, c == 0x205f, c == 0x3000:
		return true
	}
	return false
}

// lineSpace is white space that breaks no line.
func lineSpace(c rune) bool {
	return pySpace(c) && (c < '\n' || c > '\r') && c != 0x85 && c != 0x2028 && c != 0x2029
}

// escapedSpace is the width of a blank written as %20, %09, %C2%A0, \t or \u0020 at s[i], or 0.
func escapedSpace(s string, i int) int {
	rest := s[i:]
	switch {
	case len(rest) >= 3 && rest[0] == '%':
		if rest[1] == '2' && rest[2] == '0' || rest[1] == '0' && strings.IndexByte("9abcdABCD", rest[2]) >= 0 {
			return 3
		}
		if prefixASCII(rest, "%c2%a0") {
			return 6
		}
	case len(rest) >= 2 && rest[0] == '\\':
		if strings.IndexByte("tnrfb", rest[1]) >= 0 {
			return 2
		}
		if u := unicodeEscape(rest[:min(len(rest), 6)]); u >= 0 && pySpace(u) {
			return 6
		}
	}
	return 0
}

// source maps UTF-8 byte boundaries in text back to the original spelling.
// Interior bytes of an escaped scalar point to its start; the next scalar's
// first byte (or the sentinel at EOF) points just beyond the whole escape.
type spellingView struct {
	text    string
	source  []int
	blocked [][2]int // invalid escapes and literal markers, in view coordinates
}

// unicodeEscape reads the backslash, the u and the four hexadecimal digits that s begins with, or returns -1.
func unicodeEscape(s string) rune {
	if len(s) < 6 || s[:2] != `\u` || !every(s[2:6], isHex) {
		return -1
	}
	var v rune
	for i := 2; i < 6; i++ {
		v = v*16 + rune(hexDigit(s[i]))
	}
	return v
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

// secretMatches visits every match [first, last) of the view (view byte positions) of every secret, at every position, whose
// source holds at least one escape. A match never holds a boundary (an invalid escape or a marker) or a byte of an escaped
// scalar it does not hold whole.
func (v spellingView) secretMatches(secrets []string, visit func(first, last int)) {
	match := func(first, last int) {
		for _, secret := range secrets {
			if secret == "" || secret == CredentialRedacted {
				continue
			}
			for k := first; last-k >= len(secret); {
				at := strings.Index(v.text[k:last], secret)
				if at < 0 {
					break
				}
				k += at
				end := k + len(secret)
				// A process registry entry is a Go string, possibly not UTF-8.
				// A byte substring of an escaped scalar is not that scalar.
				if (k == 0 || v.source[k] != v.source[k-1]) && v.source[end] != v.source[end-1] && v.source[end]-v.source[k] > end-k {
					visit(k, end)
				}
				k++
			}
		}
	}
	start := 0
	for _, bound := range v.blocked {
		match(start, bound[0])
		start = bound[1]
	}
	match(start, len(v.text))
}

// pathBudgetExceeded is raised (as a panic) for a name of more than limits.max_depth components: a path, a map key or a hint
// name. The walk that exports the value recovers it and exports the whole value as the placeholder (fail closed).
type pathBudgetExceeded struct{}

// pathBudget fails closed on a name of more than limits.max_depth components (each non-empty run between '.', '[' and ']').
func pathBudget(name string) {
	separators := 0
	for i := 0; i < len(name); i++ {
		if name[i] == '.' || name[i] == '[' || name[i] == ']' {
			separators++
		}
	}
	if separators >= privacyRules.Limits.Depth && len(pathParts(name)) > privacyRules.Limits.Depth {
		panic(pathBudgetExceeded{})
	}
}
