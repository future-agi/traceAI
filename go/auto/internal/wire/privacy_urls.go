package wire

import (
	"net/url"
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
	if !strings.Contains(s, "%") && (!plus || !strings.Contains(s, "+")) {
		return strings.ToValidUTF8(s, "�")
	}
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
func urlTokenEnd(s string) int {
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
		space, size := textSpaceAt(s, i)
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
// before classifying any value.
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

func isURLValue(value string) bool {
	if urlTokenEnd(value) == len(value) && len(value) > 0 {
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
	return candidate != value && urlTokenEnd(candidate) == len(candidate)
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
		} else if raw[i] == '%' && i+2 < len(raw) && isHex(raw[i+1]) && isHex(raw[i+2]) {
			buf = append(buf, byte(hexDigit(raw[i+1])<<4|hexDigit(raw[i+2])))
			bStarts = append(bStarts, i)
			bEnds = append(bEnds, i+3)
			i += 3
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
		after, gap := k, k
		for gap < len(s) {
			if width := escapedSpace(s, gap); width > 0 {
				gap += width
				continue
			}
			c, size := utf8.DecodeRuneInString(s[gap:])
			if !lineSpace(c) {
				break
			}
			gap += size
		}
		if gap < len(s) && (s[gap] == '=' || s[gap] == ':' || prefixASCII(s[gap:], "%3d")) {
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
		end := -1
		if s[i]|0x20 == 'd' {
			end = dataMatchEnd(s, i)
		}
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

// querySecrets uses the same framing/name decoding as export-time URL handling.
func querySecrets(rawURL string) []string {
	// ParseRequestURI is not used: relative references are valid and names may
	// contain apostrophes/question marks. Only split the first ? before #.
	_, _, query, _, _ := splitURL(rawURL)
	var found []string
	pairs := queryPairs(query)
	user := queryUser(pairs)
	for _, pair := range pairs {
		if pair.equals != "" && hiddenQueryValue(pair.name, pair.value, user) {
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
