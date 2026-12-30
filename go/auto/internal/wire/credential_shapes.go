package wire

// The known shapes of the shared credential rule: keys that are recognized wherever they stand, under any name. Each shape is a
// hand-written reader, because a regular expression here has no look-around and the text can be a megabyte.
import (
	"regexp"
	"strings"
)

func wordByte(c byte) bool { return isAlnum(c) || c == '_' }
func keyByte(c byte) bool  { return wordByte(c) || c == '-' }

// runEnd is the end of the run of bytes in is that starts at i.
func runEnd(s string, i int, is func(byte) bool) int {
	for i < len(s) && is(s[i]) {
		i++
	}
	return i
}

// fixedKey is a prefix and a run of at least least bytes in is.
func fixedKey(s string, i int, prefix string, least int, is func(byte) bool) int {
	if !strings.HasPrefix(s[i:], prefix) {
		return -1
	}
	start := i + len(prefix)
	if end := runEnd(s, start, is); end-start >= least {
		return end
	}
	return -1
}

const (
	shapeOpenAI = iota
	shapeAWS
	shapeJWT
	shapeScheme
	shapePrivateKey
	shapeOtherPrivateKey
	shapeLiveKey
	shapeGitHub
	shapeGitHubPAT
	shapeSlack
	shapeGoogle
	shapeGitLab
	shapeModelKey
	shapeBearer
	shapeCount
)

// shapeStarts are the shapes that can begin with a byte.
var shapeStarts = func() (starts [256][]int) {
	for shape, first := range map[int]string{
		shapeOpenAI: "s", shapeAWS: "A", shapeJWT: "e", shapeScheme: "bB", shapePrivateKey: "-", shapeOtherPrivateKey: "-",
		shapeLiveKey: "spr", shapeGitHub: "g", shapeGitHubPAT: "g", shapeSlack: "x", shapeGoogle: "A", shapeGitLab: "g",
		shapeModelKey: "gxrtphfc", shapeBearer: "bB",
	} {
		for i := range len(first) {
			starts[first[i]] = append(starts[first[i]], shape)
		}
	}
	return starts
}()

// shapeAt is the end of the shape at s[i], or -1. The caller has checked that no letter, digit or underscore stands before it
// (the private key headers need no such check).
func shapeAt(s string, i, shape int) int {
	switch shape {
	case shapeOpenAI:
		return fixedKey(s, i, "sk-", 20, keyByte)
	case shapeAWS:
		if !strings.HasPrefix(s[i:], "AKIA") && !strings.HasPrefix(s[i:], "ASIA") {
			return -1
		}
		end := i + 20
		if end > len(s) || !every(s[i+4:end], func(c byte) bool { return isUpper(c) || isDigit(c) }) || end < len(s) && wordByte(s[end]) {
			return -1
		}
		return end
	case shapeJWT:
		if head := fixedKey(s, i, "eyJ", 8, keyByte); head >= 0 {
			return jwtTail(s, head)
		}
		return -1
	case shapeScheme, shapeBearer:
		return schemeShape(s, i, shape == shapeBearer)
	case shapePrivateKey, shapeOtherPrivateKey:
		return privateKeyShape(s, i, shape == shapePrivateKey)
	case shapeLiveKey:
		if len(s)-i < 28 || s[i+1] != 'k' || s[i+2] != '-' && s[i+2] != '_' {
			return -1
		}
		for _, stage := range [...]string{"live", "test", "prod"} {
			if at := i + 3 + len(stage); strings.HasPrefix(s[i+3:], stage) && (s[at] == '-' || s[at] == '_') {
				if end := runEnd(s, at+1, isAlnum); end-at > 20 {
					return end
				}
			}
		}
		return -1
	case shapeGitHub:
		if len(s)-i < 40 || s[i+1] != 'h' || s[i+3] != '_' || strings.IndexByte("pousr", s[i+2]) < 0 {
			return -1
		}
		if end := runEnd(s, i+4, isAlnum); end-i >= 40 {
			return end
		}
		return -1
	case shapeGitHubPAT:
		return fixedKey(s, i, "github_pat_", 20, wordByte)
	case shapeSlack:
		if len(s)-i < 15 || s[i+1] != 'o' || s[i+2] != 'x' || strings.IndexByte("abprs", s[i+3]) < 0 {
			return -1
		}
		return fixedKey(s, i+4, "-", 10, func(c byte) bool { return isAlnum(c) || c == '-' })
	case shapeGoogle:
		if end := fixedKey(s, i, "AIza", 35, keyByte); end >= 0 {
			return i + 39
		}
		return -1
	case shapeGitLab:
		return fixedKey(s, i, "glpat-", 20, keyByte)
	case shapeModelKey:
		return modelKeyShape(s, i)
	}
	return -1
}

// jwtTail is the end of the second and third part of a JWT whose first part ends at head, or -1.
func jwtTail(s string, head int) int {
	for range 2 {
		if head >= len(s) || s[head] != '.' {
			return -1
		}
		start := head + 1
		if head = runEnd(s, start, keyByte); head-start < 8 {
			return -1
		}
	}
	return head
}

func bearerByte(c byte) bool { return isAlnum(c) || strings.IndexByte("._~+/=-", c) >= 0 }

// schemeShape is Bearer or Basic, blanks and a value of eight or more characters (the published shape), or with bearer the
// longer alphabet of a bearer value with a digit in it.
func schemeShape(s string, i int, bearer bool) int {
	at := 0
	switch {
	case prefixASCII(s[i:], "bearer"):
		at = i + 6
	case !bearer && prefixASCII(s[i:], "basic"):
		at = i + 5
	default:
		return -1
	}
	value := at
	for value < len(s) {
		if bearer {
			if !isBlank(s[value]) {
				break
			}
			value++
			continue
		}
		space, size := spaceAt(s, value)
		if !space {
			break
		}
		value += size
	}
	if value == at {
		return -1
	}
	if bearer {
		if end := runEnd(s, value, bearerByte); end-value >= 16 && some(s[value:end], isDigit) {
			return end
		}
		return -1
	}
	if end := runEnd(s, value, func(c byte) bool { return keyByte(c) || c == '+' || c == '/' || c == '=' }); end-value >= 8 {
		return end
	}
	return -1
}

func prefixASCII(s, lowered string) bool {
	if len(s) < len(lowered) {
		return false
	}
	for i := range len(lowered) {
		c := s[i]
		if isUpper(c) {
			c += 'a' - 'A'
		}
		if c != lowered[i] {
			return false
		}
	}
	return true
}

const blankClass = `\t-\r\x{1c}-\x{20}\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}\x{feff}`

var (
	keyHeader      = regexp.MustCompile(`^-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----`)
	keyFooter      = regexp.MustCompile(`-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----`)
	otherKeyHeader = regexp.MustCompile(`^-----BEGIN [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----`)
	otherKeyBody   = regexp.MustCompile(`^[` + blankClass + `\\nr]*(?:[A-Za-z-]+: [^\r\n]*[` + blankClass + `\\nr]+)*[A-Za-z0-9+/]{16}`)
	otherKeyFooter = regexp.MustCompile(`^-----END [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----`)
)

// keyHeadWindow bounds how far after a private key header its first base64 characters are looked for.
const keyHeadWindow = 512

// privateKeyShape is a private key from its header to its END line, or to the end of the text. A header the published packages
// do not know counts only when base64 characters follow it.
func privateKeyShape(s string, i int, published bool) int {
	if !strings.HasPrefix(s[i:], "-----BEGIN ") {
		return -1
	}
	if published {
		head := keyHeader.FindString(s[i:min(len(s), i+64)])
		if head == "" {
			return -1
		}
		from := i + len(head)
		for {
			at := strings.Index(s[from:], "-----END ")
			if at < 0 {
				return len(s)
			}
			from += at
			if foot := keyFooter.FindStringIndex(s[from:min(len(s), from+64)]); foot != nil && foot[0] == 0 {
				return from + foot[1]
			}
			from += len("-----END ")
		}
	}
	head := otherKeyHeader.FindString(s[i:min(len(s), i+80)])
	if head == "" || !otherKeyBody.MatchString(s[i+len(head):min(len(s), i+len(head)+keyHeadWindow)]) {
		return -1
	}
	at := strings.Index(s[i+len(head):], "-----END ")
	if at < 0 {
		return len(s)
	}
	at += i + len(head)
	return at + len(otherKeyFooter.FindString(s[at:min(len(s), at+80)]))
}

// upperPair reports two neighbouring capitals.
func upperPair(s string) bool {
	for i := 1; i < len(s); i++ {
		if isUpper(s[i-1]) && isUpper(s[i]) {
			return true
		}
	}
	return false
}

// modelKeyShape recognizes the keys of model providers by their full length and their mix of characters.
func modelKeyShape(s string, i int) int {
	// exact is the end of a body of exactly n bytes that no other key byte follows.
	exact := func(prefix string, n int, is func(byte) bool, mix func(body string) bool) int {
		start := i + len(prefix)
		end := start + n
		if end > len(s) || !every(s[start:end], is) || end < len(s) && keyByte(s[end]) || !mix(s[start:end]) {
			return -1
		}
		return end
	}
	mixed := func(body string) bool {
		if !some(body, isUpper) || !some(body, isLower) {
			return false
		}
		for k := 2; k < len(body); k++ {
			if isLetter(body[k-2]) && isDigit(body[k-1]) && isLetter(body[k]) {
				return true
			}
		}
		return false
	}
	rest := s[i:]
	switch {
	case strings.HasPrefix(rest, "gsk_"):
		return exact("gsk_", 52, isAlnum, mixed)
	case strings.HasPrefix(rest, "xai-"):
		return exact("xai-", 80, keyByte, mixed)
	case strings.HasPrefix(rest, "r8_"):
		return exact("r8_", 37, keyByte, mixed)
	case strings.HasPrefix(rest, "tgp_v1_"):
		return exact("tgp_v1_", 43, keyByte, mixed)
	case strings.HasPrefix(rest, "pa-"):
		if i > 0 && strings.IndexByte("/.-", s[i-1]) >= 0 {
			return -1
		}
		return exact("pa-", 43, keyByte, mixed)
	case strings.HasPrefix(rest, "hf_"):
		return exact("hf_", 34, isAlnum, func(body string) bool { return upperPair(body) && some(body, isLower) })
	case strings.HasPrefix(rest, "fw_"):
		mix := func(body string) bool {
			if !some(body, isDigit) || !some(body, isLower) || !some(body, isUpper) {
				return false
			}
			for k := 1; k < len(body); k++ {
				if isDigit(body[k-1]) && isLower(body[k]) {
					return true
				}
			}
			return upperPair(body)
		}
		if end := exact("fw_", 24, isAlnum, mix); end >= 0 {
			return end
		}
		return exact("fw_", 22, isAlnum, mix)
	case strings.HasPrefix(rest, "csk-"), strings.HasPrefix(rest, "pplx-"):
		start := i + strings.IndexByte(rest, '-') + 1
		end := runEnd(s, start, isAlnum)
		if body := s[start:end]; len(body) < 48 || len(body) > 60 || end < len(s) && keyByte(s[end]) || !some(body, isLower) || !some(body, isDigit) {
			return -1
		}
		return end
	}
	return -1
}

// wholeShape reports that v is exactly one known shape.
func wholeShape(v string) bool {
	if v == "" {
		return false
	}
	for _, shape := range shapeStarts[v[0]] {
		if shapeAt(v, 0, shape) == len(v) {
			return true
		}
	}
	return false
}

// HoldsCredentialShape reports that s holds a known shape of a credential.
func HoldsCredentialShape(s string) (found bool) {
	shapeEdits(s, func(int, int) { found = true })
	return found
}

// shapeEdits are the known shapes in s, each shape read left to right without overlap.
func shapeEdits(s string, put func(start, end int)) {
	var next [shapeCount]int
	head, tail := 0, -1 // the run of key characters a JWT may start in, and where that JWT ends
	for i := range len(s) {
		shapes := shapeStarts[s[i]]
		if len(shapes) == 0 || s[i] != '-' && i > 0 && wordByte(s[i-1]) {
			continue
		}
		for _, shape := range shapes {
			if i < next[shape] || shape == shapeOtherPrivateKey && i < next[shapePrivateKey] {
				continue // inside a match already
			}
			end := -1
			if shape != shapeJWT {
				end = shapeAt(s, i, shape)
			} else if strings.HasPrefix(s[i:], "eyJ") {
				if i >= head {
					head = runEnd(s, i, keyByte) // read once for every start in the run
					tail = jwtTail(s, head)
				}
				if head-i >= 11 {
					end = tail
				}
			}
			if end >= 0 {
				put(i, end)
				next[shape] = end
			}
		}
	}
}
