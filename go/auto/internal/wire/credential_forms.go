package wire

// Forms that name a credential without a separator: command line flags, XML and HTML, argument lists, name and value members,
// form data and the phrases of a few tools.
import (
	"regexp"
	"strings"
	"unicode/utf8"
)

// Command line ----------------------------------------------------------------------------------------------------------------

var (
	commandLine  = regexp.MustCompile(`^[ \t]*(?:[$>#%] )?(?:(?:sudo|env|time|nohup)[ \t]+)*(?:[A-Z_][A-Z0-9_]*=[^ \t]*[ \t]+)*[a-z./~][A-Za-z0-9_./~+-]*(?:[ \t]|$)`)
	capitalWord  = regexp.MustCompile(`^[A-Z][A-Z_]*$`)
	commandWords = wordSet{"run": true, "add": true, "pass": true, "in": true, "a": true, "at": true, "e": true}
)

// commandBefore reports that the line begins like a command before i and holds no words of a sentence.
func (t *ruleText) commandBefore(i int) bool {
	start := t.lineStart(i)
	if open := t.openQuote(i); open != 0 {
		start = max(start, strings.LastIndexByte(t.s[:i], open)+1)
	}
	line := atMost(t.s[start:i], longLine)
	if !commandLine.MatchString(line) {
		return false
	}
	for _, word := range strings.FieldsFunc(line, pySpace) {
		if !commandWords[word] && credentialWords.flagWords[strings.Trim(asciiLower(word), ".,:")] {
			return false
		}
	}
	return true
}

// flagEdits reads --name value and -name value.
func (t *ruleText) flagEdits(hide func(start, end int)) {
	s := t.s
	for i := 0; i < len(s); i++ {
		if s[i] != '-' || i > 0 && strings.IndexByte(" \t\r\n\v\f\"'`([", s[i-1]) < 0 {
			continue
		}
		start, dashes := i+1, 1
		if t.byteAt(start) == '-' {
			start, dashes = i+2, 2
		}
		if !isLetter(t.byteAt(start)) {
			continue
		}
		end := start
		for end < len(s) && end-start < nameWindow && isNameChar(s[end]) && s[end] != '[' && s[end] != ']' {
			end++
		}
		if !t.blankAt(end) {
			continue
		}
		name := s[start:end]
		kind := t.kindOf(name)
		if kind.class == kindNone || kind.class == kindAuth || dashes == 1 && !(kind.clearOrSecret() && len(name) > 3) {
			continue
		}
		value := t.skipBlanks(end, 0)
		if t.byteAt(value) == '\\' && (t.byteAt(value+1) == '\n' || t.has("\r\n", value+1)) {
			value = t.skipBlanks(t.nextLine(value+1), 0)
		}
		if c := t.byteAt(value); c == 0 || c == '\r' || c == '\n' || c == '\\' {
			continue
		}
		t.flagValue(i, value, name, kind, hide)
	}
}

func (t *ruleText) flagValue(flag, start int, name string, kind credentialKind, hide func(start, end int)) {
	quote, eol := t.quoteAt(start), t.lineEndFrom(start)
	if len(quote) == 1 && quote[0] == t.openQuote(flag) {
		return
	}
	end := 0
	if quote != "" {
		start += len(quote)
		if end = t.closeOf(quote, start, eol); end < 0 {
			end = max(eol, start)
		}
	} else {
		end = t.wordEnd(start, eol)
	}
	v := t.s[start:end]
	if v == "" || v[0] == '-' || v[0] == '\\' || v == CredentialRedacted {
		return
	}
	hidden := false
	switch {
	case kind.class == kindCookie:
		t.cookie(start, end, hide)
		return
	case kind.class == kindPin:
		hidden = pinValue(v, kind.owner) || ambiguousValue(v, kind)
	case kind.class == kindAmbiguous:
		hidden = ambiguousValue(v, kind)
	case quote != "":
		hidden = hiddenInQuotes(v, kind)
	case placeholderLike(v, credentialWords.plain, credentialWords.flagWords) || capitalWord.MatchString(strings.TrimRight(v, ".,;]")) ||
		referenceLike(v, atMost(t.s[start:eol], longLine), name) || pathLike(v) || namesSecret(v) || dateLike(v):
	case kind.class == kindSecret:
		hidden = weakSecret(v, true)
	case mixedLook(v) || every(v, isDigit) && len(v) > 3:
		hidden = true
	case lowerWords(v) && len(v) > 3 && t.commandBefore(flag):
		next := ""
		if words := strings.FieldsFunc(atMost(t.s[end:eol], longLine), pySpace); len(words) > 0 {
			next = strings.Trim(asciiLower(words[0]), ".,")
		}
		hidden = !credentialWords.afterWords[next]
	}
	if hidden {
		hide(start, end)
	}
}

// Other forms -----------------------------------------------------------------------------------------------------------------

// passwordKind is the kind of a value that a form itself calls a password.
var passwordKind = credentialKind{class: kindClear, last: "password"}

// namedValue hides the value of a name that some form gives.
func (t *ruleText) namedValue(name string, start, end int, hide func(start, end int)) {
	kind := t.kindOf(name)
	switch v := t.s[start:end]; {
	case kind.class == kindNone:
	case kind.class == kindAuth:
		t.authorization(start, end, headerForm{quoted: true, header: true}, hide)
	case kind.class == kindCookie:
		t.cookie(start, end, hide)
	case v != CredentialRedacted && hiddenInQuotes(v, kind):
		hide(start, end)
	}
}

// formEdits reads the text once and looks at each place where one of the forms can begin.
func (t *ruleText) formEdits(hide func(start, end int)) {
	s := t.s
	named := func(name string, start, end int) { t.namedValue(name, start, end, hide) }
	mixed := func(name string, start, end int) {
		if v := s[start:end]; mixedLook(v) || strings.Contains(v, " ") {
			named(name, start, end)
		}
	}
	wordEnd := 0 // where the last name and value with one blank between ended
	for i := 0; i < len(s); i++ {
		switch s[i] {
		case '(':
			t.callEdits(i, hide)
			t.twoItems(i, mixed)
		case '[':
			t.twoItems(i, mixed)
		case '"', '\'':
			t.flagItem(i, named)
			if s[i] == '\'' {
				t.quotedPhrase(i, hide)
			}
		case '<':
			t.tagEdits(i, hide)
		case ' ':
			wordEnd = t.blankPair(i, wordEnd, hide)
			t.isPhrase(i, hide)
		case 'n', 'k':
			if t.has("name", i) || t.has("key", i) {
				t.nameValue(i, named)
				t.yamlValue(i, hide)
			}
		case ':', '=':
			t.otherLanguage(i, hide)
		case '#', '-', 'c':
			t.toolEdits(i, hide)
		}
	}
	if strings.Contains(s, "password") && strings.Contains(s, "login") {
		for _, m := range netrcLine.FindAllStringSubmatchIndex(s, -1) {
			hide(m[2], m[3])
		}
	}
}

var (
	netrcLine = regexp.MustCompile(`(?:^|\n)[ \t]*(?:machine[ \t]+[^ \t\r\n]+|default)[ \t\r\n]+login[ \t]+[^ \t\r\n]+[ \t\r\n]+(?:account[ \t]+[^ \t\r\n]+[ \t\r\n]+)?password[ \t]+([^ \t\r\n]+)`)
	yamlValue = regexp.MustCompile(`^(?:name|key):[ \t]*["']?([A-Za-z_][A-Za-z0-9_.-]{1,127})["']?[ \t]*\r?\n[ \t]*value:[ \t]*["']?([^"'\r\n]+)`)
	formData  = regexp.MustCompile(`^name="([^"\r\n]{2,128})"(?:;[^\r\n]*)?\r?\n(?:[A-Za-z-]+:[^\r\n]*\r?\n)*\r?\n([^\r\n]+)\r?\n--`)
	defineTag = regexp.MustCompile(`^#define[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]+"([^"\r\n]+)"`)
	passInput = regexp.MustCompile(`^-pass(?:in|out)[ \t]+pass:([^ \t\r\n"']+)`)
	curlUser  = regexp.MustCompile(`^(?:-u|--user)[ \t]+["']?[^ \t\r\n:"'$]+:([^ \t\r\n"']+)`)
	userTag   = regexp.MustCompile(`(?i)<(?:user|username|login)>[^<>]+</[a-z]+>[ \t\r\n]*$`)
	isValue   = regexp.MustCompile(`^ (?:(?i:is)[ ]?:?|->|:[ ](?i:is))[ ]+["'` + "`" + `]?([^ \t\r\n"'` + "`" + `]+)`)
	countUnit = regexp.MustCompile(`^[0-9]+[a-z]+$`)
)

// setsNamedValue reports code that ends in a call that takes a name and its value.
func setsNamedValue(code string) bool {
	for _, call := range [...]string{"setHeader", "SetHeader", "setRequestHeader", "SetRequestHeader", ".header", ".Header", ".Add", "addHeader", "AddHeader",
		"setenv", "putenv", "define", "setdefault", "getenv", ".get", ".set", ".put", ".append", ".fetch"} {
		if strings.HasSuffix(code, call) {
			return true
		}
	}
	return false
}

// callEdits reads setHeader("X-Api-Key", "x"), .password("x") and auth=("user", "x").
func (t *ruleText) callEdits(i int, hide func(start, end int)) {
	first := t.skipBlanks(i+1, nameWindow)
	if c := t.byteAt(first); c != '"' && c != '\'' {
		return
	}
	before := t.s[max(0, i-20):i]
	if strings.HasSuffix(before, "assword") && len(before) > 8 {
		if at := len(before) - 8; before[at] == 'P' && isLower(before[at-1]) || before[at] == 'p' && before[at-1] == '.' {
			if start, end, next, ok := t.stringAt(first, 1, 0); ok && t.byteAt(t.skipBlanks(next, nameWindow)) == ')' && hiddenInQuotes(t.s[start:end], passwordKind) {
				hide(start, end)
			}
		}
		return
	}
	user := strings.TrimRight(before, " \t")
	auth := false
	if name, ok := strings.CutSuffix(user, "="); ok {
		name, ok = strings.CutSuffix(strings.TrimRight(name, " \t"), "auth")
		auth = ok && (name == "" || !wordByte(name[len(name)-1]))
	}
	if !auth && !setsNamedValue(before) {
		return
	}
	least, most := 2, nameWindow
	if auth {
		least, most = 0, 0
	}
	nameStart, nameEnd, next, ok := t.stringAt(first, least, most)
	if !ok {
		return
	}
	if next = t.skipBlanks(next, nameWindow); t.byteAt(next) != ',' {
		return
	}
	start, end, next, ok := t.stringAt(t.skipBlanks(next+1, nameWindow), 1, 0)
	switch {
	case !ok:
	case !auth:
		t.namedValue(t.s[nameStart:nameEnd], start, end, hide)
	case t.byteAt(t.skipBlanks(next, nameWindow)) == ')' && hiddenInQuotes(t.s[start:end], passwordKind):
		hide(start, end)
	}
}

// twoItems reads ("name", "value") and ["name", "value"].
func (t *ruleText) twoItems(i int, found func(name string, start, end int)) {
	if wordByte(t.byteAt(i - 1)) {
		return
	}
	first := t.skipBlanks(i+1, 0)
	nameStart, nameEnd, next, ok := t.stringAt(first, 2, nameWindow)
	if !ok || !maybeCredential(t.s[nameStart:nameEnd]) {
		return
	}
	if next = t.skipBlanks(next, 0); t.byteAt(next) != ',' {
		return
	}
	start, end, next, ok := t.stringAt(t.skipBlanks(next+1, 0), 1, 0)
	if !ok {
		return
	}
	if c := t.byteAt(t.skipBlanks(next, 0)); c == ')' || c == ']' {
		found(t.s[nameStart:nameEnd], start, end)
	}
}

// flagItem reads "--name", "value" in a list.
func (t *ruleText) flagItem(i int, found func(name string, start, end int)) {
	if t.byteAt(i+1) != '-' {
		return
	}
	start, end, next, ok := t.stringAt(i, 3, nameWindow+2)
	if !ok {
		return
	}
	name := strings.TrimPrefix(t.s[start+1:end], "-")
	if len(name) < 2 || !isLetter(name[0]) || !every(name, func(c byte) bool { return isNameChar(c) && c != '[' && c != ']' }) || !maybeCredential(name) {
		return
	}
	if next = t.skipBlanks(next, 0); t.byteAt(next) != ',' {
		return
	}
	for next++; next < len(t.s) && strings.IndexByte(" \t\r\n", t.s[next]) >= 0; {
		next++
	}
	if start, end, _, ok := t.stringAt(next, 1, 0); ok && t.s[start] != '-' {
		found(name, start, end)
	}
}

// nameValue reads "name": "DB_PASSWORD", "value": "x" and name="password" value="x". i is at name or key.
func (t *ruleText) nameValue(i int, found func(name string, start, end int)) {
	if i > 0 && keyByte(t.s[i-1]) {
		return
	}
	separator := func(at int) int {
		if c := t.byteAt(at); c == '"' || c == '\'' {
			at++
		}
		at = t.skipBlanks(at, 0)
		if c := t.byteAt(at); c != ':' && c != '=' {
			return -1
		}
		return t.skipBlanks(at+1, 0)
	}
	word := 4
	if t.s[i] == 'k' {
		word = 3
	}
	at := separator(i + word)
	if at < 0 {
		return
	}
	nameStart, nameEnd, next, ok := t.stringAt(at, 2, nameWindow)
	if !ok || !maybeCredential(t.s[nameStart:nameEnd]) {
		return
	}
	for next < len(t.s) && strings.IndexByte(" \t\r\n,;", t.s[next]) >= 0 {
		next++
	}
	if c := t.byteAt(next); c == '"' || c == '\'' {
		next++
	}
	if !t.has("value", next) {
		return
	}
	if at = separator(next + 5); at < 0 {
		return
	}
	if start, end, _, ok := t.stringAt(at, 1, 0); ok {
		found(t.s[nameStart:nameEnd], start, end)
	}
}

// yamlValue reads name: DB_PASSWORD with value: x on the next line, and form data. i is at name or key.
func (t *ruleText) yamlValue(i int, hide func(start, end int)) {
	window := t.s[i:min(len(t.s), i+longLine)]
	var m []int
	if strings.HasPrefix(window, `name="`) {
		m = formData.FindStringSubmatchIndex(window)
	} else if strings.HasPrefix(window, "name:") || strings.HasPrefix(window, "key:") {
		line := i
		if strings.HasSuffix(t.s[:line], "- ") {
			line -= 2
		}
		for line > 0 && isBlank(t.s[line-1]) {
			line--
		}
		if line == 0 || t.s[line-1] == '\n' {
			m = yamlValue.FindStringSubmatchIndex(window)
		}
	}
	if m != nil {
		t.namedValue(window[m[2]:m[3]], i+m[4], i+m[5], hide)
	}
}

// tagEdits reads <password>x</password>, also with CDATA, and <entry key="db.password">x</entry>.
func (t *ruleText) tagEdits(i int, hide func(start, end int)) {
	s := t.s
	if !isLetter(t.byteAt(i+1)) && !isDigit(t.byteAt(i+1)) && t.byteAt(i+1) != '_' {
		return
	}
	close := strings.IndexAny(s[i+1:], "<>")
	if close < 0 {
		t.charge(len(s) - i)
		return
	}
	close += i + 1
	t.charge(close - i)
	if s[close] != '>' {
		return
	}
	nameEnd := runEnd(s, i+1, wordByte)
	nameStart := i + 1
	if t.byteAt(nameEnd) == ':' {
		nameStart = nameEnd + 1
	}
	nameEnd = nameStart
	for nameEnd < close && isNameChar(s[nameEnd]) && s[nameEnd] != '[' && s[nameEnd] != ']' {
		nameEnd++
	}
	name := s[nameStart:nameEnd]
	if (nameEnd == close || isBlank(s[nameEnd])) && name != "" && len(name) <= nameWindow && !isDigit(name[0]) && name[0] != '.' && name[0] != '-' && maybeCredential(name) {
		t.tagValue(i, close+1, name, hide)
	}
	if tag := s[i+1 : close]; strings.Contains(tag, "name=") || strings.Contains(tag, "key=") {
		if named := attributeName(tag); named != "" && maybeCredential(named) {
			end := close + 1
			for end < len(s) && strings.IndexByte("<>\r\n", s[end]) < 0 {
				end++
			}
			if end > close+1 && t.has("</", end) {
				t.namedValue(named, close+1, end, hide)
			}
		}
	}
}

// attributeName is the first name="..." or key="..." of a tag.
func attributeName(tag string) string {
	element := runEnd(tag, 0, func(c byte) bool { return keyByte(c) || c == ':' })
	if !isLetter(tag[0]) || element == len(tag) || !isBlank(tag[element]) {
		return ""
	}
	for i := element; i < len(tag); i++ {
		if tag[i] != '=' || !strings.HasSuffix(tag[element+1:i], "name") && !strings.HasSuffix(tag[element+1:i], "key") || i+1 == len(tag) || tag[i+1] != '"' && tag[i+1] != '\'' {
			continue
		}
		end := strings.IndexAny(tag[i+2:], "\"'\r\n")
		if end < 0 || tag[i+2+end] != tag[i+1] {
			continue
		}
		if name := tag[i+2 : i+2+end]; utf8.RuneCountInString(name) >= 2 && utf8.RuneCountInString(name) <= nameWindow {
			return name
		}
	}
	return ""
}

func (t *ruleText) tagValue(tag, start int, name string, hide func(start, end int)) {
	s := t.s
	const open = "<![CDATA["
	blank := start
	for blank < len(s) && strings.IndexByte(" \t\r\n", s[blank]) >= 0 {
		blank++
	}
	if t.has(open, blank) {
		start = blank + len(open)
	}
	end := strings.IndexAny(s[start:], "<>]")
	if end <= 0 {
		return
	}
	end += start
	t.charge(end - start)
	after := end
	if t.has("]]>", end) {
		for after = end + 3; after < len(s) && strings.IndexByte(" \t\r\n", s[after]) >= 0; {
			after++
		}
	}
	if !t.has("</", after) {
		return
	}
	kind := kindOfName(name)
	if kind.last == "pass" && userTag.MatchString(s[backWindow(s, tag, 200):tag]) {
		kind = credentialKind{class: kindClear, last: "pass", owner: true, name: kind.name}
	}
	v := strings.TrimLeftFunc(s[start:end], pySpace)
	start = end - len(v)
	v = strings.TrimRightFunc(v, pySpace)
	if v == "" || kind.class == kindNone || strings.HasSuffix(v, ":") || strings.Contains(v, "\n") || kind.class == kindClear && kind.last == "pass" && kind.owner && strings.Contains(v, " ") {
		return
	}
	if hiddenInQuotes(v, kind) {
		hide(start, start+len(v))
	}
}

// blankPair reads a name and a token with one blank between: aws_secret_access_key wJalr... It returns where the pair ends.
func (t *ruleText) blankPair(i, last int, hide func(start, end int)) int {
	valueByte := func(c byte) bool { return keyByte(c) || strings.IndexByte("+/=.", c) >= 0 }
	if i+17 > len(t.s) || !valueByte(t.s[i+1]) {
		return last
	}
	start := i
	for start > last && i-start <= 64 && keyByte(t.s[start-1]) {
		start--
	}
	if i-start < 5 || i-start > 64 || !isLetter(t.s[start]) && t.s[start] != '_' || t.byteAt(start-1) == '.' || start == last && start > 0 && keyByte(t.s[start-1]) {
		return last
	}
	end := runEnd(t.s, i+1, valueByte)
	if end-i-1 < 16 {
		return last
	}
	if t.kindOf(t.s[start:i]).clearOrSecret() {
		v := trimEnd(t.s[i+1 : end])
		if tokenLike(v) && !digestLike(v) && !wordy(v) && !pathLike(v) {
			hide(i+1, i+1+len(v))
		}
	}
	return end
}

var isNames = [...]string{"password", "passwd", "passphrase", "passcode", "pin", "api key", "access token", "secret key"}

// isPhrase reads "password is x" when x is mixed and nothing of a sentence follows. i is at the blank after the name.
func (t *ruleText) isPhrase(i int, hide func(start, end int)) {
	if next := t.byteAt(i + 1); next != 'i' && next != 'I' && next != '-' && next != ':' {
		return
	}
	low := asciiLower(t.s[max(0, i-13):i])
	found := ""
	for _, name := range isNames {
		if strings.HasSuffix(low, name) && !isAlnum(t.byteAt(i-len(name)-1)) {
			found = name
		}
	}
	if found == "" || found == "pin" || found == "passcode" {
		return
	}
	window := t.s[i:min(len(t.s), i+longLine)]
	m := isValue.FindStringSubmatchIndex(window)
	if m == nil {
		return
	}
	v := trimEnd(window[m[2]:m[3]])
	start := i + m[2]
	if mixedLook(v) && t.closed(start+len(v)) && !placeholderLike(v, credentialWords.plain) && !standardName.MatchString(v) && !countUnit.MatchString(v) {
		hide(start, start+len(v))
	}
}

var passwordInWords = [...]string{"passwort", "kennwort", "mot de passe", "contrase\u00f1a", "contrasena", "senha", "wachtwoord", "has\u0142o", "heslo", "\u043f\u0430\u0440\u043e\u043b\u044c", "\u5bc6\u7801", "\u30d1\u30b9\u30ef\u30fc\u30c9"}

// otherLanguage reads Passwort: x and the same word in other languages. i is at the separator.
func (t *ruleText) otherLanguage(i int, hide func(start, end int)) {
	end := i
	for end > 0 && isBlank(t.s[end-1]) {
		end--
	}
	if end == 0 || strings.IndexByte("tTdDeEaAoO\x8c\xac\x81\x89", t.s[end-1]) < 0 {
		return // the last bytes of the words
	}
	low := strings.ToLower(t.s[max(0, end-24):end])
	found := false
	for _, word := range passwordInWords {
		if before, ok := strings.CutSuffix(low, word); ok {
			found = before == "" || !isAlnum(before[len(before)-1]) && before[len(before)-1] != '_'
			break
		}
	}
	if !found {
		return
	}
	start := t.skipBlanks(i+1, 0)
	stop := runEnd(t.s, start, printable)
	if v := t.s[start:stop]; len(v) >= 6 && t.closed(stop) && mixedLook(v) && !standardName.MatchString(v) && !referenceLike(v, v, "") {
		hide(start, stop)
	}
}

// quotedPhrase reads IDENTIFIED BY 'x', PASSWORD 'x' and password 'x' . i is at the quote.
func (t *ruleText) quotedPhrase(i int, hide func(start, end int)) {
	end := i
	for end > 0 && isBlank(t.s[end-1]) {
		end--
	}
	if end == i || end == 0 || strings.IndexByte("YDd", t.s[end-1]) < 0 {
		return
	}
	before := t.s[max(0, end-13):end]
	statement := strings.HasSuffix(before, "IDENTIFIED BY")
	if rest, ok := strings.CutSuffix(before, "PASSWORD"); ok {
		statement = rest == "" || rest[len(rest)-1] == ' ' || rest[len(rest)-1] == '\n'
	}
	small := i-end == 1 && t.s[end] == ' ' && (strings.HasSuffix(before, "password") || strings.HasSuffix(before, "passwd"))
	if !statement && !small {
		return
	}
	length := strings.IndexAny(t.s[i+1:min(len(t.s), i+longLine)], "'\r\n")
	if length < 1 || t.s[i+1+length] != '\'' {
		return
	}
	v := t.s[i+1 : i+1+length]
	if small && (strings.Contains(v, " ") || t.byteAt(i+length+2) != ' ' || !mixedLook(v)) {
		return
	}
	if v != CredentialRedacted && hiddenInQuotes(v, passwordKind) {
		hide(i+1, i+1+length)
	}
}

// curlEdits hides the password of the first -u user:x on the line after a curl. A part of the line that an earlier curl has
// looked through is not read again.
func (t *ruleText) curlEdits(i int, hide func(start, end int)) {
	eol := t.lineEndFrom(i)
	for i = max(i, t.curl); i < eol; i++ {
		next := strings.IndexByte(t.s[i:eol], '-')
		if next < 0 {
			break
		}
		if i += next; !t.blankAt(i-1) || !t.has("-u", i) && !t.has("--user", i) {
			continue
		}
		if m := curlUser.FindStringSubmatchIndex(t.s[i:min(eol, i+longLine)]); m != nil {
			if v := t.s[i+m[2] : i+m[3]]; v != CredentialRedacted && hiddenInQuotes(v, passwordKind) {
				hide(i+m[2], i+m[3])
			}
			t.curl = i + m[1]
			return
		}
	}
	t.curl = eol
}

// toolEdits reads #define X_PASSWORD "x", -passin pass:x and curl -u user:x.
func (t *ruleText) toolEdits(i int, hide func(start, end int)) {
	window := t.s[i:min(len(t.s), i+longLine)]
	start, end := 0, 0
	switch {
	case strings.HasPrefix(window, "#define"):
		if m := defineTag.FindStringSubmatchIndex(window); m != nil && kindOfName(window[m[2]:m[3]]).class == kindClear {
			start, end = m[4], m[5]
		}
	case strings.HasPrefix(window, "-pass"):
		if m := passInput.FindStringSubmatchIndex(window); m != nil {
			start, end = m[2], m[3]
		}
	case strings.HasPrefix(window, "curl") && !wordByte(t.byteAt(i-1)) && t.blankAt(i+4):
		t.curlEdits(i+4, hide)
		return
	}
	if v := window[start:end]; v != "" && v != CredentialRedacted && hiddenInQuotes(v, passwordKind) {
		hide(i+start, i+end)
	}
}
