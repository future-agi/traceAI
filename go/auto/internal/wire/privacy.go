package wire

import (
	"encoding/json"
	"net/http"
	"strings"
)

const CredentialRedacted = "<redacted>"

// HeaderCredentialValues also serves native httptrace callbacks, which see the
// actual headers after auth RoundTrippers have cloned/modified a request.
func HeaderCredentialValues(name string, values []string) []string {
	if !CredentialAttributeKey(name) {
		return nil
	}
	var secrets []string
	for _, value := range values {
		value = strings.TrimSpace(value)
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
	emitNodes    int // separate traversal of the already-walked final tree
	takeEmitText func(int) bool
	mask         func(string) string
	registered   *KnownValues // the values of mask, for mapping an already-masked piece
	// degraded is the fail-closed media mode (see PrivacyValueFailClosed): a
	// limit or fallback may have separated MIME/type context from its payload.
	degraded bool
	risk     MediaRisk
	// cutText follows a possibly-truncated string into decoded JSON tokens and
	// URL query values; their shorter lengths cannot disprove the original cut.
	cutText bool
	// pairs applies the text rule to this one walk or emission (see PrivacyPairRuleValue).
	pairs bool
}

// pairRule reports that this walk reads credential pairs in its texts.
func (b *privacyBudget) pairRule() bool { return b.pairs || textRule.Load() }

// shapeRules are the readings of the value shapes this walk applies, in order (see shapeRuns): the one of the switch, and before
// it the text rule's own when only this walk follows that rule.
func (b *privacyBudget) shapeRules() []bool {
	if b.pairs && !textRule.Load() {
		return []bool{true, false}
	}
	return []bool{textRule.Load()}
}

func newPrivacyBudget() *privacyBudget {
	return &privacyBudget{nodes: privacyRules.Limits.Nodes, bytes: privacyRules.Limits.Text}
}
func (b *privacyBudget) text(value string, secrets []string, framed, structured bool) string {
	// Registered secrets are masked whole with the listed known secrets, before
	// the value shapes and the pair rule can split them around punctuation.
	value = privacyText(value, secrets, framed, structured, b.cutText, b, true)
	if b.cutText {
		value = truncatedPrivacyText(value)
	}
	return value
}

func (b *privacyBudget) take(bytes, depth int) bool {
	b.nodes--
	b.bytes -= bytes
	return b.nodes >= 0 && b.bytes >= 0 && depth <= privacyRules.Limits.Depth
}

// PrivacyAttributeString also handles values whose structural key is provided
// separately by OpenTelemetry rather than inside a serialized JSON object.
func PrivacyAttributeString(key, value string, secrets []string) (out string) {
	defer func() {
		if recover() != nil {
			out = CredentialRedacted
		}
	}()
	return privacyAttributeString(key, value, secrets)
}
func privacyAttributeString(key, value string, secrets []string) string {
	return privacyValue(value, key, nil, secrets).(string)
}
func PrivacyAttributeStringWithMasker(key, value string, mask func(string) string, registered ...string) (out string) {
	defer func() {
		if recover() != nil {
			out = CredentialRedacted
		}
	}()
	return privacyAttributeStringWithMasker(key, value, mask, registered...)
}
func privacyAttributeStringWithMasker(key, value string, mask func(string) string, registered ...string) string {
	return privacyValueWithMasker(value, key, nil, mask, registered...).(string)
}

// PrivacyPairRuleValue is PrivacyValueWithMasker, or with risk PrivacyValueFailClosed, for a value whose texts always follow the
// credential pair rule with the vocabulary words (see KnownValues.PairRuleValue).
func PrivacyPairRuleValue(value any, path string, siblings map[string]any, mask func(string) string, risk *MediaRisk, registered ...string) (out any) {
	defer func() {
		if recover() != nil {
			out = CredentialRedacted
		}
	}()
	return IndexKnownValues(registered).PairRuleValue(value, path, siblings, mask, risk)
}

// PrivacyPairRuleString is PrivacyPairRuleValue and the final emission of one text.
func PrivacyPairRuleString(key, value string, mask func(string) string, risk *MediaRisk, registered ...string) (out string) {
	defer func() {
		if recover() != nil {
			out = CredentialRedacted
		}
	}()
	return IndexKnownValues(registered).PairRuleString(key, value, mask, risk)
}

// PrivacyString is shared by core attributes, status descriptions and OTel
// context attributes. Untouched JSON retains its original whitespace.
func PrivacyString(s string, secrets []string) (out string) {
	defer func() {
		if recover() != nil {
			out = CredentialRedacted
		}
	}()
	return privacyString(s, secrets)
}
func privacyString(s string, secrets []string) string {
	return privacyValue(s, "", nil, secrets).(string)
}

// Unguarded runs the same filters as the exported entry points without their
// recover, for callers in this module. Where a caller has a fallback of its
// own, that fallback decides what the span keeps.
var Unguarded = struct {
	PrivacyString                    func(s string, secrets []string) string
	PrivacyAttributeStringWithMasker func(key, value string, mask func(string) string, registered ...string) string
	PrivacyValueWithMasker           func(value any, path string, siblings map[string]any, mask func(string) string, registered ...string) any
	PrivacyValueFailClosed           func(value any, path string, siblings map[string]any, mask func(string) string, risk MediaRisk, registered ...string) any
}{privacyString, privacyAttributeStringWithMasker, privacyValueWithMasker, privacyValueFailClosed}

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

func partialPrivacy(s string, secrets []string, budget *privacyBudget, depth int) string {
	registered := budget.registered
	if registered == nil {
		registered = IndexKnownValues(orderedSecrets(secrets))
	}
	var writes []sourceEdit
	for i := 0; i < len(s); i++ {
		if s[i] != '"' {
			continue
		}
		end := stringEnd(s, i)
		var token string
		complete := json.Unmarshal([]byte(s[i:end]), &token) == nil
		colon := end
		for colon < len(s) && jsonSpace(s[colon]) {
			colon++
		}
		key := ""
		start, stop := i, end
		if complete && colon < len(s) && s[colon] == ':' {
			key = token
			start = colon + 1
			for start < len(s) && jsonSpace(s[start]) {
				start++
			}
			if len(pathParts(key)) > privacyRules.Limits.Depth || credentialNameRule(key, budget.pairRule()) {
				if !budget.pairRule() {
					stop = partialValueEnd(s, start)
					writes = append(writes, sourceEdit{start, stop, dump(CredentialRedacted)})
					i = stop - 1
					continue
				}
				// The pair rule reads a credential member's value to its end by
				// the quoted-name ruling, over the whole text. It does not decode the
				// escapes of a name, so the value of a member whose name is written
				// with an escape is replaced here, whatever the pair rule did.
				nameEscaped := strings.Contains(s[i:end], "\\")
				i = end - 1
				if nameEscaped {
					if stop := partialValueEnd(s, start); stop > start {
						if value := s[start:stop]; value != CredentialRedacted && value != dump(CredentialRedacted) {
							written := CredentialRedacted
							if value[0] == '"' {
								written = dump(CredentialRedacted)
							}
							writes = append(writes, sourceEdit{start, stop, written})
							i = stop - 1
						}
					}
				}
				continue
			}
			if start == len(s) || s[start] != '"' {
				i = end - 1
				continue
			}
			stop = stringEnd(s, start)
		}
		raw := s[start:stop]
		var ok bool
		if token, ok = privacyStringToken(raw, budget.cutText); !ok {
			break
		}
		if scrubbed := privacyWalk(token, key, secrets, budget, depth+1, mediaHint{}, nil, true).(string); scrubbed != token {
			written := dump(scrubbed)
			// The piece walker already hides some escaped secrets/URLs. Keep
			// its privacy floor, but don't re-encode the whole piece just to
			// replace userinfo (or manufacture a quote on an open piece).
			if strings.Contains(raw, `\`) {
				edits := budget.spellingEdits(raw, registered)
				if len(edits) > 0 {
					mapped := applySourceEdits(raw, edits)
					if decoded, ok := privacyStringToken(mapped, budget.cutText); ok && decoded == scrubbed {
						written = mapped
					}
				}
			}
			writes = append(writes, sourceEdit{start, stop, written})
		}
		i = stop - 1
	}
	if !budget.pairRule() {
		writes = budget.wholeSecrets(s, writes, registered)
	}
	return applySourceEdits(s, writes)
}

// wholeSecrets widens each write on s that holds only a part of a registered secret, in its raw or an escaped spelling, to the
// whole secret.
func (b *privacyBudget) wholeSecrets(s string, writes []sourceEdit, registered *KnownValues) []sourceEdit {
	if len(writes) == 0 || registered.empty() {
		return writes
	}
	var view *spellingView
	if strings.Contains(s, `\`) {
		b.chargeSpellings(len(s))
		v := newSpellingView(s)
		view = &v
	}
	var cut []sourceEdit
	k := 0
	for _, run := range secretOccurrences(s, registered, view) {
		for k < len(writes) && writes[k].end <= run.start {
			k++
		}
		for _, w := range writes[k:] {
			if w.start >= run.end {
				break
			}
			// A write that leaves its part of the secret as it is needs nothing: the text around it is read next, with the
			// whole secret in it.
			before, after := run.start < w.start, w.end < run.end
			if before && !strings.HasPrefix(w.text, s[w.start:min(w.end, run.end)]) || after && !strings.HasSuffix(w.text, s[max(w.start, run.start):w.end]) {
				cut = append(cut, sourceEdit{run.start, run.end, dump(CredentialRedacted)})
				break
			}
		}
	}
	return mergeSourceEdits(writes, cut)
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
	r.Name = privacyString(r.Name, secrets)
	r.Description = privacyString(r.Description, secrets)
	clean := privacyValue(r.Attributes, "", nil, secrets).(map[string]any)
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
	clean := privacyValue(retained, "", nil, secrets).(map[string]any)
	for key, value := range clean {
		out[key] = value
	}
	return out
}
