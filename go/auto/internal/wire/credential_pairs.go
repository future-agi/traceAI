package wire

// Pairs of a name and a value in text: password=x, "api_key": "x", Authorization: Bearer x. The class of the name and the look
// of the value decide together.
import (
	"regexp"
	"sort"
	"strings"
	"unicode/utf8"
)

const nameWindow = 128

// separatorWidth is the width of = == === => : := != !== at i, or 0.
func separatorWidth(s string, i int) int {
	next := func(c byte) bool { return i+1 < len(s) && s[i+1] == c }
	switch s[i] {
	case ':':
		if next('=') {
			return 2
		}
		return 1
	case '=':
		if next('=') {
			if i+2 < len(s) && s[i+2] == '=' {
				return 3
			}
			return 2
		}
		if next('>') {
			return 2
		}
		return 1
	case '!':
		if next('=') {
			if i+2 < len(s) && s[i+2] == '=' {
				return 3
			}
			return 2
		}
	}
	return 0
}

// quoteAt is the quote that begins at i: three of a kind, or one.
func (t *ruleText) quoteAt(i int) string {
	c := t.byteAt(i)
	if c != '"' && c != '\'' && c != '`' {
		return ""
	}
	if c != '`' && i+2 < len(t.s) && t.s[i+1] == c && t.s[i+2] == c {
		return t.s[i : i+3]
	}
	return t.s[i : i+1]
}

func (t *ruleText) quoteBefore(i int) string {
	if c := t.byteAt(i - 1); c == '"' || c == '\'' || c == '`' {
		return t.s[i-1 : i]
	}
	return ""
}

// closeOf is the closing quote after i, or -1. In a plain quote a backslash skips the next character and at most three line
// breaks may stand.
func (t *ruleText) closeOf(quote string, i, limit int) int {
	c := &t.closing
	if c.quote == quote && c.limit == limit && i >= c.from && (c.at < 0 || i <= c.at) && t.byteAt(i-1) != '\\' && c.from >= t.line[0] && limit <= t.line[1] {
		return c.at
	}
	from, at, lines := i, -1, 0
	for i < limit {
		if len(quote) == 1 && t.s[i] == '\n' {
			if lines++; lines > 3 {
				break
			}
		}
		if t.has(quote, i) {
			at = i
			break
		}
		if len(quote) == 1 && t.s[i] == '\\' {
			i++
		}
		i++
	}
	t.charge(min(i, len(t.s)) - from)
	c.quote, c.from, c.limit, c.at = quote, from, limit, at
	return at
}

// pairAhead reports that a name and a separator start at i. Blanks and one quote may stand before the name.
func (t *ruleText) pairAhead(i int) bool {
	i = t.skipBlanks(i, nameWindow)
	quote := t.quoteAt(i)
	i += len(quote)
	end := i
	for end < len(t.s) && end-i < nameWindow && isNameChar(t.s[end]) {
		end++
	}
	if end == i || !isLetter(t.s[i]) && t.s[i] != '_' && t.s[i] != '-' {
		return false
	}
	if quote != "" && t.has(quote, end) {
		end += len(quote)
	}
	end = t.skipBlanks(end, 8)
	return end < len(t.s) && separatorWidth(t.s, end) > 0 && !t.has("://", end)
}

// spaceOrEnd reports white space or the end of the text at i.
func (t *ruleText) spaceOrEnd(i int) bool {
	if i >= len(t.s) {
		return true
	}
	space, _ := spaceAt(t.s, i)
	return space
}

// wordEnd is the end of a value without quotes: a blank, a delimiter before another pair, an unbalanced closer, an escaped line
// break or quote.
func (t *ruleText) wordEnd(i, limit int) int {
	from, depth := i, 0
	for t.has(CredentialRedacted, i) {
		i += len(CredentialRedacted)
	}
scan:
	for i < limit {
		size := 1
		switch c := t.s[i]; c {
		case '(', '[', '{':
			depth++
		case ')', ']', '}':
			if depth == 0 {
				break scan
			}
			depth--
		case ',', ';', '&':
			if i+1 >= limit || t.spaceOrEnd(i+1) || t.pairAhead(i+1) || c == '&' && t.has("&quot;", i) {
				break scan
			}
		case '\\':
			if next := t.byteAt(i + 1); next != 0 && strings.IndexByte(`nrt"'\`, next) >= 0 {
				break scan
			}
		case '<':
			if t.byteAt(i+1) == '/' {
				break scan
			}
		case '|':
			if i+1 >= len(t.s) || t.s[i+1] == ' ' {
				break scan
			}
		case '"', '`':
			break scan
		case '\'':
			if i+1 >= limit || !isAlnum(t.s[i+1]) {
				break scan
			}
		default:
			var space bool
			if space, size = spaceAt(t.s, i); space {
				break scan
			}
		}
		i += size
	}
	t.charge(i - from)
	for i > from && (t.s[i-1] == ',' || t.s[i-1] == ';') {
		i--
	}
	return i
}

// closed reports that no sentence goes on at i: the end of the line, the punctuation of a list, a comment, a flag or another
// pair.
func (t *ruleText) closed(i int) bool {
	j := t.skipBlanks(i, 0)
	if j >= len(t.s) || strings.IndexByte("\r\n,;)]}(|&<>\"'`#", t.s[j]) >= 0 || t.has("//", j) || t.has(`\n`, j) || t.has(`\r`, j) || t.has(`\"`, j) || t.has("--", j) {
		return true
	}
	if t.s[j] == '.' && t.spaceOrEnd(j+1) {
		return true
	}
	return j > i && (t.s[j] == '-' || t.pairAhead(j))
}

const wordClass = `[^` + blankClass + `,;&"'` + "`"

var (
	userPair = regexp.MustCompile(`(?i)(?:^|[^A-Za-z0-9])(?:user|user[ _-]?name|usr|uid|login|e-?mail|user[ _-]?id)["'` + "`" + `*]{0,3}[ \t]*(?:=>|[:=])[* \t]*["'` + "`" + `]?` +
		wordClass + `(){}=]{1,80}["'` + "`" + `]?[ \t]*(?:[,;&/]|and|or)?[ \t]*(?:\r?\n)?[ \t]*(?:- )?["'` + "`" + `*:]{0,2}\n?$`)
	passPair = regexp.MustCompile(`(?i)(?:pass|password|passcode|pwd)["']?[ \t]*(?:=>|[:=])[ \t]*["']?[^` + blankClass + `,;&"'{}()=]{1,80}["']?[ \t]*[,;&]?[ \t]*["':]{0,2}\n?$`)
)

// userBefore reports a pair such as user: bob directly before i.
func (t *ruleText) userBefore(i int) bool {
	return t.pairBefore(i, userPair, "us", "ui", "lo", "ma")
}
func (t *ruleText) passBefore(i int) bool { return t.pairBefore(i, passPair, "pa", "pw") }

// pairBefore looks for a pair in the 160 characters before i. Each of its names begins with, or holds, one of starts.
func (t *ruleText) pairBefore(i int, pair *regexp.Regexp, starts ...string) bool {
	i = max(i, 0)
	window := t.s[backWindow(t.s, i, 160):i]
	for k := 0; k+1 < len(window); k++ {
		for _, start := range starts {
			if window[k]|0x20 == start[0] && window[k+1]|0x20 == start[1] {
				return pair.MatchString(window[k-min(k, 5):])
			}
		}
	}
	return false
}

// envLine reports that the name at i stands where a setting does: first on its line, after export, set, -e or env, after other
// X=y words, or after a semicolon.
func (t *ruleText) envLine(i int) bool {
	start := t.lineStart(i)
	before := t.s[start:i]
	switch strings.TrimLeft(before, " \t") {
	case "", "- ", `"`, `'`, `- "`, `- '`:
		return true
	}
	if strings.HasSuffix(before, ";") {
		return true
	}
	word := before
	if last := word[len(word)-1]; last == '"' || last == '\'' {
		word = word[:len(word)-1]
	}
	if trimmed := strings.TrimRight(word, " \t"); len(trimmed) < len(word) {
		for _, starter := range [...]string{"-e", "--env", "export", "set", "ENV", "ARG", "environment:"} {
			if rest, ok := strings.CutSuffix(trimmed, starter); ok && (rest == "" || strings.IndexByte(" \t\"'", rest[len(rest)-1]) >= 0) {
				return true
			}
		}
	}
	return t.onlySettingsBefore(start, i)
}

// onlySettingsBefore reports that only X=y words stand between the line start and i, after an optional prompt and env.
func (t *ruleText) onlySettingsBefore(start, i int) bool {
	c := &t.setting
	if c.line != start {
		c.line, c.failed = start, false
		c.first = t.skipBlanks(start, 0)
		if t.has("$ ", c.first) || t.has("> ", c.first) {
			c.first += 2
		}
		c.second = c.first
		if t.has("env", c.first) && t.blankAt(c.first+3) {
			c.second = t.skipBlanks(c.first+3, 0)
		}
		c.at = c.second
	}
	if i == c.first || i == c.second {
		return true
	}
	if i < c.at {
		return false
	}
	for c.at < i && !c.failed {
		name := c.at
		for name < i && (isUpper(t.s[name]) || t.s[name] == '_' || name > c.at && isDigit(t.s[name])) {
			name++
		}
		end := name
		for end < i && !isBlank(t.s[end]) {
			end++
		}
		if name == c.at || t.byteAt(name) != '=' || end == i {
			// A word that runs up to i may still be a setting for a later i.
			c.failed = name == c.at || t.byteAt(name) != '=' && name < i
			return false
		}
		c.at = t.skipBlanks(end, 0)
	}
	return c.at == i
}

// settingEnd is the end of name=value at the start of a line or after a semicolon, where the value may hold blanks: it runs to
// the next pair, a comment or the end of the line. When the rest is a command or a sentence it ends at its first word, end.
func (t *ruleText) settingEnd(start, end, eol int, upper bool) int {
	i := start
scan:
	for ; i < eol; i++ {
		switch c := t.s[i]; c {
		case ',', ';', '&':
			if i+1 >= eol || t.pairAhead(i+1) || c == '&' && t.has("&quot;", i) {
				break scan
			}
		case ' ', '\t':
			if next := t.byteAt(i + 1); next == '#' || isBlank(next) || t.pairAhead(i+1) {
				break scan
			}
		case ')', ']', '}', '"', '\'', '`', '<':
			if !upper || i >= end {
				break scan
			}
		case '\\':
			if next := t.byteAt(i + 1); next == 'n' || next == 'r' || next == '"' {
				break scan
			}
		}
	}
	for i > start && isBlank(t.s[i-1]) {
		i--
	}
	if i < end {
		return end
	}
	rest := t.s[end:i]
	for _, mark := range [...]string{" -", " /", "|", "&&", ">", ", "} {
		if strings.Contains(rest, mark) {
			return end
		}
	}
	words := strings.FieldsFunc(rest, pySpace)
	if len(words) == 0 {
		return i
	}
	if credentialWords.commands[asciiLower(words[0])] || strings.HasSuffix(rest, ".") || strings.HasSuffix(rest, "?") {
		return end
	}
	for _, word := range words {
		if credentialWords.sentence[strings.Trim(asciiLower(word), ".,")] {
			return end
		}
	}
	return i
}

// upperEnd is the end of the word in DB_PASSWORD=ab)c"d: only a blank, an escape or a closing tag ends it.
func (t *ruleText) upperEnd(start, eol int) int {
	i := start
	for i < eol {
		c := t.s[i]
		space, size := spaceAt(t.s, i)
		if space || c == '\\' && t.byteAt(i+1) != 0 && strings.IndexByte(`nr"'`, t.byteAt(i+1)) >= 0 || c == '&' && t.has("&quot;", i) || c == '<' && t.byteAt(i+1) == '/' ||
			(c == ',' || c == ';' || c == '&') && t.pairAhead(i+1) {
			break
		}
		i += size
	}
	for i > start && (t.s[i-1] == ',' || t.s[i-1] == ';') {
		i--
	}
	return i
}

// lowerWords reports words of small letters that are no sentence.
func lowerWords(v string) bool {
	for _, word := range strings.FieldsFunc(v, pySpace) {
		if !every(word, isLower) || credentialWords.sentence[word] {
			return false
		}
	}
	return true
}

var (
	pairLine    = regexp.MustCompile(`^[ \t]*(?:- )?["']?[A-Za-z_][A-Za-z0-9_.-]*["']?[ \t]*:(?:[ \t]+[^ \t].*)?$`)
	sectionLine = regexp.MustCompile(`(?:^|\n)[ \t]*\[[A-Za-z0-9_. :"-]+\][ \t]*\r?\n`)
)

// settingsBlock reports a pair that stands alone on its line in a YAML block, or below a [section] line.
func (t *ruleText) settingsBlock(name, eol int, separator string) bool {
	if before := t.lineBefore(name); before != "" && before != "-" {
		return false
	}
	start := t.lineStart(name)
	if separator == "=" {
		if t.section == -2 {
			t.section = -1
			if m := sectionLine.FindStringIndex(t.s); m != nil {
				t.section = m[1]
			}
		}
		return t.section >= 0 && t.section <= start
	}
	if separator != ":" {
		return false
	}
	isPair := func(line string) bool { return pairLine.MatchString(strings.TrimRight(atMost(line, longLine), "\r")) }
	filled := func(line string) bool { return strings.TrimFunc(line, pySpace) != "" }
	for end := start; ; {
		from := strings.LastIndexByte(t.s[:end], '\n') + 1
		t.charge(end - from)
		if line := t.s[from:end]; filled(line) {
			if isPair(line) {
				return true
			}
			break
		}
		if from == 0 {
			break
		}
		end = from - 1
	}
	for from := eol; from <= len(t.s); {
		end := len(t.s)
		if next := strings.IndexByte(t.s[from:], '\n'); next >= 0 {
			end = from + next
		}
		t.charge(end - from)
		if line := t.s[from:end]; filled(line) {
			return isPair(line)
		}
		from = end + 1
	}
	return false
}

// Headers ---------------------------------------------------------------------------------------------------------------------

var (
	standardName = regexp.MustCompile(`^(?:[A-Z]{2,6}[ -]?[0-9.]+|(?:[Oo]?[Aa]uth|SAML|saml|HTTP|http|[Rr]bac|RBAC|[Ll]evel|[Aa]rgon)[0-9](?:[.][0-9])?)$`)
	curlHeader   = regexp.MustCompile(`(?:-H|--header)[ \t]*["']$`)
	parameter    = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]*=`)
	longValue    = regexp.MustCompile(`=["']?[^ "',]{6,}`)
	cookiePart   = regexp.MustCompile(`([!#$%&'*+.^_` + "`" + `|~0-9A-Za-z-]+)=([^;` + blankClass + `]+)`)
)

func atMost(s string, n int) string { return s[:min(len(s), n)] }

// headerForm says how a header value stands in the text.
type headerForm struct{ quoted, tight, header, curl bool }

// authorization hides the value of an Authorization header, which ends at end (the line end or the closing quote).
func (t *ruleText) authorization(start, end int, form headerForm, hide func(start, end int)) {
	schemeEnd := start
	if start < end && isLetter(t.s[start]) {
		for schemeEnd < end && (isAlnum(t.s[schemeEnd]) || t.s[schemeEnd] == '-') {
			schemeEnd++
		}
	}
	w := &credentialWords
	if schemeEnd == start || schemeEnd >= end || !isBlank(t.s[schemeEnd]) {
		stop := end
		if !form.quoted {
			stop = t.wordEnd(start, end)
		}
		v := t.s[start:stop]
		if v == "" || placeholderLike(v, w.plain) || referenceLike(v, atMost(t.s[start:end], longLine), "authorization") || pathLike(v) {
			return
		}
		if form.quoted && !strings.Contains(v, " ") || form.tight || form.curl && stop >= end || tokenLike(v) ||
			form.header && t.closed(stop) && t.byteAt(stop) != ',' && mixedLook(v) && utf8.RuneCountInString(v) >= 8 && !standardName.MatchString(v) {
			hide(start, stop)
		}
		return
	}
	scheme := asciiLower(t.s[start:schemeEnd])
	from := t.skipBlanks(schemeEnd, 0)
	stop := t.wordEnd(from, end)
	if stop <= from {
		return
	}
	v := t.s[from:stop]
	if strings.IndexByte("<[{(", v[0]) >= 0 || strings.HasPrefix(v, "${") || placeholderLike(v, w.plain) || referenceLike(v, atMost(t.s[from:end], longLine), "") {
		return
	}
	alone := t.skipBlanks(stop, 0) >= end || t.byteAt(stop) == ',' || t.byteAt(stop) == ';'
	mixed := mixedLook(v)
	standard := standardName.MatchString(v)
	switch known := w.schemes[scheme]; {
	case scheme == "bearer" || scheme == "basic":
		if alone || mixed || form.quoted {
			hide(start, stop)
		}
	case (known || form.header) && parameter.MatchString(v) && longValue.MatchString(atMost(t.s[from:end], longLine)):
		_, value, _ := strings.Cut(v, "=")
		if known && scheme != "token" || !alone || mixedLook(strings.Trim(value, `"'`)) {
			hide(start, end)
		}
	case known:
		if mixed && !standard || form.header && alone && strings.Contains(inner(v), ":") || (form.quoted || form.curl) && alone && !strings.HasSuffix(v, ".") && !strings.HasSuffix(v, "?") {
			hide(start, stop)
		}
	case form.header && alone && (mixed && utf8.RuneCountInString(v) >= 8 && !standard || uuidIn.MatchString(v)):
		hide(start, end)
	}
}

var (
	cookieOptions  = wordSet{"samesite": true, "path": true, "domain": true, "max-age": true, "expires": true, "version": true}
	cookieSessions = wordSet{"sid": true, "ssid": true, "jsessionid": true, "phpsessid": true, "connect.sid": true}
)

// cookie hides a whole cookie header when one of its parts holds a credential; Path=/ and theme=dark hold none.
func (t *ruleText) cookie(start, end int, hide func(start, end int)) {
	head := atMost(t.s[start:end], 4*longLine)
	v := strings.Trim(head, " \t")
	if m := cookiePart.FindStringIndex(v); m == nil || m[0] != 0 || base64Tail.MatchString(v) {
		if !strings.Contains(v, " ") && (weakSecret(v, false) || tokenLike(v)) {
			hide(start, start+len(v))
		}
		return
	}
	for _, m := range cookiePart.FindAllStringSubmatch(head, -1) {
		name, value := asciiLower(m[1]), strings.Trim(m[2], `"',`)
		if cookieOptions[name] || value == CredentialRedacted || placeholderLike(value, credentialWords.plain) {
			continue
		}
		long := utf8.RuneCountInString(value) > 3
		hidden := tokenLike(value) && !dateLike(value) || weakSecret(value, true) || cookieSessions[name] && long
		if !hidden && long {
			kind := kindOfName(m[1])
			hidden = kind.class != kindNone && (mixedLook(value) || kind.last == "session" || kind.last == "token" || kind.last == "sid" || kind.last == "auth")
		}
		if hidden {
			hide(start, end)
			return
		}
	}
}

// Code ------------------------------------------------------------------------------------------------------------------------

var secretWrapper = regexp.MustCompile(`^(?:await[ ]+|new[ ]+)?(?:[A-Za-z_][A-Za-z0-9_]*(?:\.|::))*(?:SecretStr|SecretString|SecretBytes|Secret|Some|str|String|bytes|b64decode|new|from)\([ ]*b?(["'])([^"'\r\n]+)(["'])`)

func skipSpacesBack(s string, end int) int {
	for end > 0 && s[end-1] == ' ' {
		end--
	}
	return end
}

// stringBefore reads back over blanks and one string in quotes that ends before end: where it begins and how long it is.
func stringBefore(s string, end int) (start, length int) {
	end = skipSpacesBack(s, end) - 1
	if end < 1 || s[end] != '"' && s[end] != '\'' {
		return -1, 0
	}
	start = strings.LastIndexAny(s[:end], "\"'\r\n")
	if start < 0 || s[start] != s[end] {
		return -1, 0
	}
	return start, end - start - 1
}

// defaultBefore is where the code begins that makes the string at line[i] a default: or "x", || "x", ?? "x",
// getenv("NAME", "x") and a ? "b" : "x". It is -1 when there is none.
func defaultBefore(line string, i int) int {
	end := skipSpacesBack(line, i)
	if end < 3 {
		return -1
	}
	switch line[end-1] {
	case 'r', '|', '?':
		if word := line[end-2 : end]; end < i && line[end-3] == ' ' && (word == "or" || word == "||" || word == "??") {
			return end - 3
		}
	case ':':
		if start, _ := stringBefore(line, end-1); start >= 0 {
			if start = skipSpacesBack(line, start); start > 0 && line[start-1] == '?' {
				return start - 1
			}
		}
	case ',':
		start, length := stringBefore(line, end-1)
		if start < 0 || length == 0 {
			return -1
		}
		if start = skipSpacesBack(line, start); start > 0 && line[start-1] == '(' {
			for _, call := range [...]string{"getenv", "get", "env", "fetch", "getOrDefault", "getProperty"} {
				if strings.HasSuffix(line[:start-1], call) {
					return start - 1 - len(call)
				}
			}
		}
	}
	return -1
}

// statementEdits hides the secret in password = os.getenv("X", "secret"), = a or "secret", = SecretStr("secret").
func (t *ruleText) statementEdits(start, eol int, kind credentialKind, hide func(start, end int)) {
	line := t.s[start:max(start, min(eol, start+longLine))]
	level, counted, taken := 0, 0, 0
	for at := 0; ; at++ {
		next := strings.IndexAny(line[at:], "\"'`")
		if next < 0 {
			break
		}
		at += next
		length := strings.IndexAny(line[at+1:], "\"'`\r\n")
		if length < 1 || line[at+1+length] != line[at] {
			continue
		}
		from := defaultBefore(line, at)
		if from < taken {
			continue
		}
		for ; counted < from; counted++ {
			switch line[counted] {
			case '(', '[', '{':
				level++
			case ')', ']', '}':
				level--
			}
		}
		if (level == 0 || line[from] != ' ' && line[from] != '?') && hiddenInQuotes(line[at+1:at+1+length], kind) {
			hide(start+at+1, start+at+1+length)
		}
		at += 1 + length
		taken = at + 1
	}
	if m := secretWrapper.FindStringSubmatchIndex(line); m != nil && line[m[2]] == line[m[6]] && hiddenInQuotes(line[m[4]:m[5]], kind) {
		hide(start+m[4], start+m[5])
	}
}

// tightDump reports {Host:db Password:x} or map[a:b password:x]: tight pairs side by side.
func (t *ruleText) tightDump(name, end int) bool {
	if open := t.openBracket(name); open != '[' && open != '{' {
		return false
	}
	if t.byteAt(name-1) == ' ' {
		start := t.lineStart(name)
		i := name
		for i > start && t.s[i-1] == ' ' {
			i--
		}
		for i > start && strings.IndexByte(" \t:\"'", t.s[i-1]) < 0 {
			i--
		}
		if i > start+1 && t.s[i-1] == ':' && (isLetter(t.s[i-2]) || t.s[i-2] == '_') {
			return true
		}
	}
	return nextTight.MatchString(atMost(t.s[end:], 80))
}

var nextTight = regexp.MustCompile(`^[ ]+[A-Za-z_][A-Za-z0-9_]*:[^ \t]`)

// Values without quotes -------------------------------------------------------------------------------------------------------

// quotedStrings visits the strings in quotes in v that are no names of members.
func quotedStrings(v string, visit func(string)) {
	for i := 0; i < len(v); i++ {
		if v[i] != '"' && v[i] != '\'' {
			continue
		}
		end := strings.IndexAny(v[i+1:], "\"'\r\n")
		if end < 0 {
			return
		}
		if end += i + 1; v[end] != v[i] {
			continue
		}
		after := end + 1
		for after < len(v) && isBlank(v[after]) {
			after++
		}
		if after < len(v) && v[after] == ':' {
			i = after
			continue
		}
		visit(v[i+1 : end])
		i = end
	}
}

// onlyStrings reports ("a", 'b'): brackets around nothing but strings in quotes.
func onlyStrings(v string) bool {
	const blanks = " \t\r\n"
	if len(v) < 2 || v[len(v)-1] != ')' {
		return false
	}
	rest := strings.TrimLeft(v[1:len(v)-1], blanks)
	for {
		rest = strings.TrimPrefix(rest, "b")
		if rest == "" || rest[0] != '"' && rest[0] != '\'' {
			return false
		}
		end := strings.IndexAny(rest[1:], "\"'\r\n")
		if end < 0 || rest[end+1] != rest[0] {
			return false
		}
		rest = strings.TrimLeft(rest[end+2:], blanks)
		if strings.Trim(rest, blanks+",") == "" {
			return true
		}
		if rest[0] != ',' {
			return false
		}
		rest = strings.TrimLeft(rest[1:], blanks)
	}
}

var schemaMember = regexp.MustCompile(`(?:type|description|minLength|required|valueFrom)["']?[ \t]*:`)

// bracketEdits hides a value that begins with a bracket, up to the closing one, when a word in it is a credential.
func (t *ruleText) bracketEdits(start int, kind credentialKind, mark string, tight bool, put putEdit) bool {
	limit := min(len(t.s), start+longBracket)
	end := memberEnd(t.s[:limit], start, true)
	t.charge(end - start)
	if end > limit || strings.IndexByte(")]}", t.s[end-1]) < 0 {
		return false
	}
	v := t.s[start:end]
	if schemaMember.MatchString(v) || v[0] == '(' && !onlyStrings(v) {
		return false
	}
	bad, strs := false, 0
	quotedStrings(v, func(word string) {
		strs++
		bad = bad || utf8.RuneCountInString(word) > 1 && hiddenInQuotes(word, kind) && (kind.class != kindClear || !strings.Contains(word, " "))
	})
	if strs == 0 {
		if v[0] == '(' {
			return false
		}
		words := strings.FieldsFunc(v, func(c rune) bool { return strings.ContainsRune("[](){},; \t\r\n", c) })
		for _, word := range words {
			if kind.class == kindClear {
				bad = bad || mixedLook(word) && !referenceLike(word, word, "")
			} else {
				bad = bad || kind.class == kindSecret && weakSecret(word, false)
			}
		}
		if kind.class == kindClear && tight && len(words) == 1 && v[0] == '[' {
			bad = bad || !credentialWords.plain[words[0]] && every(words[0], isLower)
		}
	}
	if bad {
		put(start, end, mark)
	}
	return bad
}

// lineEndFrom is the end of the line that i stands in. Unlike lineEnd it does not look back, for lines after the current one.
func (t *ruleText) lineEndFrom(i int) int {
	if i < t.ahead[0] || i > t.ahead[1] {
		t.ahead = [2]int{i, len(t.s)}
		if end := strings.IndexAny(t.s[i:], "\r\n"); end >= 0 {
			t.ahead[1] = i + end
		}
	}
	return t.ahead[1]
}

// nextLine is the start of the line after the line break at i.
func (t *ruleText) nextLine(i int) int {
	if t.has("\r\n", i) {
		return i + 2
	}
	return i + 1
}

// nextValue hides the value of a name with nothing behind it: one word on the next line, or a list of words.
func (t *ruleText) nextValue(eol int, kind credentialKind, hide func(start, end int)) {
	type line struct{ start, end int }
	var full []line
	count, empty := 0, true
	for at := eol; at < len(t.s) && count < 40; count++ {
		at = t.nextLine(at)
		if at > len(t.s) {
			break
		}
		end, start := t.lineEndFrom(at), t.skipBlanks(at, 0)
		t.charge(end - at)
		if count < 3 && start < end {
			empty = false
		}
		if start < end && !t.has("```", start) {
			full = append(full, line{start, end})
		}
		at = end
	}
	if len(full) == 0 || count-len(full) > 3 && empty {
		return
	}
	trimmed := func(start, end int) string { return strings.TrimRight(t.s[start:end], " \t") }
	first := full[0]
	if t.has("- ", first.start) {
		for _, l := range full {
			if !t.has("- ", l.start) {
				break
			}
			from := t.skipBlanks(l.start+1, nameWindow)
			if from > l.end {
				continue
			}
			v := strings.Trim(trimmed(from, l.end), `"'`)
			if !strings.Contains(v, " ") && mixedLook(v) {
				from += strings.Index(t.s[from:], v)
				hide(from, from+len(v))
			}
		}
		return
	}
	if quote := t.quoteAt(first.start); quote == `"` || quote == "'" {
		end := t.closeOf(quote, first.start+1, first.end)
		if end > 0 && t.skipBlanks(end+1, nameWindow) >= first.end-1 && hiddenInQuotes(t.s[first.start+1:end], kind) {
			hide(first.start+1, end)
		}
		return
	}
	v := trimmed(first.start, first.end)
	if !strings.Contains(v, " ") && mixedLook(v) && !placeholderLike(v, credentialWords.plain) && !referenceLike(v, v, kind.name) && !dateLike(v) {
		hide(first.start, first.start+len(v))
	}
}

// blockEdits hides the deeper lines after a YAML | or >.
func (t *ruleText) blockEdits(eol, name int, hide func(start, end int)) {
	line := t.lineStart(name)
	own := t.skipBlanks(line, nameWindow) - line
	var spans [][2]int
	var words []string
	for at := eol; at < len(t.s); {
		if at = t.nextLine(at); at > len(t.s) {
			break
		}
		end, start := t.lineEndFrom(at), t.skipBlanks(at, 0)
		if start < end {
			if start-at <= own {
				break
			}
			spans, words = append(spans, [2]int{start, end}), append(words, t.s[start:end])
		}
		at = end
	}
	v := strings.Join(words, " ")
	t.charge(len(v))
	if v == "" || labelLike(v) || placeholderLike(v, credentialWords.plain) {
		return
	}
	for _, span := range spans {
		hide(span[0], span[1])
	}
}

// Pairs -----------------------------------------------------------------------------------------------------------------------

// inside is the URL that holds i.
func (t *ruleText) inside(i int) ([2]int, bool) {
	for _, spans := range [...][][2]int{t.urls, t.near} {
		if k := sort.Search(len(spans), func(k int) bool { return spans[k][1] > i }); k < len(spans) && spans[k][0] <= i {
			return spans[k], true
		}
	}
	return [2]int{}, false
}

// typedName is the name in password: String = "x", read back from the separator at i whose own name starts at name.
func (t *ruleText) typedName(name, i int) string {
	from := max(t.lineStart(name), backWindow(t.s, name, 200))
	if from >= i {
		return ""
	}
	colon := strings.LastIndexByte(t.s[from:i], ':')
	if colon < 1 {
		return ""
	}
	colon += from
	typed := t.s[colon+1 : i]
	if typed == "" || strings.ContainsAny(typed, "=\"'\r\n") || utf8.RuneCountInString(strings.TrimLeft(typed, " \t")) > 60 {
		return ""
	}
	end := colon
	for end > from && isBlank(t.s[end-1]) {
		end--
	}
	if end > from && t.s[end-1] == '?' {
		end--
	}
	start := end
	for k := end; k > from && end-k < nameWindow && (isAlnum(t.s[k-1]) || strings.IndexByte("_.-", t.s[k-1]) >= 0); k-- {
		if isLetter(t.s[k-1]) || t.s[k-1] == '_' {
			start = k - 1
		}
	}
	return t.s[start:end]
}

// pairName is the name before a separator.
type pairName struct {
	start, end int    // the name; start includes the first word of "API key"
	name       string // as written, without that first word
	quote      string // the quote around it
	bracket    byte   // '"' for x["name"], '[' for [name] =>
	gap        int    // blanks between the name and the separator
	kind       credentialKind
	typed      bool
}

// readName reads the name before the separator at i. ok is false when there is no credential name.
func (t *ruleText) readName(i int, separator string) (n pairName, ok bool) {
	end := i
	for end > 0 && i-end < nameWindow && isBlank(t.s[end-1]) {
		end--
	}
	n.gap = i - end
	for stars := 0; stars < 3 && t.byteAt(end-1) == '*'; stars++ {
		end-- // **password**: x
	}
	n.end = end
	if t.byteAt(end-1) == ']' {
		if quote := t.quoteBefore(end - 1); quote == `"` || quote == "'" {
			n.quote, n.end, n.bracket = quote, end-2, '"'
		} else if separator == "=>" {
			n.end, n.bracket = end-1, '['
		}
	}
	if n.bracket == 0 {
		n.quote = t.quoteBefore(end)
		n.end = end - len(n.quote)
	}
	start := n.end
	for start > 0 && n.end-start < nameWindow && isNameChar(t.s[start-1]) && (n.bracket == 0 || t.s[start-1] != '[' && t.s[start-1] != ']') {
		start--
	}
	if open := strings.LastIndexByte(t.s[start:n.end], '['); open >= 0 && !strings.Contains(t.s[start+open:n.end], "]") {
		start += open + 1 // map[password:x
	}
	name := t.s[start:n.end]
	n.start, n.name = start, name
	n.kind = t.kindOf(name)
	if name != "" && t.byteAt(start-1) == ' ' {
		t.twoWords(&n, name)
	}
	if n.quote != "" && !strings.HasSuffix(t.s[:n.start], n.quote) && !strings.HasSuffix(t.s[:start], n.quote) {
		return n, false
	}
	if separator == "=" && n.quote == "" && (n.kind.class == kindNone || n.kind.class == kindAmbiguous) {
		if typed := t.typedName(start, i); typed != "" {
			if kind := t.kindOf(typed); kind.class == kindClear || kind.class == kindPin {
				n.kind, n.typed = kind, true
			}
		}
	}
	return n, n.kind.class != kindNone
}

// twoWords reads the word before a name: "API key" is one clear name, "cache key" an ambiguous one.
func (t *ruleText) twoWords(n *pairName, name string) {
	from := n.start - 1
	for from > 0 && n.start-1-from < 13 && isLetter(t.s[from-1]) {
		from--
	}
	word := t.s[from : n.start-1]
	if len(word) < 2 || len(word) > 12 || from > 0 && wordByte(t.s[from-1]) {
		return
	}
	w := &credentialWords
	if n.kind.class == kindNone && (len(name) > 24 || strings.IndexByte("yYeEtTnNsS_-.", name[len(name)-1]) < 0) {
		return
	}
	two := foldName(word + name)
	low := asciiLower(word)
	switch {
	case w.twoWords[two] || strings.HasSuffix(two, "s") && w.twoWords[two[:len(two)-1]]:
		n.start = from
		n.kind = t.kindOf(word + "_" + name)
	case n.kind.class == kindPin && w.pinOwner[low]:
		n.kind = credentialKind{class: kindPin, last: "pin", owner: true, name: name}
	case n.kind.last == "key" && (w.notKey[low] || low == "public"):
		n.kind = credentialKind{class: kindAmbiguous, last: "key", owner: true, name: name}
	case n.kind.class == kindSecret && w.notToken[low]:
		n.kind = credentialKind{class: kindAmbiguous, last: n.kind.last, name: name}
	}
}

var (
	valueTag    = regexp.MustCompile(`^(?:(?:!![a-z]+|&[A-Za-z_][A-Za-z0-9_]*)[ \t]+[^ \t\r\n]|string\([0-9]+\)[ ]+")`)
	quotePrefix = regexp.MustCompile(`^(?:[bfruBFRUL]{1,2}|[@$]{1,2})?["']`)
)

// skipValueTag goes over !!str, &anchor and string(9) before a value.
func (t *ruleText) skipValueTag(i int) int {
	if c := t.byteAt(i); c != '!' && c != '&' && c != 's' {
		return i
	}
	if tag := valueTag.FindString(t.s[i:min(len(t.s), i+512)]); tag != "" {
		_, size := utf8.DecodeLastRuneInString(tag)
		return i + len(tag) - size
	}
	return i
}

func (t *ruleText) pairEdits(put putEdit) {
	done := 0
	for i := 0; i < len(t.s); {
		c := t.s[i]
		if c != '=' && c != ':' && c != '!' {
			i++
			continue
		}
		width := separatorWidth(t.s, i)
		if width == 0 {
			i++
			continue
		}
		if i >= done {
			done = max(done, t.pairAt(i, i+width, put))
		}
		i += width
	}
}

// pairAt reads the pair with the separator t.s[at:after]. It returns where the reading may go on.
func (t *ruleText) pairAt(at, after int, put putEdit) int {
	separator := t.s[at:after]
	previous := t.byteAt(at - 1)
	switch separator {
	case ":":
		if t.has("//", after) || t.byteAt(after) == ':' || previous == ':' {
			return 0
		}
	case "=":
		if t.byteAt(after) == '~' {
			if next := t.byteAt(after + 1); after+1 >= len(t.s) || strings.IndexByte(" \t/\"'", next) >= 0 {
				return 0
			}
		}
		if at > 0 && strings.IndexByte("<>~+*/|^:-", previous) >= 0 {
			return 0
		}
		fallthrough
	default:
		if previous == '`' {
			return 0
		}
	}
	n, ok := t.readName(at, separator)
	if !ok {
		return 0
	}
	kind, quote := n.kind, n.quote
	if separator == ":" {
		if quote != "" && n.gap > 0 && t.questionBefore(n.start) {
			return 0 // a ? "SECRET_KEY" : "API_KEY"
		}
		if quote == "" && t.byteAt(n.start-1) == ':' && !t.blankAt(after) {
			return 0 // user:password:generate
		}
	}
	pass, pin := kind.last == "pass" && kind.class == kindAmbiguous, kind.class == kindPin
	if (pass || pin) && t.userBefore(n.start-len(quote)) || pin && t.passBefore(n.start-len(quote)) {
		if kind.last == "pass" {
			kind = ownedPass(kind, kind.name)
		} else {
			kind = credentialKind{class: kindPin, last: kind.last, upper: kind.upper, owner: true, name: kind.name}
		}
	}
	dash := separator == ":" && t.byteAt(n.start-1) == '/' && t.blankAt(n.start-2) // /password:x
	if dash && kind.last == "pass" {
		kind = credentialKind{class: kindClear, last: "pass", owner: true, name: kind.name}
	}
	value, joined := after, false
	for value-after < 3 && (t.byteAt(value) == '*' || t.byteAt(value) == '_') {
		value++ // **Password:** x
	}
	if value == after || t.blankAt(value) {
		value = t.skipBlanks(value, nameWindow)
	} else {
		value = t.skipBlanks(after, nameWindow)
	}
	if t.byteAt(value) == '\\' && (t.byteAt(value+1) == '\r' || t.byteAt(value+1) == '\n') {
		joined = value == after
		value = t.skipBlanks(t.nextLine(value+1), nameWindow)
	}
	if separator == ":" || separator == "=>" {
		value = t.skipValueTag(value)
	}
	if value > len(t.s) {
		return 0
	}
	p := pairValue{ruleText: t, pairName: n, separator: separator, after: after, value: value, dash: dash, put: put}
	p.kind = kind
	p.url, p.inURL = t.inside(after)
	p.eol = t.lineEndFrom(value)
	p.tight = (separator == "=" || dash) && (value == after || joined) && n.gap == 0
	if p.inURL {
		p.eol = min(p.eol, p.url[1])
	}
	if quote == "" {
		p.open = t.openQuote(n.start)
	}
	return p.decide()
}

// pairValue is a pair whose name is a credential name, and where its value begins.
type pairValue struct {
	*ruleText
	pairName
	separator          string
	after, value, eol  int
	tight, inURL, dash bool // tight: no blanks around the separator; dash: /password:x
	open               byte // the quote that is open where the name stands
	url                [2]int
	put                putEdit
	hidden             bool
	last               int
}

func (p *pairValue) hide(start, end int) { p.replace(start, end, CredentialRedacted) }
func (p *pairValue) replace(start, end int, text string) {
	p.hidden = true
	p.last = max(p.last, end)
	p.put(start, end, text)
}

func (p *pairValue) decide() int {
	quote := ""
	if !p.inURL {
		quote = p.quoteAt(p.value)
		if c := p.byteAt(p.value); c != 0 && strings.IndexByte("bfruBFRUL@$\"'", c) >= 0 {
			start := p.s[p.value:min(len(p.s), p.value+3)]
			if strings.ContainsAny(start, `"'`) {
				if prefix := quotePrefix.FindString(start); prefix != "" { // f"x", @"x"
					p.value += len(prefix) - 1
					quote = p.quoteAt(p.value)
				}
			}
		}
	}
	if len(quote) == 1 && p.open != 0 && quote[0] == p.open {
		if next := p.byteAt(p.value + 1); p.value+1 >= len(p.s) || strings.IndexByte(" \t\r\n),;]}.:+>|", next) >= 0 {
			return 0 // it closes the text the name stands in
		}
	}
	if p.has(CredentialRedacted, p.value) {
		end := p.wordEnd(p.value, max(p.eol, p.value))
		rest := p.value + len(CredentialRedacted)
		if rest < end && isAlnum(p.s[rest]) {
			p.hide(p.value, end) // text right after a marker is a rest of the value
		}
		return rest
	}
	if quote == "" && p.byteAt(p.value) == '<' {
		if next := p.byteAt(p.value + 1); next != 0 && (isLetter(next) || strings.IndexByte("/!%", next) >= 0) {
			end := -1
			if p.value < p.eol {
				end = strings.IndexByte(p.s[p.value:p.eol], '>')
			}
			if end < 0 || p.kind.class != kindClear {
				return 0 // a tag or <your key>
			}
			word := p.s[p.value+1 : p.value+end]
			if !mixedLook(word) || kindOfName(word).class != kindNone || strings.Contains(word, " ") {
				return 0
			}
		}
	}
	compare := p.separator == "==" || p.separator == "===" || p.separator == "!=" || p.separator == "!=="
	switch {
	case quote != "":
		if done, whole := p.quoted(quote); whole {
			return done
		}
	case compare || p.typed:
		if p.typed {
			p.statementEdits(p.value, p.eol, p.kind, p.hide)
		}
	case p.kind.class == kindAuth:
		if p.inURL {
			return 0
		}
		p.header()
	case p.kind.class == kindCookie:
		p.cookieHeader()
	default:
		p.bare()
		if !p.hidden && !p.inURL && p.kind.class == kindClear {
			p.statementEdits(p.value, p.lineEndFrom(p.value), p.kind, p.hide)
		}
	}
	return p.last
}

// quoted decides for a value in quotes. whole is true when the value is a marker already.
func (p *pairValue) quoted(quote string) (done int, whole bool) {
	start := p.value + len(quote)
	end := p.closeOf(quote, start, len(p.s))
	if end < 0 {
		end = p.wordEnd(start, max(p.eol, start))
	}
	value := p.s[start:end]
	after := end + len(quote)
	switch {
	case value == CredentialRedacted:
		return end, true
	case strings.HasPrefix(value, CredentialRedacted) && isAlnum(value[len(CredentialRedacted)]):
		p.hide(start, end)
	case p.kind.class == kindAuth:
		p.authorization(start, end, headerForm{quoted: true, header: true}, p.hide)
	case p.kind.class == kindCookie:
		p.cookie(start, end, p.hide)
	case value == "":
	case hiddenInQuotes(value, p.kind):
		next := p.byteAt(after)
		if p.kind.class == kindClear && p.has(quote, end) && next != 0 && (isAlnum(next) || strings.IndexByte(`"'\`, next) >= 0) {
			stop := max(after, p.wordEnd(after, p.lineEndFrom(after))) // 'a'b, 'a''b'
			for stop < len(p.s) && !p.spaceOrEnd(stop) && strings.IndexByte(",;)]}", p.s[stop]) < 0 {
				stop++
			}
			p.replace(start, stop, CredentialRedacted+quote)
			after = stop
		} else {
			p.hide(start, end)
		}
		p.addedString(min(after, len(p.s)))
	case p.kind.class == kindClear || p.kind.class == kindPin:
		p.statementEdits(p.value, p.lineEndFrom(min(end, len(p.s))), p.kind, p.hide)
	}
	return 0, false
}

// addedString hides the second part of "a" + "b".
func (p *pairValue) addedString(at int) {
	for i := at; i < len(p.s); i++ {
		k := i
		for p.byteAt(k) == ' ' {
			k++
		}
		if c := p.byteAt(k); c == '+' || c == '.' {
			k++
		}
		for p.byteAt(k) == ' ' {
			k++
		}
		if start, end, next, ok := p.stringAt(k, 4, 0); ok {
			if strings.Contains(p.s[i:next], "+") {
				p.hide(start, end)
			}
			return
		}
		if p.s[i] != ' ' && p.s[i] != '+' {
			return
		}
	}
}

// stringAt reads one string in quotes on one line that begins at i: its content, and where the text goes on. The content holds
// no quotes and between least and most characters (0: no bound).
func (t *ruleText) stringAt(i, least, most int) (start, end, next int, ok bool) {
	c := t.byteAt(i)
	if c != '"' && c != '\'' {
		return 0, 0, 0, false
	}
	start = i + 1
	limit := len(t.s)
	if most > 0 {
		limit = min(limit, start+4*most+1)
	}
	end = strings.IndexAny(t.s[start:limit], "\"'\r\n")
	if end < 0 {
		t.charge(limit - start)
		return 0, 0, 0, false
	}
	t.charge(end)
	end += start
	if count := utf8.RuneCountInString(t.s[start:end]); t.s[end] != c || count < least || most > 0 && count > most {
		return 0, 0, 0, false
	}
	return start, end, end + 1, true
}

// closingEnd is the line end, or the quote that closes the text the name stands in.
func (p *pairValue) closingEnd() int {
	if p.open != 0 && p.value < p.eol {
		if end := p.closeOf(string(p.open), p.value, p.eol); end >= 0 {
			return end
		}
	}
	return p.eol
}

func (p *pairValue) header() {
	line := p.lineBefore(p.start)
	form := headerForm{tight: p.tight, curl: curlHeader.MatchString(p.s[max(0, p.start-24):p.start])}
	switch line {
	case "", ">", "<", "-", "--header", "-H":
		form.header = true
	default:
		form.header = p.open != 0 || strings.Trim(line, "*`\"'- ") == ""
	}
	mark := p.quote + CredentialRedacted + p.quote
	p.authorization(p.value, p.closingEnd(), form, func(start, end int) { p.replace(start, end, mark) })
}

func (p *pairValue) cookieHeader() {
	if !p.tight && !p.inURL {
		p.cookie(p.value, p.closingEnd(), p.hide)
	} else if p.value < p.eol {
		end := p.wordEnd(p.value, p.eol)
		if p.inURL {
			if stop := strings.IndexAny(p.s[p.value:p.eol], "&#;"); stop >= 0 {
				end = min(end, p.value+stop)
			}
		}
		if v := p.s[p.value:end]; strings.Contains(strings.TrimRight(v, "="), "=") || weakSecret(v, true) {
			p.cookie(p.value, end, p.hide)
		}
	}
	if p.value >= p.eol && !p.inURL {
		next := p.eol
		for next < len(p.s) {
			space, size := spaceAt(p.s, next)
			if !space {
				break
			}
			next += size
		}
		p.cookie(next, p.lineEndFrom(next), p.hide)
	}
}

var (
	shellDefault  = regexp.MustCompile(`^\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}\r\n]{4,})\}`)
	settingCode   = regexp.MustCompile(`^` + identifier + `(?:\.` + identifier + `)*(?:\(["')A-Za-z]|\[["'])`)
	dottedName    = regexp.MustCompile(`^` + identifier + `(?:\.` + identifier + `)+$`)
	argumentName  = regexp.MustCompile(`^[A-Za-z_][A-Za-z_.]*$`)
	flagExample   = regexp.MustCompile(`^[A-Z][A-Z_]+$`)
	fourLetters   = regexp.MustCompile(`^[a-z]{4}(?: [a-z]{4}){3}(?:[^A-Za-z0-9 ]|$)`)
	partOfNumber  = regexp.MustCompile(`^[.,/][0-9]`)
	queryTailName = wordSet{"session": true, "key": true, "pass": true, "signature": true, "sessionid": true, "cookie": true}
)

// bare decides for a value without quotes.
func (p *pairValue) bare() {
	if p.eol = p.closingEnd(); p.eol < p.value {
		p.eol = p.value
	}
	start, end := p.value, p.bareEnd()
	value := p.s[start:end]
	mark := CredentialRedacted
	if p.quote != "" && p.separator == ":" && p.bracket == 0 {
		mark = p.quote + mark + p.quote
	}
	class := p.kind.class
	if value == "" {
		if eol := p.lineEndFrom(start); class == kindClear && (p.separator == ":" || p.separator == "=") && !p.inURL && p.open == 0 && p.skipBlanks(start, nameWindow) >= eol {
			p.nextValue(eol, p.kind, p.hide)
		}
		return
	}
	if class == kindClear && p.separator == ":" {
		switch value {
		case "|", ">", "|-", ">-", "|+", ">+":
			p.blockEdits(p.lineEndFrom(start), p.start, p.hide)
			return
		}
	}
	list := p.byteAt(p.start-1) == ';'
	if p.kind.clearOrSecret() && strings.IndexByte("[({", value[0]) >= 0 && (!p.inURL || list) {
		if close := strings.IndexByte(p.s[start:p.eol], '}'); list && value[0] == '{' && p.tight && class == kindClear && close >= 0 {
			word := p.s[start+1 : start+close] // Pwd={a;b}
			if kindOfName(word).class == kindNone && !credentialWords.plain[asciiLower(word)] {
				p.replace(start, start+close+1, mark)
			}
			return
		}
		if value[0] != '{' || !templateLike(value) {
			bracketMark := CredentialRedacted
			if p.quote != "" && p.separator == ":" {
				bracketMark = p.quote + bracketMark + p.quote
			}
			if p.bracketEdits(start, p.kind, bracketMark, p.tight, p.replace) || !framedPlace.MatchString(trimEnd(value)) {
				return
			}
		}
	}
	raw := value
	if p.inURL {
		raw = percentDecode(value, false)
	}
	if end = p.bareHidden(raw, start, end); end > start {
		p.replace(start, end, mark)
	}
}

// bareEnd is the end of the first word of the value.
func (p *pairValue) bareEnd() int {
	if !p.inURL {
		return p.wordEnd(p.value, p.eol)
	}
	before := p.s[min(p.url[0], p.value):p.value]
	slash := strings.IndexAny(before, "?#") < 0
	end := p.value
	for end < p.eol && strings.IndexByte("&#;?", p.s[end]) < 0 && (p.s[end] != '/' || !slash) {
		end++
	}
	return end
}

// bareHidden is the end of what is hidden from start on, or 0. raw is the value at start:end, decoded in a URL.
func (p *pairValue) bareHidden(raw string, start, end int) int {
	w := &credentialWords
	kind := p.kind
	line := p.s[start:min(p.eol, start+longLine)]
	setting := p.tight && !p.inURL && p.byteAt(end) != ',' && (kind.upper || foldName(raw) != foldName(p.name)) && p.envLine(p.start)
	if kind.class == kindPin {
		if pinValue(raw, kind.owner) && !partOfNumber.MatchString(p.s[end:min(len(p.s), end+2)]) || ambiguousValue(raw, kind) {
			if last := raw[len(raw)-1]; last == '.' || last == '!' || last == '?' {
				return end - 1
			}
			return end
		}
		return 0
	}
	if kind.clearOrSecret() && !p.tight && prefixASCII(p.name, "x-") && p.skipBlanks(end, nameWindow) >= p.eol {
		if before := p.lineBefore(p.start); p.open != 0 || before == "" || before == ">" || before == "<" || before == "-" {
			if placeholderLike(raw, w.plain) || referenceLike(raw, line, p.name) || every(raw, isDigit) {
				return 0
			}
			return end // a header line with one word
		}
	}
	if kind.class == kindSecret && !(setting && kind.upper && (kind.owner || kind.last == "secret" || mixedLook(raw))) {
		switch {
		case placeholderLike(raw, w.plain) || referenceLike(raw, line, p.name) || strings.HasPrefix(raw, "$"):
		case p.tight:
			if weakSecret(raw, true) {
				return end
			}
		case kind.last == "auth" && strings.Count(raw, ":") == 1 && raw[0] != ':':
		case weakSecret(raw, false) && (p.closed(end) || tokenLike(raw)):
			return end
		}
		return 0
	}
	if kind.class == kindAmbiguous && !(setting && kind.upper && kind.last == "credential") {
		if ambiguousValue(raw, kind) || p.tight && kind.last == "pass" && weakSecret(raw, true) ||
			p.inURL && !every(raw, isDigit) && weakSecret(raw, true) && queryTailName[kind.last] && !kind.owner {
			return end
		}
		return 0
	}
	return p.clearHidden(raw, line, start, end, setting)
}

// clearHidden decides for a clear name, and for NAME_TOKEN=value in capitals in a settings line.
func (p *pairValue) clearHidden(raw, line string, start, end int, setting bool) int {
	w := &credentialWords
	kind := p.kind
	if strings.HasPrefix(line, "${") {
		if m := shellDefault.FindStringSubmatch(line); m != nil && !w.plain[asciiLower(m[1])] && strings.IndexByte("?+$", m[1][0]) < 0 && !pathLike(m[1]) {
			return start + len(m[0]) // ${NAME:-value}
		}
	}
	if kind.keyLike() && w.keyDummy[asciiLower(raw)] {
		return 0
	}
	if number := trimEnd(raw); number != raw && every(number, isDigit) {
		end -= len(raw) - len(number)
		raw = number
	}
	if kind.last == "pwd" && folderLike(raw) && p.byteAt(p.start-1) != ';' && !p.userBefore(p.start) {
		return 0
	}
	digits := every(raw, isDigit)
	if !digits && dateLike(raw) || kind.last != "pwd" && pathLike(raw) {
		return 0
	}
	if digits {
		if kind.plural || len(raw) < 4 || kind.last == "pass" && passNumber(raw) || len(raw) == 4 && p.separator == ":" && kind.last != "passcode" && !p.closed(end) {
			return 0
		}
		if p.tight || kind.last == "passcode" || p.closed(end) {
			return end
		}
		return 0
	}
	if setting {
		if settingCode.MatchString(line) || !kind.upper && dottedName.MatchString(raw) && w.roots[raw[:strings.IndexByte(raw, '.')]] {
			return 0
		}
	} else if referenceLike(raw, line, p.name) || p.openBracket(p.start) == '(' && argumentName.MatchString(raw) && !p.userBefore(p.start) {
		return 0
	}
	if setting && p.open == 0 {
		before := p.lineBefore(p.start)
		if list := strings.HasSuffix(before, ";"); list || before == "" || before == "export" || before == "set" || before == "-" {
			// The value of a settings line may hold blanks.
			if long := p.settingEnd(start, end, p.eol, kind.upper); long > end {
				if list || !labelLike(p.s[start:long]) {
					return long
				}
				return 0
			}
			if !mixedLook(raw) && (w.sentence[strings.Trim(asciiLower(raw), ".,")] && strings.TrimFunc(p.s[end:max(end, p.eol)], pySpace) != "" || labelLike(line)) {
				return 0
			}
			if kind.upper {
				end = max(p.upperEnd(start, p.eol), end)
				raw = p.s[start:end]
			}
		}
	}
	if raw == "" || strings.IndexByte("([{", raw[0]) >= 0 && !framedPlace.MatchString(trimEnd(raw)) {
		return 0
	}
	if p.tight {
		known := w.plain
		if setting && kind.upper {
			known = w.fixed
		}
		if p.byteAt(p.start-1) == '-' && flagExample.MatchString(raw) || placeholderLike(raw, known) || raw == "0" || raw == "1" || !setting && namesSecret(raw) {
			return 0 // --password=PASS
		}
		return end
	}
	return p.looseHidden(raw, start, end)
}

// looseHidden decides for a clear name and a value after a colon, or after = with blanks around it.
func (p *pairValue) looseHidden(raw string, start, end int) int {
	kind := p.kind
	if placeholderLike(raw, credentialWords.plain) || strings.HasPrefix(raw, "http://") || strings.HasPrefix(raw, "https://") || strings.HasPrefix(raw, "--") || raw[0] == '!' {
		return 0
	}
	if len(raw) == 4 && kind.last == "password" && every(raw, isLower) && fourLetters.MatchString(p.s[start:min(len(p.s), start+20)]) && lowerWords(p.s[start:start+19]) {
		return start + 19 // an app password: four groups of four letters
	}
	if mixedLook(raw) && !namesSecret(raw) && !(p.separator == ":" && standardName.MatchString(raw)) {
		if p.closed(end) {
			if !kind.plural || tokenLike(raw) || p.skipBlanks(end, nameWindow) >= p.eol {
				return end
			}
			return 0
		}
		last := raw[len(raw)-1]
		if tokenLike(raw) || isLower(raw[0]) && (isDigit(last) || symbol(last)) && some(raw, isDigit) && !kind.plural {
			return end
		}
		return 0
	}
	word := trimEnd(raw)
	if !lowerWords(word) {
		return 0
	}
	if len(raw) >= 24 {
		return end
	}
	if len(word) <= 3 {
		return 0
	}
	if (p.separator == ":" || p.separator == "=") && p.open == 0 && p.eol-start <= longLine && lowerWords(p.s[start:p.eol]) && p.settingsBlock(p.start, p.eol, p.separator) {
		return start + len(strings.TrimRight(p.s[start:p.eol], " \t"))
	}
	if last := raw[len(raw)-1]; (last == '.' || last == ',' || last == ';' || p.closed(end)) && p.userBefore(p.start) && p.openBracket(p.start) != '(' {
		return end
	}
	if p.separator == ":" && p.value == p.end+len(p.quote)+1 && p.tightDump(p.start, end) || p.bracket == '[' || p.separator == "=>" && p.byteAt(p.start-1) == ':' || p.dash {
		return end
	}
	return 0
}
