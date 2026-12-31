package traceaiopenai_test

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	traceaiopenai "github.com/future-agi/traceAI/go/openai"
	"github.com/openai/openai-go/v3/option"
)

// The API can repeat the caller's key in an error, in a body or in a stream.
func TestErrorTextHasNoRequestCredential(t *testing.T) {
	payload := fmt.Sprintf(`{"error":{"type":"invalid_request_error","code":"invalid_api_key","message":"no access for %s"}}`, testOpenAIKey)
	for name, respond := range map[string]http.HandlerFunc{
		"error status": func(w http.ResponseWriter, _ *http.Request) {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusUnauthorized)
			fmt.Fprint(w, payload)
		},
		"error event": func(w http.ResponseWriter, _ *http.Request) {
			w.Header().Set("Content-Type", "text/event-stream")
			fmt.Fprintf(w, "data: %s\n\n", payload)
		},
	} {
		t.Run(name, func(t *testing.T) {
			srv := httptest.NewServer(respond)
			defer srv.Close()
			h := newHarness(t, nil, option.WithBaseURL(srv.URL+"/v1/"))
			stream := h.client.Chat.Completions.NewStreaming(context.Background(), chatParams("gpt-4.1-mini"))
			for stream.Next() {
			}
			_ = stream.Close()

			s := onlySpan(t, h.rec)
			if got := str(attrs(s), traceaiopenai.ErrorMessage); got != "no access for "+traceaiopenai.RedactedValue {
				t.Errorf("error.message = %q", got)
			}
			if strings.Contains(allText(s), testOpenAIKey) {
				t.Errorf("span carries the request credential: %s", allText(s))
			}
		})
	}
}
