package wire

import (
	"slices"
	"sort"
	"strings"
)

// KnownValues is an immutable list of registered values with an index over them, so that one pass over a text finds every place
// where one of them starts, whatever their number. A nil list is no list: the values listed with a call are used instead.
type KnownValues struct {
	values []string // the order given, each once, without the empty string and the placeholder
	sorted []string // the values in byte order
	place  []int32  // the place in values of each sorted value
	within []int32  // the longest other sorted value that each sorted value starts with, or -1
	width  int      // the bytes of a head: the length of the shortest value, at most 8
	heads  [1 << 10]uint64
}

// IndexKnownValues indexes registered values; nil gives nil.
func IndexKnownValues(registered []string) *KnownValues {
	if registered == nil {
		return nil
	}
	k := &KnownValues{width: 8}
	seen := make(map[string]bool, len(registered))
	for _, value := range registered {
		if value != "" && value != CredentialRedacted && !seen[value] {
			seen[value] = true
			k.values = append(k.values, value)
			k.width = min(k.width, len(value))
		}
	}
	k.place = make([]int32, len(k.values))
	for i := range k.place {
		k.place[i] = int32(i)
	}
	slices.SortFunc(k.place, func(a, b int32) int { return strings.Compare(k.values[a], k.values[b]) })
	k.sorted, k.within = make([]string, len(k.values)), make([]int32, len(k.values))
	for at, place := range k.place {
		value := k.values[place]
		k.sorted[at] = value
		// In byte order, a value stands behind all of its beginnings, and only values with the same beginning stand between.
		outer := int32(at) - 1
		for outer >= 0 && !strings.HasPrefix(value, k.sorted[outer]) {
			outer = k.within[outer]
		}
		k.within[at] = outer
		var head uint64
		for i := range k.width {
			head = head<<8 | uint64(value[i])
		}
		word, bit := headBit(head)
		k.heads[word] |= bit
	}
	return k
}

func headBit(head uint64) (word int, bit uint64) {
	hash := head * 0x9E3779B97F4A7C15 >> 48
	return int(hash >> 6), 1 << (hash & 63)
}

func (k *KnownValues) empty() bool { return k == nil || len(k.values) == 0 }

// each visits every position of text where a value starts, in order, with the place in sorted of the longest value there. The
// other values that start at the position are the ones reached through within.
func (k *KnownValues) each(text string, visit func(start, at int)) {
	if k.empty() {
		return
	}
	mask := ^uint64(0) >> (64 - 8*k.width)
	last := -1 // the place found before: a text that repeats a long value is not compared with all of them again
	var head uint64
	for i := range len(text) {
		head = head<<8 | uint64(text[i])
		start := i + 1 - k.width
		if start < 0 {
			continue
		}
		if word, bit := headBit(head & mask); k.heads[word]&bit == 0 {
			continue
		}
		// Every value that rest starts with is the last value up to rest in byte order, or a beginning of that one.
		rest := text[start:]
		at := last
		if at < 0 || !strings.HasPrefix(rest, k.sorted[at]) || at+1 < len(k.sorted) && k.sorted[at+1] <= rest {
			at = sort.Search(len(k.sorted), func(j int) bool { return k.sorted[j] > rest }) - 1
			for at >= 0 && !strings.HasPrefix(rest, k.sorted[at]) {
				at = int(k.within[at])
			}
		}
		if at >= 0 {
			last = at
			visit(start, at)
		}
	}
}

// in lists the values that occur in text, in the order of the list.
func (k *KnownValues) in(text string) []string {
	var seen []bool
	var places []int32
	k.each(text, func(_, at int) {
		if seen == nil {
			seen = make([]bool, len(k.sorted))
		}
		for ; at >= 0 && !seen[at]; at = int(k.within[at]) {
			seen[at] = true
			places = append(places, k.place[at])
		}
	})
	slices.Sort(places)
	found := make([]string, len(places))
	for i, place := range places {
		found[i] = k.values[place]
	}
	return found
}

// Value is PrivacyValue with a masker and the values it replaces. With risk, the MIME/type context of value may be incomplete
// (see PrivacyValueFailClosed).
func (k *KnownValues) Value(value any, path string, siblings map[string]any, mask func(string) string, risk *MediaRisk) any {
	budget := newPrivacyBudget()
	budget.mask, budget.registered = mask, k
	if risk != nil {
		budget.degraded, budget.risk = true, *risk
	}
	return privacyWalk(value, path, nil, budget, 0, mediaHint{}, indexHints(siblings, "", nil), true)
}

// Emitter is the final emitter of one export with these values (see PrivacyEmitter).
func (k *KnownValues) Emitter(takeText func(int) bool) PrivacyEmitter {
	return PrivacyEmitter{TakeText: takeText, known: k}
}
