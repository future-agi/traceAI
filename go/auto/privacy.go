package auto

import (
	"context"
	"math"
	"reflect"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"github.com/future-agi/traceAI/go/auto/internal/wire"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/sdk/instrumentation"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

type spanIdentity struct {
	trace trace.TraceID
	span  trace.SpanID
}

func identity(span trace.SpanContext) spanIdentity {
	return spanIdentity{span.TraceID(), span.SpanID()}
}

type spanRecord struct {
	span    sdktrace.ReadOnlySpan
	parent  spanIdentity
	covered bool
	// session is the session.id value the agent wrote on its own wire span
	// from ContextWithSessionID, if any. Only that value keeps its value at
	// export.
	session *string
	// What a dedicated module wrote before known-secret replacement, kept in the span's record until it ends
	// (an unended span keeps it until shutdown): the export to Future AGI starts from it (see rawSpan). Only
	// attributes whose replaced value differs are kept; events, links and the status are not on the SDK span
	// until the span ends, so they are kept whole.
	raw     map[attribute.Key]attribute.Value
	rawName *string
	events  []rawEvent
	links   []rawLink
	// Events and links the buffer let go of because the provider's count limit would drop them (the oldest first, as
	// the SDK does); the span gets that many placeholders when it ends so its dropped counts stay the SDK's.
	eventsDropped, linksDropped int
	status                      *rawStatus
	pairs                       bool // the module's texts follow the credential pair rule (see moduleMask)
	// ending is set by the update that takes End's snapshot: what is added after it is ignored, so the record stays the
	// snapshot the span replayed.
	ending bool
}

// Live dedup ancestry is process-local and removed at OnEnd. Credentials are
// deliberately independent: there is no credential inheritance at span start.
// Coverage is inherited at OnStart, so native intermediate spans do not create
// duplicate wire spans, even if an ancestor ends before its child.
type spanPrivacy struct {
	mu    sync.Mutex
	spans map[spanIdentity]*spanRecord
}

func (p *spanPrivacy) clear() {
	p.mu.Lock()
	p.spans = nil
	p.mu.Unlock()
}

func modelSpan(span sdktrace.ReadOnlySpan) bool {
	if span != nil {
		for _, kv := range span.Attributes() {
			if kv.Key == "gen_ai.span.kind" {
				switch kv.Value.AsString() {
				case "LLM", "EMBEDDING", "RERANKER", "GUARDRAIL":
					return true
				}
			}
		}
	}
	return false
}

// Called with the store locked. Recheck live attributes as middleware may set
// its model kind after Start. No user stringification or context traversal.
func (p *spanPrivacy) covered(key spanIdentity) bool {
	for depth := 0; depth < 256; depth++ {
		r := p.spans[key]
		if r == nil {
			return false
		}
		if r.covered || modelSpan(r.span) {
			r.covered = true
			return true
		}
		key = r.parent
	}
	return false
}

func (p *processorRegistration) startPrivacy(ctx context.Context, span sdktrace.ReadWriteSpan) {
	store := p.privacy
	store.mu.Lock()
	defer store.mu.Unlock()
	if !p.active.Load() {
		return
	}
	if store.spans == nil {
		store.spans = make(map[spanIdentity]*spanRecord)
	}
	parent := identity(span.Parent())
	store.spans[identity(span.SpanContext())] = &spanRecord{span: span, parent: parent, covered: modelSpan(span) || store.covered(parent)}
}
func (p *processorRegistration) covered(ctx context.Context) bool {
	store := p.privacy
	store.mu.Lock()
	defer store.mu.Unlock()
	return store.covered(identity(trace.SpanFromContext(ctx).SpanContext()))
}

// wroteSession keeps the session.id value the agent wrote on one of its wire
// spans in that span's record, until the span ends.
func (p *processorRegistration) wroteSession(span trace.SpanContext, value string) {
	store := p.privacy
	store.mu.Lock()
	defer store.mu.Unlock()
	if r := store.spans[identity(span)]; r != nil {
		r.session = &value
	}
}

type rawEvent struct {
	name  string
	attrs []attribute.KeyValue
	time  time.Time
}

type rawLink struct {
	sc    trace.SpanContext
	attrs []attribute.KeyValue
}

type rawStatus struct {
	code        codes.Code
	description string
}

// update changes the module span's record under the store lock; a span that is not recorded has none.
func (p *processorRegistration) update(span trace.SpanContext, change func(*spanRecord)) {
	store := p.privacy
	store.mu.Lock()
	defer store.mu.Unlock()
	if r := store.spans[identity(span)]; r != nil {
		change(r)
	}
}

// rawSnapshot copies the module span's raw values and marks the record as ending: later events and links are ignored.
func (p *processorRegistration) rawSnapshot(span trace.SpanContext) (out rawSpan) {
	p.update(span, func(r *spanRecord) {
		out.attrs = make(map[attribute.Key]attribute.Value, len(r.raw))
		for k, v := range r.raw {
			out.attrs[k] = v
		}
		out.name = r.rawName
		out.events = append([]rawEvent(nil), r.events...)
		out.links = append([]rawLink(nil), r.links...)
		out.status = r.status
		out.eventsDropped, out.linksDropped = r.eventsDropped, r.linksDropped
		r.ending = true
	})
	return out
}

// endPrivacy removes the span's record and returns the session.id value the
// agent wrote on it, if any, and the raw values a dedicated module wrote.
func (p *processorRegistration) endPrivacy(span sdktrace.ReadOnlySpan) (*string, *rawSpan) {
	store := p.privacy
	store.mu.Lock()
	defer store.mu.Unlock()
	key := identity(span.SpanContext())
	var session *string
	var raw *rawSpan
	if r := store.spans[key]; r != nil {
		session = r.session
		if r.raw != nil || r.rawName != nil || r.events != nil || r.links != nil || r.status != nil {
			raw = &rawSpan{attrs: r.raw, name: r.rawName, events: r.events, links: r.links, status: r.status, pairs: r.pairs}
		}
	}
	delete(store.spans, key)
	return session, raw
}

// rawSpan restores, for the export to Future AGI, what a dedicated module wrote before the agent replaced known
// secrets in the span the application's own provider exports: attributes, name, events, links and the status. The
// export boundary then replaces secrets with the snapshot taken at export, so a secret learned after the value was
// written still matches as a whole, and caps what the application's provider caps (capAfterReplacement).
type rawSpan struct {
	sdktrace.ReadOnlySpan
	attrs  map[attribute.Key]attribute.Value
	name   *string
	events []rawEvent
	links  []rawLink
	status *rawStatus
	pairs  bool // see spanRecord
	// What the record let go of past the provider's count limits (see spanRecord).
	eventsDropped, linksDropped int
}

func (s rawSpan) with(span sdktrace.ReadOnlySpan) rawSpan { s.ReadOnlySpan = span; return s }

func (s rawSpan) Attributes() []attribute.KeyValue {
	src := s.ReadOnlySpan.Attributes()
	out := make([]attribute.KeyValue, len(src))
	for i, kv := range src {
		if v, ok := s.attrs[kv.Key]; ok {
			kv.Value = v
		}
		out[i] = kv
	}
	return out
}

func (s rawSpan) Name() string {
	if s.name != nil {
		return *s.name
	}
	return s.ReadOnlySpan.Name()
}

// restoreAttributes puts the value the module wrote on each attribute the SDK kept. The SDK keeps the first attributes of an
// event or a link up to its per-event or per-link limit, in order and without removing duplicate keys, and the record holds
// the same first attributes (see limitAttributes), so entry i of what the SDK kept is entry i of the record. An entry whose
// key differs is left as the SDK holds it.
func restoreAttributes(kept, raw []attribute.KeyValue) []attribute.KeyValue {
	out := make([]attribute.KeyValue, len(kept))
	for i, kv := range kept {
		if i < len(raw) && raw[i].Key == kv.Key {
			kv.Value = raw[i].Value
		}
		out[i] = kv
	}
	return out
}

// limitAttributes keeps the first attributes of an event or a link up to the provider's limit, as the SDK does (-1: unlimited,
// or not readable, in which case nothing is cut; 0: none).
func limitAttributes(kvs []attribute.KeyValue, limit int) []attribute.KeyValue {
	switch {
	case limit < 0 || len(kvs) <= limit:
		return kvs
	case limit == 0:
		return nil
	}
	return append([]attribute.KeyValue(nil), kvs[:limit]...)
}

// Events are the module's, in the order they were added when the span ended. When the span ended the record was trimmed to
// exactly the events the SDK kept (see maskedSpan.End), so entry i of the record is entry i of the SDK's list.
func (s rawSpan) Events() []sdktrace.Event {
	src := s.ReadOnlySpan.Events()
	out := make([]sdktrace.Event, len(src))
	for i, e := range src {
		if i < len(s.events) {
			e.Name, e.Attributes = s.events[i].name, restoreAttributes(e.Attributes, s.events[i].attrs)
		}
		out[i] = e
	}
	return out
}

func (s rawSpan) Links() []sdktrace.Link {
	src := s.ReadOnlySpan.Links()
	out := make([]sdktrace.Link, len(src))
	for i, l := range src {
		if i < len(s.links) {
			l.Attributes = restoreAttributes(l.Attributes, s.links[i].attrs)
		}
		out[i] = l
	}
	return out
}

func (s rawSpan) Status() sdktrace.Status {
	st := s.ReadOnlySpan.Status()
	if s.status != nil && st.Code == codes.Error {
		st.Description = s.status.description
	}
	return st
}

// rawView finds the raw record under the wrappers the agent puts on a span on its way to the export.
func rawView(span sdktrace.ReadOnlySpan) (rawSpan, bool) {
	for i := 0; i < 4 && span != nil; i++ {
		switch v := span.(type) {
		case rawSpan:
			return v, true
		case sessionSpan:
			span = v.ReadOnlySpan
		default:
			return rawSpan{}, false
		}
	}
	return rawSpan{}, false
}

// maxStackTrace is the size of the stack trace the SDK records for WithStackTrace(true).
const maxStackTrace = 2048

// capText cuts s to limit runes, as the SDK cuts attribute values; a negative limit is unlimited.
func capText(s string, limit int) string {
	if limit < 0 || utf8.RuneCountInString(s) <= limit {
		return s
	}
	n := 0
	for i := range s {
		if n == limit {
			return s[:i]
		}
		n++
	}
	return s
}

// capStack cuts a stack trace to maxStackTrace bytes at a rune boundary.
func capStack(s string) string { return capStackTo(s, maxStackTrace) }

func capStackTo(s string, limit int) string {
	if len(s) <= limit {
		return s
	}
	cut := limit
	for cut > 0 && !utf8.RuneStart(s[cut]) {
		cut--
	}
	return s[:cut]
}

// capAfterReplacement applies what the application's provider caps to the values restored from the raw record, after the
// export boundary replaced secrets in them: the secret is replaced on the whole value first, so a cap can never leave a
// fragment of one. Attributes follow the provider's value-length limit; a stack trace is cut to maxStackTrace.
func capAfterReplacement(span sdktrace.ReadOnlySpan, attrs []attribute.KeyValue, events []sdktrace.Event, valueLimit int) ([]attribute.KeyValue, []sdktrace.Event) {
	raw, ok := rawView(span)
	if !ok {
		return attrs, events
	}
	if valueLimit >= 0 {
		for i, kv := range attrs {
			if _, restored := raw.attrs[kv.Key]; !restored {
				continue
			}
			switch kv.Value.Type() {
			case attribute.STRING:
				attrs[i].Value = attribute.StringValue(capText(kv.Value.AsString(), valueLimit))
			case attribute.STRINGSLICE:
				values := append([]string(nil), kv.Value.AsStringSlice()...)
				for j, v := range values {
					values[j] = capText(v, valueLimit)
				}
				attrs[i].Value = attribute.StringSliceValue(values)
			}
		}
	}
	for i := range events {
		for j, kv := range events[i].Attributes {
			if kv.Key == "exception.stacktrace" && kv.Value.Type() == attribute.STRING {
				events[i].Attributes = append([]attribute.KeyValue(nil), events[i].Attributes...)
				events[i].Attributes[j].Value = attribute.StringValue(capStack(kv.Value.AsString()))
			}
		}
	}
	return attrs, events
}

// sessionSpan is one of the agent's wire spans on its way to the export
// sanitizer, carrying the session.id value the agent wrote on it. The record
// itself ends with the span, but the agent's exporter sanitizes queued spans
// later. Only the agent creates it.
type sessionSpan struct {
	sdktrace.ReadOnlySpan
	session string
}

// Never mutate an SDK snapshot: other application exporters see their original
// span. Override every metadata surface, including all tracestate locations.
type privateSpan struct {
	sdktrace.ReadOnlySpan
	name        string
	attrs       []attribute.KeyValue
	events      []sdktrace.Event
	links       []sdktrace.Link
	status      sdktrace.Status
	res         *resource.Resource
	scope       instrumentation.Scope
	ctx, parent trace.SpanContext
}

func (s privateSpan) Name() string                                    { return s.name }
func (s privateSpan) Attributes() []attribute.KeyValue                { return s.attrs }
func (s privateSpan) Events() []sdktrace.Event                        { return s.events }
func (s privateSpan) Links() []sdktrace.Link                          { return s.links }
func (s privateSpan) Status() sdktrace.Status                         { return s.status }
func (s privateSpan) Resource() *resource.Resource                    { return s.res }
func (s privateSpan) InstrumentationScope() instrumentation.Scope     { return s.scope }
func (s privateSpan) InstrumentationLibrary() instrumentation.Library { return s.scope }
func (s privateSpan) SpanContext() trace.SpanContext                  { return s.ctx }
func (s privateSpan) Parent() trace.SpanContext                       { return s.parent }

func hidesContent(c TraceConfig) bool {
	return c.HideInputs || c.HideOutputs || c.HideInputText || c.HideOutputText || c.HideInputMessages || c.HideOutputMessages
}

// A single bounded walk covers attributes of every OTel type and every surface.
// OTel values are immutable typed trees (unknown application objects cannot be
// stored in them). Avoid Emit/AsInterface/JSON marshaling unknown values.
type spanSanitizer struct {
	config       Config
	operation    string
	secrets      *secretSnapshot
	nodes, bytes int
	// siblings are extra MIME/type hints for one attribute object (capture
	// time: wire hint keys for context attributes). Nil at export.
	siblings map[string]any
	// risk, when set, walks the next attribute object in the catalog's
	// fail-closed media mode (wire.PrivacyValueFailClosed): its MIME/type
	// context may have been dropped or truncated by a span limit, or discarded
	// by a fallback. A zero MediaRisk (nil scopes) puts every path at risk.
	risk *wire.MediaRisk
	// session, set only for the attributes of one of the agent's own wire
	// spans, is the session.id value the agent wrote on it from
	// ContextWithSessionID (see sessionID). Every other session.id, including
	// one another span processor set or replaced, is redacted by name.
	session *string
	// pairs, set for what a module wrote on its span (see moduleMask), walks and
	// emits those texts under the credential pair rule.
	pairs bool
}

func (s *spanSanitizer) spend(n, bytes, depth int) {
	s.nodes -= n
	s.bytes -= bytes
	if depth > 32 || s.nodes < 0 || s.bytes < 0 {
		panic("traceai privacy budget") // Caught by exportSpan; never export raw fallback.
	}
}
func (s *spanSanitizer) text(key, value string) string {
	if s.pairs {
		s.spend(1, len(value), 0)
		return sanitize(wire.PrivacyPairRuleValue(value, key, nil, s.secrets.replace, nil, s.registered()...), s.config.TraceConfig).(string)
	}
	s.spend(1, len(value), 0)
	value = wire.PrivacyAttributeStringWithMasker(key, value, s.secrets.replace, s.registered()...)
	return sanitize(value, s.config.TraceConfig).(string)
}

// registered is the admitted values of the span's one secret snapshot (the
// same list its masker replaces), for the quoted-piece mapping and for final
// emission. It never reads the registry again.
func (s *spanSanitizer) registered() []string {
	if s.secrets == nil {
		return nil
	}
	return s.secrets.values
}

// takeText charges final emission's escaped-spelling reads to the span's own
// byte budget. Unlike spend it never panics: when the budget is exhausted the
// emitter redacts the enclosing exported value (a whole map or array
// attribute value), never the whole span.
func (s *spanSanitizer) takeText(size int) bool {
	s.bytes -= size
	return s.bytes >= 0
}

// emitter is the span's one final emitter. Build it only after every walk and
// projection of the span has run: nothing spends the budget after emission.
func (s *spanSanitizer) emitter() spanEmitter {
	return spanEmitter{emit: wire.PrivacyEmitter{Registered: s.registered(), TakeText: s.takeText, Pairs: s.pairs}}
}

// sessionID scrubs a top-level session.id on one of the agent's wire spans.
// Its name is not a credential marker only while it is still the exact value
// the agent wrote (*s.session), or that value cut by the provider's
// value-length limit. Known secrets and credential shapes in it are redacted,
// and a cut value takes the same fail-closed text path as any other cut
// attribute. Any other value reports false, and the name rule applies.
func (s *spanSanitizer) sessionID(value string) (string, bool) {
	switch {
	case value == *s.session:
		return s.text("", value), true
	case s.risk != nil && s.risk.Truncated != nil && s.risk.Truncated(value) && strings.HasPrefix(*s.session, value):
		s.spend(1, len(value), 0)
		value = wire.PrivacyValueFailClosed(value, "", nil, s.secrets.replace, *s.risk, s.registered()...).(string)
		return sanitize(value, s.config.TraceConfig).(string), true
	}
	return "", false
}

// walk is the catalog walk of one attribute object, in the fail-closed media
// mode when its MIME/type context may be incomplete.
func (s *spanSanitizer) walk(values, siblings map[string]any) any {
	if s.pairs {
		return wire.PrivacyPairRuleValue(values, "", siblings, s.secrets.replace, s.risk, s.registered()...)
	}
	if s.risk != nil {
		return wire.PrivacyValueFailClosed(values, "", siblings, s.secrets.replace, *s.risk, s.registered()...)
	}
	return wire.PrivacyValueWithMasker(values, "", siblings, s.secrets.replace, s.registered()...)
}

func (s *spanSanitizer) attrs(attrs []attribute.KeyValue, event bool, depth int, _ int) []attribute.KeyValue {
	s.spend(len(attrs), 0, depth)
	// One object preserves all sibling hints, including string-array/indexed MIME
	// hints. The catalog walker is shared with JSON bodies, not reimplemented here.
	values := make(map[string]any, len(attrs))
	original := make(map[string]attribute.Value, len(attrs))
	var session map[string]string
	for _, kv := range attrs {
		key := string(kv.Key)
		s.spend(0, len(key), depth)
		if event && hidesContent(s.config.TraceConfig) && key != "exception.type" {
			kv.Value = attribute.StringValue(RedactedValue)
		}
		kv, keep := s.config.TraceConfig.mask(kv, s.operation)
		if !keep {
			continue
		}
		if s.session != nil && depth == 0 && key == "session.id" && kv.Value.Type() == attribute.STRING {
			if value, ok := s.sessionID(kv.Value.AsString()); ok {
				session = map[string]string{key: value}
				continue
			}
		}
		original[key] = kv.Value
		values[key] = s.native(kv.Value, depth+1)
	}
	clean := s.walk(values, s.siblings)
	if clean == wire.CredentialRedacted {
		// A name of more than the catalog's depth budget makes its exported
		// value the placeholder. Each attribute is one exported value: walk
		// them one by one, every attribute still a sibling hint of the others.
		siblings := make(map[string]any, len(s.siblings)+len(values))
		for key, value := range s.siblings {
			siblings[key] = value
		}
		for key, value := range values {
			siblings[key] = value
		}
		each := make(map[string]any, len(values))
		for _, kv := range attrs {
			key := string(kv.Key)
			value, ok := values[key]
			if !ok {
				continue
			}
			one, _ := s.walk(map[string]any{key: value}, siblings).(map[string]any)
			if one == nil {
				one = map[string]any{s.text("", key): wire.CredentialRedacted}
			}
			for name, value := range one {
				if _, collision := each[name]; collision {
					value = wire.CredentialRedacted
				}
				each[name] = value
			}
		}
		clean = each
	}
	// Hide references with the same detached sibling context as the catalog
	// walk. Per-value hiding cannot associate flattened MIME/type hints with URLs.
	hidden := sanitize(clean, s.config.TraceConfig)
	if hidden == RedactedValue {
		// The attribute object itself was an image block (or exceeded the hide
		// policy's own budget): all content is hidden. Protected identity,
		// outcome and usage keep their CATALOG-WALKED form (scrubbed with every
		// sibling hint), never the unchecked original, then pass the hide policy
		// alone. Callers must not restore omitted keys from their input.
		hidden = s.protectedOnly(clean, attrs, original)
	}
	fields, ok := hidden.(map[string]any)
	if !ok {
		panic("traceai privacy attribute object")
	}
	out := make([]attribute.KeyValue, 0, len(attrs))
	for _, kv := range attrs {
		key := string(kv.Key)
		if value, ok := session[key]; ok {
			out = append(out, attribute.String(key, value))
			delete(session, key)
			continue
		}
		// The catalog walk scrubs keys as it scrubs text; keys that are one
		// after scrubbing keep one key (the first one's place).
		name := s.text("", key)
		if value, ok := fields[name]; ok {
			// The host hide-policy marker is not raw base64. Keep that stronger
			// policy's stable result even if its spelling resembles media magic.
			if old := original[key]; old.Type() == attribute.STRING && old.AsString() == RedactedValue {
				value = RedactedValue
			}
			out = append(out, attribute.KeyValue{Key: attribute.Key(name), Value: s.typed(value, original[key], depth+1)})
			delete(fields, name)
		}
	}
	return out
}

// protectedOnly selects the A7 protected keys from a catalog-walked attribute
// object whose hide-policy result was the whole-object replacement. Each value
// is hidden on its own (keyed, so path-based image policy still applies); a
// value the policy cannot check is dropped.
func (s *spanSanitizer) protectedOnly(clean any, attrs []attribute.KeyValue, original map[string]attribute.Value) map[string]any {
	fields, _ := clean.(map[string]any)
	out := map[string]any{}
	for _, kv := range attrs {
		key := string(kv.Key)
		name := s.text("", key)
		value, present := fields[name]
		old, kept := original[key]
		if !present || !kept || protectedAttributePriority(attribute.KeyValue{Key: kv.Key, Value: old}) < 0 {
			continue
		}
		if one, ok := sanitize(map[string]any{name: value}, s.config.TraceConfig).(map[string]any); ok {
			if value, ok := one[name]; ok {
				out[name] = value
			}
		}
	}
	return out
}

// Convert only immutable OTel types; never call Emit, AsInterface, String or a
// user marshaler. Both conversion directions share the span's fail-closed budget.
func (s *spanSanitizer) native(v attribute.Value, depth int) any {
	s.spend(1, 0, depth)
	switch v.Type() {
	case attribute.STRING:
		text := v.AsString()
		s.spend(0, len(text), depth)
		return text
	case attribute.BYTESLICE:
		return "<bytes omitted>"
	case attribute.FLOAT64:
		f := privateFloat(v.AsFloat64())
		if f.Type() == attribute.STRING {
			return f.AsString()
		}
		return f.AsFloat64()
	case attribute.BOOL:
		return v.AsBool()
	case attribute.INT64:
		return v.AsInt64()
	case attribute.EMPTY:
		return nil
	case attribute.MAP:
		fields := v.AsMap()
		s.spend(len(fields), 0, depth)
		out := make(map[string]any, len(fields))
		for _, field := range fields {
			s.spend(0, len(field.Key), depth)
			out[string(field.Key)] = s.native(field.Value, depth+1)
		}
		return out
	case attribute.STRINGSLICE:
		values := v.AsStringSlice()
		s.spend(len(values), 0, depth)
		out := make([]any, len(values))
		for i, value := range values {
			s.spend(0, len(value), depth)
			out[i] = value
		}
		return out
	case attribute.FLOAT64SLICE:
		values := v.AsFloat64Slice()
		s.spend(len(values), 0, depth)
		out := make([]any, len(values))
		for i, value := range values {
			out[i] = s.native(attribute.Float64Value(value), depth+1)
		}
		return out
	case attribute.BOOLSLICE:
		values := v.AsBoolSlice()
		s.spend(len(values), 0, depth)
		out := make([]any, len(values))
		for i, value := range values {
			out[i] = value
		}
		return out
	case attribute.INT64SLICE:
		values := v.AsInt64Slice()
		s.spend(len(values), 0, depth)
		out := make([]any, len(values))
		for i, value := range values {
			out[i] = value
		}
		return out
	case attribute.SLICE:
		values := v.AsSlice()
		s.spend(len(values), 0, depth)
		out := make([]any, len(values))
		for i, value := range values {
			out[i] = s.native(value, depth+1)
		}
		return out
	default:
		return "attribute.Value"
	}
}
func (s *spanSanitizer) typed(value any, original attribute.Value, depth int) attribute.Value {
	s.spend(1, 0, depth)
	switch x := value.(type) {
	case nil:
		return attribute.Value{}
	case string:
		return attribute.StringValue(x)
	case bool:
		return attribute.BoolValue(x)
	case int64:
		return attribute.Int64Value(x)
	case float64:
		return privateFloat(x)
	case map[string]any:
		old := map[string]attribute.Value{}
		if original.Type() == attribute.MAP {
			for _, field := range original.AsMap() {
				old[string(field.Key)] = field.Value
			}
		}
		keys := make([]string, 0, len(x))
		for key := range x {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		out := make([]attribute.KeyValue, 0, len(x))
		for _, key := range keys {
			out = append(out, attribute.KeyValue{Key: attribute.Key(s.text("", key)), Value: s.typed(x[key], old[key], depth+1)})
		}
		return attribute.MapValue(out...)
	case []any:
		out := make([]attribute.Value, len(x))
		for i, item := range x {
			out[i] = s.typed(item, attribute.Value{}, depth+1)
		}
		switch original.Type() {
		case attribute.STRINGSLICE:
			values := make([]string, len(x))
			for i, item := range out {
				if item.Type() != attribute.STRING {
					return attribute.SliceValue(out...)
				}
				values[i] = item.AsString()
			}
			return attribute.StringSliceValue(values)
		case attribute.INT64SLICE:
			values := make([]int64, len(x))
			for i, item := range out {
				if item.Type() != attribute.INT64 {
					return attribute.SliceValue(out...)
				}
				values[i] = item.AsInt64()
			}
			return attribute.Int64SliceValue(values)
		case attribute.BOOLSLICE:
			values := make([]bool, len(x))
			for i, item := range out {
				if item.Type() != attribute.BOOL {
					return attribute.SliceValue(out...)
				}
				values[i] = item.AsBool()
			}
			return attribute.BoolSliceValue(values)
		case attribute.FLOAT64SLICE:
			values := make([]float64, len(x))
			for i, item := range out {
				if item.Type() != attribute.FLOAT64 {
					return attribute.SliceValue(out...)
				}
				values[i] = item.AsFloat64()
			}
			return attribute.Float64SliceValue(values)
		}
		return attribute.SliceValue(out...)
	default:
		return attribute.StringValue("attribute.Value")
	}
}
func privateFloat(v float64) attribute.Value {
	switch {
	case math.IsNaN(v):
		return attribute.StringValue("NaN")
	case math.IsInf(v, 1):
		return attribute.StringValue("Infinity")
	case math.IsInf(v, -1):
		return attribute.StringValue("-Infinity")
	default:
		return attribute.Float64Value(v)
	}
}
func (s *spanSanitizer) spanContext(ctx trace.SpanContext) trace.SpanContext {
	state := trace.TraceState{}
	ctx.TraceState().Walk(func(key, value string) bool {
		var err error
		state, err = state.Insert(s.text("", key), s.text(key, value))
		if err != nil {
			state = state.Delete(key)
		}
		return true
	})
	return ctx.WithTraceState(state)
}

// exportResource builds the FI-owned resource view (A6). Every application
// resource attribute is kept exactly, including service.name; FI routing
// (project_*) is overlaid; other agent defaults only fill absent keys. The
// span's own resource (other exporters' view) is never mutated.
func exportResource(app, agent *resource.Resource) *resource.Resource {
	values := map[attribute.Key]attribute.KeyValue{}
	schema := ""
	if app != nil {
		schema = app.SchemaURL()
		for _, kv := range app.Attributes() {
			values[kv.Key] = kv
		}
	}
	if agent != nil {
		for _, kv := range agent.Attributes() {
			if _, exists := values[kv.Key]; !exists || strings.HasPrefix(string(kv.Key), "project_") {
				values[kv.Key] = kv
			}
		}
	}
	attrs := make([]attribute.KeyValue, 0, len(values))
	for _, kv := range values {
		attrs = append(attrs, kv)
	}
	return resource.NewWithAttributes(schema, attrs...)
}

// exportLimits carries the provider's attribute value-length limit to the
// export boundary (the SDK reports dropped counts, never truncation). It is
// written once, after the provider is final and before the registration is
// active. -1 is unlimited; an unreadable SDK layout fails closed to 0.
type exportLimits struct{ valueLength atomic.Int64 }

func (l *exportLimits) value() int {
	if l == nil {
		return -1 // Directly constructed test adapters: no provider limits.
	}
	return int(l.valueLength.Load())
}

// providerValueLengthLimit mirrors providerAttributeLimit: one read-only look
// at the pinned SDK's immutable numeric configuration, failing closed.
func providerValueLengthLimit(provider *sdktrace.TracerProvider) int {
	if provider == nil {
		warn()
		return 0
	}
	return spanLimit(reflect.ValueOf(provider).Elem(), "AttributeValueLengthLimit")
}

// truncatedValue reports a string that may have been cut by a value-length
// limit. The SDK truncates to exactly limit runes, and leaves any value of at
// most limit bytes unchanged, so a value of limit or more runes is treated as
// truncated (an exactly-limit-length original is indistinguishable; fail
// closed). Over-deep values are also treated as truncated.
func truncatedValue(v attribute.Value, limit, depth int) bool {
	if limit < 0 {
		return false
	}
	if depth > 64 {
		return true
	}
	switch v.Type() {
	case attribute.STRING:
		return utf8.RuneCountInString(v.AsString()) >= limit
	case attribute.STRINGSLICE:
		for _, s := range v.AsStringSlice() {
			if utf8.RuneCountInString(s) >= limit {
				return true
			}
		}
	case attribute.SLICE:
		for _, item := range v.AsSlice() {
			if truncatedValue(item, limit, depth+1) {
				return true
			}
		}
	case attribute.MAP:
		for _, field := range v.AsMap() {
			if truncatedValue(field.Value, limit, depth+1) {
				return true
			}
		}
	}
	return false
}

// incompleteAttributes decides, on the raw attribute set before any masking,
// whether MIME/type context may be missing because the SDK dropped attributes
// for a count limit or a value may be truncated.
func incompleteAttributes(attrs []attribute.KeyValue, dropped, valueLimit int) bool {
	return mediaRisk(attrs, dropped, valueLimit) != nil
}

// mediaRisk returns the fail-closed media mode for one attribute object, or
// nil when its MIME/type context is complete. Dropped attributes (any key may
// have been a hint) put every path at risk; a possibly-truncated value puts its
// hint parent's subtree at risk (a cut MIME/type value is never a safe one, and
// a cut JSON/map value may have lost hints for its own subtree). A cut string
// uses the lexical fail-closed media boundary at any path. (Agent capture fallbacks are
// already fail-closed, and the agent's own projection pins hints before the
// SDK sees the attributes.)
func mediaRisk(attrs []attribute.KeyValue, dropped, valueLimit int) *wire.MediaRisk {
	risk := &wire.MediaRisk{}
	if valueLimit >= 0 {
		risk.Truncated = func(s string) bool { return utf8.RuneCountInString(s) >= valueLimit }
	}
	if dropped > 0 {
		return risk
	}
	scopes := []string{}
	for _, kv := range attrs {
		if truncatedValue(kv.Value, valueLimit, 0) {
			scopes = append(scopes, wire.MediaRiskScope(string(kv.Key)))
		}
	}
	if len(scopes) == 0 {
		return nil
	}
	risk.Scopes = scopes
	return risk
}

func exportSpan(span sdktrace.ReadOnlySpan, c Config, res *resource.Resource) sdktrace.ReadOnlySpan {
	return exportSpanLimited(span, c, res, -1)
}

// exportSpanLimited is the S1 boundary for spans from a provider whose value
// length limit is valueLimit. Attribute objects (span, each event, each link)
// that may have lost MIME/type context are walked fail-closed.
func exportSpanLimited(span sdktrace.ReadOnlySpan, c Config, res *resource.Resource, valueLimit int) (out sdktrace.ReadOnlySpan) {
	// On sanitizer errors retain identity/timing/status code but no unchecked
	// content, resources, scopes, event names, link attributes or tracestate.
	fallback := privateSpan{ReadOnlySpan: span, name: "traceai span", status: sdktrace.Status{Code: span.Status().Code}, res: resource.Empty(), ctx: span.SpanContext().WithTraceState(trace.TraceState{}), parent: span.Parent().WithTraceState(trace.TraceState{})}
	out = fallback
	defer func() {
		if recover() != nil {
			out = fallback
			warn()
		}
	}()
	s := &spanSanitizer{config: c, secrets: processSecrets.snapshot(), nodes: 16384, bytes: 32 * 1024 * 1024}
	for _, kv := range span.Attributes() {
		if kv.Key == "gen_ai.operation.name" {
			s.operation = kv.Value.AsString()
		}
	}
	raw, _ := rawView(span)
	s.pairs = raw.pairs
	status := span.Status()
	status.Description = s.text("", status.Description)
	if hidesContent(c.TraceConfig) {
		status.Description = ""
	}
	events := append([]sdktrace.Event(nil), span.Events()...)
	s.spend(len(events), 0, 0)
	for i := range events {
		events[i].Name = s.text("", events[i].Name)
		if hidesContent(c.TraceConfig) && events[i].Name != "exception" {
			events[i].Name = RedactedValue
		}
		// The pinned SDK applies value-length limits only to span attributes,
		// not event/link values. Do not mark complete values as truncated.
		s.risk = mediaRisk(events[i].Attributes, events[i].DroppedAttributeCount, -1)
		events[i].Attributes = s.attrs(events[i].Attributes, true, 0, 0)
	}
	links := append([]sdktrace.Link(nil), span.Links()...)
	s.spend(len(links), 0, 0)
	for i := range links {
		s.risk = mediaRisk(links[i].Attributes, links[i].DroppedAttributeCount, -1)
		links[i].Attributes = s.attrs(links[i].Attributes, false, 0, 0)
		links[i].SpanContext = s.spanContext(links[i].SpanContext)
	}
	// Resource and scope attributes have no span limits, and are the same for every span of the provider.
	s.risk, s.pairs = nil, false
	r := exportResource(span.Resource(), res)
	if r != nil {
		r = resource.NewWithAttributes(s.text("", r.SchemaURL()), s.attrs(r.Attributes(), false, 0, 0)...)
	}
	scope := span.InstrumentationScope()
	scope.Name, scope.Version, scope.SchemaURL = s.text("", scope.Name), s.text("", scope.Version), s.text("", scope.SchemaURL)
	scope.Attributes = attribute.NewSet(s.attrs(scope.Attributes.ToSlice(), false, 0, 0)...)
	s.risk, s.pairs = mediaRisk(span.Attributes(), span.DroppedAttributes(), valueLimit), raw.pairs
	if own, ok := span.(sessionSpan); ok {
		s.session = &own.session
	}
	written := span.Attributes()
	if failedResult(span, s.operation) {
		written = s.resultErrors(written)
		if status.Description != "" {
			status.Description = s.resultStatus(span)
		}
	}
	attrs := s.attrs(written, false, 0, 0)
	attrs, events = capAfterReplacement(span, attrs, events, valueLimit)
	view := privateSpan{ReadOnlySpan: span, name: s.text("", span.Name()), attrs: attrs, events: events, links: links, status: status, res: r, scope: scope, ctx: s.spanContext(span.SpanContext()), parent: s.spanContext(span.Parent())}
	// Every walk and projection above is done; emission reads only the view.
	return s.emitter().span(view)
}

const (
	responsesScope  = "github.com/future-agi/traceAI/go/openai"
	errorMessageKey = "error.message"
	// The status of a failed result begins with it (setResponseError in go/openai/stream.go).
	resultErrorStatus = "error in response"
)

// failedResult reports a go/openai span of a Responses call that was answered without an HTTP error and has an error message: the
// provider's message of a failed result or of a stream's error event, which always follows the credential pair rule. A span at
// its attribute limit may have dropped both attributes, so the words go/openai begins such a status with decide too (that of an
// HTTP error begins with "HTTP").
func failedResult(span sdktrace.ReadOnlySpan, operation string) bool {
	if operation != "generate_content" || span.InstrumentationScope().Name != responsesScope {
		return false
	}
	answered, message := false, false
	for _, kv := range span.Attributes() {
		switch kv.Key {
		case "http.response.status_code":
			answered = kv.Value.AsInt64() < 400
		case errorMessageKey:
			message = true
		}
	}
	return answered && message || strings.HasPrefix(span.Status().Description, resultErrorStatus)
}

// pairText is text for a value that always follows the credential pair rule.
func (s *spanSanitizer) pairText(key, value string, risk *wire.MediaRisk) string {
	s.spend(1, len(value), 0)
	value = wire.PrivacyPairRuleString(key, value, s.secrets.replace, risk, s.registered()...)
	return sanitize(value, s.config.TraceConfig).(string)
}

// resultErrors is a failed result's attributes with the error message through the pair rule, before the walk of all of them.
func (s *spanSanitizer) resultErrors(attrs []attribute.KeyValue) []attribute.KeyValue {
	out := append([]attribute.KeyValue(nil), attrs...)
	for i, kv := range out {
		if kv.Key == errorMessageKey && kv.Value.Type() == attribute.STRING {
			out[i].Value = attribute.StringValue(s.pairText(errorMessageKey, kv.Value.AsString(), s.risk))
		}
	}
	return out
}

// resultStatus is a failed result's status text. The message at its end is read on its own, so that the provider's error code
// before it is no name of a pair.
func (s *spanSanitizer) resultStatus(span sdktrace.ReadOnlySpan) string {
	description := span.Status().Description
	for _, kv := range span.Attributes() {
		if kv.Key != errorMessageKey || kv.Value.Type() != attribute.STRING || kv.Value.AsString() == "" {
			continue
		}
		if start, found := strings.CutSuffix(description, ": "+kv.Value.AsString()); found {
			return s.text("", start) + ": " + s.pairText("", kv.Value.AsString(), nil)
		}
	}
	return s.pairText("", description, nil)
}

// spanEmitter is the final emission of one span's export view. Its one
// wire.PrivacyEmitter carries the snapshot the span's sanitizer masked with
// and charges the span's remaining byte budget; it never reads the registry.
// A string value, a string-array element and an attribute key are each one
// emitted value; a map or array attribute value (attribute.MAP or
// attribute.SLICE) is one emitted value as a whole. When a budget runs out
// (the escaped-spelling text budget or the name path budget) that value
// becomes the placeholder, never the whole span. Text without a backslash
// takes the emitter's unchanged path. The zero value emits with no secrets and
// no outer budget.
type spanEmitter struct{ emit wire.PrivacyEmitter }

// All inputs are detached, already masked export values. No capture,
// truncation or policy decision may depend on the spelling emitted here.
func (e spanEmitter) span(s privateSpan) privateSpan {
	s.name = e.emit.String(s.name)
	s.status.Description = e.emit.String(s.status.Description)
	s.attrs = e.attrs(s.attrs)
	for i := range s.events {
		ev := &s.events[i]
		ev.Name, ev.Attributes = e.emit.String(ev.Name), e.attrs(ev.Attributes)
	}
	for i := range s.links {
		l := &s.links[i]
		l.SpanContext, l.Attributes = e.context(l.SpanContext), e.attrs(l.Attributes)
	}
	s.ctx, s.parent = e.context(s.ctx), e.context(s.parent)
	e.emit.Pairs = false // As they were walked: see exportSpanLimited.
	if s.res != nil {
		s.res = resource.NewWithAttributes(e.emit.String(s.res.SchemaURL()), e.attrs(s.res.Attributes())...)
	}
	s.scope.Name, s.scope.Version, s.scope.SchemaURL = e.emit.String(s.scope.Name), e.emit.String(s.scope.Version), e.emit.String(s.scope.SchemaURL)
	s.scope.Attributes = attribute.NewSet(e.attrs(s.scope.Attributes.ToSlice())...)
	return s
}

// attrs emits keys and values; keys that coincide after emission keep one
// key (the first one's place) holding the placeholder.
func (e spanEmitter) attrs(attrs []attribute.KeyValue) []attribute.KeyValue {
	return emitAttrs(attrs, e.emit.Key, e.value)
}

// emitAttrs is attrs with the key and value emission supplied by the caller:
// the span's attributes use one emitted value per key and per value, the
// members of a map attribute value use the leaves of that one enclosing value.
func emitAttrs(attrs []attribute.KeyValue, key func(string) string, value func(attribute.Value) attribute.Value) []attribute.KeyValue {
	if len(attrs) == 0 {
		return attrs
	}
	out := make([]attribute.KeyValue, 0, len(attrs))
	seen := make(map[attribute.Key]int, len(attrs))
	for _, kv := range attrs {
		kv.Key = attribute.Key(key(string(kv.Key)))
		if index, exists := seen[kv.Key]; exists {
			out[index].Value = attribute.StringValue(wire.CredentialRedacted)
			continue
		}
		kv.Value = value(kv.Value)
		seen[kv.Key] = len(out)
		out = append(out, kv)
	}
	return out
}

func (e spanEmitter) value(v attribute.Value) attribute.Value {
	switch v.Type() {
	case attribute.STRING:
		return attribute.StringValue(e.emit.String(v.AsString()))
	case attribute.STRINGSLICE:
		values := append([]string(nil), v.AsStringSlice()...)
		for i := range values {
			values[i] = e.emit.String(values[i])
		}
		return attribute.StringSliceValue(values)
	case attribute.SLICE, attribute.MAP:
		// A map or array attribute value is one exported value: a leaf or a
		// key anywhere inside it that exhausts a budget (the escaped-spelling
		// text budget or the name path budget) makes the whole value the
		// placeholder (fail closed), as the reference exports it.
		exceeded := false
		clean := e.enclosed(v, &exceeded)
		if exceeded {
			return attribute.StringValue(wire.CredentialRedacted)
		}
		return clean
	default:
		return v
	}
}

// enclosed emits the leaves and keys of one map or array attribute value, each
// as before, and sets *exceeded when any of them exhausts a budget. After
// that no further leaf is read: the caller discards the whole value.
func (e spanEmitter) enclosed(v attribute.Value, exceeded *bool) attribute.Value {
	leaf := func(s string, key bool) string {
		if *exceeded {
			return wire.CredentialRedacted
		}
		clean, over := e.emit.Leaf(s, key)
		*exceeded = over
		return clean
	}
	switch v.Type() {
	case attribute.STRING:
		return attribute.StringValue(leaf(v.AsString(), false))
	case attribute.STRINGSLICE:
		values := append([]string(nil), v.AsStringSlice()...)
		for i := range values {
			values[i] = leaf(values[i], false)
		}
		return attribute.StringSliceValue(values)
	case attribute.SLICE:
		values := append([]attribute.Value(nil), v.AsSlice()...)
		for i := range values {
			values[i] = e.enclosed(values[i], exceeded)
		}
		return attribute.SliceValue(values...)
	case attribute.MAP:
		key := func(s string) string { return leaf(s, true) }
		member := func(value attribute.Value) attribute.Value { return e.enclosed(value, exceeded) }
		return attribute.MapValue(emitAttrs(v.AsMap(), key, member)...)
	default:
		return v
	}
}

func (e spanEmitter) context(ctx trace.SpanContext) trace.SpanContext {
	// Start from BASE's surviving members, in order. Insert prepends, so
	// rebuild in reverse. A value that becomes invalid is dropped, not repaired.
	var members [][2]string
	ctx.TraceState().Walk(func(k, v string) bool {
		// Both halves of a tracestate member are prose, never JSON documents.
		members = append(members, [2]string{e.emit.Key(k), e.emit.Key(v)})
		return true
	})
	var state trace.TraceState
	for i := len(members) - 1; i >= 0; i-- {
		if next, err := state.Insert(members[i][0], members[i][1]); err == nil {
			state = next
		}
	}
	return ctx.WithTraceState(state)
}
