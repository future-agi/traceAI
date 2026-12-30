package auto

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"reflect"
	"regexp"
	"strconv"
	"strings"
	"testing"

	"github.com/future-agi/traceAI/go/auto/internal/wire"
	"go.opentelemetry.io/otel/attribute"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	commonpb "go.opentelemetry.io/proto/otlp/common/v1"
)

// Exercise the wire Build -> scrubResult capture, the SDK's real rune cut,
// and finally the export. No transport is involved.
func TestEscapedPairBeforeAndAfterSDKTruncation(t *testing.T) {
	const limit = 1000
	text := "Order for Bartholomew Fitzgerald shipped. cfg password" + "\\" + "u003d" + strings.Repeat("q", 1200)
	quoted, err := json.Marshal(text)
	if err != nil {
		t.Fatal(err)
	}
	req := wire.Request{Method: "POST", URL: "https://api.openai.com/v1/chat/completions", Body: []byte(`{"model":"example","messages":[]}`)}
	result := wire.Build(wire.Find(req.Method, req.URL), req, wire.Response{Status: 200, Body: []byte(`{"choices":[{"message":{"role":"assistant","content":` + string(quoted) + `}}]}`)})
	hidden := "Order for Bartholomew Fitzgerald shipped. cfg password" + "\\" + "u003d" + wire.CredentialRedacted
	if len(text) != 1260 || result == nil || result.Attributes["output.value"] != hidden {
		t.Fatal("capture did not hide the escaped pair alone")
	}
	limits := sdktrace.NewSpanLimits()
	limits.AttributeValueLengthLimit = limit
	rec := tracetest.NewSpanRecorder()
	provider := sdktrace.NewTracerProvider(sdktrace.WithRawSpanLimits(limits), sdktrace.WithSpanProcessor(rec))
	t.Cleanup(func() { _ = provider.Shutdown(context.Background()) })
	_, span := provider.Tracer("capture").Start(context.Background(), "chat")
	span.SetAttributes(attribute.String("output.value", result.Attributes["output.value"].(string)), attribute.String("output.mime_type", "text/plain"))
	span.End()
	if got := spanAttr(exportSpanLimited(rec.Ended()[0], Config{}, nil, limit), "output.value").AsString(); got != hidden {
		t.Fatalf("the hidden pair is short enough for the limit: %q", got)
	}
	// The host's own value is cut by the SDK before anything is hidden: what is left of it takes the fail-closed path.
	_, span = provider.Tracer("host").Start(context.Background(), "chat")
	span.SetAttributes(attribute.String("output.value", text))
	span.End()
	original := rec.Ended()[1]
	if got := spanAttr(original, "output.value").AsString(); got != text[:limit] {
		t.Fatalf("SDK did not cut the value at %d", limit)
	}
	if got := spanAttr(exportSpanLimited(original, Config{}, nil, limit), "output.value").AsString(); got != "<omitted: media>" {
		t.Fatal("export did not apply the truncated payload omission")
	}
}

func TestExportCapsARestoredValueAfterTheRule(t *testing.T) {
	eq := "\\" + "u003d"
	key := strings.Repeat("z", 140) + eq + ".audio"
	const note = "call notes for Tuesday"
	const limit = 1000
	text := "cfg token" + eq + "Xk9q2mZr7tLw84Qa " + strings.Repeat("ab cd ", 200) + "model=keep call me at noon"
	raw := rawSpan{attrs: map[attribute.Key]attribute.Value{"note": attribute.StringValue(text)}}
	stub := tracetest.SpanStub{Attributes: []attribute.KeyValue{attribute.String(key, note), attribute.String("note", text[:limit])}}
	out := exportSpanLimited(raw.with(stub.Snapshot()), Config{}, nil, limit)
	if got := spanAttr(out, key).AsString(); got != "<omitted: media>" {
		t.Fatalf("media path decision did not hold for the key: %q", got)
	}
	if got, start := spanAttr(out, "note").AsString(), "cfg token"+eq+wire.CredentialRedacted+" ab cd "; !strings.HasPrefix(got, start) || len(got) != limit {
		t.Fatalf("restored attribute was not hidden and capped: %d characters %q", len(got), got)
	}

	// Inside a JSON-string value the key keeps its spelling, and the leaf is
	// decided on its .audio path.
	encoded, err := json.Marshal(map[string]string{key: note})
	if err != nil {
		t.Fatal(err)
	}
	stub.Attributes = []attribute.KeyValue{attribute.String("doc", string(encoded))}
	got := spanAttr(exportSpan(stub.Snapshot(), Config{}, nil), "doc").AsString()
	var parsed map[string]string
	if json.Unmarshal([]byte(got), &parsed) != nil || len(parsed) != 1 || parsed[key] != "<omitted: media>" {
		t.Fatal("document key or media omission changed")
	}
}

// The export walks native OTel containers as containers, not as reserialized
// JSON. Distinct keys that now coincide must lose both values.
func TestNestedAttributeCollisions(t *testing.T) {
	var registry secretRegistry
	registry.register("SECRET-ONE")
	registry.register("SECRET-TWO")
	fields := []attribute.KeyValue{
		attribute.String("by SECRET-ONE", "first"),
		attribute.String("by SECRET-TWO", "second"),
		attribute.StringSlice("notes", []string{"see SECRET-ONE", "keep"}),
	}
	s := &spanSanitizer{secrets: registry.snapshot(), nodes: 1000, bytes: 10000}
	out := s.attrs([]attribute.KeyValue{{Key: "list", Value: attribute.SliceValue(attribute.MapValue(fields...))}}, false, 0, 0)
	got := out[0].Value.AsSlice()[0].AsMap()
	if len(got) != 2 {
		t.Fatalf("got %d fields; want a collision and a string array", len(got))
	}
	for _, kv := range got {
		switch string(kv.Key) {
		case "by " + wire.CredentialRedacted:
			if kv.Value.AsString() != wire.CredentialRedacted {
				t.Fatal("colliding map key kept a value")
			}
		case "notes":
			if notes := kv.Value.String(); strings.Contains(notes, "SECRET-ONE") || !strings.Contains(notes, "see "+wire.CredentialRedacted) || !strings.Contains(notes, "keep") {
				t.Fatalf("string array did not keep its other leaves: %s", notes)
			}
		default:
			t.Fatalf("unexpected key %q", kv.Key)
		}
	}
}

// A trace state member that grows past the W3C limit of 256 characters when its
// credential is replaced is dropped, not repaired.
func TestExportStateValidatesAfterTheRule(t *testing.T) {
	const pair = "password:Xk9q2m"
	st, err := trace.ParseTraceState("first=ok,grows=" + strings.Repeat("a", 255-len(pair)) + " " + pair + ",last=" + pair)
	if err != nil {
		t.Fatal(err)
	}
	s := &spanSanitizer{secrets: processSecrets.snapshot(), nodes: 1000, bytes: 10000}
	state := s.spanContext(trace.NewSpanContext(trace.SpanContextConfig{TraceState: st})).TraceState()
	if state.Len() != 2 || state.Get("first") != "ok" || state.Get("last") != "password:"+wire.CredentialRedacted {
		t.Fatalf("exported trace state %q", state.String())
	}
}

// The two rc2f verifier reproductions: headerless PCM in a nested tool-argument
// JSON string (MIME before/after the payload), and a quoted ftyp literal in JSON
// or exception prose. All payloads are synthetic, and all exports are loopback.
type failClosedFixture struct{ key, value, payload string }

func failClosedFixtures() []failClosedFixture {
	pcm := base64.StdEncoding.EncodeToString(bytes.Repeat([]byte{0, 17, 34, 51}, 45))
	ftyp := base64.StdEncoding.EncodeToString(append([]byte{0, 0, 0, 24, 'f', 't', 'y', 'p', 'i', 's', 'o', 'm'}, bytes.Repeat([]byte{0, 17, 34, 51}, 18)...))
	var fixtures []failClosedFixture
	for i, clip := range []string{
		`{"clip":{"mimeType":"audio/L16","data":"` + pcm + `"}}`,
		`{"clip":{"data":"` + pcm + `","mimeType":"audio/L16"}}`,
	} {
		args, _ := json.Marshal(clip)
		value := `[{"role":"assistant","tool_calls":[{"function":{"name":"play","arguments":` + string(args) + `}}]},{"role":"user","content":"` + strings.Repeat("tail ", 60) + `"}]`
		// Keep the verifier's 647-character framing, with all named limits
		// cutting either the argument itself or the later ordinary message.
		value = value[:644] + `"}]`
		key := []string{"gen_ai.input.messages", "app.request"}[i]
		fixtures = append(fixtures, failClosedFixture{key, value, pcm})
	}
	return append(fixtures,
		failClosedFixture{"app.blob", `"` + ftyp + `"`, ftyp},
		failClosedFixture{"exception.message", `upload failed: "` + ftyp + `"`, ftyp})
}

func failClosedStrings(t *testing.T, v attribute.Value) []string {
	t.Helper()
	switch v.Type() {
	case attribute.STRING:
		return []string{v.AsString()}
	case attribute.STRINGSLICE:
		return v.AsStringSlice()
	case attribute.SLICE:
		var out []string
		for _, item := range v.AsSlice() {
			out = append(out, failClosedStrings(t, item)...)
		}
		return out
	case attribute.MAP:
		var out []string
		for _, item := range v.AsMap() {
			out = append(out, failClosedStrings(t, item.Value)...)
		}
		return out
	}
	t.Fatalf("string value/structure lost: %v", v.Type())
	return nil
}

var failClosedMarkers = regexp.MustCompile(`<(?:omitted: [^>]*|redacted)>`)

func checkFailClosedValue(t *testing.T, fixture failClosedFixture, limit int, values []string) {
	t.Helper()
	if len(values) == 0 {
		t.Fatal("attribute value dropped instead of scrubbed")
	}
	cut := fixture.value
	if limit >= 0 && limit < len(cut) {
		cut = cut[:limit]
	}
	start := strings.Index(fixture.value, fixture.payload)
	retained := min(len(fixture.payload), max(0, len(cut)-start))
	for _, got := range values {
		// Check every eight-character window, not only the payload prefix: a
		// registry marker or nested rewrite must not expose a later fragment.
		plain := failClosedMarkers.ReplaceAllString(got, " ")
		for start := 0; start+8 <= retained; start++ {
			if strings.Contains(plain, fixture.payload[start:start+8]) {
				t.Fatalf("%s at limit %d leaked a media run: %q", fixture.key, limit, got)
			}
		}
		if retained >= 8 && !strings.Contains(got, "<omitted:") {
			t.Fatalf("%s at limit %d lost its omission marker: %q", fixture.key, limit, got)
		}
	}
}

// Named reproductions use the real FI OTLP route on both ownership modes and
// every OTel value representation. Events/links are complete in this SDK and
// must continue to use precise catalog recognition, not the lexical fallback.
func TestFailClosedReproductionsOTLP(t *testing.T) {
	for _, owned := range []bool{false, true} {
		for _, limit := range []int{-1, 10, 25, 34, 42, 53, 57, 377, 527, 637} {
			t.Run(fmt.Sprintf("owned=%v/limit=%d", owned, limit), func(t *testing.T) {
				tracer, host, received := rc2Destination(t, owned, map[string]int{"length": limit})
				for _, rep := range []string{"string", "string-array", "generic-slice", "native-map"} {
					var attrs []attribute.KeyValue
					for _, fixture := range failClosedFixtures() {
						attrs = append(attrs, rc2cAttr(rep, fixture.key, fixture.value))
					}
					attrs = append(attrs, attribute.String("app.ordinary", "ordinary_identifier_123456789"))
					_, span := tracer.Start(context.Background(), rep, trace.WithLinks(trace.Link{SpanContext: trace.NewSpanContext(trace.SpanContextConfig{TraceID: trace.TraceID{1}, SpanID: trace.SpanID{1}}), Attributes: attrs}))
					span.SetAttributes(attrs...)
					span.AddEvent("event", trace.WithAttributes(attrs...))
					span.End()
				}
				request := flushedPrivacyExport(t, received)
				for _, rep := range []string{"string", "string-array", "generic-slice", "native-map"} {
					for _, fixture := range failClosedFixtures() {
						for _, surface := range []string{"span", "event", "link"} {
							v, ok := rc2bAttr(request, rep, surface, fixture.key)
							if !ok {
								t.Fatalf("%s/%s: lost %s", rep, surface, fixture.key)
							}
							var texts []string
							rc2AnyValues(v, func(v *commonpb.AnyValue) {
								if s, ok := v.Value.(*commonpb.AnyValue_StringValue); ok {
									texts = append(texts, s.StringValue)
								}
							})
							effective := limit
							if surface != "span" {
								effective = -1
							}
							checkFailClosedValue(t, fixture, effective, texts)
						}
					}
					for _, surface := range []string{"event", "link"} {
						v, _ := rc2bAttr(request, rep, surface, "app.ordinary")
						if v.GetStringValue() != "ordinary_identifier_123456789" {
							t.Fatalf("complete %s value changed: %q", surface, v.GetStringValue())
						}
					}
				}
				if host != nil {
					for _, span := range host.Ended() {
						for _, fixture := range failClosedFixtures() {
							want := fixture.value
							if limit >= 0 {
								want = want[:min(limit, len(want))]
							}
							for _, got := range failClosedStrings(t, spanAttr(span, fixture.key)) {
								if got != want {
									t.Fatal("agent mutated the host's original span")
								}
							}
						}
					}
				}
			})
		}
	}
}

// Sweep every SDK cut, not just the previously reproduced positions. A real
// registered agent destination (custom processor) exercises the same S1 export
// boundary without thousands of loopback collectors. No provider internals are
// mutated to change limits; each case initializes a fresh provider.
func TestFailClosedEverySDKCut(t *testing.T) {
	fixtures := failClosedFixtures()
	controls := failClosedOrdinaryAttributes()
	maxLength := 0
	for _, f := range fixtures {
		maxLength = max(maxLength, len(f.value))
	}
	for _, owned := range []bool{false, true} {
		for limit := 0; limit <= maxLength+1; limit++ {
			t.Run(fmt.Sprintf("owned=%v/cut=%d", owned, limit), func(t *testing.T) {
				if owned {
					ownedRegressionSetup(t)
				} else {
					exporterRegressionSetup(t)
				}
				t.Setenv("OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT", strconv.Itoa(limit))
				sink, host := tracetest.NewSpanRecorder(), tracetest.NewSpanRecorder()
				opts := []Option{WithSpanProcessor(sink)}
				if !owned {
					p := sdktrace.NewTracerProvider()
					t.Cleanup(func() { _ = p.Shutdown(context.Background()) })
					opts = append(opts, WithTracerProvider(p))
				}
				if _, err := InitForTest(context.Background(), opts...); err != nil {
					t.Fatal(err)
				}
				p := agent.current.provider
				if agent.current.owned != owned {
					t.Fatal("wrong provider ownership")
				}
				p.RegisterSpanProcessor(host)
				for _, rep := range []string{"string", "string-array", "generic-slice", "native-map"} {
					var attrs []attribute.KeyValue
					for _, f := range fixtures {
						attrs = append(attrs, rc2cAttr(rep, f.key, f.value))
					}
					attrs = append(attrs, controls...)
					_, span := p.Tracer("app").Start(context.Background(), rep)
					// Include the agent projection before the SDK container too.
					span.SetAttributes(budgetAttributes(attrs, 32)...)
					span.End()
				}
				if len(sink.Ended()) != 4 || len(host.Ended()) != 4 {
					t.Fatal("span lost or duplicated")
				}
				for i, span := range sink.Ended() {
					for _, control := range controls {
						if !truncatedValue(control.Value, limit, 0) && !reflect.DeepEqual(spanAttr(span, string(control.Key)), control.Value) {
							t.Fatalf("complete sibling %s changed at limit %d", control.Key, limit)
						}
					}
					for _, f := range fixtures {
						value := spanAttr(span, f.key)
						original := spanAttr(host.Ended()[i], f.key)
						if value.Type() != original.Type() {
							t.Fatalf("%s: attribute representation lost", f.key)
						}
						checkFailClosedValue(t, f, limit, failClosedStrings(t, value))
						for _, raw := range failClosedStrings(t, original) {
							if raw != f.value[:min(limit, len(f.value))] {
								t.Fatalf("%s: host value changed or SDK did not cut", f.key)
							}
						}
					}
				}
			})
		}
	}
}

func failClosedOrdinaryAttributes() []attribute.KeyValue {
	return []attribute.KeyValue{
		attribute.String("app.word", "hellohellohellohellohello"),
		attribute.String("app.id", "identifier_0123456789"),
		attribute.String("app.number", "12345678901234567890"),
		attribute.String("app.note", "short ordinary prose stays unchanged"),
		attribute.String("app.json", `{"arguments":"{\"blob\":\"AbCdEf012\"}"}`),
		attribute.String("app.prefix", "data:audio/L16"),
		attribute.StringSlice("app.strings", []string{"AbCdEf012", "ordinary"}),
		attribute.Slice("app.slice", attribute.StringValue("AbCdEf012")),
		attribute.Map("app.map", attribute.String("item", "AbCdEf012")),
		attribute.Int64("app.integer", 123456789),
	}
}

func TestFailClosedUntruncatedOrdinaryAttributes(t *testing.T) {
	attrs := failClosedOrdinaryAttributes()
	for _, limit := range []int{-1, 1000} {
		s := &spanSanitizer{secrets: noSecrets, nodes: 16384, bytes: 32 * 1024 * 1024, risk: mediaRisk(attrs, 0, limit)}
		if got := s.attrs(attrs, false, 0, 0); !reflect.DeepEqual(got, attrs) {
			t.Fatalf("complete attributes changed (limit %d): %v", limit, got)
		}
	}
	// One cut string in a native tree does not taint complete siblings, even
	// when they are themselves base64-shaped, nor unrelated scalar attributes.
	values := map[string]any{"app.note": "failed: AbCdEf012", "app.other": "AbCdEf012", "app.tree": []any{"AbCdEf012", "failed: AbCdEf012"}}
	got := wire.PrivacyValueFailClosed(values, "", nil, nil, wire.MediaRisk{Truncated: func(s string) bool { return len(s) == 17 }}).(map[string]any)
	if got["app.other"] != values["app.other"] || got["app.tree"].([]any)[0] != "AbCdEf012" {
		t.Fatalf("cut state escaped to complete siblings: %v", got)
	}
}
