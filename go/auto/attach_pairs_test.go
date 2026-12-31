package auto

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/sdk/instrumentation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

const pairValue = "venikif64"

// pairSpan writes one text with a credential pair to every surface of a span.
func pairSpan(tracer trace.Tracer, text string) {
	link := trace.Link{SpanContext: trace.NewSpanContext(trace.SpanContextConfig{TraceID: trace.TraceID{7}, SpanID: trace.SpanID{7}}), Attributes: []attribute.KeyValue{attribute.String("note", text)}}
	_, span := tracer.Start(context.Background(), "run "+text, trace.WithAttributes(attribute.String("input.value", text)), trace.WithLinks(link))
	span.SetAttributes(attribute.String("output.value", text), attribute.StringSlice("notes", []string{text}))
	span.AddEvent("event "+text, trace.WithAttributes(attribute.String("note", text)))
	span.RecordError(fmt.Errorf("failed: %s", text))
	span.SetName("renamed " + text)
	span.SetStatus(codes.Error, "failed: "+text)
	span.End()
}

// exported is what Future AGI receives for a span of the recorder on its route.
func exported(span sdktrace.ReadOnlySpan) string { return dump(exportSpan(span, Config{}, nil)) }

// The spans of the go/eino/auto blank import follow the credential pair rule on every surface, in both copies. The mark is the
// pair of the attached module and the scope of its handler: with only one of the two, a span keeps the other rule.
func TestEinoModuleSpansFollowTheCredentialPairRule(t *testing.T) {
	const text = "login with password=" + pairValue + " failed"
	const surfaces = 9 // the name, two attributes, a list, the event's name and attribute, the recorded error, the link, the status
	for _, c := range []struct {
		module, scope string
		pairs         bool
	}{{einoModule, einoScope, true}, {einoModule, "module", false}, {"genai", einoScope, false}} {
		t.Run(c.module+" "+c.scope, func(t *testing.T) {
			app, fi := both(t, nil)
			pairSpan(Attach(c.module).TracerProvider().Tracer(c.scope), text)
			for name, got := range map[string]string{"application": dump(one(t, app)), "export": exported(one(t, fi))} {
				want := captureString(text, Config{})
				if c.pairs {
					want = "login with password=<redacted>"
				}
				if n := strings.Count(got, want); n != surfaces || c.pairs && strings.Contains(got, pairValue) {
					t.Errorf("%s: %q %d times: %s", name, want, n, got)
				}
			}
		})
	}
	// The same scope on a provider of the application's own.
	rec := tracetest.NewSpanRecorder()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(rec))
	pairSpan(provider.Tracer(einoScope), text)
	if got := exported(one(t, rec)); strings.Count(got, captureString(text, Config{})) != surfaces {
		t.Errorf("a span without the attachment changed: %s", got)
	}
}

// A text that the privacy filter cannot finish does not stop the program that writes it, and the span arrives without it.
func TestModuleSpansWithAnUncheckableTextArrive(t *testing.T) {
	for _, module := range []string{einoModule, "genai"} {
		for i, text := range uncheckableTexts() {
			t.Run(fmt.Sprintf("%s text%d", module, i), func(t *testing.T) {
				app, fi := both(t, nil)
				tracer := Attach(module).TracerProvider().Tracer(einoScope)
				within(t, "the span", func() { pairSpan(tracer, text) })
				for name, span := range map[string]sdktrace.ReadOnlySpan{"application": one(t, app), "export": one(t, fi)} {
					if strings.Contains(fmt.Sprint(span.Attributes()), "sk-live-0123456789abcdef") {
						t.Errorf("%s: the text is on the span", name)
					}
				}
			})
		}
	}
}

// Ordinary sentences on those spans stay whole.
func TestEinoModuleSpansKeepOrdinaryTexts(t *testing.T) {
	for _, text := range []string{
		"The password must have 12 characters.", "Your token has expired, please sign in again.", "total tokens = 42 for the run",
		"see https://example.com/docs?page=2#top",
	} {
		app, fi := both(t, nil)
		pairSpan(Attach(einoModule).TracerProvider().Tracer(einoScope), text)
		if a, f := strings.Count(dump(one(t, app)), text), strings.Count(exported(one(t, fi)), text); a != 9 || f != 9 {
			t.Errorf("%q: %d whole texts in the application's copy, %d in the export", text, a, f)
		}
	}
}

// The rule belongs to the span: spans of both kinds written and exported at the same time each keep their own.
func TestThePairRuleBelongsToTheSpan(t *testing.T) {
	app, fi := both(t, nil)
	const text = "password=" + pairValue
	module, other := Attach(einoModule).TracerProvider().Tracer(einoScope), Attach("genai").TracerProvider().Tracer("module")
	const workers, rounds = 8, 25
	var wg sync.WaitGroup
	each := func(run func(worker, round int)) {
		for w := range workers {
			wg.Add(1)
			go func() {
				defer wg.Done()
				for r := range rounds {
					run(w, r)
				}
			}()
		}
		wg.Wait()
	}
	each(func(w, _ int) {
		if w%2 == 0 {
			pairSpan(module, text)
		} else {
			pairSpan(other, text)
		}
	})
	check := func(got, scope string) {
		want := captureString(text, Config{})
		if scope == einoScope {
			want = "password=<redacted>"
		}
		if strings.Count(got, want) != 9 || scope == einoScope && strings.Contains(got, pairValue) {
			t.Errorf("%s: %s", scope, got)
		}
	}
	spans := fi.Ended()
	if len(spans) != workers*rounds || len(app.Ended()) != len(spans) {
		t.Fatalf("%d and %d spans", len(app.Ended()), len(spans))
	}
	for _, span := range app.Ended() {
		check(dump(span), span.InstrumentationScope().Name)
	}
	result := tracetest.SpanStub{
		InstrumentationScope: instrumentation.Scope{Name: responsesScope},
		Attributes: []attribute.KeyValue{attribute.String("gen_ai.operation.name", "generate_content"), attribute.Int("http.response.status_code", 200),
			attribute.String("error.message", text), attribute.String("input.value", text)},
	}.Snapshot()
	each(func(w, r int) {
		span := spans[w*rounds+r]
		check(exported(span), span.InstrumentationScope().Name)
		// A failed result reads one attribute with the rule and the others without it.
		out := exportSpan(result, Config{}, nil)
		if message, input := spanAttr(out, "error.message").AsString(), spanAttr(out, "input.value").AsString(); message != "password=<redacted>" || input != captureString(text, Config{}) {
			t.Errorf("result: %q, %q", message, input)
		}
	})
}
