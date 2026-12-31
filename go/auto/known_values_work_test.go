package auto

import (
	"fmt"
	"strings"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// A process that has seen many credentials exports a span with the work of a process that has seen few. The work is counted in
// allocations, which do not depend on the machine: a list or a search per known value shows as thousands of them.
func TestExportWorkDoesNotGrowWithKnownValues(t *testing.T) {
	span := tracetest.SpanStub{
		Name: "chat example",
		Attributes: []attribute.KeyValue{
			attribute.String("gen_ai.span.kind", "LLM"),
			attribute.String("input.value", `{"messages":[{"role":"user","content":"Read C:\\data\\new and https://docs.example.com/a?page=2 for \u00e9lan."}]}`),
			attribute.String("output.value", `He said "yes" at \u0031 o'clock, see https://docs.example.com/a?page=2&sort=asc or C:\data`),
			attribute.String("url.full", "https://api.example.com/v1/chat/completions?session_token=SYNTHETIC-value-0000&page=1"),
			attribute.StringSlice("app.list", []string{"one", "two", `three \ four`, "SYNTHETIC-value-0001"}),
		},
	}.Snapshot()
	forget := func() {
		processSecrets.mu.Lock()
		defer processSecrets.mu.Unlock()
		processSecrets.values = nil
		processSecrets.lru.Init()
		processSecrets.cached.Store(nil)
	}
	t.Cleanup(forget)
	work := func(values int) float64 {
		t.Helper()
		forget()
		for i := range values {
			RegisterSecret(fmt.Sprintf("SYNTHETIC-value-%04d", i))
		}
		return testing.AllocsPerRun(20, func() {
			for _, kv := range exportSpan(span, Config{}, nil).Attributes() {
				if text := kv.Value.Emit(); strings.Contains(text, "SYNTHETIC-value-") {
					t.Errorf("%s holds a known value: %s", kv.Key, text)
				}
			}
		})
	}
	few, many := work(2), work(secretLimit)
	t.Logf("allocations with 2 known values: %.0f, with %d: %.0f", few, secretLimit, many)
	if many > 1.5*few {
		t.Errorf("an export with %d known values makes %.0f allocations, one with 2 makes %.0f", secretLimit, many, few)
	}
}
