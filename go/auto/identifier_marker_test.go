package auto

import (
	"context"
	"strings"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// madeUpKey has the form of a provider key.
func madeUpKey(letter string) string { return "sk-" + strings.Repeat(letter, 24) }

// The value is the same in every traceAI agent.
func TestIdentifierMarkerIsMadeWithTheSecretKey(t *testing.T) {
	id := "user of " + madeUpKey("a")
	const want = "<API_KEY:4d2c56fac0e3>"
	if got := identifierMarker(id, Config{APIKey: "test-api-key", SecretKey: "test-secret-key"}); got != want {
		t.Errorf("with the secret key: %s, want %s", got, want)
	}
	if got := identifierMarker(id, Config{APIKey: "test-secret-key"}); got != want {
		t.Errorf("without a secret key the API key counts: %s, want %s", got, want)
	}
	first, second := identifierMarker(id, Config{}), identifierMarker(id, Config{})
	if first == want || first != second || !identifierMark.MatchString(first) {
		t.Errorf("without a key: %s and %s, want one marker of this process", first, second)
	}
}

func TestIdentifiersThatHoldACredentialBecomeMarkers(t *testing.T) {
	const secret = "registered-id-secret-1"
	registry := &secretRegistry{}
	registry.register(secret)
	config := Config{SecretKey: "test-secret-key"}
	export := func(key, value string) string {
		s := &spanSanitizer{config: config, secrets: registry.snapshot(), nodes: 16384, bytes: 32 * 1024 * 1024}
		if key == "session.id" {
			s.session = &value
		}
		out := s.attrs([]attribute.KeyValue{attribute.String(key, value), attribute.String("note", "kept")}, false, 0, 0)
		if len(out) != 2 || out[1].Value.AsString() != "kept" {
			t.Fatalf("%s: %v", key, out)
		}
		return out[0].Value.AsString()
	}
	for _, key := range []string{"session.id", "user.id", "gen_ai.conversation.id", "conversation.id"} {
		seen := map[string]bool{}
		for _, id := range []string{"visit " + secret, "visit 2 " + secret, "visit " + madeUpKey("a"), "visit " + madeUpKey("b")} {
			got := export(key, id)
			if got != identifierMarker(id, config) || seen[got] {
				t.Errorf("%s %q: %q", key, id, got)
			}
			seen[got] = true
			if again := export(key, got); again != got {
				t.Errorf("%s: a second export changes %q to %q", key, got, again)
			}
		}
		for _, id := range []string{"checkout-session-42", "maria@example.com", "b0c7a5f2-1d2e-4f60-9a43-6d1a1f0a7c11", "tenant 4: token of the day"} {
			if got := export(key, id); got != id {
				t.Errorf("%s %q: %q", key, id, got)
			}
		}
	}
}

// Through a request: the id is read before any other rule changes it, so the same id has the same marker everywhere.
func TestIdentifierMarkerReachesEveryExportPath(t *testing.T) {
	id := "visit of " + madeUpKey("c") + " and registered-id-secret-2"
	RegisterSecret("registered-id-secret-2")
	want := identifierMarker(id, Config{SecretKey: "SESSION_ORIGIN_FI_SECRET"})
	for _, queued := range []bool{true, false} {
		got, ok := exportedSessionID(t, ContextWithSessionID(context.Background(), id), queued, sdktrace.NewSpanLimits())
		if !ok || got != want {
			t.Errorf("queued=%v: session.id = %q (present %v), want %q", queued, got, ok, want)
		}
	}
	for _, kv := range captureContext([]attribute.KeyValue{attribute.String("user.id", id)}, nil, Config{SecretKey: "SESSION_ORIGIN_FI_SECRET"}, "chat") {
		if kv.Key == "user.id" && kv.Value.AsString() != want {
			t.Errorf("user.id = %q, want %q", kv.Value.AsString(), want)
		}
	}
}
