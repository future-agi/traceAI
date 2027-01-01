package auto

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/protobuf/encoding/protojson"
)

// Credentials in texts on the whole way of a span with default settings: a model call and an application span, from Init to the
// collector. Every value stands in a text next to another credential, so that no step can take one and leave the other. The
// key-shaped values are assembled at run time so this file holds no key-shaped literal.
func TestTextsFromInitToCollector(t *testing.T) {
	access := "AKIA" + strings.Repeat("A1B2", 4)
	provider := "sk-" + strings.Repeat("Ab1_", 6)
	jwt := "eyJ" + strings.Repeat("abcd", 3) + "." + strings.Repeat("efgh", 3) + "." + strings.Repeat("ijkl", 3)
	const registered = "SYNTHETIC-pair part/77"
	hidden := []string{"SYNTHETIC-", "part/77", access, "Ab1_Ab1_", "ijklijkl"}
	texts := []string{
		"Read https://bucket.example.com/a.pdf?X-Amz-Credential=" + access + "%2F20261231&X-Amz-Date=20261231&X-Amz-Security-Token=SYNTHETIC-session&X-Amz-Signature=SYNTHETIC-signature please",
		"https://bucket.example.com/a.pdf?AWSAccessKeyId=" + access + "&Expires=1798675200&Signature=SYNTHETIC-signature",
		"[report](https://app.example.com/cb?id_token=" + jwt + "&code_token=SYNTHETIC-code&state=1)",
		"git clone https://" + provider + ":SYNTHETIC-password@git.example.com/r?token=SYNTHETIC-token",
		"https://app.example.com/r?next=https://bob:SYNTHETIC-password@x.example.com/a?key=" + provider + "&token=SYNTHETIC-token",
		"密钥: " + provider + "登录失败",
		"upload with " + registered + " failed",
	}
	const file = "wrote /data/session_date=2026-01-01/part-0.parquet"

	t.Setenv("EXAMPLE_API_SECRET", registered)
	p := exporterRegressionSetup(t)
	received := privacyCollector(t)
	if _, err := InitForTest(context.Background(), WithCredentials("DUMMY_FI_KEY", "DUMMY_FI_SECRET")); err != nil {
		t.Fatal(err)
	}
	model := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var request struct {
			Messages []struct{ Content string }
		}
		body, _ := io.ReadAll(r.Body)
		if err := json.Unmarshal(body, &request); err != nil || len(request.Messages) == 0 {
			t.Error("application request changed")
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"choices": []any{map[string]any{"message": map[string]any{"role": "assistant", "content": request.Messages[0].Content}}}})
	}))
	defer model.Close()

	for _, text := range append([]string{file}, texts...) {
		nested := string(mustJSON(t, map[string]string{"note": text}))
		for _, content := range []string{text, nested, nested[:len(nested)-2]} {
			body := mustJSON(t, map[string]any{"model": "example", "messages": []any{map[string]any{"role": "user", "content": content}}})
			response, err := http.Post(model.URL+"/v1/chat/completions", "application/json", strings.NewReader(string(body)))
			if err != nil {
				t.Fatal(err)
			}
			_, _ = io.Copy(io.Discard, response.Body)
			_ = response.Body.Close()

			_, span := p.Tracer("application").Start(context.Background(), "step "+content, trace.WithAttributes(attribute.String("gen_ai.span.kind", "TOOL")))
			span.SetAttributes(attribute.String("input.value", content), attribute.String("url.full", content), attribute.StringSlice("app.list", []string{content}))
			span.AddEvent("note "+content, trace.WithAttributes(attribute.String("text", content)))
			span.RecordError(errors.New("failed: " + content))
			span.SetStatus(codes.Error, "failed: "+content)
			span.End()
		}
	}
	exported := protojson.Format(flushedPrivacyExport(t, received))
	for _, part := range hidden {
		if at := strings.Index(exported, part); at >= 0 {
			t.Errorf("the collector received %q in %q", part, exported[max(0, at-160):min(len(exported), at+80)])
		}
	}
	// The file name stands in the call's input and output and in every place of the application span.
	if n := strings.Count(exported, file); n < 20 {
		t.Errorf("the collector received the file name %d times", n)
	}
	for _, kept := range []string{"Read https://bucket.example.com/a.pdf?X-Amz-Credential=<redacted>&X-Amz-Date=20261231&X-Amz-Security-Token=<redacted>&X-Amz-Signature=<redacted> please", "密钥: <redacted>登录失败", "upload with <redacted>"} {
		if !strings.Contains(exported, kept) {
			t.Errorf("the collector did not receive %q", kept)
		}
	}
}
