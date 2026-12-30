package wire

// The shared credential rule on one text: the text is read as it is and with its escapes undone, every step records edits on
// the original, and the edits are written once. A text without edits is not changed by a single byte.
import (
	"cmp"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"
)

const (
	// longLine bounds how much of a line the rule looks at to understand one value.
	longLine = 4096
	// longBracket bounds how far a closing bracket is looked for.
	longBracket = 1 << 14
	// viewLevels is how many levels of escapes are undone.
	viewLevels = 4
)

// ruleBudgetExceeded is raised when a text costs far more reads than its length allows; the text is then hidden whole.
type ruleBudgetExceeded struct{}

// ruleText is one view of a text while the rule reads it.
type ruleText struct {
	s    string
	work int
	urls [][2]int // http URLs, and relative ones after a blank
	near [][2]int // URLs of every scheme, and host.tld/path without one
	// kinds are the names read so far: a text repeats few of them often.
	kinds map[string]credentialKind

	// What is known about the line that was read last. Names are read from left to right, so each part of a line is read once.
	line   [2]int
	ahead  [2]int // from here to there no line ends
	quotes struct {
		line, at int
		open     byte
	}
	brackets struct {
		line, at int
		open     []byte
	}
	questions struct{ line, at int }
	setting   struct {
		line, first, second, at int
		failed                  bool
	}
	closing struct {
		quote           string
		from, limit, at int
	}
	curl    int // up to here the line after a curl has been read
	section int // the end of the first [section] line, -1 when there is none, -2 before the first look
}

func newRuleText(s string) *ruleText {
	t := &ruleText{s: s, work: 256*len(s) + 1<<22, line: [2]int{0, -1}, ahead: [2]int{0, -1}, section: -2}
	t.quotes.line, t.brackets.line, t.questions.line, t.setting.line = -1, -1, -1, -1
	return t
}

// kindOf is kindOfName with a memory.
func (t *ruleText) kindOf(name string) credentialKind {
	if len(name) < 2 || !maybeCredential(name) {
		return credentialKind{}
	}
	kind, known := t.kinds[name]
	if !known {
		if kind = kindOfName(name); t.kinds == nil || len(t.kinds) >= 1024 {
			t.kinds = map[string]credentialKind{}
		}
		t.kinds[name] = kind
	}
	return kind
}

func (t *ruleText) charge(n int) {
	if t.work -= n; t.work < 0 {
		panic(ruleBudgetExceeded{})
	}
}

// byteAt is the byte at i, or 0 outside the text.
func (t *ruleText) byteAt(i int) byte {
	if i < 0 || i >= len(t.s) {
		return 0
	}
	return t.s[i]
}

func (t *ruleText) has(prefix string, i int) bool {
	return i <= len(t.s) && strings.HasPrefix(t.s[i:], prefix)
}

func (t *ruleText) findLine(i int) {
	if i < t.line[0] || i > t.line[1] {
		t.line[0] = strings.LastIndexAny(t.s[:i], "\r\n") + 1
		t.line[1] = len(t.s)
		if end := strings.IndexAny(t.s[i:], "\r\n"); end >= 0 {
			t.line[1] = i + end
		}
	}
}
func (t *ruleText) lineStart(i int) int { t.findLine(i); return t.line[0] }
func (t *ruleText) lineEnd(i int) int   { t.findLine(i); return t.line[1] }

// lineBefore is the text of the line before i, without the blanks around it.
func (t *ruleText) lineBefore(i int) string { return strings.Trim(t.s[t.lineStart(i):i], " \t") }

// skipBlanks goes over spaces and tabs, at most most of them (0: all).
func (t *ruleText) skipBlanks(i, most int) int {
	from := i
	for i < len(t.s) && isBlank(t.s[i]) && (most == 0 || i-from < most) {
		i++
	}
	return i
}

func (t *ruleText) blankAt(i int) bool { return i >= 0 && i < len(t.s) && isBlank(t.s[i]) }

// backWindow is where the last count characters before end begin.
func backWindow(s string, end, count int) int {
	at := end
	for ; count > 0 && at > 0; count-- {
		at--
		for at > 0 && !utf8.RuneStart(s[at]) {
			at--
		}
	}
	return at
}

// openQuote is the quote that is open at i on its line, or 0. An apostrophe or an inch mark after a letter or a digit opens
// nothing.
func (t *ruleText) openQuote(i int) byte {
	q := &t.quotes
	if start := t.lineStart(i); q.line != start || i < q.at {
		q.line, q.at, q.open = start, start, 0
	}
	for q.at < i {
		switch c := t.s[q.at]; {
		case c == '\\':
			q.at++
		case c != '"' && c != '\'':
		case q.open == c:
			q.open = 0
		case q.open == 0 && !isAlnum(t.byteAt(q.at-1)):
			q.open = c
		}
		q.at++
	}
	return q.open
}

// openBracket is the bracket that is open at i on its line, or 0.
func (t *ruleText) openBracket(i int) byte {
	b := &t.brackets
	if start := t.lineStart(i); b.line != start || i < b.at {
		b.line, b.at, b.open = start, start, b.open[:0]
	}
	for ; b.at < i; b.at++ {
		switch c := t.s[b.at]; c {
		case '(', '[', '{':
			b.open = append(b.open, c)
		case ')', ']', '}':
			if len(b.open) > 0 {
				b.open = b.open[:len(b.open)-1]
			}
		}
	}
	if len(b.open) == 0 {
		return 0
	}
	return b.open[len(b.open)-1]
}

// questionBefore reports a question mark before i on its line.
func (t *ruleText) questionBefore(i int) bool {
	start := t.lineStart(i)
	if t.questions.line != start {
		at := strings.IndexByte(t.s[start:t.line[1]], '?')
		if at < 0 {
			at = len(t.s)
		}
		t.questions.line, t.questions.at = start, start+at
	}
	return t.questions.at < i
}

// joinEdits sorts edits and joins those that overlap into one over their union, with the replacement of the first.
func joinEdits(edits []sourceEdit) []sourceEdit {
	if len(edits) < 2 {
		return edits
	}
	slices.SortStableFunc(edits, func(a, b sourceEdit) int {
		return cmp.Or(cmp.Compare(a.start, b.start), cmp.Compare(b.end, a.end), cmp.Compare(len(b.text), len(a.text)))
	})
	out := edits[:1]
	for _, e := range edits[1:] {
		if last := &out[len(out)-1]; e.start < last.end {
			last.end = max(last.end, e.end)
			continue
		}
		out = append(out, e)
	}
	return out
}

// ruleView is a text with some levels of escapes undone. start and end give, for each byte, the place of its character in the
// original text; nil when nothing was undone.
type ruleView struct {
	text       string
	start, end []int32
}

func (v ruleView) source(start, end int) (int, int) {
	if v.start == nil {
		return start, end
	}
	return int(v.start[start]), int(v.end[end-1])
}

var htmlEntities = map[string]string{"quot": `"`, "amp": "&", "lt": "<", "gt": ">", "apos": "'", "nbsp": " "}
var styleTags = regexp.MustCompile(`^</?(?:b|strong|i|em|u|code|span|font|kbd)(?:[ \t][^<>]{0,200})?>`)

// escapeStart are the bytes an escape can begin with; the last five begin the UTF-8 form of quotes, blanks and wide signs.
var escapeStart = [256]bool{'\\': true, '%': true, '&': true, '<': true, 0x1b: true, 0xc2: true, 0xe1: true, 0xe2: true, 0xe3: true, 0xef: true}

// readEscape reads one escape at s[i]: the text it stands for, its width, and whether it stands for something else than itself.
// The width is 0 when no escape starts there.
func readEscape(s string, i int) (text string, width int, undone bool) {
	c := s[i]
	if c >= utf8.RuneSelf {
		switch r, size := utf8.DecodeRuneInString(s[i:]); r {
		case '\u201c', '\u201d', '\u201e', '\u00ab', '\u00bb':
			return `"`, size, true
		case '\u2018', '\u2019', '\u201a':
			return "'", size, true
		case '\uff1d':
			return "=", size, true
		case '\uff1a':
			return ":", size, true
		case '\u200b', '\u200c', '\u200d', '\u2060', '\ufeff':
			return "", size, true
		case '\u00a0', '\u1680', '\u202f', '\u205f', '\u3000':
			return " ", size, true
		default:
			if r >= 0x2000 && r <= 0x200a {
				return " ", size, true
			}
		}
		return "", 0, false
	}
	code := func(digits string, base, width int) (string, int, bool) {
		n := 0
		for k := range len(digits) {
			n = n*base + hexDigit(digits[k])
		}
		if n >= 32 && n < 127 || n == 160 {
			return string(rune(n)), width, true
		}
		return "", width, false
	}
	switch rest := s[i:]; c {
	case '\\':
		switch {
		case len(rest) >= 6 && rest[1] == 'u' && every(rest[2:6], isHex):
			return code(rest[2:6], 16, 6)
		case len(rest) >= 4 && rest[1] == 'x' && every(rest[2:4], isHex):
			return code(rest[2:4], 16, 4)
		case len(rest) >= 2:
			switch rest[1] {
			case 'n':
				return "\n", 2, true
			case 'r':
				return "\r", 2, true
			case 't':
				return "\t", 2, true
			case '"', '\'', '/', '\\', '`':
				return rest[1:2], 2, true
			}
		}
	case '%':
		if len(rest) >= 3 && rest[1] >= '2' && rest[1] <= '7' && isHex(rest[2]) {
			return code(rest[1:3], 16, 3)
		}
	case '&':
		end := strings.IndexByte(rest[:min(len(rest), 9)], ';')
		if end < 2 {
			break
		}
		name := rest[1:end]
		if text, ok := htmlEntities[name]; ok {
			return text, end + 1, true
		}
		if digits := strings.TrimPrefix(name, "#x"); digits != name && len(digits) <= 5 && every(digits, isHex) {
			return code(digits, 16, end+1)
		}
		if digits := strings.TrimPrefix(name, "#"); digits != name && len(digits) <= 5 && every(digits, isDigit) {
			return code(digits, 10, end+1)
		}
	case 0x1b:
		if len(rest) > 1 && rest[1] == '[' {
			end := 2
			for end < len(rest) && end < 18 && (isDigit(rest[end]) || rest[end] == ';') {
				end++
			}
			if end < len(rest) && rest[end] == 'm' {
				return "", end + 1, true
			}
		}
	case '<':
		if len(rest) > 2 && (rest[1] == '/' || isLower(rest[1])) {
			if tag := styleTags.FindString(rest[:min(len(rest), 900)]); tag != "" {
				return "", len(tag), true
			}
		}
	}
	return "", 0, false
}

func isHex(c byte) bool { return hexDigit(c) >= 0 }

// undoEscapes undoes one level of escapes. It reports false when the text holds none.
func (v ruleView) undoEscapes() (ruleView, bool) {
	s := v.text
	first := -1
	for i := range len(s) {
		if escapeStart[s[i]] {
			if _, width, undone := readEscape(s, i); width > 0 && undone {
				first = i
				break
			}
		}
	}
	if first < 0 {
		return v, false
	}
	var text strings.Builder
	text.Grow(len(s))
	start, end := make([]int32, 0, len(s)), make([]int32, 0, len(s))
	keep := func(from, to int) {
		text.WriteString(s[from:to])
		if v.start != nil {
			start, end = append(start, v.start[from:to]...), append(end, v.end[from:to]...)
			return
		}
		for from < to {
			_, size := utf8.DecodeRuneInString(s[from:])
			for range size {
				start, end = append(start, int32(from)), append(end, int32(from+size))
			}
			from += size
		}
	}
	kept := 0
	for i := first; i < len(s); {
		read, width, undone := "", 0, false
		if escapeStart[s[i]] {
			read, width, undone = readEscape(s, i)
		}
		if width == 0 {
			i++
			continue
		}
		if !undone {
			i += width
			continue
		}
		keep(kept, i)
		from, to := ruleView{s, v.start, v.end}.source(i, i+width)
		text.WriteString(read)
		for range len(read) {
			start, end = append(start, int32(from)), append(end, int32(to))
		}
		i += width
		kept = i
	}
	keep(kept, len(s))
	return ruleView{text.String(), start, end}, true
}

// ruleEdits are the edits of the shared rule for one text that is no JSON. cut is true for a text that begins like JSON. escaped,
// when given, adds edits on the text with its escapes undone.
func ruleEdits(s string, cut bool, escaped func(text string) []sourceEdit) (edits []sourceEdit) {
	defer func() {
		if r := recover(); r != nil {
			if _, over := r.(ruleBudgetExceeded); !over {
				panic(r)
			}
			edits = []sourceEdit{{0, len(s), CredentialRedacted}}
		}
	}()
	view, more := ruleView{text: s}, true
	for level := 0; more && level <= viewLevels; level++ {
		put := func(start, end int, text string) {
			if start < end {
				from, to := view.source(start, end)
				edits = append(edits, sourceEdit{from, to, text})
			}
		}
		newRuleText(view.text).edits(cut, level, put)
		if level > 0 && escaped != nil {
			for _, e := range escaped(view.text) {
				put(e.start, e.end, e.text)
			}
		}
		view, more = view.undoEscapes()
	}
	return edits
}

type putEdit func(start, end int, text string)

func (t *ruleText) edits(cut bool, level int, put putEdit) {
	hide := func(start, end int) { put(start, end, CredentialRedacted) }
	t.shapesAndURLs(hide)
	if cut && level == 0 {
		memberEdits(t.s, put)
	} else if cut {
		looseMembers(t.s, hide)
	}
	t.near = hostSpans(t.s)
	t.pairEdits(put)
	t.flagEdits(hide)
	t.formEdits(hide)
}

// shapesAndURLs hides the known shapes and the credentials in URLs.
func (t *ruleText) shapesAndURLs(hide func(start, end int)) {
	var whole []byte
	shapeEdits(t.s, func(start, end int) {
		hide(start, end)
		if whole == nil {
			whole = []byte(t.s)
		}
		for i := start; i < end; i++ {
			whole[i] = 'x'
		}
	})
	t.urls = urlSpans(t.s)
	t.urlEdits(hide)
	if whole != nil {
		// A known shape is one word for the URL steps, blanks included.
		plain := newRuleText(string(whole))
		plain.urls = urlSpans(plain.s)
		plain.urlEdits(hide)
	}
}

// URLs ----------------------------------------------------------------------------------------------------------------------

// urlByte is the width of the URL character at s[i], 0 where a URL ends. A marker counts as part of the URL.
func urlByte(s string, i int, more string) int {
	switch c := s[i]; {
	case c == '<':
		if more == "" || strings.HasPrefix(s[i:], CredentialRedacted) {
			return markerEnd(s[i:])
		}
		return 0
	case c == '"' || c == '>' || c == '\\' || strings.IndexByte(more, c) >= 0:
		return 0
	}
	space, size := spaceAt(s, i)
	if space {
		return 0
	}
	return size
}

// urlSpans are the http URLs of a text, and the paths and queries after a blank or at its start.
func urlSpans(s string) [][2]int {
	var spans [][2]int
	for i := 0; i < len(s); {
		width := 0
		switch s[i] {
		case 'h', 'H':
			if prefixASCII(s[i:], "http://") {
				width = 7
			} else if prefixASCII(s[i:], "https://") {
				width = 8
			}
		case '/', '?':
			if i == 0 {
				width = 1
			} else if r, _ := utf8.DecodeLastRuneInString(s[:i]); ruleSpace(r) {
				width = 1
			}
		}
		if width == 0 {
			i++
			continue
		}
		end := i + width
		for end < len(s) {
			size := urlByte(s, end, "")
			if size == 0 {
				break
			}
			end += size
		}
		if end == i+width {
			i++
			continue
		}
		spans = append(spans, [2]int{i, end})
		i = end
	}
	return spans
}

func schemeByte(c byte) bool { return isAlnum(c) || c == '+' || c == '.' || c == '-' }

// hostSpans are the URLs of every scheme and the forms host.tld/path without one.
func hostSpans(s string) [][2]int {
	var spans [][2]int
	for i := 0; i < len(s); {
		if !schemeByte(s[i]) {
			i++
			continue
		}
		first := i
		i = runEnd(s, i, schemeByte)
		from, scheme := 0, strings.HasPrefix(s[i:], "://")
		if scheme {
			for first < i && !isLetter(s[first]) {
				first++
			}
			if from = i + 3; first == i {
				continue
			}
		} else if i == len(s) || s[i] != ':' && s[i] != '/' {
			continue
		} else if first, from = hostStart(s, first, i); first < 0 {
			continue
		}
		stop := from
		for stop < len(s) && (scheme || s[stop] != '<') {
			size := urlByte(s, stop, "'`")
			if size == 0 {
				break
			}
			stop += size
		}
		if stop > from {
			spans = append(spans, [2]int{first, stop})
			i = stop
		}
	}
	return spans
}

// hostStart reads the run s[start:stop] as host.tld with an optional port and a slash after it: where the host begins and where
// its path begins, or -1.
func hostStart(s string, start, stop int) (int, int) {
	from := stop
	if s[from] == ':' {
		port := runEnd(s, from+1, isDigit)
		if port == from+1 || port-from > 6 {
			return -1, 0
		}
		from = port
	}
	if from >= len(s) || s[from] != '/' {
		return -1, 0
	}
	start += strings.LastIndexByte(s[start:stop], '+') + 1
	// Nothing of a longer name, a path or an address may stand before the host.
	if start > 0 && strings.IndexByte("_/@", s[start-1]) >= 0 {
		return -1, 0
	}
	labels := strings.Split(s[start:stop], ".")
	last := labels[len(labels)-1]
	if len(labels) < 2 || len(last) < 2 || len(last) > 12 || !every(last, isLetter) {
		return -1, 0
	}
	for _, label := range labels {
		if label == "" {
			return -1, 0
		}
	}
	return start, from + 1
}

// hiddenQueryValue decides for one pair of a URL query, its name and value decoded.
func hiddenQueryValue(name, value string, user bool) bool {
	if privacyRules.signed[foldName(name)] || publishedName(name) {
		return true
	}
	if value == "" || !maybeCredential(name) || !newName(name) {
		return false
	}
	kind := kindOfName(name)
	if kind.last == "pass" && user {
		kind = ownedPass(kind, name)
	}
	return hiddenInQuotes(value, kind)
}

func queryUser(pairs []queryPair) bool {
	for _, pair := range pairs {
		if pair.equals != "" && pair.value != "" && credentialWords.userNames[foldName(pair.name)] {
			return true
		}
	}
	return false
}

// queryEdits are the hidden query values of the URL url, which stands at offset at.
func queryEdits(url string, at int, hide func(start, end int)) {
	base, question, query, _, _ := splitURL(url)
	if question == "" || !strings.Contains(query, "=") {
		return
	}
	pairs := queryPairs(query)
	user := queryUser(pairs)
	at += len(base) + 1
	for _, pair := range pairs {
		start := at + len(pair.rawName) + len(pair.equals)
		at = start + len(pair.rawValue) + 1
		if pair.equals != "" && pair.rawValue != CredentialRedacted && hiddenQueryValue(pair.name, pair.value, user) {
			hide(start, at-1)
		}
	}
}

func (t *ruleText) urlEdits(hide func(start, end int)) {
	for _, span := range t.urls {
		queryEdits(t.s[span[0]:span[1]], span[0], hide)
	}
	t.userinfoEdits(hide)
}

var (
	portLike     = regexp.MustCompile(`^(?:[0-9]{1,5}|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\{[A-Za-z_][A-Za-z0-9_]*\}|PORT|<[a-z_]+>)$`)
	imageVersion = regexp.MustCompile(`^(?:sha256:|v[0-9]|[0-9]+[.][0-9]+[.][0-9]+(?:[^.0-9]|$))`)
	variableInfo = regexp.MustCompile(`^(?:\$\{?[A-Za-z_]+\}?|\{[A-Za-z_]+\}|<[a-z_]+>)$`)
	userNouns    = wordSet{"username": true, "name": true, "benutzer": true, "usuario": true}
)

// userinfoEdits hides scheme://info@ when the info holds a password or is a key.
func (t *ruleText) userinfoEdits(hide func(start, end int)) {
	s := t.s
	wordFrom, wordTo, wordAt := 0, -1, -1 // the last word looked at, and the last @ in it
	for from := 0; ; {
		at := strings.Index(s[from:], "://")
		if at < 0 {
			return
		}
		colon := from + at
		start := colon + 3
		scheme := colon
		for i := colon; i > from && schemeByte(s[i-1]); i-- {
			if isLetter(s[i-1]) {
				scheme = i - 1
			}
		}
		from = start
		if scheme == colon {
			continue
		}
		name := asciiLower(s[scheme:colon])
		stop := start
		for stop < len(s) {
			if strings.HasPrefix(s[stop:], CredentialRedacted) {
				stop += len(CredentialRedacted)
				continue
			}
			space, size := spaceAt(s, stop)
			if space || strings.IndexByte("/?#\"<>\\", s[stop]) >= 0 {
				break
			}
			stop += size
		}
		end := strings.LastIndexByte(s[start:stop], '@')
		if end >= 0 {
			end += start
		} else {
			port := strings.IndexByte(s[start:stop], ':')
			if port < 0 || t.byteAt(start) == '[' || stop >= len(s) || strings.IndexByte("/?#", s[stop]) < 0 || portLike.MatchString(s[start+port+1:stop]) {
				continue
			}
			if stop < wordFrom || stop > wordTo {
				wordFrom, wordTo = stop, stop
				for wordTo < len(s) {
					space, size := spaceAt(s, wordTo)
					if space || strings.IndexByte("\"'<>\\`", s[wordTo]) >= 0 {
						break
					}
					wordTo += size
				}
				wordAt = strings.LastIndexByte(s[wordFrom:wordTo], '@') + wordFrom
			}
			if end = wordAt; end < stop || s[end] != '@' {
				continue
			}
		}
		if hiddenUserinfo(name, s[start:end], s[end+1:]) {
			hide(start, end)
		}
	}
}

// hiddenUserinfo decides for scheme://info@host.
func hiddenUserinfo(scheme, info, host string) bool {
	if info == "" || info == CredentialRedacted || strings.HasSuffix(info, ":"+CredentialRedacted) {
		return false
	}
	user, word, both := strings.Cut(info, ":")
	if !both {
		return tokenLike(info) || isUUID(info)
	}
	if scheme == "http" || scheme == "https" {
		return true
	}
	if strings.HasSuffix(scheme, "http") || strings.HasSuffix(scheme, "https") {
		return !variableInfo.MatchString(word)
	}
	if word == "" && !tokenLike(user) && !isUUID(user) {
		return false
	}
	if imageVersion.MatchString(host[:min(len(host), 23)]) {
		return false // docker://alpine:3.20@sha256:...
	}
	low := asciiLower(word)
	w := &credentialWords
	return word == "" || !(placeholderLike(word, w.fixed) || placeholderLike(user) && w.nouns[low] ||
		(w.nouns[low] || w.passwordWords[low]) && (w.nouns[asciiLower(user)] || userNouns[asciiLower(user)]))
}
