package wire

// JSON in the shared credential rule. The text is parsed with the place of every value, and each hidden value is one edit on
// it: blanks, the spelling of numbers and escapes, the order of members and repeated names stay as they were written.
import (
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf16"
	"unicode/utf8"
)

// decodedString is a JSON string without its escapes. places holds, for each byte, where its character begins in the document,
// and one more entry for the closing quote; it is nil when the string holds no escapes and begins at start.
type decodedString struct {
	text   string
	start  int
	places []int32
}

func (d decodedString) place(i int) int {
	if d.places == nil {
		return d.start + i
	}
	return int(d.places[i])
}

// decodeString reads the JSON string that begins at the quote s[i] and returns where it ends. open also accepts a string that
// the text ends in.
func decodeString(s string, i int, open bool) (d decodedString, end int, ok bool) {
	start := i + 1
	plain := start
	for plain < len(s) && s[plain] != '"' && s[plain] != '\\' {
		if s[plain] < ' ' {
			return d, 0, false
		}
		plain++
	}
	if plain == len(s) {
		return decodedString{text: s[start:], start: start}, plain, open
	}
	if s[plain] == '"' {
		return decodedString{text: s[start:plain], start: start}, plain + 1, true
	}
	longest := stringEnd(s, start-1) - start // no character is longer than its spelling
	var text strings.Builder
	text.Grow(longest)
	places := make([]int32, 0, longest+1)
	put := func(value string, at int) {
		text.WriteString(value)
		for range len(value) {
			places = append(places, int32(at))
		}
	}
	for i = start; i < len(s); {
		c := s[i]
		if c == '"' || c < ' ' {
			break
		}
		if c != '\\' {
			run := i // ASCII characters stand for themselves, one byte each
			for i < len(s) && s[i] >= ' ' && s[i] < utf8.RuneSelf && s[i] != '"' && s[i] != '\\' {
				places = append(places, int32(i))
				i++
			}
			text.WriteString(s[run:i])
			if i == run {
				_, size := utf8.DecodeRuneInString(s[i:])
				put(s[i:i+size], i)
				i += size
			}
			continue
		}
		if i+1 == len(s) {
			return d, 0, false
		}
		switch n := s[i+1]; n {
		case '"', '\\', '/':
			put(s[i+1:i+2], i)
		case 'b':
			put("\b", i)
		case 'f':
			put("\f", i)
		case 'n':
			put("\n", i)
		case 'r':
			put("\r", i)
		case 't':
			put("\t", i)
		case 'u':
			u := unicodeEscape(s[i:min(len(s), i+6)])
			if u < 0 {
				return d, 0, false
			}
			at := i
			if utf16.IsSurrogate(u) && i+12 <= len(s) {
				if pair := utf16.DecodeRune(u, unicodeEscape(s[i+6:i+12])); pair != utf8.RuneError {
					u = pair
					i += 6
				}
			}
			put(string(u), at)
			i += 6
			continue
		default:
			return d, 0, false
		}
		i += 2
	}
	d = decodedString{text: text.String(), start: start, places: append(places, int32(min(i, len(s))))}
	if i >= len(s) {
		return d, len(s), open
	}
	return d, i + 1, s[i] == '"'
}

// jsonText is text as it stands inside a JSON string.
func jsonText(text string) string {
	quoted := dump(text)
	if len(quoted) < 2 {
		return text
	}
	return quoted[1 : len(quoted)-1]
}

// documentWalk reads one JSON document and records the edits of the export rules on it. The values of the document have been
// counted when its media hints were read (indexHints); here only their characters and their depth are charged.
type documentWalk struct {
	s       string
	budget  *privacyBudget
	secrets []string
	hints   privacyHints
	edits   []sourceEdit
	muted   int                     // inside a value that is hidden whole, only the syntax is read
	names   map[string][]sourceEdit // the edits of the names already read; most documents repeat a few
}

// memberOwner says whether a user name stands beside a member, which makes "pass" and "pin" its owner's. It is read only when a
// member needs it.
type memberOwner struct {
	document  string
	at        int
	read, has bool
}

var userMember = regexp.MustCompile(`(?i)"(?:user|user_?name|login|e-?mail|uid|usr|user_?id)"[ \t\r\n]*:[ \t\r\n]*"[^" ]+"`)

func (o *memberOwner) present() bool {
	if o != nil && !o.read {
		end := o.at
		for count := 0; count < 400 && end < len(o.document); count++ {
			_, size := utf8.DecodeRuneInString(o.document[end:])
			end += size
		}
		o.read, o.has = true, userMember.MatchString(o.document[o.at:end])
	}
	return o != nil && o.has
}

// ownedKind is the kind of a new name such as pass or pin, whose value alone cannot decide.
func ownedKind(name string, owner func() bool) credentialKind {
	kind := kindOfName(name)
	if kind.last == "pass" && kind.class == kindAmbiguous && owner() {
		return ownedPass(kind, name)
	}
	if kind.class == kindPin && !kind.owner && owner() {
		return ownedPin(kind, name)
	}
	return kind
}

// documentEdits are the edits of a text that is one JSON value, or false when it is none. path is the place of the value in the
// exported attribute.
func (b *privacyBudget) documentEdits(s, path string, secrets []string, depth int, inherited mediaHint, hints privacyHints) ([]sourceEdit, bool) {
	start := 0
	for start < len(s) {
		space, size := spaceAt(s, start)
		if !space {
			break
		}
		start += size
	}
	if start == len(s) || s[start] != '{' && s[start] != '[' && s[start] != '"' {
		return nil, false
	}
	if !json.Valid([]byte(s[start:])) && !validNonFinite(s[start:]) || tooDeep(s[start:]) {
		return nil, false
	}
	d := &documentWalk{s: s, budget: b, secrets: secrets, hints: hints}
	d.value(start, path, "", depth, inherited, nil)
	if !b.published {
		d.members(start)
	}
	return d.edits, true
}

// tooDeep reports a document with values below limits.max_depth levels; it is read as text.
func tooDeep(s string) bool {
	for i, depth := 0, 0; i < len(s); i++ {
		switch s[i] {
		case '"':
			i = stringEnd(s, i) - 1
		case '{', '[':
			depth++
			if next := skipJSONSpace(s, i+1); depth > privacyRules.Limits.Depth && s[next] != ']' && s[next] != '}' {
				return true
			}
		case '}', ']':
			depth--
		}
	}
	return false
}

// validNonFinite reports JSON that also holds the bare literals NaN, Infinity and -Infinity, which Python writes and reads.
func validNonFinite(s string) bool {
	var out strings.Builder
	last := 0
	for i := 0; i < len(s); i++ {
		switch c := s[i]; {
		case c == '"':
			for i++; i < len(s) && s[i] != '"'; i++ {
				if s[i] == '\\' {
					i++
				}
			}
		case c == 'N' || c == 'I' || c == '-':
			for _, literal := range [...]string{"NaN", "Infinity", "-Infinity"} {
				if strings.HasPrefix(s[i:], literal) {
					out.WriteString(s[last:i] + "0")
					i += len(literal) - 1
					last = i + 1
					break
				}
			}
		}
	}
	return last > 0 && json.Valid([]byte(out.String()+s[last:]))
}

func (d *documentWalk) skip(i int) int { return skipJSONSpace(d.s, i) }

func (d *documentWalk) put(start, end int, text string) {
	d.edits = append(d.edits, sourceEdit{start, end, text})
}

// value reads the value at i, whose syntax is known to be right, and returns where it ends. name is the path of member names in
// this document.
func (d *documentWalk) value(i int, path, name string, depth int, inherited mediaHint, owner *memberOwner) int {
	i = d.skip(i)
	hidden := false
	if d.muted == 0 {
		if d.budget.nodes++; !d.budget.take(0, depth) {
			panic("traceai privacy structure budget")
		}
		hidden = name != "" && credentialName(path)
	}
	switch c := d.s[i]; c {
	case '"':
		decoded, end, _ := decodeString(d.s, i, false)
		if d.muted == 0 {
			d.text(decoded, i, end, path, name, hidden, depth, inherited, owner)
		}
		return end
	case '{', '[':
		if hidden {
			d.muted++
		}
		first := len(d.edits)
		end, numbers := d.container(i, path, name, depth, inherited, owner)
		if hidden {
			d.muted--
			d.edits = d.edits[:first]
			d.put(i, end, `"`+CredentialRedacted+`"`)
		} else if numbers && d.muted == 0 {
			if _, payload := mediaContext(path, inherited, d.hints); payload || d.budget.atRisk(path) && failClosedMediaPath(path) {
				d.edits = d.edits[:first]
				d.put(i, end, `"`+privacyRules.Media.Other+`"`)
			}
		}
		return end
	}
	end := i
	for end < len(d.s) && strings.IndexByte(",]} \t\r\n", d.s[end]) < 0 {
		end++
	}
	if d.muted == 0 {
		d.scalar(i, end, path, name, hidden, inherited, owner)
	}
	return end
}

// container reads an object or an array. numbers is true for an array of nothing but numbers and booleans.
func (d *documentWalk) container(i int, path, name string, depth int, inherited mediaHint, owner *memberOwner) (end int, numbers bool) {
	object := d.s[i] == '{'
	closer := byte(']')
	if object {
		closer = '}'
	}
	i = d.skip(i + 1)
	if d.s[i] == closer {
		return i + 1, false
	}
	if object {
		owner = &memberOwner{document: d.s, at: i}
	}
	numbers = !object
	for index := 0; ; index++ {
		member, rule := path, name
		if object {
			decoded, after, _ := decodeString(d.s, i, false)
			if d.muted == 0 {
				if d.budget.nodes++; !d.budget.take(len(decoded.text), depth) {
					panic("traceai privacy text budget")
				}
				d.name(decoded)
				member, rule = joinPath(path, decoded.text), joinPath(name, decoded.text)
			}
			i = d.skip(d.skip(after) + 1)
		} else {
			if d.muted == 0 {
				member = joinPath(path, strconv.Itoa(index))
			}
			numbers = numbers && strings.IndexByte("{[\"n", d.s[i]) < 0
		}
		i = d.skip(d.value(i, member, rule, depth+1, inherited, owner))
		if d.s[i] == closer {
			return i + 1, numbers
		}
		i = d.skip(i + 1)
	}
}

// name records the edits of an object name: a name is changed only where it holds a known secret, a known shape, a URL
// credential or media.
func (d *documentWalk) name(decoded decodedString) {
	edits, read := d.names[decoded.text]
	if !read {
		if edits = d.budget.nameEdits(decoded.text, d.secrets); d.names == nil {
			d.names = map[string][]sourceEdit{}
		}
		d.names[decoded.text] = edits
	}
	for _, e := range edits {
		d.put(decoded.place(e.start), decoded.place(e.end), jsonText(e.text))
	}
}

func (d *documentWalk) text(decoded decodedString, start, end int, path, name string, hidden bool, depth int, inherited mediaHint, owner *memberOwner) {
	value := decoded.text
	if hidden && value == "" {
		d.put(start, end, `"`+CredentialRedacted+`"`)
		return
	}
	if hidden || d.budget.newNameHides(value, name, owner.present) {
		d.put(start+1, end-1, CredentialRedacted)
		return
	}
	d.budget.nodes++
	for _, e := range d.budget.stringEdits(value, path, d.secrets, depth, inherited, d.hints, true) {
		d.put(decoded.place(e.start), decoded.place(e.end), jsonText(e.text))
	}
}

func (d *documentWalk) scalar(start, end int, path, name string, hidden bool, inherited mediaHint, owner *memberOwner) {
	literal := d.s[start:end]
	switch {
	case hidden:
	case literal == "null":
		return
	case !d.budget.published && isDigit(literal[0]) && newName(name) && hiddenNumber(literal, ownedKind(name, owner.present)):
	default:
		var value any = json.Number(literal)
		if literal == "true" || literal == "false" {
			value = literal == "true"
		}
		if _, payload := mediaContext(path, inherited, d.hints); (payload || d.budget.atRisk(path) && failClosedMediaPath(path)) && !scalarMetric(value, path, inherited, d.hints) {
			d.put(start, end, `"`+privacyRules.Media.Other+`"`)
		}
		return
	}
	d.put(start, end, `"`+CredentialRedacted+`"`)
}

// newNameHides decides for a string under a new name such as pass or pwd.
func (b *privacyBudget) newNameHides(value, name string, owner func() bool) bool {
	return !b.published && value != "" && value != CredentialRedacted && name != "" && maybeCredential(name) && newName(name) && kindHides(value, ownedKind(name, owner))
}

func kindHides(value string, kind credentialKind) bool {
	return kind.class != kindNone && hiddenInQuotes(value, kind)
}

// members reads the members that name a credential beside its value: {"name": "DB_PASSWORD", "value": "x"} and
// ["--password", "x"].
func (d *documentWalk) members(start int) {
	t := newRuleText(d.s)
	hide := func(from, to int) { d.put(from, to, CredentialRedacted) }
	item := func(name string, from, to int) {
		if kind := kindOfName(name); (kind.clearOrSecret() || kind.class == kindPin) && t.s[from:to] != CredentialRedacted && hiddenInQuotes(t.s[from:to], kind) {
			hide(from, to)
		}
	}
	for i := start; i < len(d.s); i++ {
		switch d.s[i] {
		case 'n', 'k':
			if !t.has("name", i) && !t.has("key", i) {
				continue
			}
			t.nameValue(i, func(name string, from, to int) {
				whole := func(int, int) { hide(from, to) }
				switch kind := kindOfName(name); kind.class {
				case kindAuth:
					newRuleText(t.s[from:to]).authorization(0, to-from, headerForm{quoted: true, header: true}, whole)
				case kindCookie:
					newRuleText(t.s[from:to]).cookie(0, to-from, whole)
				default:
					item(name, from, to)
				}
			})
		case '"', '\'':
			t.flagItem(i, item)
		case '[', '(':
			t.twoItems(i, func(name string, from, to int) {
				if mixedLook(t.s[from:to]) {
					item(name, from, to)
				}
			})
		}
	}
}

// Cut JSON --------------------------------------------------------------------------------------------------------------------

// quotedEnd is the end of the string that begins with the quote s[i], or -1. An odd run of backslashes escapes a quote.
func quotedEnd(s string, i int) int {
	for k := i + 1; ; {
		at := strings.IndexByte(s[k:], s[i])
		if at < 0 {
			return -1
		}
		k += at
		slashes := 0
		for k-1-slashes > i && s[k-1-slashes] == '\\' {
			slashes++
		}
		k++
		if slashes%2 == 0 {
			return k
		}
	}
}

// memberEnd is the end of the brackets that open at s[i], or the end of the text. round says whether round brackets count.
func memberEnd(s string, i int, round bool) int {
	for depth := 0; i < len(s); i++ {
		if !round && (s[i] == '(' || s[i] == ')') {
			continue
		}
		switch s[i] {
		case '"', '\'':
			end := quotedEnd(s, i)
			if end < 0 {
				return len(s)
			}
			i = end - 1
		case '{', '[', '(':
			depth++
		case '}', ']', ')':
			if depth--; depth == 0 {
				return i + 1
			}
		}
	}
	return len(s)
}

// memberValueEnd is the end of the value at s[i] in cut JSON or in a mapping of Python.
func memberValueEnd(s string, i int) int {
	if i >= len(s) {
		return len(s)
	}
	switch s[i] {
	case '"', '\'':
		if end := quotedEnd(s, i); end >= 0 {
			return end
		}
		return len(s)
	case '{', '[', '(':
		return memberEnd(s, i, true)
	}
	for i < len(s) && strings.IndexByte(",}] \t\r\n\v\f", s[i]) < 0 {
		i++
	}
	return i
}

func skipJSONSpace(s string, i int) int {
	for i < len(s) && jsonSpace(s[i]) {
		i++
	}
	return i
}

// memberEdits reads a text that begins like JSON and is none (cut JSON, a mapping of Python): one pass over its strings in
// quotes, and each published name loses its value.
func memberEdits(s string, put putEdit) {
	for i := 0; i < len(s); {
		if s[i] != '"' && s[i] != '\'' {
			i++
			continue
		}
		end := quotedEnd(s, i)
		if end < 0 {
			return
		}
		if colon := skipJSONSpace(s, end); colon < len(s) && s[colon] == ':' && publishedName(s[i+1:end-1]) {
			start := skipJSONSpace(s, colon+1)
			end = memberValueEnd(s, start)
			if start < len(s) && (s[start] == '{' || s[start] == '[') {
				end = max(end, memberEnd(s, start, false)) // a single round bracket in it does not end the value
			}
			put(start, end, s[i:i+1]+CredentialRedacted+s[i:i+1])
		}
		i = max(end, i+1)
	}
}

// looseMembers reads cut JSON with its escapes undone, where the quotes of the outer string are gone: "name": value anywhere.
func looseMembers(s string, hide func(start, end int)) {
	for i := 0; i < len(s); i++ {
		if s[i] != '"' {
			continue
		}
		end := i + 1
		for end < len(s) && end-i <= 4*nameWindow && strings.IndexByte("\"\\\r\n", s[end]) < 0 {
			end++
		}
		if end >= len(s) || s[end] != '"' || end == i+1 || utf8.RuneCountInString(s[i+1:end]) > nameWindow {
			continue
		}
		colon := skipJSONSpace(s, end+1)
		if colon >= len(s) || s[colon] != ':' {
			continue
		}
		start := skipJSONSpace(s, colon+1)
		if !publishedName(s[i+1 : end]) {
			i = max(i, start-1)
			continue
		}
		stop := memberValueEnd(s, start)
		if start < len(s) && s[start] == '"' {
			inner := stop
			if stop > start+1 && s[stop-1] == '"' {
				inner--
			}
			hide(start+1, max(start+1, inner))
		} else {
			hide(start, stop)
		}
		i = max(i, stop-1)
	}
}
