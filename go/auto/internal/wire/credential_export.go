package wire

// One exported string: media, known secrets, the shared credential rule and the member step of the published packages each
// record edits on the original text, and the text is written once.
import (
	"sort"
	"strings"
	"unicode/utf8"
)

// stringEdits are the edits of one exported string at path, sorted and disjoint. A budget that runs out raises a panic, as in the
// rest of the walk.
func (b *privacyBudget) stringEdits(x, path string, secrets []string, depth int, inherited mediaHint, hints privacyHints, framed bool) []sourceEdit {
	if !b.take(len(x), depth) {
		panic("traceai privacy text budget")
	}
	// Preserve the cut before JSON/credential rewriting changes its length.
	// Descendant tokens inherit it, but unrelated sibling values do not.
	previousCut := b.cutText
	b.cutText = previousCut || b.degraded && b.risk.Truncated != nil && b.risk.Truncated(x)
	defer func() { b.cutText = previousCut }()
	whole := func(text string) []sourceEdit { return []sourceEdit{{0, len(x), text}} }
	if replacement, ok := mediaString(x, path, inherited, hints, framed); ok && !b.ruleOnly {
		return whole(replacement)
	}
	if b.failClosedString(x, path, b.cutText) {
		return whole(failClosedReplacement(x))
	}
	if x == "" || x == CredentialRedacted {
		return nil
	}
	context, _ := mediaContext(path, inherited, hints)
	edits, document := b.documentEdits(x, path, secrets, depth+1, context, hints)
	if !document {
		edits = b.proseEdits(x, secrets, depth, framed)
	}
	edits = joinEdits(append(edits, b.secretEdits(x, secrets)...))
	unlisted := b.mask != nil && b.registered == nil
	if !unlisted && !b.degraded {
		return edits
	}
	// A masker without its list of values, and the fail-closed media mode, read the finished text.
	text := applySourceEdits(x, edits)
	if unlisted {
		masked := maskText(text, b.mask)
		if masked == text && !b.degraded {
			return edits
		}
		text = masked
	}
	if b.degraded && !document && startsLikeJSON(x) {
		text = failClosedPartial(text, path, b)
	}
	if b.cutText {
		text = truncatedPrivacyText(text)
	}
	if text == x {
		return nil
	}
	return whole(text)
}

func startsLikeJSON(x string) bool {
	trimmed := strings.TrimLeftFunc(x, ruleSpace)
	return strings.HasPrefix(trimmed, "{") || strings.HasPrefix(trimmed, "[")
}

// proseEdits are the edits of a text that is no JSON document. In the published mode, which reads the strings in quotes inside a
// text, only the rules of the published packages count: the shared rule has read the whole text already.
func (b *privacyBudget) proseEdits(x string, secrets []string, depth int, framed bool) []sourceEdit {
	if b.ruleOnly {
		return ruleEdits(x, startsLikeJSON(x), nil)
	}
	if b.published && tooShortForAKey(x) {
		return nil
	}
	edits := b.mediaEdits(x, framed)
	if b.published {
		edits = append(edits, knownEdits(x)...)
	} else {
		media := func(text string) []sourceEdit { return b.mediaEdits(text, false) }
		edits = append(edits, ruleEdits(x, startsLikeJSON(x), media)...)
	}
	edits = append(edits, publishedURLEdits(x, framed)...)
	return append(edits, partialPrivacy(x, secrets, b, depth+1)...)
}

// tooShortForAKey reports a short word such as the strings in code: no known shape, URL, data URI or member fits in it.
func tooShortForAKey(x string) bool {
	return len(x) < 15 && !some(x, func(c byte) bool { return c >= utf8.RuneSelf || c <= ' ' || strings.IndexByte("?/@:{[\"\\", c) >= 0 })
}

// knownEdits hides known shapes and URL credentials.
func knownEdits(x string) (edits []sourceEdit) {
	hide := func(start, end int) {
		if start < end {
			edits = append(edits, sourceEdit{start, end, CredentialRedacted})
		}
	}
	newRuleText(x).shapesAndURLs(hide)
	return edits
}

// publishedURLEdits reads the URLs as the published packages do: a value that is one URL is read as a whole, and in a text only
// an ASCII blank ends a URL. The shared rule ends it at every blank, and it keeps a template such as {user} before an @ when
// the http stands inside a longer word.
func publishedURLEdits(x string, framed bool) (edits []sourceEdit) {
	hide := func(start, end int) {
		if start < end {
			edits = append(edits, sourceEdit{start, end, CredentialRedacted})
		}
	}
	read := func(start, end, prefix int) {
		if prefix > 1 {
			authority := x[start+prefix : end]
			if stop := strings.IndexAny(authority, "/?#"); stop >= 0 {
				authority = authority[:stop]
			}
			if at := strings.LastIndexByte(authority, '@'); at >= 0 && strings.Contains(authority[:at], ":") {
				hide(start+prefix, start+prefix+at)
			}
		}
		queryEdits(x[start:end], start, hide)
	}
	if framed && isURLValue(x) {
		read(0, len(x), urlPrefix(x))
		return edits
	}
	if !some(x, func(c byte) bool { return c >= utf8.RuneSelf || c >= 0x1c && c < ' ' }) && !strings.Contains(x, "@") {
		return edits // no other blanks and no user: the shared rule has read the same URLs
	}
	for i := 0; i < len(x); {
		prefix := 0
		if c := x[i] | 0x20; c == 'h' || x[i] == '/' || x[i] == '?' {
			prefix = urlPrefix(x[i:])
		}
		if prefix == 0 || prefix == 1 && i > 0 && !textSpace(x[i-1]) {
			i++
			continue
		}
		end := i + prefix
		for end < len(x) && !textSpace(x[end]) {
			if n := markerEnd(x[end:]); n > 0 {
				end += n
				continue
			}
			if strings.IndexByte("\"<>\\", x[end]) >= 0 {
				break
			}
			end++
		}
		read(i, end, prefix)
		i = max(end, i+prefix)
	}
	return edits
}

// nameEdits are the edits of the name of a member.
func (b *privacyBudget) nameEdits(name string, secrets []string) []sourceEdit {
	if replacement, ok := mediaString(name, "", mediaHint{}, nil, true); ok {
		return []sourceEdit{{0, len(name), replacement}}
	}
	edits := append(b.mediaEdits(name, true), knownEdits(name)...)
	edits = append(edits, publishedURLEdits(name, true)...)
	return joinEdits(append(edits, b.secretEdits(name, secrets)...))
}

// secretEdits hides every occurrence of the known secrets, as they are and with the escapes of a JSON string. Occurrences that
// overlap become one placeholder.
func (b *privacyBudget) secretEdits(x string, secrets []string) []sourceEdit {
	known := b.registered
	if known == nil {
		known = orderedSecrets(secrets)
	}
	if len(known) == 0 {
		return nil
	}
	var view *spellingView
	if strings.Contains(x, `\`) {
		v := newSpellingView(x)
		view = &v
	} else if b.registered != nil && b.mask != nil && b.mask(x) == x {
		return nil // the masker looks for all values at once
	}
	var edits []sourceEdit
	for _, run := range secretOccurrences(x, known, view) {
		edits = append(edits, sourceEdit{run[0], run[1], CredentialRedacted})
	}
	return edits
}

// secretOccurrences are the runs of overlapping occurrences of the secrets in text; runs that only touch stay apart. An
// occurrence that holds a byte of a placeholder already in text is none. With view, the text with its JSON escapes undone,
// escaped occurrences count too.
func secretOccurrences(text string, secrets []string, view *spellingView) [][2]int {
	var spans [][2]int
	held := placeholderStarts(text)
	for _, secret := range secrets {
		if secret == "" || secret == CredentialRedacted {
			continue
		}
		for at := 0; ; {
			k := strings.Index(text[at:], secret)
			if k < 0 {
				break
			}
			start := at + k
			end := start + len(secret)
			// The first placeholder that ends after start: the occurrence is kept when it starts at or after end.
			h := sort.SearchInts(held, start-len(CredentialRedacted)+1)
			if h == len(held) || held[h] >= end {
				spans = append(spans, [2]int{start, end})
			}
			at = start + 1
		}
	}
	if view != nil {
		view.secretMatches(secrets, func(first, last int) {
			spans = append(spans, [2]int{view.source[first], view.source[last]})
		})
	}
	sort.Slice(spans, func(i, j int) bool {
		return spans[i][0] < spans[j][0] || spans[i][0] == spans[j][0] && spans[i][1] < spans[j][1]
	})
	runs := spans[:0]
	for _, span := range spans {
		if n := len(runs); n > 0 && span[0] < runs[n-1][1] {
			runs[n-1][1] = max(runs[n-1][1], span[1])
			continue
		}
		runs = append(runs, span)
	}
	return runs
}

// placeholderStarts are the starts of the placeholders in text, found left to right without overlap.
func placeholderStarts(text string) []int {
	var starts []int
	for at := 0; ; {
		k := strings.Index(text[at:], CredentialRedacted)
		if k < 0 {
			return starts
		}
		starts = append(starts, at+k)
		at += k + len(CredentialRedacted)
	}
}

// maskText applies a masker between the placeholders of a text.
func maskText(text string, mask func(string) string) string {
	parts := strings.Split(text, CredentialRedacted)
	for i := range parts {
		parts[i] = mask(parts[i])
	}
	return strings.Join(parts, CredentialRedacted)
}

// mediaEdits omits data URIs in a text and media in the query values of its URLs.
func (b *privacyBudget) mediaEdits(x string, framed bool) (edits []sourceEdit) {
	put := func(from, to int, text string) { edits = append(edits, sourceEdit{from, to, text}) }
	if framed && isURLValue(x) {
		b.mediaURL(x, 0, put)
		return edits
	}
	data := func(from, to int) { dataEdits(x[from:to], from, put) }
	carries := hasDataScheme(x)
	at := 0
	for _, span := range urlSpans(x) {
		url := x[span[0]:span[1]]
		if !carries && !strings.Contains(url, "?") {
			continue
		}
		if span[0] < at {
			continue // inside a data URI
		}
		if carries {
			data(at, span[0])
			if n := len(edits); n > 0 && edits[n-1].end > span[0] {
				at = edits[n-1].end
				continue
			}
		}
		end := span[1]
		if span[0] > 0 && x[span[0]-1] == '\'' && x[end-1] == '\'' {
			end-- // the closing quote belongs to the text
		}
		b.mediaURL(x[span[0]:end], span[0], put)
		at = end
	}
	if carries {
		data(at, len(x))
	}
	return edits
}

// dataEdits omits the data URIs of a plain text, which stands at offset at.
func dataEdits(text string, at int, put putEdit) {
	for _, m := range dataMatches(text) {
		if replacement, ok := dataURI(text[m[0]:m[1]]); ok {
			put(at+m[0], at+m[1], replacement)
		}
	}
}

// hasDataScheme reports data: in any case.
func hasDataScheme(x string) bool {
	for i := 4; i < len(x); i++ {
		if x[i] == ':' && prefixASCII(x[i-4:], "data:") {
			return true
		}
	}
	return false
}

// mediaURL omits media in one URL, which stands at offset at.
func (b *privacyBudget) mediaURL(url string, at int, put putEdit) {
	base, question, query, hash, fragment := splitURL(url)
	if hasDataScheme(url) {
		dataEdits(base, at, put)
		dataEdits(fragment, at+len(url)-len(fragment), put)
	}
	if question == "" || !strings.Contains(query, "=") {
		return
	}
	pairs := queryPairs(query)
	hints := queryHints(pairs)
	start := at + len(base) + 1
	for i, pair := range pairs {
		from := start + len(pair.rawName) + len(pair.equals)
		start = from + len(pair.rawValue) + 1
		if pair.equals == "" || pair.rawValue == "" || privacyRules.signed[foldName(pair.name)] || publishedName(pair.name) {
			continue
		}
		if clean, ok := mediaString(pair.value, pair.name, mediaHint{}, hints, true); ok {
			put(from, start-1, clean)
			continue
		}
		// A cut URL may have lost any later MIME/type sibling. Only its final query value can have lost magic bytes; ignore
		// an unfinished percent escape when checking that decoded prefix.
		prefix, cutValue := pair.value, b.cutText && hash == "" && i == len(pairs)-1
		if cutValue {
			if percent := strings.LastIndexByte(pair.rawValue, '%'); percent >= 0 && len(pair.rawValue)-percent < 3 {
				prefix = percentDecode(pair.rawValue[:percent], true)
			}
		}
		risk := privacyBudget{degraded: b.cutText}
		if risk.failClosedString(pair.value, pair.name, false) || cutValue && magicPrefix(prefix) {
			put(from, start-1, failClosedReplacement(pair.value))
			continue
		}
		if hasDataScheme(pair.value) {
			decoded, starts, ends := percentDecodePositions(pair.rawValue)
			for _, m := range dataMatches(decoded) {
				if replacement, ok := dataURI(decoded[m[0]:m[1]]); ok && m[0] < m[1] {
					put(from+starts[m[0]], from+ends[m[1]-1], replacement)
				}
			}
		}
	}
}
