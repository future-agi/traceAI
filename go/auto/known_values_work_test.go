package auto

import (
	"fmt"
	"runtime"
	"strings"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/sdk/instrumentation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// A process that has seen many credentials exports a span with the work of a process that has seen few, whichever rules read the
// texts of the span. The work is counted in allocations and their bytes, which do not depend on the machine: a list or a search
// per known value shows as thousands of allocations, an index made again for a text as many bytes.
func TestExportWorkDoesNotGrowWithKnownValues(t *testing.T) {
	forget := func() {
		processSecrets.mu.Lock()
		defer processSecrets.mu.Unlock()
		processSecrets.values = nil
		processSecrets.lru.Init()
		processSecrets.cached.Store(nil)
	}
	know := func(values int) {
		forget()
		for i := range values {
			RegisterSecret(fmt.Sprintf("SYNTHETIC-value-%04d", i))
		}
	}
	t.Cleanup(forget)
	const pair = "login with password=" + pairValue + " and SYNTHETIC-value-0001 failed"
	attributes := []attribute.KeyValue{
		attribute.String("gen_ai.span.kind", "LLM"),
		attribute.String("input.value", `{"messages":[{"role":"user","content":"Read C:\\data\\new and https://docs.example.com/a?page=2 for \u00e9lan."}]}`),
		attribute.String("output.value", `He said "yes" at \u0031 o'clock, see https://docs.example.com/a?page=2&sort=asc or C:\data`),
		attribute.String("url.full", "https://api.example.com/v1/chat/completions?session_token=SYNTHETIC-value-0000&page=1"),
		attribute.StringSlice("app.list", []string{"one", "two", `three \ four`, "SYNTHETIC-value-0001"}),
	}
	failed := append([]attribute.KeyValue{attribute.String("gen_ai.operation.name", "generate_content"),
		attribute.Int("http.response.status_code", 200), attribute.String("error.message", pair)}, attributes...)
	module := append([]attribute.KeyValue{attribute.String("note", pair)}, attributes...)
	for _, c := range []struct {
		name string
		span sdktrace.ReadOnlySpan
	}{
		{"client", tracetest.SpanStub{Name: "chat example", Attributes: attributes}.Snapshot()},
		{"failed result", tracetest.SpanStub{Name: "chat example", InstrumentationScope: instrumentation.Scope{Name: responsesScope}, Attributes: failed}.Snapshot()},
		{"eino module", rawSpan{pairs: true}.with(tracetest.SpanStub{Name: "chat example", Attributes: module}.Snapshot())},
	} {
		t.Run(c.name, func(t *testing.T) {
			work := func(values int) (allocations, bytes float64) {
				t.Helper()
				know(values)
				const runs = 20
				var begin, end runtime.MemStats
				count := testing.AllocsPerRun(runs, func() {
					if begin.TotalAlloc == 0 { // after the first call, which AllocsPerRun does not count and which makes the index
						for _, kv := range exportSpan(c.span, Config{}, nil).Attributes() {
							if text := kv.Value.Emit(); strings.Contains(text, "SYNTHETIC-value-") || strings.Contains(text, pairValue) {
								t.Errorf("%s holds a known value or the value of a pair: %s", kv.Key, text)
							}
						}
						runtime.ReadMemStats(&begin)
						return
					}
					exportSpan(c.span, Config{}, nil)
				})
				runtime.ReadMemStats(&end)
				return count, float64(end.TotalAlloc-begin.TotalAlloc) / runs
			}
			few, fewBytes := work(2)
			many, manyBytes := work(secretLimit)
			t.Logf("allocations with 2 known values: %.0f (%.0f bytes), with %d: %.0f (%.0f bytes)", few, fewBytes, secretLimit, many, manyBytes)
			if many > 1.5*few || manyBytes > 1.5*fewBytes {
				t.Errorf("an export with %d known values makes %.0f allocations of %.0f bytes, one with 2 makes %.0f of %.0f", secretLimit, many, manyBytes, few, fewBytes)
			}
		})
	}
}
