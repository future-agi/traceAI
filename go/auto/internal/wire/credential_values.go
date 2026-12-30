package wire

// The values half of the shared credential rule: does a value look like a credential, or does it only name or explain one.
import (
	"regexp"
	"strings"
	"unicode/utf8"
)

// ruleSpace is every blank the rule reads as white space: Python's str.isspace and the byte order mark.
func ruleSpace(c rune) bool { return pySpace(c) || c == '\ufeff' }

// spaceAt reports white space at s[i] and the width of the character there.
func spaceAt(s string, i int) (bool, int) {
	if c := s[i]; c < utf8.RuneSelf {
		return c <= ' ' && ruleSpace(rune(c)), 1
	}
	c, size := utf8.DecodeRuneInString(s[i:])
	return ruleSpace(c), size
}

func trimEnd(v string) string { return strings.TrimRight(v, ".,;:!?") }

func changeCount(v string) int {
	n := 0
	for i := 1; i < len(v); i++ {
		a, b := v[i-1], v[i]
		if isLetter(a) && isDigit(b) || isDigit(a) && isLetter(b) || isLower(a) && isUpper(b) {
			n++
		}
	}
	return n
}

func letterBesideDigit(v string) bool {
	for i := 1; i < len(v); i++ {
		if isLetter(v[i-1]) && isDigit(v[i]) || isDigit(v[i-1]) && isLetter(v[i]) {
			return true
		}
	}
	return false
}

func printable(c byte) bool { return c >= '!' && c <= '~' }
func symbol(c byte) bool    { return strings.IndexByte("!@#$%^&*", c) >= 0 }

// inner is v without its first and last character.
func inner(v string) string {
	if len(v) < 3 {
		return ""
	}
	return v[1 : len(v)-1]
}

// alnumRuns visits the longest runs of letters and digits.
func alnumRuns(v string, visit func(run string) bool) bool {
	for i := 0; i < len(v); {
		if !isAlnum(v[i]) {
			i++
			continue
		}
		start := i
		for i < len(v) && isAlnum(v[i]) {
			i++
		}
		if visit(v[start:i]) {
			return true
		}
	}
	return false
}

var (
	uuidValue = regexp.MustCompile(`^[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$`)
	uuidIn    = regexp.MustCompile(`[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}`)
	mailValue = regexp.MustCompile(`^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$`)
)

func isUUID(v string) bool { return len(v) == 36 && uuidValue.MatchString(v) }
func isMail(v string) bool { return strings.Contains(v, "@") && mailValue.MatchString(v) }

// fileEnding reports a path whose last part ends in a file ending.
func fileEnding(v string) bool {
	slash := strings.LastIndexByte(v, '/')
	if slash < 0 {
		return false
	}
	dot := strings.LastIndexByte(v, '.')
	if dot < slash {
		return false
	}
	ending := v[dot+1:]
	return len(ending) >= 1 && len(ending) <= 5 && isLetter(ending[0]) && every(ending, isAlnum)
}

// tokenLike reports one run of characters that is a credential by its look alone.
func tokenLike(v string) bool {
	v = trimEnd(v)
	if len(v) < 8 || !every(v, printable) {
		return false
	}
	if wholeShape(v) {
		return true
	}
	if strings.HasPrefix(v, "./") || strings.HasPrefix(v, "~/") || strings.HasPrefix(v, "http://") || strings.HasPrefix(v, "https://") || fileEnding(v) || isMail(v) {
		return false
	}
	if alnumRuns(v, func(run string) bool {
		return len(run) >= 16 && some(run, isDigit) && some(run, isLetter) && changeCount(run)*5 >= len(run)
	}) {
		return true
	}
	if !some(v, isLower) || !some(v, isUpper) || !some(v, isDigit) {
		return false
	}
	plain := func(c byte) bool { return isAlnum(c) || strings.IndexByte("+/=_-", c) >= 0 }
	if len(v) >= 20 && every(v, plain) && changeCount(v)*4 >= len(v) {
		return true
	}
	return len(v) <= 64 && some(inner(v), symbol) && changeCount(v) >= 3
}

func lowerHex(c byte) bool { return isDigit(c) || c >= 'a' && c <= 'f' }
func upperHex(c byte) bool { return isDigit(c) || c >= 'A' && c <= 'F' }

var digestStart = regexp.MustCompile(`^sha(?:1|256|384|512)[:-]`)

// digestLike reports a hash with a word, a path or a prefix in front, or a 0x number: it names a thing.
func digestLike(v string) bool {
	if strings.HasPrefix(v, "0x") || strings.HasPrefix(v, "0X") || strings.HasPrefix(v, "sha") && digestStart.MatchString(v) {
		return true
	}
	longest := ""
	alnumRuns(v, func(run string) bool {
		if len(run) > len(longest) {
			longest = run
		}
		return false
	})
	if len(longest) < 16 || !every(longest, lowerHex) && !every(longest, upperHex) {
		return false
	}
	return alnumRuns(v, func(run string) bool { return run != longest && len(run) > 1 && every(run, isLetter) })
}

func vowel(c byte) bool { return strings.IndexByte("aeiouyAEIOUY", c) >= 0 }

var hashWith = regexp.MustCompile(`^(?:SHA|MD)[0-9]+with`)

// wordy reports a name built of words, such as iPhone15ProMax256GB: half of its letters and digits stand in words of three or
// more letters with a vowel.
func wordy(v string) bool {
	words, total := 0, 0
	for i := 0; i < len(v); i++ {
		if isAlnum(v[i]) {
			total++
		}
	}
	for i := 0; i < len(v); {
		if !isLetter(v[i]) {
			i++
			continue
		}
		end := i + 1
		for end < len(v) && isLower(v[end]) {
			end++
		}
		if end-i < 3 {
			i++
			continue
		}
		if some(v[i:end], vowel) {
			words += end - i
		}
		i = end
	}
	return words*2 >= total || hashWith.MatchString(v)
}

var nameOfWords = regexp.MustCompile(`^(?:[A-Za-z][a-z]{2,}(?:[A-Z][a-z]{2,})+[0-9]{0,4}|[A-Z][a-z]{3,}[0-9]{1,4})$`)

func hexadecimal(v string) bool {
	return every(v, func(c byte) bool { return lowerHex(c) || c == '-' }) || every(v, func(c byte) bool { return upperHex(c) || c == '-' })
}

var sessionIDName = regexp.MustCompile(`session[_-]?id$`)

// ambiguousValue decides for names such as key, session or assignee: a known shape, or a token that is no digest with a word, no
// name made of words and no time. A session, or a key with a kind (cache key), may be a plain hexadecimal id.
func ambiguousValue(v string, k credentialKind) bool {
	v = trimEnd(v)
	if wholeShape(v) {
		return true
	}
	if !tokenLike(v) || digestLike(v) || wordy(v) || dateLike(v) {
		return false
	}
	if hexadecimal(v) && (k.owner || k.last == "session" || sessionIDName.MatchString(asciiLower(k.name))) {
		return false
	}
	return k.last == "pass" || k.last == "pin" || alnumRuns(v, func(run string) bool { return len(run) >= 16 }) || len(v) >= 20 && !some(v, symbol)
}

var (
	base64Tail  = regexp.MustCompile(`^[A-Za-z0-9+/]{8,}={1,2}$`)
	joinedWords = regexp.MustCompile(`^[A-Za-z]+(?:[-_./:][A-Za-z0-9.]+)+$`)
)

// weakSecret decides for names such as token or secret: a UUID, or eight or more letters and digits mixed. Symbols count only
// when the value is tight (name=value) or in quotes.
func weakSecret(v string, tight bool) bool {
	if strings.HasSuffix(v, "...") {
		return false // shown cut already
	}
	v = trimEnd(v)
	if isUUID(v) || tokenLike(v) && !digestLike(v) && !wordy(v) {
		return true
	}
	if len(v) < 8 || !every(v, printable) || dateLike(v) || isMail(v) || strings.HasPrefix(v, "0x") || strings.ContainsAny(v, "()[]{}<>\"'`$") {
		return false
	}
	if len(v) >= 20 && every(v, isLower) || len(v) >= 24 && every(v, isDigit) {
		return true
	}
	if !letterBesideDigit(v) || nameOfWords.MatchString(v) && wordy(v) {
		return false
	}
	return every(v, isAlnum) || base64Tail.MatchString(v) || tight && !joinedWords.MatchString(v)
}

var (
	dayStart  = regexp.MustCompile(`^(?:[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?(?:[^0-9A-Za-z-]|$)|[0-9]{4}-[0-9]{2}-[0-9]{2}T)`)
	quantity  = regexp.MustCompile(`^[0-9]+(?:[.,][0-9]+)*(?:%|ms|s|m|h|d|x|px|kb|mb|gb|min|sec|chars)?$`)
	dayEnding = regexp.MustCompile(`[-/_.][0-9]{4}-[0-9]{2}-[0-9]{2}$`)
)

// dateLike reports a date, a time or a quantity with a unit.
func dateLike(v string) bool {
	if v == "" {
		return false
	}
	return isDigit(v[0]) && (dayStart.MatchString(v) || quantity.MatchString(asciiLower(v)) && !every(v, isDigit)) || len(v) > 10 && isDigit(v[len(v)-1]) && dayEnding.MatchString(v)
}

// The variables of templates and shells. The last group is one letter or digit after a percent sign, which must end there.
var templateVariable = regexp.MustCompile(`\$\{[^{}]*\}|\$\([^()]*\)?|\$\{?[A-Za-z_][A-Za-z0-9_]*(?:(?:->|::)[A-Za-z0-9_]+|\[[^\]]*\]?|:[A-Za-z_][A-Za-z0-9_]*)*\}?|\$[0-9]` +
	`|\{\{[^{}]*\}\}|\{[A-Za-z_][A-Za-z0-9_.]*(?:\[[^\]]*\]|\([^()]*\))?(?:![rsa])?(?::[^{}]{0,12})?\}|#\{[^{}]*\}|\\\([^()]*\)|%\([^()]*\)s?` +
	`|%[A-Za-z_][A-Za-z0-9_.:()]*%|@[A-Za-z_][A-Za-z0-9_.]*@|<%[^%]*%>|(%[a-z0-9])(?:[^A-Za-z0-9]|$)`)
var templateDefault = regexp.MustCompile(`\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}]+)\}`)

// templateLike reports that nothing but its frame is left when the variables are taken out. ${NAME:-word} holds a value.
func templateLike(v string) bool {
	if len(v) > 1 && v[0] == '`' {
		return true
	}
	if !strings.ContainsAny(v, "$%@{<\\") {
		return false
	}
	left, at, found := 0, 0, false
	for at <= len(v) {
		m := templateVariable.FindStringSubmatchIndex(v[at:])
		if m == nil {
			break
		}
		found = true
		start, end := at+m[0], at+m[1]
		if m[3] >= 0 {
			end = at + m[3]
		}
		left += alnumCount(v[at:start])
		at = end
	}
	if !found {
		return false
	}
	if d := templateDefault.FindStringSubmatch(v); d != nil {
		if word := d[1]; utf8.RuneCountInString(word) > 3 && !credentialWords.plain[asciiLower(word)] && word[0] != '?' && word[0] != '+' {
			return false
		}
	}
	return left+alnumCount(v[at:]) < 4
}

func alnumCount(v string) int {
	n := 0
	for i := range len(v) {
		if isAlnum(v[i]) {
			n++
		}
	}
	return n
}

var (
	framedPlace = regexp.MustCompile(`^(?:<[^<>]*>|\{[^{}]*\}|\[[^\[\]]*\]|\([^()]*\))$`)
	toolWord    = regexp.MustCompile(`^(?:\^[A-Z]+\^?|(?:FILE|PASS|FUZZ|USER|KEY|VALUE|STRING)[0-9]?)$`)
)

// placeholderLike reports that nothing secret can be read in v: it is empty, a word of the lists, a template, a mask or the name
// of an algorithm.
func placeholderLike(v string, lists ...wordSet) bool {
	t := strings.Trim(v, " \t")
	if strings.HasSuffix(t, "...") && utf8.RuneCountInString(t) < 12 {
		return true
	}
	t = trimEnd(t)
	low := asciiLower(t)
	if utf8.RuneCountInString(t) < 2 || credentialWords.algorithms[low] {
		return true
	}
	for _, list := range lists {
		if list[low] {
			return true
		}
	}
	for _, start := range [...]string{"enc[", "!vault", "!secret", "!ref", "!env", "!sub"} {
		if strings.HasPrefix(low, start) {
			return true
		}
	}
	if templateLike(t) {
		return true
	}
	if strings.IndexByte("<{[(", t[0]) >= 0 && framedPlace.MatchString(t) {
		word := t[1 : len(t)-1]
		return !mixedLook(word) || kindOfName(word).class != kindNone || templateLike(word)
	}
	if len(t) <= 3 && every(t, func(c byte) bool { return strings.IndexByte(`|>-+?!/.\*`, c) >= 0 }) {
		return true // YAML block marks and dashes
	}
	if strings.IndexByte("*xX.-_#", t[0]) >= 0 && strings.Trim(t, t[:1]) == "" || strings.Trim(t, "\u2022\u2026*.") == "" {
		return true
	}
	if (isUpper(t[0]) || t[0] == '^') && toolWord.MatchString(t) || strings.HasPrefix(t, "/^") {
		return true
	}
	for _, start := range [...]string{"your-", "your_", "your ", "my-api-key", "enter ", "insert "} {
		if strings.HasPrefix(low, start) {
			return true
		}
	}
	return false
}

// mixedLook is the weaker look for clear names only: hunter2, p@ssword. Letters are ASCII, Latin and Cyrillic.
func mixedLook(v string) bool {
	v = trimEnd(v)
	count, letters, beside := 0, false, false
	previous := rune(0)
	letter := func(c rune) bool { return c > '~' || isLetter(byte(c)) }
	digit := func(c rune) bool { return c < utf8.RuneSelf && isDigit(byte(c)) }
	for _, c := range v {
		if !(c >= '!' && c <= '~' || c >= 0xc0 && c <= 0x4ff) {
			return false
		}
		letters = letters || c < utf8.RuneSelf && isLetter(byte(c))
		if count > 0 && (letter(previous) && digit(c) || digit(previous) && letter(c)) {
			beside = true
		}
		previous = c
		count++
	}
	if count < 5 || !letters || credentialWords.algorithms[asciiLower(v)] || dateLike(v) {
		return false
	}
	if tokenLike(v) || isUUID(v) {
		return true
	}
	if beside {
		return count >= 6
	}
	if count < 6 || isMail(v) || strings.IndexByte("@&*", v[0]) >= 0 || len(v) > 2 && isUpper(v[0]) && v[1] == '&' && isUpper(v[2]) {
		return false
	}
	_, first := utf8.DecodeRuneInString(v)
	_, end := utf8.DecodeLastRuneInString(v)
	return some(v[first:len(v)-end], symbol)
}

var secretWords = wordSet{"password": true, "passwd": true, "secret": true, "token": true, "key": true, "credentials": true, "apikey": true, "pwd": true}

// namesSecret reports the name of a secret, not the secret: db-password, RESET_PASSWORD, auth/resetPassword.
func namesSecret(v string) bool {
	v = strings.TrimRight(v, ",;)!.")
	if !every(v, func(c byte) bool { return isLetter(c) || strings.IndexByte("_./:@ -", c) >= 0 }) {
		return false
	}
	segments := nameSegments(v)
	if len(segments) < 2 {
		return false
	}
	for _, segment := range segments {
		if secretWords[segment] {
			return true
		}
	}
	return false
}

var (
	vaultPath   = regexp.MustCompile(`^(?:file|vault|op|env|arn|ref\+[a-z0-9]+|awssm|gcpsm|keyvault|doppler|secretsmanager|ssm):[A-Za-z/_]`)
	startedPath = regexp.MustCompile(`^(?:~|\.\.?)[/\\]|^[A-Za-z]:[/\\][A-Za-z_]|^\$[A-Za-z_{][A-Za-z0-9_}]*[/\\]`)
	plainPath   = regexp.MustCompile(`^(?:/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?|[a-z_][a-z0-9_-]*(?:/[a-z_][a-z0-9_.-]*){2,}|[A-Za-z0-9_./-]+\.(?:pem|key|crt|cer|p12|pfx|jks|pub|ppk|txt|json|gpg))$`)
)

// pathLike reports a file or folder, or the address of a secret in a vault.
func pathLike(v string) bool {
	if strings.IndexByte(v, ':') > 0 && vaultPath.MatchString(v) {
		return true
	}
	if !strings.ContainsAny(v, `/\.`) || !every(v, func(c byte) bool { return isAlnum(c) || strings.IndexByte(`_.,:$~@%+\/{}-`, c) >= 0 }) {
		return false
	}
	if !startedPath.MatchString(v) && !plainPath.MatchString(v) {
		return false
	}
	return !tokenLike(v[strings.LastIndexByte(v, '/')+1:]) && !tokenLike(v)
}

func folderLike(v string) bool {
	return v == "" || strings.IndexByte("/~.", v[0]) >= 0 || strings.ContainsAny(v, `/\`) || pathLike(v)
}

const identifier = `[A-Za-z_$][A-Za-z0-9_$]*`

var (
	sizedType = regexp.MustCompile(`^(?:Uint|Int|Float|BigInt|Utf)[0-9]+(?:Array|String)?$`)
	indexCode = regexp.MustCompile(`^(?:["':$A-Za-z_-]|[0-9]{1,3}\])`)
	orNothing = regexp.MustCompile(`^[ ]*[|][ ]*(?:undefined|null|None|string|str)(?:[^A-Za-z0-9_]|$)`)
)

// identifierEnd is the end of the identifier at v[i], or i.
func identifierEnd(v string, i int) int {
	if i >= len(v) || !isLetter(v[i]) && v[i] != '_' && v[i] != '$' {
		return i
	}
	return runEnd(v, i, func(c byte) bool { return wordByte(c) || c == '$' })
}

// dottedParts reads a.b, a?.b, a->b, a::b at the start of v: its identifiers, and where it ends.
func dottedParts(v string) (parts []string, end int) {
	for at := 0; ; {
		next := identifierEnd(v, at)
		if next == at {
			return parts, end
		}
		parts, end = append(parts, v[at:next]), next
		at = -1
		for _, join := range [...]string{".", "?.", "->", "::", "!.", "?->"} {
			if strings.HasPrefix(v[next:], join) {
				at = next + len(join)
			}
		}
		if at < 0 {
			return parts, end
		}
	}
}

// typeLike reports Optional[str], Vec<String> and Uint8Array at the start of the text rest, whose first word is v.
func typeLike(v, rest string) bool {
	if isLetter(v[0]) || v[0] == '_' {
		end := runEnd(rest, 1, func(c byte) bool { return wordByte(c) || c == '.' })
		if end+1 < len(rest) {
			next := rest[end+1]
			if rest[end] == '[' && (isLetter(next) || strings.IndexByte("_([", next) >= 0) || rest[end] == '<' && (isLetter(next) || next == ' ') {
				return true
			}
		}
	}
	return strings.IndexByte("UIFB", v[0]) >= 0 && sizedType.MatchString(v)
}

// referenceLike reports code that names a value instead of holding it. v is the raw word, rest the text from v to the end of
// the line.
func referenceLike(v, rest, name string) bool {
	v = strings.TrimRight(v, ",;)!?")
	if v == "" {
		return false
	}
	if v[0] == '&' || v[0] == '*' {
		word := strings.TrimPrefix(v[1:], "'")
		return word != "" && (isLetter(word[0]) || word[0] == '_') // &str, *string, a YAML alias
	}
	if typeLike(v, rest) {
		return true
	}
	parts, end := dottedParts(v)
	if end == 0 {
		return false
	}
	if end < len(rest) {
		if rest[end] == '(' || rest[end] == '`' || rest[end] == '[' && indexCode.MatchString(rest[end+1:]) {
			return true
		}
	}
	if end != len(v) {
		return false
	}
	if end < len(rest) && (rest[end] == ' ' || rest[end] == '|') && orNothing.MatchString(rest[end:]) {
		return true
	}
	folded := foldName(v)
	above := ""
	if components := nameComponents(name); len(components) > 0 {
		above = components[len(components)-1]
	}
	if folded == foldName(above) {
		return true
	}
	if len(parts) > 1 {
		digits := false
		for _, part := range parts {
			digits = digits || some(part, isDigit)
		}
		if !digits || credentialWords.roots[parts[0]] || kindOfName(parts[len(parts)-1]).clearOrSecret() {
			return true
		}
	}
	return folded == foldName(name) || namesSecret(v)
}

var countWord = regexp.MustCompile(`^[0-9]+[a-z]{1,5}$`)

// labelLike reports text for a person: more than one word, and it ends like a sentence, holds a small word of a sentence or
// names the password.
func labelLike(v string) bool {
	for _, c := range v {
		if c > 0x4ff && !ruleSpace(c) {
			return true // a word in another script
		}
	}
	words := strings.FieldsFunc(v, pySpace)
	if len(words) < 2 {
		return false
	}
	for _, word := range words {
		if mixedLook(word) && !countWord.MatchString(word) {
			return false
		}
	}
	plain := true
	for _, word := range words {
		low := strings.Trim(asciiLower(word), ".,;:!?\u00bf\u00a1\"'()")
		if credentialWords.sentence[low] || credentialWords.passwordWords[low] {
			return true
		}
		plain = plain && credentialWords.plain[low]
	}
	last := words[len(words)-1]
	return plain || strings.HasSuffix(last, ".") || strings.HasSuffix(last, "?")
}

var validationRules = regexp.MustCompile(`^[a-z_]+(?::[^|]*)?(?:[|][a-z_]+(?::[^|]*)?)+$`)

// rulesLike reports a validation rule such as required|min:8.
func rulesLike(v string) bool {
	if !strings.Contains(v, "|") || !validationRules.MatchString(v) {
		return false
	}
	switch first := v[:strings.IndexAny(v, "|:")]; first {
	case "bail", "confirmed", "min", "max":
		return true
	default:
		return credentialWords.fixed[first]
	}
}

func pinValue(v string, owner bool) bool {
	v = trimEnd(strings.Trim(v, " \t"))
	return owner && len(v) >= 4 && len(v) <= 8 && every(v, isDigit)
}

var fraction = regexp.MustCompile(`^[0-9]+[.,/][0-9]+$`)

// passNumber reports a number under a "pass" name that counts something.
func passNumber(v string) bool {
	return every(v, isDigit) && len(v) < 6 || fraction.MatchString(v)
}

// hiddenInQuotes decides for a value in quotes, a JSON string under a new name and an attribute.
func hiddenInQuotes(v string, k credentialKind) bool {
	switch k.class {
	case kindPin:
		return pinValue(v, k.owner) || ambiguousValue(v, k)
	case kindSecret:
		return weakSecret(v, true)
	case kindClear:
	default:
		return ambiguousValue(v, k)
	}
	digits := every(v, isDigit)
	switch {
	case k.keyLike() && credentialWords.keyDummy[asciiLower(v)]:
	case placeholderLike(v, credentialWords.fixed, credentialWords.passwordWords) || labelLike(v) || rulesLike(v) || pathLike(v) || namesSecret(v) || !digits && dateLike(v):
	case k.last == "pwd" && folderLike(v):
	case k.last == "pass" && (passNumber(v) || !k.upper && len(strings.FieldsFunc(v, pySpace)) > 1):
	case digits && (len(v) < 3 || k.plural && k.last != "passcode"):
	default:
		return true
	}
	return false
}

// hiddenNumber decides for a JSON number under a new name. literal is its text.
func hiddenNumber(literal string, k credentialKind) bool {
	if !every(literal, isDigit) {
		return false
	}
	least := 4
	if k.last == "pass" {
		least = 6
	}
	return k.class == kindPin && pinValue(literal, k.owner) || k.class == kindClear && !k.plural && len(literal) >= least
}
