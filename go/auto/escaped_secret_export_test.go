package auto

import (
	"context"
	"reflect"
	"strings"
	"testing"

	"github.com/future-agi/traceAI/go/auto/internal/wire"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// A registered secret in a one-layer JSON-escaped spelling reaches final emit
// through the exporter. The span name, an attribute key and an attribute value
// each export as the placeholder; a second export of that result is identical;
// a look-alike that decodes to another value stays as written.
func TestExporterEscapedRegisteredSecret(t *testing.T) {
	const secret = "FABLE/123"
	const escaped = `FABLE\/123`
	const lookalike = `FaBLE\/123` // decodes to FaBLE/123: not the registered value
	const note = "plain note"
	RegisterSecret(secret)

	export := func(span sdktrace.ReadOnlySpan) tracetest.SpanStub {
		t.Helper()
		sink := tracetest.NewInMemoryExporter()
		exporter := resourceExporter{SpanExporter: sink, res: resource.Empty()}
		if err := exporter.ExportSpans(context.Background(), []sdktrace.ReadOnlySpan{span}); err != nil {
			t.Fatal(err)
		}
		spans := sink.GetSpans()
		if len(spans) != 1 {
			t.Fatalf("exported %d spans; want 1", len(spans))
		}
		return spans[0]
	}

	stub := tracetest.SpanStub{
		Name: escaped,
		Attributes: []attribute.KeyValue{
			attribute.String(escaped, note),
			attribute.String("app.note", escaped),
			attribute.String(lookalike, note),
			attribute.String("app.lookalike", lookalike),
		},
	}
	first := export(stub.Snapshot())
	want := []attribute.KeyValue{
		attribute.String(wire.CredentialRedacted, note),
		attribute.String("app.note", wire.CredentialRedacted),
		attribute.String(lookalike, note),
		attribute.String("app.lookalike", lookalike),
	}
	if first.Name != wire.CredentialRedacted {
		t.Fatalf("span name exported as %q; want the placeholder", first.Name)
	}
	if !reflect.DeepEqual(first.Attributes, want) {
		t.Fatalf("attributes exported as %v; want %v", first.Attributes, want)
	}
	texts := []string{first.Name}
	for _, kv := range first.Attributes {
		texts = append(texts, string(kv.Key), kv.Value.AsString())
	}
	for _, text := range texts {
		if strings.Contains(text, "FABLE") || strings.Contains(text, `FABLE`) {
			t.Fatalf("registered secret survived export in %q", text)
		}
	}

	second := export(first.Snapshot())
	if second.Name != first.Name || !reflect.DeepEqual(second.Attributes, first.Attributes) {
		t.Fatalf("second export changed the result: %q %v -> %q %v", first.Name, first.Attributes, second.Name, second.Attributes)
	}
}

// Final emission charges the span's own byte budget. Exhaustion redacts each
// escaped value it reaches, never the whole span; text without a backslash
// takes the unchanged path and is not charged.
func TestEmitterBudgetRedactsEnclosingValue(t *testing.T) {
	const plain = "no backslash here, and longer than the remaining budget"
	s := &spanSanitizer{secrets: noSecrets, nodes: 16384, bytes: 8}
	got := s.emitter().attrs([]attribute.KeyValue{
		attribute.String("plain", plain),
		attribute.String("escaped", `a\/b runs past the remaining budget`),
		attribute.StringSlice("list", []string{"keep", `x\/y runs past the remaining budget`}),
	})
	want := []attribute.KeyValue{
		attribute.String("plain", plain),
		attribute.String("escaped", wire.CredentialRedacted),
		attribute.StringSlice("list", []string{"keep", wire.CredentialRedacted}),
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v; want %v", got, want)
	}
}
