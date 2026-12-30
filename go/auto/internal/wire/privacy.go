package wire

import (
	"encoding/json"
	"net/http"
	"strings"
)

const CredentialRedacted = "<redacted>"

// HeaderCredentialValues also serves native httptrace callbacks, which see the
// actual headers after auth RoundTrippers have cloned/modified a request. A
// value under a name such as pass is learned only when it looks like a
// credential: {"pass": "The answer is right."} must not hide that sentence
// everywhere after it.
func HeaderCredentialValues(name string, values []string) []string {
	if !CredentialAttributeKey(name) {
		return nil
	}
	certain := len(pathParts(name)) > privacyRules.Limits.Depth || publishedName(name)
	var secrets []string
	for _, value := range values {
		value = strings.TrimSpace(value)
		if !certain && !kindHides(value, kindOfName(name)) {
			continue
		}
		secrets = append(secrets, value)
		if strings.HasSuffix(privacyLeaf(name), "authorization") {
			if fields := strings.Fields(value); len(fields) > 1 {
				_, token, _ := strings.Cut(value, fields[0])
				secrets = append(secrets, strings.TrimSpace(token))
			}
		}
	}
	return secrets
}

// CredentialValues collects only values for scrubbing, never for export. Header
// names are compared without relying on a caller having canonicalized its map.
func CredentialValues(h http.Header, rawURL string) []string {
	var secrets []string
	for k, values := range h {
		secrets = append(secrets, HeaderCredentialValues(k, values)...)
	}
	return append(secrets, querySecrets(rawURL)...)
}

type privacyBudget struct {
	nodes, bytes int
	mask         func(string) string
	registered   []string // the values that mask replaces
	// published reads by the rules of the published packages alone (see
	// partialPrivacy).
	published bool
	// ruleOnly reads by the shared credential rule alone, without media, known
	// secrets and partialPrivacy: the shared examples state its results.
	ruleOnly bool
	// siblings are the members of the object being walked: a user name among
	// them says whose "pass" or "pin" stands beside it.
	siblings map[string]any
	// degraded is the fail-closed media mode (see PrivacyValueFailClosed): a
	// limit or fallback may have separated MIME/type context from its payload.
	degraded bool
	risk     MediaRisk
	// cutText follows a possibly-truncated string into decoded JSON tokens and
	// URL query values; their shorter lengths cannot disprove the original cut.
	cutText bool
}

func newPrivacyBudget() *privacyBudget {
	return &privacyBudget{nodes: privacyRules.Limits.Nodes, bytes: privacyRules.Limits.Text}
}

func (b *privacyBudget) take(bytes, depth int) bool {
	b.nodes--
	b.bytes -= bytes
	return b.nodes >= 0 && b.bytes >= 0 && depth <= privacyRules.Limits.Depth
}

// PrivacyAttributeString also handles values whose structural key is provided
// separately by OpenTelemetry rather than inside a serialized JSON object.
func PrivacyAttributeString(key, value string, secrets []string) string {
	return PrivacyValue(value, key, nil, secrets).(string)
}
func PrivacyAttributeStringWithMasker(key, value string, mask func(string) string, registered ...string) string {
	return PrivacyValueWithMasker(value, key, nil, mask, registered...).(string)
}

// PrivacyString is shared by core attributes, status descriptions and OTel
// context attributes. Untouched JSON retains its original whitespace.
func PrivacyString(s string, secrets []string) string {
	return PrivacyValue(s, "", nil, secrets).(string)
}

func jsonSpace(c byte) bool { return c == ' ' || c == '\t' || c == '\r' || c == '\n' }
func stringEnd(s string, start int) int {
	for i := start + 1; i < len(s); i++ {
		if s[i] == '\\' {
			i++
		} else if s[i] == '"' {
			return i + 1
		}
	}
	return len(s)
}
func partialValueEnd(s string, start int) int {
	if start == len(s) {
		return start
	}
	if s[start] == '"' {
		return stringEnd(s, start)
	}
	depth := 0
	for i := start; i < len(s); i++ {
		switch s[i] {
		case '"':
			i = stringEnd(s, i) - 1
		case '{', '[':
			depth++
		case '}', ']':
			if depth == 0 {
				return i
			}
			depth--
			if depth == 0 {
				return i + 1
			}
		case ',':
			if depth == 0 {
				return i
			}
		default:
			if depth == 0 && jsonSpace(s[i]) {
				return i
			}
		}
	}
	return len(s)
}

// privacyStringToken decodes a complete or unterminated JSON string. For a
// known cut, an unfinished trailing escape carries no complete character: drop
// that escape only for recognition, rather than losing the whole decoded URL.
func privacyStringToken(raw string, cut bool) (token string, ok bool) {
	if json.Unmarshal([]byte(raw), &token) == nil || json.Unmarshal([]byte(raw+`"`), &token) == nil {
		return token, true
	}
	if cut {
		if at := strings.LastIndexByte(raw, '\\'); at >= 0 {
			tail := raw[at+1:]
			incomplete := tail == ""
			if len(tail) > 0 && len(tail) < 5 && tail[0] == 'u' {
				incomplete = true
				for i := 1; i < len(tail); i++ {
					incomplete = incomplete && hexDigit(tail[i]) >= 0
				}
			}
			if incomplete && json.Unmarshal([]byte(raw[:at]+`"`), &token) == nil {
				return token, true
			}
		}
	}
	return "", false
}

// partialPrivacy reads "name": value in any text, also where the text around it
// is no JSON: the value of a published credential name is hidden whatever it
// is, and every other string in double quotes is decoded and read on its own.
// The shared rule alone would show weak values under ambiguous names there
// (result: {"token": "word"}), which this package has always hidden.
func partialPrivacy(s string, secrets []string, budget *privacyBudget, depth int) (edits []sourceEdit) {
	outer := budget.published
	budget.published = true
	defer func() { budget.published = outer }()
	for i := strings.IndexByte(s, '"'); i >= 0 && i < len(s); i++ {
		if s[i] != '"' {
			next := strings.IndexByte(s[i:], '"')
			if next < 0 {
				break
			}
			i += next
		}
		end := stringEnd(s, i)
		key := ""
		start, stop := i, end
		if colon := skipJSONSpace(s, end); colon < len(s) && s[colon] == ':' {
			if name, _, complete := decodeString(s[:end], i, false); complete {
				key = name.text
				start = skipJSONSpace(s, colon+1)
				if len(pathParts(key)) > privacyRules.Limits.Depth || publishedName(key) {
					stop = partialValueEnd(s, start)
					if value := s[start:stop]; value != "" && value != CredentialRedacted && value != `"`+CredentialRedacted+`"` {
						edits = append(edits, sourceEdit{start, stop, `"` + CredentialRedacted + `"`})
					}
					i = max(stop, end) - 1
					continue
				}
				if start == len(s) || s[start] != '"' {
					i = end - 1
					continue
				}
				stop = stringEnd(s, start)
			}
		}
		token, ok := quotedToken(s[:stop], start, budget.cutText)
		if !ok {
			break
		}
		pathBudget(key)
		budget.nodes++ // a string inside a text is no node of the value; its characters are charged
		for _, e := range budget.stringEdits(token.text, key, secrets, depth+1, mediaHint{}, nil, true) {
			if e.start == 0 && e.end == len(token.text) {
				// A string that is replaced whole is closed, also where the text ends in it.
				edits = append(edits, sourceEdit{start, stop, `"` + jsonText(e.text) + `"`})
				break
			}
			edits = append(edits, sourceEdit{token.place(e.start), token.place(e.end), jsonText(e.text)})
		}
		i = stop - 1
	}
	return edits
}

// quotedToken decodes the string that begins at start, complete or open. See
// privacyStringToken for a text that a length limit has cut.
func quotedToken(s string, start int, cut bool) (decodedString, bool) {
	if token, _, ok := decodeString(s, start, true); ok {
		return token, true
	}
	if at := strings.LastIndexByte(s[start:], '\\'); cut && at >= 0 {
		if _, ok := privacyStringToken(s[start:], true); ok {
			token, _, ok := decodeString(s[:start+at], start, true)
			return token, ok
		}
	}
	return decodedString{}, false
}

// Only walk already-parsed JSON/native form values. Credential ancestry is kept
// through objects/arrays. Never decode JSON in an opaque string for harvesting,
// stringify arbitrary values, or buffer a body solely for discovery.
func observeCredentials(value any, key string, observe func(string), budget *privacyBudget, depth int) {
	if observe == nil || !budget.take(0, depth) {
		return
	}
	switch value := value.(type) {
	case string:
		for _, secret := range HeaderCredentialValues(key, []string{value}) {
			observe(secret)
		}
	case map[string]any:
		for name, value := range value {
			observeCredentials(value, joinPath(key, name), observe, budget, depth+1)
		}
	case []any:
		for _, value := range value {
			observeCredentials(value, key, observe, budget, depth+1)
		}
	}
}

func scrubResult(r *Result, req Request) {
	var secrets []string
	if req.ObserveSecret == nil {
		secrets = append(append([]string(nil), req.Secrets...), CredentialValues(req.Header, req.URL)...)
	}
	// Structural scrubbing is best-effort upstream of S1. Exhausting the catalog
	// budget must discard content, not unwind into Build's nil-result guard and
	// erase the entire request (raw/decoded/flattened copies share this budget).
	defer func() {
		if recover() != nil {
			r.Name = "traceai span"
			r.Description = ""
			r.Attributes = privacyResultFallback(r.Attributes, secrets)
		}
	}()
	// Value masking for agent exports waits until S1; structural privacy applies
	// here too, without replacing a known prefix of a later-discovered secret.
	r.Name = PrivacyString(r.Name, secrets)
	r.Description = PrivacyString(r.Description, secrets)
	clean := PrivacyValue(r.Attributes, "", nil, secrets).(map[string]any)
	for key, value := range clean {
		if original, ok := r.Attributes[key].([]string); ok {
			if values, ok := value.([]any); ok {
				stringsOut := make([]string, len(original))
				for i, item := range values {
					stringsOut[i], _ = item.(string)
				}
				value = stringsOut
			}
		}
		clean[key] = value
	}
	r.Attributes = clean
}

// Keep generated protocol identity, outcome, usage and degradation metadata, but
// no request/response content or opaque parameter blobs. Even these fields pass
// the catalog: a malformed/oversize identity falls back to fixed provenance only.
func privacyResultFallback(attrs map[string]any, secrets []string) (out map[string]any) {
	out = map[string]any{"traceai.capture.layer": "wire", "traceai.wire.privacy_degraded": true}
	defer func() {
		if recover() != nil {
			out = map[string]any{"traceai.capture.layer": "wire", "traceai.wire.privacy_degraded": true}
		}
	}()
	retained := map[string]any{}
	for key, value := range attrs {
		switch key {
		case "gen_ai.span.kind", "gen_ai.operation.name", "gen_ai.provider.name", "traceai.wire.endpoint", "server.address", "server.port", "http.request.method", "http.response.status_code", "error.type":
			retained[key] = value
		default:
			if strings.HasPrefix(key, "gen_ai.usage.") || strings.HasPrefix(key, "traceai.") {
				switch value.(type) {
				case bool, int, int64, float64:
					retained[key] = value
				}
			}
		}
	}
	clean := PrivacyValue(retained, "", nil, secrets).(map[string]any)
	for key, value := range clean {
		out[key] = value
	}
	return out
}
