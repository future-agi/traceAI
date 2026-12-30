package wire

// The names half of the shared credential rule: what kind of credential, if any, a name stands for. The word lists are the
// shared file spec/auto-instrumentation/credential-rule.json, which every SDK ships unchanged.
import (
	_ "embed"
	"encoding/json"
	"strings"
	"unicode/utf8"
)

//go:embed credential-rule.json
var credentialRuleJSON []byte

type wordSet map[string]bool

// credentialWords are the shared word lists.
var credentialWords = loadCredentialWords()

type credentialWordLists struct {
	newWords, gluedPass, clear, twoWords, variant, verbs, labels, passOwner, stores, pinOwner, notKey, notToken wordSet
	authNames, cookieNames, userNames, algorithms, fixed, nouns, plain, keyDummy, sentence, roots, commands     wordSet
	schemes, flagWords, afterWords, passwordWords                                                               wordSet
	glued                                                                                                       []string
}

func loadCredentialWords() credentialWordLists {
	var lists map[string][]string
	if err := json.Unmarshal(credentialRuleJSON, &lists); err != nil {
		panic("invalid embedded credential rule")
	}
	set := func(names ...string) wordSet {
		out := wordSet{}
		for _, name := range names {
			if len(lists[name]) == 0 {
				panic("missing list in the embedded credential rule: " + name)
			}
			for _, word := range lists[name] {
				out[word] = true
			}
		}
		return out
	}
	w := credentialWordLists{
		newWords: set("new_words"), gluedPass: set("glued_pass"), clear: set("clear_set"), twoWords: set("clear_set"),
		variant: set("variant"), verbs: set("verbs"), labels: set("labels"), passOwner: set("pass_owner"), stores: set("stores"),
		pinOwner: set("pin_owner"), notKey: set("not_key"), notToken: set("not_token"), authNames: set("auth_names"),
		cookieNames: set("cookie_names"), userNames: set("user_names"), algorithms: set("algorithms"),
		fixed: set("states", "types"), nouns: set("nouns"), plain: set("plain"), keyDummy: set("key_dummy"),
		sentence: set("sentence"), roots: set("roots"), commands: set("commands"), schemes: set("schemes"),
		flagWords: set("flag_words"), afterWords: set("after_words"), passwordWords: set("password_words"), glued: lists["glued"],
	}
	for _, one := range []string{"pwd", "password", "passwd", "passphrase", "passcode"} {
		delete(w.twoWords, one)
	}
	return w
}

// Characters are ASCII and written out: no locale, no Unicode classes.
func isLower(c byte) bool  { return c >= 'a' && c <= 'z' }
func isUpper(c byte) bool  { return c >= 'A' && c <= 'Z' }
func isLetter(c byte) bool { return isLower(c | 0x20) }
func isDigit(c byte) bool  { return c >= '0' && c <= '9' }
func isAlnum(c byte) bool  { return isLetter(c) || isDigit(c) }
func isBlank(c byte) bool  { return c == ' ' || c == '\t' }
func isNameChar(c byte) bool {
	return isAlnum(c) || c == '_' || c == '.' || c == '-' || c == '[' || c == ']'
}

// every reports that s is not empty and holds only bytes in is.
func every(s string, is func(byte) bool) bool {
	for i := range len(s) {
		if !is(s[i]) {
			return false
		}
	}
	return s != ""
}

// some reports that one byte of s is in is.
func some(s string, is func(byte) bool) bool {
	for i := range len(s) {
		if is(s[i]) {
			return true
		}
	}
	return false
}

func foldName(s string) string { return privacyRules.normalize(s) }

// nameKind is the kind of a name.
type nameKind byte

const (
	kindNone      nameKind = 0
	kindClear     nameKind = 'C' // password, client_secret, DB_PASS
	kindSecret    nameKind = 'S' // token, secret, STRIPE_KEY
	kindAmbiguous nameKind = 'A' // key, session, assignee, reset_password
	kindPin       nameKind = 'P'
	kindAuth      nameKind = 'H' // Authorization
	kindCookie    nameKind = 'K'
)

// credentialKind is what a name says about its value.
type credentialKind struct {
	class  nameKind
	last   string // the last segment of the name
	plural bool
	upper  bool // the name is written in capitals
	owner  bool // a word in the name says whose credential it is
	name   string
}

func (k credentialKind) clearOrSecret() bool { return k.class == kindClear || k.class == kindSecret }

// keyLike reports the last segments for which the documented dummy keys count.
func (k credentialKind) keyLike() bool {
	return k.last == "key" || k.last == "apikey" || k.last == "token"
}

// ownedPass is an ambiguous "pass" beside a user name: the password of that user.
func ownedPass(k credentialKind, name string) credentialKind {
	return credentialKind{class: kindClear, last: "pass", upper: k.upper, owner: true, name: name}
}
func ownedPin(k credentialKind, name string) credentialKind {
	return credentialKind{class: kindPin, last: "pin", upper: k.upper, owner: true, name: name}
}

// maybeCredential is false when no form of name can be a credential name. It allocates nothing.
func maybeCredential(name string) bool {
	var buffer [160]byte
	folded := buffer[:0]
	for i := range len(name) {
		switch c := name[i]; {
		case c == '-' || c == '_' || c == '.':
		case isUpper(c):
			folded = append(folded, c+'a'-'A')
		default:
			folded = append(folded, c)
		}
	}
	for i := 0; i+3 <= len(folded); i++ {
		switch folded[i] {
		case 'p':
			if next := string(folded[i+1 : i+3]); next == "as" || next == "wd" || next == "in" {
				return true
			}
		case 't', 's', 'k', 'a', 'c':
			for _, pattern := range privacyRules.Credentials.Patterns {
				if len(folded)-i >= len(pattern.Contains) && string(folded[i:i+len(pattern.Contains)]) == pattern.Contains {
					return true
				}
			}
		}
	}
	return false
}

// publishedName is the name rule of the published packages: a catalog pattern in one component of the name, or in the folded
// whole name when no component is excluded. A value under such a name is always hidden in structured data.
func publishedName(name string) bool {
	p := privacyRules
	if !p.pattern(p.normalize(name)) {
		return false
	}
	excluded := false
	for _, part := range pathParts(name) {
		if numericPart(part) {
			continue
		}
		folded := p.normalize(part)
		if p.excluded(folded) {
			excluded = true
		} else if p.pattern(folded) {
			return true
		}
	}
	return !excluded && !p.excluded(p.normalize(name))
}

// newName reports a name with a segment such as pass, pwd or pin. The value under it is hidden only when it looks like one.
func newName(name string) bool {
	for _, part := range pathParts(name) {
		if numericPart(part) || privacyRules.excluded(privacyRules.normalize(part)) {
			continue
		}
		for _, segment := range nameSegments(part) {
			if credentialWords.newWords[segment] || credentialWords.gluedPass[segment] || credentialWords.newWords[segment[:len(segment)-1]] {
				return true
			}
		}
	}
	return false
}

// nameSegments splits a name at every character that is no letter or digit and before a capital after a small letter, in
// lower case.
func nameSegments(name string) []string {
	var out []string
	start := -1
	for i := 0; i <= len(name); i++ {
		word := i < len(name) && isAlnum(name[i])
		if start >= 0 && (!word || isUpper(name[i]) && isLower(name[i-1])) {
			out = append(out, asciiLower(name[start:i]))
			start = -1
		}
		if word && start < 0 {
			start = i
		}
	}
	return out
}

func nameComponents(name string) []string {
	var out []string
	for _, part := range pathParts(name) {
		if !numericPart(part) {
			out = append(out, part)
		}
	}
	return out
}

func hasSegment(parts []string, set wordSet) bool {
	for _, part := range parts {
		for _, segment := range nameSegments(part) {
			if set[segment] {
				return true
			}
		}
	}
	return false
}

func allIn(words []string, set wordSet) bool {
	for _, word := range words {
		if !set[word] {
			return false
		}
	}
	return true
}

// versionSegment is v1 to v99.
func versionSegment(s string) bool {
	return (len(s) == 2 || len(s) == 3) && s[0] == 'v' && every(s[1:], isDigit)
}

// kindOfName reads a name. Only its last component decides, and an ending such as _PROD is dropped.
func kindOfName(name string) credentialKind {
	name = strings.TrimLeft(name, "-")
	if strings.HasPrefix(name, "D") && strings.Contains(name, ".") {
		name = name[1:] // java -Ddb.password=x
	}
	name = strings.Trim(name, ".[]-_")
	if utf8.RuneCountInString(name) < 2 || !maybeCredential(name) || !publishedName(name) && !newName(name) {
		return credentialKind{}
	}
	w := &credentialWords
	switch folded := foldName(name); {
	case w.authNames[folded]:
		return credentialKind{class: kindAuth, name: name}
	case w.cookieNames[folded]:
		return credentialKind{class: kindCookie, name: name}
	}
	parts := nameComponents(name)
	part := name
	if len(parts) > 0 {
		part = parts[len(parts)-1]
	}
	segments := nameSegments(part)
	if len(segments) == 0 {
		return credentialKind{}
	}
	if len(parts) > 1 && allIn(segments, w.variant) {
		segments = append(nameSegments(parts[len(parts)-2]), segments...) // pwd.old
	}
	kind := credentialKind{class: kindAmbiguous, last: segments[len(segments)-1], upper: !some(part, isLower) && some(part, isUpper), name: name}
	if w.verbs[segments[0]] || hasSegment(parts, w.labels) {
		return kind
	}
	for n := len(segments); n > 1; n = len(segments) {
		if last := segments[n-1]; !numericPart(last) && !w.variant[last] && !versionSegment(last) {
			break
		}
		segments = segments[:n-1]
	}
	for i := 1; i < len(segments); i++ {
		if segments[i] == "for" {
			segments = segments[:i]
			break
		}
	}
	last := segments[len(segments)-1]
	kind.plural = len(last) > 3 && strings.HasSuffix(last, "s") && !strings.HasSuffix(last, "ss")
	if kind.plural {
		last = last[:len(last)-1] // api_keys, passwords
	}
	if trimmed := strings.TrimRight(last, "0123456789"); trimmed != "" {
		last = trimmed
	}
	segments = append(append([]string(nil), segments[:len(segments)-1]...), last)
	before := ""
	if len(segments) > 1 {
		before = segments[len(segments)-2]
	}
	kind.last = last
	return kind.classify(segments, parts, before, strings.Contains(part, "-"))
}

// classify decides the class of a name from its segments, after the endings are dropped.
func (k credentialKind) classify(segments, parts []string, before string, dashed bool) credentialKind {
	w := &credentialWords
	last := k.last
	if last == "publickey" || last == "key" && before == "public" {
		return credentialKind{}
	}
	if segments[0] == "pin" || segments[0] == "ping" {
		for _, segment := range segments {
			if segment == "sha" {
				return credentialKind{} // a certificate pin
			}
		}
	}
	is := func(class nameKind, owner bool) credentialKind {
		k.class, k.owner = class, owner
		return k
	}
	joined := ""
	for n := 1; n <= 3 && n <= len(segments); n++ {
		joined = segments[len(segments)-n] + joined
		if w.clear[joined] {
			return is(kindClear, false)
		}
	}
	for _, glued := range w.glued {
		if rest, ok := strings.CutSuffix(last, glued); ok && !w.verbs[rest] {
			return is(kindClear, false)
		}
	}
	switch {
	case w.gluedPass[last]:
		k.last, k.plural = "pass", false
		return is(kindClear, true)
	case last == "pass":
		owner := before != "" && (w.passOwner[before] || k.upper)
		for _, part := range parts[:max(len(parts)-1, 0)] {
			owner = owner || w.stores[foldName(part)]
		}
		if owner {
			return is(kindClear, true)
		}
		return is(kindAmbiguous, false)
	case last == "pin":
		owner := w.pinOwner[before]
		if !owner && len(parts) > 1 {
			if above := nameSegments(parts[len(parts)-2]); len(above) > 0 {
				owner = w.pinOwner[above[len(above)-1]]
			}
		}
		return is(kindPin, owner)
	case (last == "token" || last == "secret" || last == "auth") && !k.plural && !w.notToken[before] && !w.notToken[segments[0]]:
		return is(kindSecret, before != "")
	case last == "key" && before != "" && !w.notKey[before] && !k.plural && (k.upper || dashed):
		return is(kindSecret, true)
	case (last == "session" || last == "signature") && dashed && before != "":
		return is(kindSecret, true)
	case before == "" && (last == "credential" || last == "sid" || last == "jsessionid" || last == "phpsessid"):
		return is(kindSecret, false)
	}
	return is(kindAmbiguous, w.notKey[before])
}
