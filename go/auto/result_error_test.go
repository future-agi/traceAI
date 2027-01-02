package auto

import (
	"context"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/sdk/instrumentation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// The provider's message of a failed Responses result or of a stream's error event follows the credential pair rule in
// error.message and in the status text; the error code before it and every other text of the span stay as they are.
func TestResultErrorFollowsTheCredentialPairRule(t *testing.T) {
	const start = "error in response invalid_api_key"
	export := func(scope, operation string, status int, message, description string, c Config) (string, string, string) {
		stub := tracetest.SpanStub{
			InstrumentationScope: instrumentation.Scope{Name: scope},
			Attributes: []attribute.KeyValue{
				attribute.String("gen_ai.span.kind", "LLM"), attribute.String("gen_ai.operation.name", operation),
				attribute.Int("http.response.status_code", status), attribute.String("input.value", "note "+message), attribute.String("error.message", message),
			},
			Status: sdktrace.Status{Code: codes.Error, Description: description},
		}
		out := exportSpan(stub.Snapshot(), c, nil)
		return spanAttr(out, "error.message").AsString(), out.Status().Description, spanAttr(out, "input.value").AsString()
	}
	const object = "login failed for User(name=ann, password=venikif64)"
	for _, c := range []struct{ message, want string }{
		{object, "login failed for User(name=ann, password=<redacted>"},
		{"connect postgres://app:venikif64@db.example.com/app failed", "connect postgres://<redacted>@db.example.com/app failed"},
		{`{"message": "password=venikif64", "db_pass": "venikif64"}`, `{"message":"password=<redacted>","db_pass":"<redacted>"}`},
		{"Your token has expired, please sign in again.", "Your token has expired, please sign in again."},
		{"The password must have 12 characters.", "The password must have 12 characters."},
		{"The server had an error while processing your request.", "The server had an error while processing your request."},
	} {
		message, status, input := export(responsesScope, "generate_content", 200, c.message, start+": "+c.message, Config{})
		if message != c.want || status != start+": "+c.want {
			t.Errorf("%q:\n message %q\n  status %q\n    want %q", c.message, message, status, c.want)
		}
		if _, _, plain := export("app", "chat", 200, c.message, "", Config{}); input != plain {
			t.Errorf("the input changed: %q; want %q", input, plain)
		}
	}
	// A status text that does not end in the message is read as a whole.
	if _, status, _ := export(responsesScope, "generate_content", 200, "cut", "failed: "+object, Config{}); status != "failed: login failed for User(name=ann, password=<redacted>" {
		t.Errorf("status %q", status)
	}
	if message, status, _ := export(responsesScope, "generate_content", 200, object, start+": "+object, Config{TraceConfig: TraceConfig{HideInputs: true}}); status != "" || message == object {
		t.Errorf("hidden content: message %q, status %q", message, status)
	}
	for _, other := range []struct {
		scope, operation string
		status           int
	}{{responsesScope, "generate_content", 400}, {responsesScope, "chat", 200}, {responsesScope, "embeddings", 200}, {"app", "generate_content", 200}, {wireScope, "generate_content", 200}} {
		if message, status, _ := export(other.scope, other.operation, other.status, object, "failed: "+object, Config{}); message != captureString(object, Config{}) || status != captureString("failed: "+object, Config{}) {
			t.Errorf("%v: message %q, status %q", other, message, status)
		}
	}
	// A long conversation fills the span up to the provider's attribute limit, and the attributes written last are dropped: first
	// error.message, then the answer's status code too. The status text is still sent.
	for name, limit := range map[string]int{"both kept": 5, "error.message dropped": 4, "status code dropped too": 3} {
		exporter := tracetest.NewInMemoryExporter()
		limits := sdktrace.NewSpanLimits()
		limits.AttributeCountLimit = limit
		provider := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exporter), sdktrace.WithRawSpanLimits(limits))
		_, span := provider.Tracer(responsesScope).Start(context.Background(), "generate_content m")
		span.SetAttributes(attribute.String("gen_ai.operation.name", "generate_content"), attribute.String("gen_ai.input.messages.0.message.role", "user"),
			attribute.String("gen_ai.input.messages.0.message.content", "why does the job fail?"))
		span.SetAttributes(attribute.Int("http.response.status_code", 200))
		span.SetAttributes(attribute.String("error.message", object))
		span.SetStatus(codes.Error, "error in response server_error: "+object)
		span.End()
		stub := exporter.GetSpans()[0]
		if len(stub.Attributes) != limit || stub.DroppedAttributes != 5-limit {
			t.Fatalf("%s: %d attributes, %d dropped", name, len(stub.Attributes), stub.DroppedAttributes)
		}
		if got := exportSpan(stub.Snapshot(), Config{}, nil).Status().Description; got != "error in response server_error: login failed for User(name=ann, password=<redacted>" {
			t.Errorf("%s: status %q", name, got)
		}
	}
	// Without an answer, or without a message, the span has no error text of a provider.
	kind, answered := attribute.String("gen_ai.operation.name", "generate_content"), attribute.Int("http.response.status_code", 200)
	for _, attrs := range [][]attribute.KeyValue{{kind}, {kind, answered}, {kind, attribute.String("error.message", object)}} {
		stub := tracetest.SpanStub{InstrumentationScope: instrumentation.Scope{Name: responsesScope}, Attributes: attrs, Status: sdktrace.Status{Code: codes.Error, Description: object}}
		if got := exportSpan(stub.Snapshot(), Config{}, nil).Status().Description; got != captureString(object, Config{}) {
			t.Errorf("%v: status %q", attrs, got)
		}
	}
}
