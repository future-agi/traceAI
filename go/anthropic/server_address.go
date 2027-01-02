package traceaianthropic

import (
	"net/url"
	"regexp"
	"strings"
	"unicode/utf8"
)

// The address of an MCP server as it is recorded, by the same rule as in the
// TypeScript and Python packages: the host, an ordinary path, versions, dates
// and UUIDs stay; user name and password, the values of the query and the parts
// of the path that look like a key are replaced.
var (
	// Scheme, host with the user part, path, query, fragment.
	addressPattern = regexp.MustCompile(`(?is)^((?:[a-z][a-z0-9+.-]*:)?[/\\]*)([^/\\?#]*)([^?#]*)(\?[^#]*)?(#.*)?$`)
	addressPart    = regexp.MustCompile(`[^/\\]+`)
	uuidPattern    = regexp.MustCompile(`(?i)^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$`)
	keyShape       = regexp.MustCompile(`\bsk-[A-Za-z0-9_-]{20,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|` +
		`\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|(?i:\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_=-]{8,})`)
	separators = regexp.MustCompile(`[^A-Za-z0-9]+`)
	// Numbers, versions and the parts of a date with a time say nothing either way.
	numberOrDate = regexp.MustCompile(`(?i)^(?:v?[0-9]*|[0-9]{2,8}T[0-9]{2,6}Z?|[0-9]{2,6}Z)$`)
	plainWord    = regexp.MustCompile(`^[A-Z]?[a-z]{2,}$`)
	// Four letters or more in front of the digits, see readableName.
	wordWithDigits = regexp.MustCompile(`^[A-Z]?[a-z]+(?:[A-Z][a-z]+)*[0-9]{0,8}$`)
	fourLetters    = regexp.MustCompile(`^[A-Za-z]{4}`)
	noWord         = regexp.MustCompile(`(?i)[bcdfghjklmnpqrstvwxz]{5}`)
	abbreviation   = regexp.MustCompile(`^[A-Z]{1,8}$`)
)

// redactAddress returns the address with only what can be a credential replaced.
func redactAddress(address string) string {
	m := addressPattern.FindStringSubmatch(address)
	if m == nil {
		return redactedValue
	}
	scheme, authority, path, query, fragment := m[1], m[2], m[3], m[4], m[5]
	host, user := authority[strings.LastIndexByte(authority, '@')+1:], ""
	if host != authority {
		user = redactedValue + "@"
	}
	if n := len(strings.TrimRight(scheme, `/\`)); len(scheme)-n < 2 {
		// No host: localhost:3000/mcp, or a path alone.
		host = redactParts(host)
	}
	return scheme + user + host + redactParts(path) + redactPairs(query) + redactPairs(fragment)
}

func redactParts(path string) string {
	return addressPart.ReplaceAllStringFunc(path, func(part string) string {
		if looksLikeKey(part) {
			return redactedValue
		}
		return part
	})
}

// redactPairs replaces the values of a query or a fragment, whose first
// character is the ? or #. Names and empty values stay.
func redactPairs(query string) string {
	if query == "" {
		return ""
	}
	pairs := strings.Split(query[1:], "&")
	for i, pair := range pairs {
		name, value, hasValue := strings.Cut(pair, "=")
		if looksLikeKey(name) {
			name = redactedValue
		}
		if hasValue {
			name += "="
		}
		if strings.Trim(value, "=") != "" {
			name += redactedValue
		}
		pairs[i] = name
	}
	return query[:1] + strings.Join(pairs, "&")
}

// looksLikeKey reports whether a part of an address has a known shape, or 16 or
// more characters with a letter, a digit and 8 different characters that are no
// name and no UUID.
func looksLikeKey(part string) bool {
	text := part
	if decoded, err := url.PathUnescape(part); err == nil && utf8.ValidString(decoded) {
		text = decoded
	}
	if text == redactedValue {
		return false
	}
	if keyShape.MatchString(text) {
		return true
	}
	letter, digit, different := false, false, map[rune]bool{}
	for _, r := range text {
		letter = letter || r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z'
		digit = digit || r >= '0' && r <= '9'
		different[r] = true
	}
	return letter && digit && len(different) >= 8 && utf8.RuneCountInString(text) >= 16 &&
		!uuidPattern.MatchString(text) && !readableName(text)
}

// readableName reports whether a text is a name of words, numbers, dates and
// versions, such as my-company-mcp-server-v2, and not a random text with
// separators in it.
func readableName(text string) bool {
	words, other := 0, 0
	for _, piece := range separators.Split(text, -1) {
		switch {
		case numberOrDate.MatchString(piece):
		case (plainWord.MatchString(piece) || wordWithDigits.MatchString(piece) && fourLetters.MatchString(piece)) && !noWord.MatchString(piece):
			words += len(piece)
		case abbreviation.MatchString(piece):
			if other == 0 {
				other = 1
			}
		case len(piece) >= 8:
			return false
		default:
			other += len(piece)
		}
	}
	return words > other || other == 0
}
