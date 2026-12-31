package wire

import (
	"slices"
	"strings"
)

// KnownValues is an immutable list of registered values with an index over them, so that one pass over a text finds every place
// where one of them starts, whatever their number. A nil list is no list: the values listed with a call are used instead.
type KnownValues struct {
	values []string // the order given, each once, without the empty string and the placeholder
	sorted []string // the values in byte order
	place  []int32  // the place in values of each sorted value
	within []int32  // the longest other sorted value that each sorted value starts with, or -1
	// The bytes that each sorted value shares with the lower and the upper bound of the search step that tries it (before).
	lower, upper []int32
	width        int // the bytes of a head: the length of the shortest value, at most 8
	heads        [1 << 10]uint64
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
	k.lower, k.upper = make([]int32, len(k.values)), make([]int32, len(k.values))
	k.bounds(-1, len(k.sorted))
	return k
}

// bounds fills lower and upper for the steps of a search between the places low and high.
func (k *KnownValues) bounds(low, high int) {
	if high-low < 2 {
		return
	}
	try := (low + high) / 2
	if low >= 0 {
		k.lower[try] = int32(sharedStart(k.sorted[low], k.sorted[try]))
	}
	if high < len(k.sorted) {
		k.upper[try] = int32(sharedStart(k.sorted[try], k.sorted[high]))
	}
	k.bounds(low, try)
	k.bounds(try, high)
}

// sharedStart is the number of bytes that a and b have in common at their start.
func sharedStart(a, b string) int {
	same, end := 0, min(len(a), len(b))
	for ; same < end; same += 512 {
		if next := min(same+512, end); a[same:next] != b[same:next] {
			end = next
			break
		}
	}
	if same >= end {
		return end
	}
	for end-same > 8 {
		if middle := (same + end) / 2; a[same:middle] == b[same:middle] {
			same = middle
		} else {
			end = middle
		}
	}
	for a[same] == b[same] {
		same++
	}
	return same
}

// before is the place of the last value up to text in byte order, or -1, and the number of bytes the two share. No byte of text
// is compared again with a value that goes on like a bound of the search: many values with one long beginning cost what one costs.
func (k *KnownValues) before(text string) (at, shared int) {
	low, high, atLow, atHigh := -1, len(k.sorted), 0, 0
	for high-low > 1 {
		try := (low + high) / 2
		if atLow >= atHigh {
			if with := int(k.lower[try]); with > atLow {
				low = try
				continue
			} else if with < atLow {
				high, atHigh = try, with
				continue
			}
		} else if with := int(k.upper[try]); with > atHigh {
			high = try
			continue
		} else if with < atHigh {
			low, atLow = try, with
			continue
		}
		value, same := k.sorted[try], max(atLow, atHigh)
		same += sharedStart(value[same:], text[same:])
		if same == len(value) || same < len(text) && value[same] < text[same] {
			low, atLow = try, same
		} else {
			high, atHigh = try, same
		}
	}
	return low, atLow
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
	last, lastStart, step := -1, 0, 0 // the value found before, and the distance to the place where the same one stood before that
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
		at := last
		if step == 0 || start != lastStart+step || !k.again(text[start:], last, step) {
			// Every value that the text starts with here is the last value up to the text in byte order, or a beginning of that
			// one. So it lies in what the two share, and the search goes on in there until the value found lies in it too.
			var shared int
			at, shared = k.before(text[start:])
			for at >= 0 && len(k.sorted[at]) > shared {
				at, shared = k.before(text[start : start+shared])
			}
		}
		if at >= 0 {
			step = start - lastStart
			if at != last || step > len(k.sorted[at]) {
				step = 0
			}
			last, lastStart = at, start
			visit(start, at)
		}
	}
}

// again reports that the value at a place is the longest one that text starts with, after it stood step bytes before text and
// twice that far before. So the value repeats itself after step bytes, and only its last step bytes are left to compare.
func (k *KnownValues) again(text string, at, step int) bool {
	value := k.sorted[at]
	// A longer value that starts with this one would be the next in byte order.
	longer := at+1 < len(k.sorted) && int(k.within[at+1]) == at
	return !longer && len(text) >= len(value) && text[len(value)-step:len(value)] == value[len(value)-step:]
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
	return k.walk(value, path, siblings, mask, risk, false)
}

// PairRuleValue is Value for a value whose texts always follow the credential pair rule with the vocabulary words, whatever
// textRule says. The rule belongs to this walk only. The value's final emission needs PrivacyEmitter.Pairs.
func (k *KnownValues) PairRuleValue(value any, path string, siblings map[string]any, mask func(string) string, risk *MediaRisk) any {
	return k.walk(value, path, siblings, mask, risk, true)
}

// PairRuleString is PairRuleValue and the final emission of one text.
func (k *KnownValues) PairRuleString(key, value string, mask func(string) string, risk *MediaRisk) string {
	emit := k.Emitter(nil)
	emit.Pairs = true
	return emit.String(k.PairRuleValue(value, key, nil, mask, risk).(string))
}

func (k *KnownValues) walk(value any, path string, siblings map[string]any, mask func(string) string, risk *MediaRisk, pairs bool) any {
	budget := newPrivacyBudget()
	budget.mask, budget.registered, budget.pairs = mask, k, pairs
	if risk != nil {
		budget.degraded, budget.risk = true, *risk
	}
	return privacyWalk(value, path, nil, budget, 0, mediaHint{}, indexHints(siblings, "", nil), true)
}

// Emitter is the final emitter of one export with these values (see PrivacyEmitter).
func (k *KnownValues) Emitter(takeText func(int) bool) PrivacyEmitter {
	return PrivacyEmitter{TakeText: takeText, known: k}
}
