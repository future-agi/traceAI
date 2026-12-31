package wire

import (
	"net/url"
	"regexp"
	"sort"
	"strings"
	"unicode/utf8"
)

// Data URIs have exact value boundaries in scalars and query values. Only prose
// uses token boundaries; never let a payload quote expose the rest of a scalar.
func dataURI(value string) (string, bool) {
	if len(value) < 5 || !strings.EqualFold(value[:5], "data:") {
		return "", false
	}
	metadata, payload, comma := strings.Cut(value[5:], ",")
	if !comma {
		return "", false
	}
	payload = percentDecode(payload, false)
	if strings.HasSuffix(asciiLower(metadata), ";base64") && (payload == "" || base64Alphabet(payload)) {
		return omitted(payload), true
	}
	return privacyRules.Media.DataURI.Other, true
}

// Like unquote/unquote_plus in the catalog reference, malformed percent escapes
// remain literal rather than discarding a whole credential-bearing parameter.
func percentDecode(s string, plus bool) string {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '%' && i+2 < len(s) {
			hi, lo := hexDigit(s[i+1]), hexDigit(s[i+2])
			if hi >= 0 && lo >= 0 {
				b.WriteByte(byte(hi*16 + lo))
				i += 2
				continue
			}
		}
		if s[i] == '+' && plus {
			b.WriteByte(' ')
		} else {
			b.WriteByte(s[i])
		}
	}
	return strings.ToValidUTF8(b.String(), "�")
}
func hexDigit(c byte) int {
	switch {
	case c >= '0' && c <= '9':
		return int(c - '0')
	case c >= 'a' && c <= 'f':
		return int(c - 'a' + 10)
	case c >= 'A' && c <= 'F':
		return int(c - 'A' + 10)
	}
	return -1
}
func textSpace(c byte) bool {
	return c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '\v' || c == '\f'
}
func schemeChar(c byte) bool {
	return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || strings.ContainsRune("+.-_:", rune(c))
}

// dataBlocked is the reference's look-behind before data: ([A-Za-z0-9+.\-_:] under re.I, which also matches long s, dotted
// capital I, dotless i and the Kelvin sign): no data URI starts after such a character.
func dataBlocked(s string, i int) bool {
	if i == 0 {
		return false
	}
	if c := s[i-1]; c < utf8.RuneSelf {
		return schemeChar(c)
	}
	r, _ := utf8.DecodeLastRuneInString(s[:i])
	return r == '\u017f' || r == '\u0130' || r == '\u0131' || r == '\u212a'
}
func prefixFold(value, prefix string) bool {
	return len(value) >= len(prefix) && strings.EqualFold(value[:len(prefix)], prefix)
}
func urlPrefix(s string) int {
	if prefixFold(s, "https://") {
		return 8
	}
	if prefixFold(s, "http://") {
		return 7
	}
	if len(s) > 0 && (s[0] == '/' || s[0] == '?') {
		return 1
	}
	return 0
}
func markerEnd(s string) int {
	if strings.HasPrefix(s, CredentialRedacted) {
		return len(CredentialRedacted)
	}
	if rest, ok := strings.CutPrefix(s, "<omitted: "); ok {
		for _, suffix := range [...]string{"media>", "data URI>"} {
			if strings.HasPrefix(rest, suffix) {
				return len("<omitted: ") + len(suffix)
			}
		}
		i := 0
		for i < len(rest) && rest[i] >= '0' && rest[i] <= '9' {
			i++
		}
		if i > 0 && strings.HasPrefix(rest[i:], " base64 chars>") {
			return len("<omitted: ") + i + len(" base64 chars>")
		}
	}
	return 0
}

// urlTokenEnd is the end of the URL token that starts s, or 0. pairs is as in urlRule: with it, any Unicode whitespace
// ends the token, else only an ASCII one.
func urlTokenEnd(s string, pairs bool) int {
	prefix := urlPrefix(s)
	if prefix == 0 {
		return 0
	}
	i := prefix
	for i < len(s) {
		if s[i] == '<' {
			if n := markerEnd(s[i:]); n > 0 {
				i += n
				continue
			}
		}
		space, size := textSpace(s[i]), 1
		if pairs {
			space, size = textSpaceAt(s, i)
		}
		if space || strings.IndexByte("\"<>\\", s[i]) >= 0 {
			break
		}
		i += size
	}
	if i == prefix {
		return 0
	}
	return i
}
func dataTokenEnd(s string) int {
	i := 5
	for i < len(s) && !textSpace(s[i]) && !strings.ContainsRune("\"'<>\\", rune(s[i])) {
		i++
	}
	for i < len(s) && (s[i] == '\r' || s[i] == '\n') {
		start := i
		for i < len(s) && (s[i] == '\r' || s[i] == '\n') {
			i++
		}
		payload := i
		for i < len(s) && privacyRules.alphabet[s[i]] && s[i] != '\r' && s[i] != '\n' {
			i++
		}
		if i == payload {
			return start
		}
	}
	return i
}
func splitURL(original string) (base, question, query, hash, fragment string) {
	target := original
	if i := strings.IndexByte(target, '#'); i >= 0 {
		hash, fragment = "#", target[i+1:]
		target = target[:i]
	}
	base = target
	if i := strings.IndexByte(target, '?'); i >= 0 {
		base, question, query = target[:i], "?", target[i+1:]
	}
	return
}

type queryPair struct{ rawName, equals, rawValue, name, value string }

func queryPairs(raw string) []queryPair {
	parts := strings.Split(raw, "&")
	pairs := make([]queryPair, 0, len(parts))
	for _, part := range parts {
		name, value, equals := strings.Cut(part, "=")
		pair := queryPair{rawName: name, rawValue: value, name: percentDecode(name, true), value: percentDecode(value, true)}
		if equals {
			pair.equals = "="
		}
		pairs = append(pairs, pair)
	}
	return pairs
}

// Queries are flat objects: check each decoded name and index all MIME hints
// before classifying any value. The rendered and source-mapped URL reads agree.
func queryHints(pairs []queryPair) privacyHints {
	hints := privacyHints{}
	for _, pair := range pairs {
		if pair.equals != "" {
			pathBudget(pair.name)
			if h := hint(pair.name, pair.value); h.media || h.audio {
				parent := hintParent(pair.name)
				hints[parent] = combineHint(hints[parent], h)
			}
		}
	}
	return hints
}

// urlRule says how a URL is read. pairs: also the credential-named pairs that are no query parameters (those in the path, after a
// second '?' and after the '#'), and any Unicode whitespace ends the URL. words: as the text rule reads it, with the vocabulary
// words as names and a path also in an address without a scheme.
type urlRule struct{ pairs, words bool }

// replacement is what a query value becomes, if anything.
func (pair queryPair) replacement(hints privacyHints, rule urlRule) (string, bool) {
	if queryName(pair.name, rule.words) || rule.pairs && questionName(pair.rawName, rule.words) {
		return CredentialRedacted, true
	}
	return mediaString(pair.value, pair.name, mediaHint{}, hints, true)
}

// isURLValue reports that value is one whole URL. With rule (the text rule), any Unicode whitespace ends a URL, else an ASCII one.
func isURLValue(value string, rule bool) bool {
	if urlTokenEnd(value, rule) == len(value) && len(value) > 0 {
		return true
	}
	if urlPrefix(value) == 0 {
		return false
	}
	base, question, query, hash, fragment := splitURL(value)
	if question == "" {
		return false
	}
	pairs := queryPairs(query)
	var b strings.Builder
	b.WriteString(base)
	b.WriteString(question)
	for i, pair := range pairs {
		if i > 0 {
			b.WriteByte('&')
		}
		b.WriteString(pair.rawName)
		b.WriteString(pair.equals)
		if _, ok := dataURI(pair.value); pair.equals != "" && ok {
			b.WriteString(privacyRules.Media.DataURI.Other)
		} else {
			b.WriteString(pair.rawValue)
		}
	}
	b.WriteString(hash)
	b.WriteString(fragment)
	candidate := b.String()
	return candidate != value && urlTokenEnd(candidate, rule) == len(candidate)
}

// rewrite is an output text built from kept and replaced pieces. It records by position (bytes) every span the catalog replaced:
// each placeholder, and each omission it writes (a data URI or media value), with its kind.
func unhexDigit(b byte) (byte, bool) {
	switch {
	case b >= '0' && b <= '9':
		return b - '0', true
	case b >= 'a' && b <= 'f':
		return b - 'a' + 10, true
	case b >= 'A' && b <= 'F':
		return b - 'A' + 10, true
	default:
		return 0, false
	}
}

type rewrite struct {
	b      strings.Builder
	spans  []pairSpan
	srcPos int
	edits  []sourceEdit
}

func (w *rewrite) keep(s string) {
	w.b.WriteString(s)
	w.srcPos += len(s)
}
func (w *rewrite) put(s string, omission bool) {
	w.putSpan(s, omission, 0)
}
func (w *rewrite) putSpan(s string, omission bool, srcLen int) {
	start := w.b.Len()
	w.b.WriteString(s)
	w.spans = append(w.spans, pairSpan{start, w.b.Len(), omission})
	w.edits = append(w.edits, sourceEdit{w.srcPos, w.srcPos + srcLen, s})
	w.srcPos += srcLen
}

func percentDecodePositions(raw string) (string, []int, []int) {
	var out strings.Builder
	var starts, ends []int
	var buf []byte
	var bStarts, bEnds []int
	flush := func() {
		if len(buf) == 0 {
			return
		}
		for i := 0; i < len(buf); {
			r, size := utf8.DecodeRune(buf[i:])
			if r == utf8.RuneError && size == 1 {
				encoded := string(utf8.RuneError)
				out.WriteString(encoded)
				for range len(encoded) {
					starts = append(starts, bStarts[i])
					ends = append(ends, bEnds[i])
				}
				i++
				continue
			}
			encoded := string(r)
			out.WriteString(encoded)
			for range len(encoded) {
				starts = append(starts, bStarts[i])
				ends = append(ends, bEnds[i+size-1])
			}
			i += size
		}
		buf, bStarts, bEnds = buf[:0], bStarts[:0], bEnds[:0]
	}
	for i := 0; i < len(raw); {
		if raw[i] == '+' {
			buf = append(buf, ' ')
			bStarts = append(bStarts, i)
			bEnds = append(bEnds, i+1)
			i++
		} else if raw[i] == '%' && i+2 < len(raw) {
			if hi, ok1 := unhexDigit(raw[i+1]); ok1 {
				if lo, ok2 := unhexDigit(raw[i+2]); ok2 {
					buf = append(buf, hi<<4|lo)
					bStarts = append(bStarts, i)
					bEnds = append(bEnds, i+3)
					i += 3
					continue
				}
			}
			flush()
			out.WriteByte(raw[i])
			starts = append(starts, i)
			ends = append(ends, i+1)
			i++
		} else {
			flush()
			out.WriteByte(raw[i])
			starts = append(starts, i)
			ends = append(ends, i+1)
			i++
		}
	}
	flush()
	return out.String(), starts, ends
}

// region writes a part of a URL: each run of runs (sorted, disjoint; an empty run inserts the placeholder) becomes the
// placeholder, and each data URI in the original text its omission. Where a run and a data URI overlap, the run's placeholder is
// written and the data URI's omission covers the rest of it.
func (w *rewrite) region(text string, runs [][2]int) {
	type dataSpan struct {
		start, end  int
		replacement string
	}
	var data []dataSpan
	for _, m := range dataMatches(text) {
		if replacement, ok := dataURI(text[m[0]:m[1]]); ok {
			data = append(data, dataSpan{m[0], m[1], replacement})
		}
	}
	const none, run, uri = 0, 1, 2
	lastKind, lastIndex := none, -1
	position, length, r, d := 0, len(text), 0, 0
	for {
		for r < len(runs) && runs[r][1] <= position && !(runs[r][0] == runs[r][1] && runs[r][1] == position) {
			r++
		}
		if r < len(runs) && runs[r][0] == runs[r][1] && runs[r][0] == position {
			w.put(CredentialRedacted, false)
			lastKind, lastIndex = run, r
			r++
			continue
		}
		for d < len(data) && data[d].end <= position {
			d++
		}
		if position >= length {
			break
		}
		switch {
		case r < len(runs) && runs[r][0] <= position:
			spanLen := runs[r][1] - position
			if lastKind != run || lastIndex != r {
				w.putSpan(CredentialRedacted, false, spanLen)
				lastKind, lastIndex = run, r
			} else {
				w.edits[len(w.edits)-1].end += spanLen
				w.srcPos += spanLen
			}
			position = runs[r][1]
		case d < len(data) && data[d].start <= position:
			end := data[d].end
			if r < len(runs) {
				end = min(end, runs[r][0])
			}
			spanLen := end - position
			if lastKind != uri || lastIndex != d {
				w.putSpan(data[d].replacement, true, spanLen)
				lastKind, lastIndex = uri, d
			} else {
				w.edits[len(w.edits)-1].end += spanLen
				w.srcPos += spanLen
			}
			position = end
		default:
			end := length
			if r < len(runs) {
				end = min(end, runs[r][0])
			}
			if d < len(data) {
				end = min(end, data[d].start)
			}
			w.keep(text[position:end])
			position, lastKind, lastIndex = end, none, -1
		}
	}
}

// pathPairs is the URL path pair rule. Each path segment is read whole, every '=' and every %3D (%3d) in it: a pair's name runs
// back to the previous ';', ',', '&', '=' or %3D of the segment (the first separator also reads the name back to the segment
// start), percent-decoded once. A credential name's value is replaced to the next pair in the segment or the segment end. The
// scheme and authority of an absolute URL are not path segments. words is as in urlRule.
func pathPairs(base string, out *rewrite, words bool) {
	path := 0
	if prefixFold(base, "http://") || prefixFold(base, "https://") {
		slashes := strings.Index(base, "//") + 2
		if path = strings.IndexByte(base[slashes:], '/'); path < 0 {
			path = len(base)
		} else {
			path += slashes
		}
	}
	var runs [][2]int
	for position := path; position < len(base); {
		end := strings.IndexByte(base[position+1:], '/')
		if end < 0 {
			end = len(base)
		} else {
			end += position + 1
		}
		first := position
		if base[position] == '/' {
			first = position + 1
		}
		k, name, decided := first, first, false
		for k < end {
			c := base[k]
			if pathPairSeparator(c) {
				k++
				name = k
				continue
			}
			size := 0
			if c == '=' {
				size = 1
			} else if encodedEqualsAt(base, k) {
				size = 3
			}
			if size == 0 {
				k++
				continue
			}
			credential := k > name && credentialName(percentDecode(base[name:k], false), words)
			if !decided && !credential && k > first {
				credential = credentialName(percentDecode(base[first:k], false), words)
			}
			decided = true
			if credential {
				valueEnd := pathValueEnd(base, k+size, end)
				runs = append(runs, [2]int{k + size, valueEnd})
				k, name = valueEnd, valueEnd
			} else {
				k += size
				name = k
			}
		}
		position = end
	}
	out.region(base, runs)
}

func pathPairSeparator(c byte) bool { return c == ';' || c == ',' || c == '&' }
func encodedEqualsAt(s string, k int) bool {
	return k+2 < len(s) && s[k] == '%' && s[k+1] == '3' && (s[k+2] == 'D' || s[k+2] == 'd')
}

// pathValueEnd is the end of a path pair's value in base[start:end] (one segment): the next ';', ',' or '&' that a non-empty
// name and then '=' or %3D follow, or the segment end.
func pathValueEnd(base string, start, end int) int {
	for k := start; k < end; {
		if !pathPairSeparator(base[k]) {
			k++
			continue
		}
		j := k + 1
		for j < end && !pathPairSeparator(base[j]) && base[j] != '=' && !encodedEqualsAt(base, j) {
			j++
		}
		if j < end && j > k+1 && !pathPairSeparator(base[j]) {
			return k
		}
		k = j
	}
	return end
}

// afterQuestion reports that a name after a '?' is a credential name: each name t[q+1:end] for a '?' q in marks is read. A name
// longer than the name window, or one that holds more than eight '?' marks, is not decided (true, fail closed).
func afterQuestion(t []rune, marks []int, end int, words bool) bool {
	if len(marks) == 0 {
		return false
	}
	if end-marks[0]-1 > pairNameCap || len(marks) > pairQuestionCap {
		return true
	}
	for _, q := range marks {
		if queryName(percentDecode(string(t[q+1:end]), true), words) {
			return true
		}
	}
	return false
}

// questionName reports that a raw query name, or the part of it after any '?', is a credential name.
func questionName(rawName string, words bool) bool {
	if queryName(percentDecode(rawName, true), words) {
		return true
	}
	if !strings.Contains(rawName, "?") {
		return false
	}
	t := []rune(rawName)
	var marks []int
	for k, c := range t {
		if c == '?' {
			if len(marks) > pairQuestionCap {
				break
			}
			marks = append(marks, k)
		}
	}
	return afterQuestion(t, marks, len(t), words)
}

// secondQuestionCut is where a value that holds '?name=' with a credential name is cut (after that pair's '='), as a byte
// offset, or -1. One forward pass: the '?' marks since the last '=' are kept (at most nine), and each '=' decides its names once.
func secondQuestionCut(rawValue string, words bool) int {
	if !strings.Contains(rawValue, "?") {
		return -1
	}
	t := make([]rune, 0, len(rawValue))
	offsets := make([]int, 0, len(rawValue))
	for at, c := range rawValue {
		t = append(t, c)
		offsets = append(offsets, at)
	}
	i := 0
	for t[i] != '?' {
		i++
	}
	var marks []int
	for ; i < len(t); i++ {
		switch t[i] {
		case '?':
			if len(marks) <= pairQuestionCap {
				marks = append(marks, i)
			}
		case '=':
			if len(marks) > 0 && afterQuestion(t, marks, i, words) {
				return offsets[i] + 1 // the byte after this '='
			}
			marks = marks[:0]
		}
	}
	return -1
}

// tailPairs is the catalog rule for the part of a URL after its '#': split at '&' like a query; a credential-named pair's value
// (the name read whole or after a '?') is replaced to the next '&'; in any other pair, a credential pair after a second '?'.
func tailPairs(segment string, out *rewrite, words bool) {
	var runs [][2]int
	offset := 0
	for _, piece := range strings.Split(segment, "&") {
		rawName, rawValue, equals := strings.Cut(piece, "=")
		value, end := offset+len(rawName)+1, offset+len(piece)
		if equals && questionName(rawName, words) {
			runs = append(runs, [2]int{value, end})
		} else if equals {
			if cut := secondQuestionCut(rawValue, words); cut >= 0 {
				runs = append(runs, [2]int{value + cut, end})
			}
		}
		offset = end + 1
	}
	out.region(segment, runs)
}

var userinfoPattern = regexp.MustCompile(`(?i)^(https?://)[^\s\v\x{1c}-\x{1f}\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}/@]+:[^\s\v\x{1c}-\x{1f}\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}/@]+@`)

// userinfoSpan gives the user information of an absolute URL's base (up to its '?' or '#'), without the '@' that ends it. While
// textRule is off, it is all of the authority before its last '@', when that part holds a ':'.
func userinfoSpan(base string) (start, end int, found bool) {
	if textRule.Load() {
		m := userinfoPattern.FindStringSubmatchIndex(base)
		if m == nil {
			return 0, 0, false
		}
		return m[3], m[1] - 1, true
	}
	start = urlPrefix(base)
	if start <= 1 {
		return 0, 0, false
	}
	authority, _, _ := strings.Cut(base[start:], "/")
	at := strings.LastIndexByte(authority, '@')
	if at < 0 || !strings.Contains(authority[:at], ":") {
		return 0, 0, false
	}
	return start, start + at, true
}

// regionDecoded writes a query value that holds a data URI percent-decoded, with the omission of each data URI in it.
func (w *rewrite) regionDecoded(rawValue string) {
	dec, rawStarts, rawEnds := percentDecodePositions(rawValue)
	type dataSpan struct {
		start, end  int
		replacement string
	}
	var data []dataSpan
	for _, m := range dataMatches(dec) {
		if replacement, ok := dataURI(dec[m[0]:m[1]]); ok {
			data = append(data, dataSpan{m[0], m[1], replacement})
		}
	}
	base := w.srcPos
	position, length, d := 0, len(dec), 0
	for position < length {
		for d < len(data) && data[d].end <= position {
			d++
		}
		if d < len(data) && data[d].start <= position {
			end := data[d].end
			rStart, rEnd := base+rawStarts[position], base+rawEnds[end-1]
			repl := data[d].replacement
			outStart := w.b.Len()
			w.b.WriteString(repl)
			w.spans = append(w.spans, pairSpan{outStart, w.b.Len(), true})
			w.edits = append(w.edits, sourceEdit{rStart, rEnd, repl})
			position = end
		} else {
			end := length
			if d < len(data) {
				end = data[d].start
			}
			w.b.WriteString(dec[position:end])
			for j := position; j < end; {
				_, size := utf8.DecodeRuneInString(dec[j:end])
				rs, re := rawStarts[j], rawEnds[j+size-1]
				if rawValue[rs:re] != dec[j:j+size] {
					w.edits = append(w.edits, sourceEdit{base + rs, base + re, dec[j : j+size]})
				}
				j += size
			}
			position = end
		}
	}
	w.srcPos = base + len(rawValue)
}

// framedURLWithEdits scrubs one already-framed URL. It returns the text, the spans (byte positions) the catalog itself replaced
// and its edits on original.
func framedURLWithEdits(original string, cut bool, rule urlRule) (string, []pairSpan, []sourceEdit) {
	out := &rewrite{}
	base, question, query, hash, fragment := splitURL(original)
	// Without rule.words, a path is read for pairs only in an address with a scheme: "/a/b=c" can be the name of a file.
	pathRead := rule.pairs && (rule.words || urlPrefix(base) > 1)
	if start, end, ok := userinfoSpan(base); ok {
		out.keep(base[:start])
		out.putSpan(CredentialRedacted, false, end-start)
		out.keep("@")
		base = base[end+1:]
	}
	if pathRead {
		pathPairs(base, out, rule.words)
	} else {
		out.region(base, nil)
	}
	out.keep(question)
	parameters := queryPairs(query)
	hints := queryHints(parameters)
	for i, pair := range parameters {
		if i > 0 {
			out.keep("&")
		}
		out.keep(pair.rawName + pair.equals)
		if pair.equals == "" {
			continue
		}
		if clean, ok := pair.replacement(hints, rule); ok {
			out.putSpan(clean, clean != CredentialRedacted, len(pair.rawValue))
			continue
		}
		prefix := pair.value
		cutValue := cut && hash == "" && i == len(parameters)-1
		if cutValue {
			if at := strings.LastIndexByte(pair.rawValue, '%'); at >= 0 && len(pair.rawValue)-at < 3 {
				prefix = percentDecode(pair.rawValue[:at], true)
			}
		}
		risk := privacyBudget{degraded: cut}
		if risk.failClosedString(pair.value, pair.name, false) || cutValue && magicPrefix(prefix) {
			out.putSpan(failClosedReplacement(pair.value), true, len(pair.rawValue))
			continue
		}
		at := -1
		if rule.pairs {
			at = secondQuestionCut(pair.rawValue, rule.words)
		}
		if at >= 0 {
			out.keep(pair.rawValue[:at])
			out.putSpan(CredentialRedacted, false, len(pair.rawValue)-at)
		} else if scanDataText(pair.value, true) != pair.value {
			out.regionDecoded(pair.rawValue)
		} else {
			out.keep(pair.rawValue)
		}
	}
	out.keep(hash)
	if hash != "" && rule.pairs {
		tailPairs(fragment, out, rule.words)
	} else {
		out.region(fragment, nil)
	}
	return out.b.String(), out.spans, out.edits
}

func scrubURL(original string, cut bool, rule urlRule) string {
	text, _, _ := framedURLWithEdits(original, cut, rule)
	return text
}

func scanDataText(s string, framed bool) string {
	if framed {
		if replacement, ok := dataURI(s); ok {
			return replacement
		}
	}
	return scanPrivacyTokens(s, false, false, urlRule{}, nil)
}

// textSpaceAt reports Unicode whitespace (the reference's \s) at s[i], and its width.
func textSpaceAt(s string, i int) (bool, int) {
	if c := s[i]; c < utf8.RuneSelf {
		return pySpace(rune(c)), 1
	}
	c, size := utf8.DecodeRuneInString(s[i:])
	return pySpace(c), size
}

// dataMatchEnd is the end of the data URI token that starts at i (the reference's DATA pattern, before the I4 cut), or -1.
func dataMatchEnd(s string, i int) int {
	if !prefixFold(s[i:], "data:") || dataBlocked(s, i) {
		return -1
	}
	k := i + 5
	for k < len(s) {
		if space, size := textSpaceAt(s, k); space || strings.IndexByte("\"'<>\\", s[k]) >= 0 {
			break
		} else {
			k += size
		}
	}
	for k < len(s) && (s[k] == '\r' || s[k] == '\n') {
		run := k
		for k < len(s) && (s[k] == '\r' || s[k] == '\n') {
			k++
		}
		body := k
		for k < len(s) && dataLineChar(s[k]) {
			k++
		}
		if k == body {
			return run
		}
	}
	return k
}

func dataLineChar(c byte) bool {
	return c >= 'A' && c <= 'Z' || c >= 'a' && c <= 'z' || c >= '0' && c <= '9' || c == '+' || c == '/' || c == '_' || c == '=' || c == '-'
}

// encodedSpaceAheadText is encodedSpaceAhead over a string (every encoded form is ASCII).
func encodedSpaceAheadText(s string, k int) int {
	if k >= len(s) || s[k] != '%' && s[k] != '\\' {
		return 0
	}
	end := min(len(s), k+6)
	return encodedSpaceAhead([]rune(s[k:end]), 0)
}

// dataURIEnd is the end of the data URI matched at s[start:end] (I4): a base64 continuation line belongs to it only if its '='
// characters are trailing base64 padding, and a line followed by a separator is a pair name. The match is cut before the first
// line that does not belong.
func dataURIEnd(s string, start, end int) int {
	head := start + 5
	for head < end && s[head] != '\r' && s[head] != '\n' {
		head++
	}
	metadata, payload, comma := strings.Cut(s[start+5:head], ",")
	base64 := comma && strings.HasSuffix(strings.ToLower(metadata), ";base64")
	decoded := percentDecode(payload, false)
	count, padded := 0, strings.Contains(decoded, "=")
	for i := 0; i < len(decoded); i++ {
		if dataLineChar(decoded[i]) && decoded[i] != '=' {
			count++
		}
	}
	position := head
	for position < end {
		k := position
		for k < end && (s[k] == '\r' || s[k] == '\n') {
			k++
		}
		body := k
		for k < end && dataLineChar(s[k]) {
			k++
		}
		if body == position || k == body {
			break
		}
		if !textRule.Load() {
			if name, value, pair := strings.Cut(s[body:k], "="); pair && value != "" && credentialNameRule(name, false) {
				position = k // a credential-named pair goes with the data URI
				continue
			}
		}
		after, gap := k, k
		for gap < len(s) {
			if width := encodedSpaceAheadText(s, gap); width > 0 {
				gap += width
				continue
			}
			c, size := utf8.DecodeRuneInString(s[gap:])
			if !dashesSpace(c) {
				break
			}
			gap += size
		}
		if gap < len(s) && (s[gap] == '=' || s[gap] == ':' || encodedEqualsAt(s, gap)) {
			break // a name, a gap and a separator: a pair, never base64
		}
		line := s[body:after]
		trimmed := strings.TrimRight(line, "=")
		pad := len(line) - len(trimmed)
		if strings.HasPrefix(trimmed, "--") || strings.Contains(trimmed, "=") || pad > 0 && !base64Padding(trimmed, pad, base64, padded, count) {
			break
		}
		count, padded, position = count+len(trimmed), padded || pad > 0, after
	}
	return position
}

// base64Padding reports that pad '=' characters after body are trailing base64 padding.
func base64Padding(body string, pad int, base64, padded bool, count int) bool {
	if !base64 || padded || pad > 2 || body == "" || strings.HasPrefix(body, "-") || (count+len(body)+pad)%4 != 0 {
		return false
	}
	index := strings.IndexByte("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/", body[len(body)-1])
	switch body[len(body)-1] {
	case '-':
		index = 62
	case '_':
		index = 63
	}
	if pad == 1 {
		return index%4 == 0
	}
	return index%16 == 0
}

// dataMatches are the data URIs in s, left to right, each cut by dataURIEnd.
func dataMatches(s string) [][2]int {
	var found [][2]int
	for i := 0; i < len(s); {
		end := dataMatchEnd(s, i)
		if end < 0 {
			i++
			continue
		}
		end = dataURIEnd(s, i, end)
		found = append(found, [2]int{i, end})
		if end > i {
			i = end
		} else {
			i++
		}
	}
	return found
}

// A single forward scan over URL and data URI tokens. Failed data: prefixes consume their token as well, so long malformed
// media input cannot cause quadratic suffix rescanning. pairs is as in urlTokenEnd, for the whitespace on both sides of a URL.
func privacyTokens(s string, urls, pairs bool, visit func(start, end int, url bool)) {
	for i := 0; i < len(s); {
		prefix := urlPrefix(s[i:])
		if urls && prefix > 0 && (prefix > 1 || i == 0 || textSpace(s[i-1]) || pairs && precededBySpace(s, i)) {
			if end := urlTokenEnd(s[i:], pairs); end > 0 {
				stop := i + end
				if i > 0 && s[i-1] == '\'' && s[stop-1] == '\'' {
					stop--
				}
				visit(i, stop, true)
				i += end
				continue
			}
		}
		if end := dataMatchEnd(s, i); end >= 0 {
			end = dataURIEnd(s, i, end)
			visit(i, end, false)
			if end > i {
				i = end
			} else {
				i++
			}
			continue
		}
		i++
	}
}

// scanPrivacyTokens rewrites the data URIs of a text and, with urls, its URL tokens (read with rule). It reports
// each token it rewrote to written (when written is not nil): its span in s in bytes (a URL token without an enclosing closing
// single quote), whether it is a URL token, and the text written for it.
func scanPrivacyTokens(s string, urls, cut bool, rule urlRule, written func(start, end int, url bool, replacement string)) string {
	var out strings.Builder
	last := 0
	privacyTokens(s, urls, rule.pairs, func(start, end int, url bool) {
		var replacement string
		if url {
			replacement = scrubURL(s[start:end], cut, rule)
		} else {
			var ok bool
			if replacement, ok = dataURI(s[start:end]); !ok {
				return
			}
		}
		if written != nil && replacement != s[start:end] {
			written(start, end, url, replacement)
		}
		out.WriteString(s[last:start])
		out.WriteString(replacement)
		last = end
	})
	if last == 0 {
		return s
	}
	out.WriteString(s[last:])
	return out.String()
}

func precededBySpace(s string, i int) bool {
	c, _ := utf8.DecodeLastRuneInString(s[:i])
	return pySpace(c)
}

func orderedSecrets(secrets []string) []string {
	var ordered []string
	seen := map[string]bool{}
	for _, secret := range secrets {
		if utf8.RuneCountInString(secret) >= 8 && secret != CredentialRedacted && !seen[secret] {
			seen[secret] = true
			ordered = append(ordered, secret)
		}
	}
	sort.Slice(ordered, func(i, j int) bool {
		if a, b := utf8.RuneCountInString(ordered[i]), utf8.RuneCountInString(ordered[j]); a != b {
			return a > b
		}
		return ordered[i] < ordered[j]
	})
	return ordered
}

// replaceRuns replaces each run (sorted, disjoint byte positions) with the placeholder. A span a run overlaps is dropped; the
// others move.
func replaceRuns(value string, runs [][2]int, spans []pairSpan) (string, []pairSpan) {
	if len(runs) == 0 {
		return value, spans
	}
	var out strings.Builder
	var moved []pairSpan
	copied, shift, k := 0, 0, 0
	for _, r := range runs {
		for k < len(spans) && spans[k].end <= r[0] {
			moved = append(moved, pairSpan{spans[k].start + shift, spans[k].end + shift, spans[k].omission})
			k++
		}
		for k < len(spans) && spans[k].start < r[1] {
			k++
		}
		out.WriteString(value[copied:r[0]])
		out.WriteString(CredentialRedacted)
		copied = r[1]
		shift += len(CredentialRedacted) - (r[1] - r[0])
	}
	for _, span := range spans[k:] {
		moved = append(moved, pairSpan{span.start + shift, span.end + shift, span.omission})
	}
	out.WriteString(value[copied:])
	return out.String(), moved
}

// maskOutsideSpans applies a known-secret masker to the text between the recorded spans, moving the spans.
func maskOutsideSpans(value string, spans []pairSpan, mask func(string) string) (string, []pairSpan) {
	var out strings.Builder
	moved := make([]pairSpan, 0, len(spans))
	copied := 0
	for _, span := range spans {
		out.WriteString(mask(value[copied:span.start]))
		start := out.Len()
		out.WriteString(value[span.start:span.end])
		moved = append(moved, pairSpan{start, out.Len(), span.omission})
		copied = span.end
	}
	out.WriteString(mask(value[copied:]))
	return out.String(), moved
}

// runeSpans converts byte spans (sorted) of value to rune positions.
func runeSpans(value string, spans []pairSpan) []pairSpan {
	out := make([]pairSpan, len(spans))
	at, runes := 0, 0
	position := func(b int) int {
		if b < at {
			at, runes = 0, 0
		}
		runes += utf8.RuneCountInString(value[at:b])
		at = b
		return runes
	}
	for i, span := range spans {
		out[i] = pairSpan{position(span.start), position(span.end), span.omission}
	}
	return out
}

// privacyText is the export text rule of one string: the URL catalog and data URIs, known secrets (the listed values, then the
// registered masker), the catalog's value shapes, then the credential pair rule. The pair rule does not read the re-dumped JSON of
// a structured string (each of its leaf strings went through the rule on its own). For a whole URL value at a framed site, the
// pair rule reads the URL text and skips only the spans the catalog itself replaced, recorded by position. The pair rule is the
// base pass alone; the escaped-separator sweep runs only on the finished export view.
//
// Before the raw steps of a text that is neither a whole URL value nor a JSON document, the joined edits (joinedEdits) are
// written. After every step, the overlap union (closeOverlaps) writes each run of overlapping registered-secret occurrences of
// the text as received (overlapRuns) as one placeholder; each step that rewrote the text records its edits by position for it,
// only when the text holds such a run. The registered secrets are b.registered (the masker's admitted values), or else the
// listed secrets. b (never nil) carries the masker; the reads are charged to it only with charge.
func privacyText(s string, secrets []string, framed, structured, cut bool, b *privacyBudget, charge bool) string {
	rule := b.pairRule()
	urls := urlRule{pairs: rule, words: rule}
	ordered := orderedSecrets(secrets)
	mask := b.mask
	snapshot := ordered
	if b.registered != nil {
		snapshot = admittedSecrets(b.registered)
	}
	var payer *privacyBudget
	if charge {
		payer = b
	}
	source := s
	var steps []overlapStep
	if !(framed && isURLValue(s, rule)) {
		var runs []overlapRun
		var joined []sourceEdit
		if structured {
			runs = overlapRuns(source, snapshot, nil, payer)
		} else {
			var view *spellingView
			joined, view = joinedEdits(source, snapshot, payer, rule)
			s = applySourceEdits(source, joined)
			runs = overlapRuns(source, snapshot, view, payer)
		}
		var joinedPairs []sourceEdit
		if !structured && len(joined) > 0 {
			var urlSpans []pairSpan
			scanPrivacyTokens(source, true, cut, urlRule{pairs: true, words: rule}, func(start, end int, _ bool, _ string) {
				urlSpans = append(urlSpans, pairSpan{start, end, false})
			})
			var jp []sourceEdit
			basePairsEdits(source, runeSpans(source, urlSpans), &jp, rule)
			jSpans := make([][2]int, len(joined))
			for idx, je := range joined {
				jSpans[idx] = [2]int{je.start, je.end}
			}
			joinedPairs = separatorTouchedPairs(source, jp, jSpans, false)
		}
		recordAll := len(runs) > 0 || len(joinedPairs) > 0
		if recordAll && !structured {
			steps = append(steps, overlapStep{edits: joined})
		}
		var written []writtenToken
		var record func(start, end int, url bool, replacement string)
		if recordAll {
			record = func(start, end int, url bool, replacement string) {
				written = append(written, writtenToken{start, end, url, replacement})
			}
		}
		before := s
		s = scanPrivacyTokens(s, true, cut, urls, record)
		if recordAll {
			steps = append(steps, catalogStep(before, written, urls))
		}
		before = s
		rawSpans := rawSecretRuns(before, ordered)
		pairTriggerSpans := rawSpans
		if mask != nil && len(snapshot) > 0 {
			pairTriggerSpans = rawSecretRuns(before, snapshot)
		}
		var prePairs, preSweep []sourceEdit
		if !structured && len(pairTriggerSpans) > 0 {
			var pp []sourceEdit
			basePairsEdits(before, nil, &pp, rule)
			prePairs = separatorTouchedPairs(before, pp, pairTriggerSpans, false)
			if strings.Contains(before, escapedSeparator) {
				preSweep = separatorTouchedPairs(before, sweepPairsEdits(before, rule), pairTriggerSpans, true)
			}
		}
		union := recordAll || len(prePairs) > 0 || len(preSweep) > 0
		pairStepStart := len(steps)
		for _, secret := range ordered {
			parts := strings.Split(s, CredentialRedacted)
			for i := range parts {
				parts[i] = strings.ReplaceAll(parts[i], secret, CredentialRedacted)
			}
			s = strings.Join(parts, CredentialRedacted)
		}
		if union {
			steps = append(steps, checkedStep(before, s, runEdits(rawSpans)))
		}
		maskRegistered := func() {
			if mask == nil {
				return
			}
			before := s
			s = mask(s)
			if union {
				steps = append(steps, maskStep(before, s, mask, runs, steps, snapshot))
			}
		}
		if rule {
			maskRegistered()
		}
		for _, reading := range b.shapeRules() {
			if !union {
				s = redactShapes(s, reading)
				continue
			}
			for k := range privacyRules.shapes {
				if edits := runEdits(shapeRuns(k, s, reading)); len(edits) > 0 {
					steps = append(steps, overlapStep{edits: edits})
					s = applySourceEdits(s, edits)
				}
			}
		}
		if !rule {
			// The value shapes read the text before a registered value can take a part of one.
			maskRegistered()
			var last []overlapStep
			s, last = urlPairs(s, snapshot, structured, cut, recordAll, payer)
			steps = append(steps, last...)
		}
		if structured {
			return closeOverlaps(s, runs, steps)
		}
		if !union {
			return basePairsEdits(s, nil, nil, rule)
		}
		var edits []sourceEdit
		before = s
		s = basePairsEdits(s, nil, &edits, rule)
		steps = append(steps, checkedStep(before, s, edits))
		var closeWrites []sourceEdit
		s, closeWrites = closeOverlapsEdits(s, runs, steps)
		if len(closeWrites) > 0 {
			steps = append(steps, overlapStep{edits: closeWrites})
		}
		if len(joinedPairs) > 0 {
			var jpWrites []sourceEdit
			s, jpWrites = closePairEdits(s, joinedPairs, steps, nil)
			if len(jpWrites) > 0 {
				steps = append(steps, overlapStep{edits: jpWrites})
			}
		}
		if len(prePairs) > 0 {
			var ppWrites []sourceEdit
			s, ppWrites = closePairEdits(s, prePairs, steps[pairStepStart:], nil)
			if len(ppWrites) > 0 {
				steps = append(steps, overlapStep{edits: ppWrites})
			}
		}
		if len(preSweep) > 0 {
			s, _ = closePairEdits(s, preSweep, steps[pairStepStart:], sweepPairsEdits(s, rule))
		}
		return s
	}
	runs := overlapRuns(source, snapshot, nil, payer)
	value, spans, _ := framedURLWithEdits(source, cut, urls)
	if len(runs) > 0 {
		var written []writtenToken
		if value != source {
			written = append(written, writtenToken{0, len(source), true, value})
		}
		steps = append(steps, catalogStep(source, written, urls))
	}
	pairTriggerSpans := rawSecretRuns(value, ordered)
	if mask != nil && len(snapshot) > 0 {
		pairTriggerSpans = rawSecretRuns(value, snapshot)
	}
	var prePairs []sourceEdit
	if len(pairTriggerSpans) > 0 {
		var pp []sourceEdit
		basePairsEdits(value, runeSpans(value, spans), &pp, rule)
		prePairs = separatorTouchedPairs(value, pp, pairTriggerSpans, false)
	}
	union := len(runs) > 0 || len(prePairs) > 0
	pairStepStart := len(steps)
	for _, secret := range ordered {
		var hits [][2]int
		offset := 0
		for _, part := range strings.Split(value, CredentialRedacted) {
			for found := 0; ; {
				at := strings.Index(part[found:], secret)
				if at < 0 {
					break
				}
				hits = append(hits, [2]int{offset + found + at, offset + found + at + len(secret)})
				found += at + len(secret)
			}
			offset += len(part) + len(CredentialRedacted)
		}
		if union {
			steps = append(steps, overlapStep{edits: runEdits(hits)})
		}
		value, spans = replaceRuns(value, hits, spans)
	}
	maskRegistered := func() {
		if mask == nil {
			return
		}
		before := value
		value, spans = maskOutsideSpans(value, spans, mask)
		if union {
			steps = append(steps, maskStep(before, value, mask, runs, steps, snapshot))
		}
	}
	if rule {
		maskRegistered()
	}
	for _, reading := range b.shapeRules() {
		for k := range privacyRules.shapes {
			shaped := shapeRuns(k, value, reading)
			if union {
				steps = append(steps, overlapStep{edits: runEdits(shaped)})
			}
			value, spans = replaceRuns(value, shaped, spans)
		}
	}
	if !rule {
		maskRegistered()
		var last []overlapStep
		value, last = urlPairs(value, snapshot, false, cut, union, payer)
		return closeOverlaps(value, runs, append(steps, last...))
	}
	if !union {
		return basePairsEdits(value, runeSpans(value, spans), nil, rule)
	}
	var edits []sourceEdit
	before := value
	value = basePairsEdits(value, runeSpans(value, spans), &edits, rule)
	steps = append(steps, checkedStep(before, value, edits))
	var closeWrites []sourceEdit
	value, closeWrites = closeOverlapsEdits(value, runs, steps)
	if len(closeWrites) > 0 {
		steps = append(steps, overlapStep{edits: closeWrites})
	}
	if len(prePairs) > 0 {
		value, _ = closePairEdits(value, prePairs, steps[pairStepStart:], nil)
	}
	return value
}

// urlPairs is the last step of privacyText while textRule is off: every URL of s is read with all of its credential-named pairs.
// By then no value shape or registered secret is left that a pair could take a part of; an escaped spelling of a registered
// secret is replaced here first (not in a JSON document, whose strings were read one by one); that read is charged to charge, when
// it is not nil. The steps are for the overlap union and are returned only with record.
func urlPairs(s string, registered []string, structured, cut, record bool, charge *privacyBudget) (string, []overlapStep) {
	if !strings.ContainsAny(s, "=%@") {
		return s, nil
	}
	var steps []overlapStep
	if !structured && len(registered) > 0 && strings.Contains(s, `\`) {
		if charge != nil {
			charge.chargeSpellings(len(s))
		}
		spelled := newSpellingView(s).secretEdits(registered)
		steps = append(steps, overlapStep{edits: spelled})
		s = applySourceEdits(s, spelled)
	}
	// A pair's value can hold the start of another address: the user information of every address goes first.
	inner := innerUserinfo(s)
	steps = append(steps, overlapStep{edits: inner})
	s = applySourceEdits(s, inner)
	rule := urlRule{pairs: true}
	if !record {
		return scanPrivacyTokens(s, true, cut, rule, nil), nil
	}
	var written []writtenToken
	out := scanPrivacyTokens(s, true, cut, rule, func(start, end int, url bool, replacement string) {
		written = append(written, writtenToken{start, end, url, replacement})
	})
	return out, append(steps, catalogStep(s, written, rule))
}

// innerUserinfo replaces the user information of every absolute http or https address in s, also of one inside another URL.
func innerUserinfo(s string) []sourceEdit {
	const mark = "://"
	var edits []sourceEdit
	for next := 0; ; {
		at := strings.Index(s[next:], mark)
		if at < 0 {
			return edits
		}
		first, end := next+at-len("http"), next+at+len(mark)
		if first > 0 && prefixFold(s[first-1:], "https"+mark) {
			first--
		}
		authority := end
		for end < len(s) && strings.IndexByte("/?#\"\\", s[end]) < 0 {
			space, size := textSpaceAt(s, end)
			if space {
				break
			}
			end += size
		}
		if first >= next && urlPrefix(s[first:]) > 1 {
			if start, stop, ok := userinfoSpan(s[first:end]); ok {
				edits = append(edits, sourceEdit{first + start, first + stop, CredentialRedacted})
			}
		}
		next = authority // the authority can end in the scheme of the next address
	}
}

// admittedSecrets is a masker's admitted values as given (their order is the masker's), each once, without the empty string and
// the placeholder.
func admittedSecrets(registered []string) []string {
	admitted := make([]string, 0, len(registered))
	seen := make(map[string]bool, len(registered))
	for _, secret := range registered {
		if secret != "" && secret != CredentialRedacted && !seen[secret] {
			seen[secret] = true
			admitted = append(admitted, secret)
		}
	}
	return admitted
}

// overlapRun is a run of overlapping spans of a text (groupSpans): raw is true when it holds a raw occurrence or replacement,
// escaped when it holds an escaped occurrence; count is the number of spans in it.
type overlapRun struct {
	start, end   int
	raw, escaped bool
	count        int
}

// secretSpan is a span of a text; raw is false for an escaped occurrence of a registered secret.
type secretSpan struct {
	start, end int
	raw        bool
}

// overlapStep is one step of privacyText as edits (sorted, disjoint, in bytes) on the text the step read: applying them gives
// the step's result. opaque holds the source spans of the edits whose rewrite is not known by position (a URL or data URI token
// rewritten as a whole, a whole URL value, a masker's write that is not one marker).
type overlapStep struct {
	edits  []sourceEdit
	opaque [][2]int
}

// writtenToken is a token the URL and data URI catalog rewrote: its span in bytes and the text written for it.
type writtenToken struct {
	start, end  int
	url         bool
	replacement string
}

// groupSpans groups spans into maximal runs of overlapping spans, in order of start; spans that only touch stay apart.
func groupSpans(spans []secretSpan) []overlapRun {
	sort.Slice(spans, func(i, j int) bool {
		if spans[i].start != spans[j].start {
			return spans[i].start < spans[j].start
		}
		return spans[i].end < spans[j].end
	})
	var runs []overlapRun
	for _, span := range spans {
		if n := len(runs); n > 0 && span.start < runs[n-1].end {
			run := &runs[n-1]
			run.end = max(run.end, span.end)
			run.raw = run.raw || span.raw
			run.escaped = run.escaped || !span.raw
			run.count++
			continue
		}
		runs = append(runs, overlapRun{span.start, span.end, span.raw, !span.raw, 1})
	}
	return runs
}

// runEdits writes the placeholder over each run (sorted, disjoint byte spans).
func runEdits(runs [][2]int) []sourceEdit {
	var edits []sourceEdit
	for _, run := range runs {
		edits = append(edits, sourceEdit{run[0], run[1], CredentialRedacted})
	}
	return edits
}

// placeholderStarts are the starts of the placeholders in text, found left to right without overlap.
func placeholderStarts(text string) []int {
	var starts []int
	for at := 0; ; {
		k := strings.Index(text[at:], CredentialRedacted)
		if k < 0 {
			return starts
		}
		starts = append(starts, at+k)
		at += k + len(CredentialRedacted)
	}
}

// omissionStarts are the starts of the omission markers in text, left to right.
func omissionStarts(text string) []int {
	var starts []int
	for at := 0; ; {
		k := strings.Index(text[at:], "<omitted: ")
		if k < 0 {
			return starts
		}
		at += k
		if n := markerEnd(text[at:]); n > 0 {
			starts = append(starts, at)
			at += n
		} else {
			at++
		}
	}
}

// rawSecretRuns are the runs of text the raw secret pass replaces, by position (sorted byte spans): the secrets in order (longest
// first), each found left to right without overlap in every stretch of text that holds no placeholder and no run an earlier
// secret took. Writing the placeholder over these runs gives the raw pass's result on the same text.
func rawSecretRuns(text string, secrets []string) [][2]int {
	var taken [][2]int
	for _, at := range placeholderStarts(text) {
		taken = append(taken, [2]int{at, at + len(CredentialRedacted)})
	}
	var runs [][2]int
	for _, secret := range secrets {
		blocked := append(append([][2]int(nil), taken...), runs...)
		sort.Slice(blocked, func(i, j int) bool {
			return blocked[i][0] < blocked[j][0] || blocked[i][0] == blocked[j][0] && blocked[i][1] < blocked[j][1]
		})
		search := func(first, last int) {
			for first < last {
				k := strings.Index(text[first:last], secret)
				if k < 0 {
					return
				}
				runs = append(runs, [2]int{first + k, first + k + len(secret)})
				first += k + len(secret)
			}
		}
		position := 0
		for _, block := range blocked {
			if block[0] > position {
				search(position, block[0])
			}
			position = max(position, block[1])
		}
		search(position, len(text))
	}
	sort.Slice(runs, func(i, j int) bool { return runs[i][0] < runs[j][0] })
	return runs
}

// secretOccurrences groups every occurrence of the registered secrets in text into maximal runs of overlapping occurrences;
// runs that only touch stay apart. A raw occurrence is each secret found at every position (overlapping and self-overlapping
// ones included); one that holds a byte of a placeholder already in text is not one. With view (the decoded view of text), an
// escaped occurrence is a secret match of the view whose source holds at least one escape (secretMatches); its source span is
// the occurrence.
func secretOccurrences(text string, secrets []string, view *spellingView) []overlapRun {
	held := placeholderStarts(text)
	var spans []secretSpan
	for _, secret := range secrets {
		for at := 0; ; {
			k := strings.Index(text[at:], secret)
			if k < 0 {
				break
			}
			start := at + k
			end := start + len(secret)
			// The first placeholder that ends after start: the occurrence is kept when it starts at or after end.
			h := sort.SearchInts(held, start-len(CredentialRedacted)+1)
			if h == len(held) || held[h] >= end {
				spans = append(spans, secretSpan{start, end, true})
			}
			at = start + 1
		}
	}
	if view != nil {
		view.secretMatches(secrets, true, func(first, last int) {
			spans = append(spans, secretSpan{view.source[first], view.source[last], false})
		})
	}
	return groupSpans(spans)
}

// overlapRuns are the runs of overlapping registered-secret occurrences of text (as privacyText receives it) that the overlap
// union closes: the runs of secretOccurrences that hold at least one raw occurrence. view adds the escaped occurrences (the view
// joinedEdits read for this same text). A text with no registered secret is not read. The read is charged to the text budget
// (the text's length in bytes), once, exactly when one of these runs holds two or more occurrences; exhaustion fails closed.
func overlapRuns(text string, secrets []string, view *spellingView, charge *privacyBudget) []overlapRun {
	if len(secrets) == 0 {
		return nil
	}
	var runs []overlapRun
	several := false
	for _, run := range secretOccurrences(text, secrets, view) {
		if run.raw {
			runs = append(runs, run)
			several = several || run.count >= 2
		}
	}
	if several && charge != nil {
		charge.chargeSpellings(len(text))
	}
	return runs
}

// joinedEdits are the joined edits of a text before its raw steps (a text that is neither a whole URL value nor a JSON
// document), as sorted, disjoint edits that each write the placeholder: an escaped spelling of a registered secret that a raw
// replacement overlaps is replaced whole, together with that replacement, as one placeholder. Three sets are read on text: the
// escaped runs (secret matches of the decoded view whose source holds an escape, overlapping ones coalesced), the runs the raw
// secret pass replaces (rawSecretRuns), and the URL catalog's userinfo and sensitive query value edits (spellingURL) of each URL
// token that an escaped run overlaps (an enclosing closing single quote outside the token; an edit stops before an omission
// marker). They are grouped by position (overlap joins, touching stays apart), and each group that holds an escaped run and a
// raw replacement or URL edit is returned; nothing else is.
//
// A text with no backslash, or with no registered secret, is not read. Otherwise the read is charged to the text budget (the
// text's length in bytes) before the view is built; exhaustion fails closed. The view read is returned for overlapRuns. words is as
// in urlRule.
func joinedEdits(text string, secrets []string, charge *privacyBudget, words bool) ([]sourceEdit, *spellingView) {
	if !strings.Contains(text, `\`) || len(secrets) == 0 {
		return nil, nil
	}
	if charge != nil {
		charge.chargeSpellings(len(text))
	}
	v := newSpellingView(text)
	escaped := v.secretRuns(secrets, true)
	if len(escaped) == 0 {
		return nil, &v
	}
	var spans []secretSpan
	for _, run := range escaped {
		spans = append(spans, secretSpan{run[0], run[1], false})
	}
	for _, run := range rawSecretRuns(text, secrets) {
		spans = append(spans, secretSpan{run[0], run[1], true})
	}
	omissions := omissionStarts(text)
	privacyTokens(text, true, true, func(start, stop int, url bool) {
		if !url {
			return
		}
		// privacyTokens leaves an enclosing closing single quote outside the token; the overlap test reads the token with it.
		end := stop
		if stop < len(text) && text[stop] == '\'' && start > 0 && text[start-1] == '\'' {
			end++
		}
		meets := false
		for _, run := range escaped {
			if run[0] < end && start < run[1] {
				meets = true
				break
			}
		}
		if !meets {
			return
		}
		spellingURL(text[start:stop], words, func(first, last int, _ string) {
			if first >= last {
				return
			}
			first, last = start+first, start+last
			for _, marker := range omissions {
				if first <= marker && marker < last {
					last = marker
					break
				}
			}
			if last > first {
				spans = append(spans, secretSpan{first, last, true})
			}
		})
	})
	var edits []sourceEdit
	for _, group := range groupSpans(spans) {
		if group.escaped && group.raw {
			edits = append(edits, sourceEdit{group.start, group.end, CredentialRedacted})
		}
	}
	return edits, &v
}

// wholeMarker reports that s is exactly one placeholder or omission marker.
func wholeMarker(s string) bool { return s != "" && markerEnd(s) == len(s) }

// catalogStep is the URL and data URI catalog's rewrite of text as a step. A token's edits are exact when known by position: a
// URL token whose userinfo and sensitive query value edits (spellingURL) write exactly the catalog's replacement gives those
// edits, and a token replaced whole by one marker gives one edit. Any other rewrite (a URL path or fragment pair, a data URI in a
// query value, anything else not recorded by position) is one edit over the whole token (or the whole URL value), and opaque.
// rule is what the rewrite was made with.
func catalogStep(text string, written []writtenToken, rule urlRule) overlapStep {
	var step overlapStep
	for _, token := range written {
		if token.url {
			core := text[token.start:token.end]
			rewritten, _, fine := framedURLWithEdits(core, false, rule)
			if rewritten == token.replacement && applySourceEdits(core, fine) == token.replacement {
				for _, e := range fine {
					step.edits = append(step.edits, sourceEdit{token.start + e.start, token.start + e.end, e.text})
				}
				continue
			}
		}
		step.edits = append(step.edits, sourceEdit{token.start, token.end, token.replacement})
		if !wholeMarker(token.replacement) {
			step.opaque = append(step.opaque, [2]int{token.start, token.end})
		}
	}
	return step
}

// coalesceEdits merges sorted edits that overlap into one edit over their union, written as the placeholder unless both write
// the same text. Touching edits stay apart.
func coalesceEdits(edits []sourceEdit) []sourceEdit {
	var merged []sourceEdit
	for _, e := range edits {
		if n := len(merged); n > 0 && e.start < merged[n-1].end {
			last := &merged[n-1]
			last.end = max(last.end, e.end)
			if last.text != e.text {
				last.text = CredentialRedacted
			}
			continue
		}
		merged = append(merged, e)
	}
	return merged
}

// checkedStep is a step whose edits on before are expected to write after. When they do not (a write the edits do not describe),
// the step is one opaque edit over the bytes that differ (diffStep): fail closed.
func checkedStep(before, after string, edits []sourceEdit) overlapStep {
	if applySourceEdits(before, edits) == after {
		return overlapStep{edits: edits}
	}
	return diffStep(before, after)
}

// diffStep is one opaque edit from the first to the last byte where before and after differ, on rune boundaries.
func diffStep(before, after string) overlapStep {
	if before == after {
		return overlapStep{}
	}
	prefix := 0
	for prefix < len(before) && prefix < len(after) && before[prefix] == after[prefix] {
		prefix++
	}
	for prefix > 0 && (prefix < len(before) && !utf8.RuneStart(before[prefix]) || prefix < len(after) && !utf8.RuneStart(after[prefix])) {
		prefix--
	}
	suffix := 0
	for suffix < len(before)-prefix && suffix < len(after)-prefix && before[len(before)-1-suffix] == after[len(after)-1-suffix] {
		suffix++
	}
	for suffix > 0 && (!utf8.RuneStart(before[len(before)-suffix]) || !utf8.RuneStart(after[len(after)-suffix])) {
		suffix--
	}
	end := len(before) - suffix
	return overlapStep{
		edits:  []sourceEdit{{prefix, end, after[prefix : len(after)-suffix]}},
		opaque: [][2]int{{prefix, end}},
	}
}

// maskStep is the registered masker's rewrite of before (into after) as a step. The masker is applied to each piece it may
// rewrite on its own: the image in before of each run (the runs mapped through the steps so far), and each run of overlapping
// raw occurrences of the registered secrets in before; overlapping pieces are one piece. A piece the masker writes as exactly
// one marker is an edit known by position; any other write is opaque, so a run it holds becomes one placeholder over the whole
// written piece. When the pieces do not reproduce after, the step is one opaque edit over the bytes that differ (diffStep).
func maskStep(before, after string, mask func(string) string, runs []overlapRun, steps []overlapStep, secrets []string) overlapStep {
	if before == after {
		return overlapStep{}
	}
	pieces := runImages(runs, steps)
	for _, run := range secretOccurrences(before, secrets, nil) {
		pieces = append(pieces, [2]int{run.start, run.end})
	}
	sort.Slice(pieces, func(i, j int) bool { return pieces[i][0] < pieces[j][0] })
	var merged [][2]int
	for _, piece := range pieces {
		if piece[0] >= piece[1] {
			continue
		}
		if n := len(merged); n > 0 && piece[0] < merged[n-1][1] {
			merged[n-1][1] = max(merged[n-1][1], piece[1])
			continue
		}
		merged = append(merged, piece)
	}
	var step overlapStep
	for _, piece := range merged {
		original := before[piece[0]:piece[1]]
		masked := mask(original)
		if masked == original {
			continue
		}
		step.edits = append(step.edits, sourceEdit{piece[0], piece[1], masked})
		if !wholeMarker(masked) {
			step.opaque = append(step.opaque, piece)
		}
	}
	if applySourceEdits(before, step.edits) == after {
		return step
	}
	return diffStep(before, after)
}

// runImages are the runs' spans carried through the steps (mapSpans), in the text the last step wrote.
func runImages(runs []overlapRun, steps []overlapStep) [][2]int {
	spans := make([][2]int, len(runs))
	for i, run := range runs {
		spans[i] = [2]int{run.start, run.end}
	}
	for _, step := range steps {
		spans = mapSpans(spans, step.edits)
	}
	return spans
}

// mapSpans is the image of each span of a text in the text the sorted, disjoint edits write from it: the smallest span that
// holds every byte the span's bytes became. A span end inside an edit's source moves to that edit's written start (a start) or
// written end (an end); every other position moves by the length change of the edits before it. An edit that writes without
// reading (an empty source) is inside an image only when the span holds the bytes on both sides of it.
func mapSpans(spans [][2]int, edits []sourceEdit) [][2]int {
	if len(edits) == 0 {
		return spans
	}
	shifts := make([]int, len(edits)+1)
	for k, e := range edits {
		shifts[k+1] = shifts[k] + len(e.text) - (e.end - e.start)
	}
	image := func(position int, isEnd bool) int {
		character := position
		if isEnd {
			character--
		}
		k := sort.Search(len(edits), func(j int) bool { return edits[j].start > character }) - 1
		if k >= 0 && character < edits[k].end {
			if isEnd {
				return edits[k].start + shifts[k] + len(edits[k].text)
			}
			return edits[k].start + shifts[k]
		}
		if isEnd {
			return character + shifts[k+1] + 1
		}
		return character + shifts[k+1]
	}
	out := make([][2]int, len(spans))
	for i, span := range spans {
		out[i] = [2]int{image(span[0], false), image(span[1], true)}
	}
	return out
}

// closeOverlaps is the overlap union, after every step of privacyText: each run of overlapping registered-secret occurrences
// (overlapRuns, on the text privacyText received) becomes one placeholder in value, and nothing outside the runs changes but the
// tokens the fail-closed rule replaces whole. Each run is carried through every step by position (mapSpans). It is written as
// one placeholder over its image unless, at some step, one edit's source holds the whole run (it is then inside that edit's
// marker). A run whose span meets an opaque edit of a step (a rewrite not known by position) is never kept at that step: its
// image then holds the whole written token or value, which becomes one placeholder with the rest of the run. Images that overlap
// are written as one placeholder; images that touch stay apart.
func closeOverlaps(value string, runs []overlapRun, steps []overlapStep) string {
	out, _ := closeOverlapsEdits(value, runs, steps)
	return out
}

func closeOverlapsEdits(value string, runs []overlapRun, steps []overlapStep) (string, []sourceEdit) {
	if len(runs) == 0 {
		return value, nil
	}
	spans := make([][2]int, len(runs))
	for i, run := range runs {
		spans[i] = [2]int{run.start, run.end}
	}
	keep := make([]bool, len(runs))
	for _, step := range steps {
		edits := step.edits
		for i, span := range spans {
			opaque := false
			for _, o := range step.opaque {
				if o[0] < span[1] && span[0] < o[1] {
					opaque = true
					break
				}
			}
			if opaque {
				continue
			}
			k := sort.Search(len(edits), func(j int) bool { return edits[j].start > span[0] }) - 1
			if k >= 0 && edits[k].start <= span[0] && span[1] <= edits[k].end {
				t := edits[k].text
				if wholeMarker(t) || (len(t) >= 2 && (t[0] == '"' || t[0] == '\'') && t[0] == t[len(t)-1] && wholeMarker(t[1:len(t)-1])) {
					keep[i] = true
				}
			}
		}
		spans = mapSpans(spans, edits)
	}
	var writes []sourceEdit
	for i, span := range spans {
		if keep[i] || span[0] >= span[1] {
			continue
		}
		if n := len(writes); n > 0 && span[0] < writes[n-1].end {
			writes[n-1].end = max(writes[n-1].end, span[1])
			continue
		}
		writes = append(writes, sourceEdit{span[0], span[1], CredentialRedacted})
	}
	edits := writes[:0]
	for _, w := range writes {
		if value[w.start:w.end] != CredentialRedacted {
			edits = append(edits, w)
		}
	}
	return applySourceEdits(value, edits), edits
}

func closePairEdits(value string, pairEdits []sourceEdit, steps []overlapStep, covered []sourceEdit) (string, []sourceEdit) {
	if len(pairEdits) == 0 {
		return value, nil
	}
	spans := make([][2]int, len(pairEdits))
	reps := make([]string, len(pairEdits))
	for i, e := range pairEdits {
		spans[i] = [2]int{e.start, e.end}
		reps[i] = e.text
	}
	keep := make([]bool, len(pairEdits))
	touched := make([]bool, len(pairEdits))
	for _, step := range steps {
		edits := step.edits
		if len(edits) == 0 {
			continue
		}
		for i, span := range spans {
			if keep[i] {
				continue
			}
			opaque := false
			for _, o := range step.opaque {
				if o[0] < span[1] && span[0] < o[1] {
					opaque = true
					break
				}
			}
			if opaque {
				touched[i] = true
				continue
			}
			k := sort.Search(len(edits), func(j int) bool { return edits[j].start > span[0] }) - 1
			if k >= 0 && edits[k].start <= span[0] && span[1] <= edits[k].end {
				keep[i] = true
				continue
			}
			if (k >= 0 && edits[k].end > span[0]) || (k+1 < len(edits) && edits[k+1].start < span[1]) {
				touched[i] = true
			}
		}
		spans = mapSpans(spans, edits)
	}
	if len(covered) > 0 {
		for i, span := range spans {
			if keep[i] {
				continue
			}
			k := sort.Search(len(covered), func(j int) bool { return covered[j].start > span[0] }) - 1
			if k >= 0 && covered[k].start <= span[0] && span[1] <= covered[k].end {
				keep[i] = true
			}
		}
	}
	var writes []sourceEdit
	for i, span := range spans {
		if keep[i] || span[0] >= span[1] {
			continue
		}
		written := reps[i]
		if touched[i] {
			written = CredentialRedacted
		}
		if n := len(writes); n > 0 && span[0] < writes[n-1].end {
			writes[n-1].end = max(writes[n-1].end, span[1])
			writes[n-1].text = CredentialRedacted
			continue
		}
		writes = append(writes, sourceEdit{span[0], span[1], written})
	}
	edits := writes[:0]
	for _, w := range writes {
		if value[w.start:w.end] != w.text {
			edits = append(edits, w)
		}
	}
	return applySourceEdits(value, edits), edits
}

// querySecrets uses the same framing/name decoding as export-time URL handling.
func querySecrets(rawURL string) []string {
	// ParseRequestURI is not used: relative references are valid and names may
	// contain apostrophes/question marks. Only split the first ? before #.
	_, _, query, _, _ := splitURL(rawURL)
	var found []string
	for _, pair := range queryPairs(query) {
		if pair.equals != "" && queryCredentialKey(pair.name) {
			found = append(found, pair.value)
		}
	}
	// URL userinfo is also a credential crossing the transport.
	if parsed, err := url.Parse(rawURL); err == nil && parsed.User != nil {
		if password, ok := parsed.User.Password(); ok {
			found = append(found, password)
		}
	}
	return found
}
