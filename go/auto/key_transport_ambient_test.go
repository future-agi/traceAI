package auto

import (
	"bytes"
	"errors"
	"log"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"testing"
)

const (
	ambientAPI    = "synthetic-api-value-0001"
	ambientSecret = "synthetic-secret-value-0002"
)

func clearAmbient(t *testing.T) {
	t.Helper()
	clearProxyEnv(t)
	t.Setenv("OTEL_EXPORTER_OTLP_HEADERS", "")
	t.Setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "")
	t.Setenv("FI_API_KEY", "")
	t.Setenv("FI_SECRET_KEY", "")
}

// A zone literal keeps %25 in the written host and url.Hostname decodes it: the same host, never loopback.
func TestKeyTransportZoneLiterals(t *testing.T) {
	clearAmbient(t)
	if _, err := collectorEndpoint(Config{BaseURL: "https://[fe80::1%25en0]:4318"}); err != nil {
		t.Fatalf("https zoned link-local refused: %v", err)
	}
	t.Setenv("FI_ALLOW_INSECURE_HTTP", "0")
	if _, err := collectorEndpoint(Config{BaseURL: "http://[fe80::1%25eth0]:4318"}); !errors.Is(err, errKeyTransport) {
		t.Fatalf("plaintext zoned address must be refused with 0, got %v", err)
	}
	t.Setenv("FI_ALLOW_INSECURE_HTTP", "")
	buf := resetInsecureWarning(t)
	u, err := collectorEndpoint(Config{BaseURL: "http://[fe80::1%25eth0]:4318"})
	if err != nil {
		t.Fatalf("plaintext zoned address refused: %v", err)
	}
	if !strings.Contains(buf.String(), "without encryption") {
		t.Fatalf("the warning was not logged: %q", buf.String())
	}
	if literalLoopback("fe80::1%eth0") || literalLoopback("::1%lo") {
		t.Fatal("a zoned address is never loopback")
	}
	if _, err := exporterProxy(mustRequest(t, u)); err != nil {
		t.Fatal(err)
	}
	// Anything else that is ambiguous stays refused.
	for _, base := range []string{"https://[fe80::1%41]:4318", "https://[fe80::1%25]x:4318", "https://[fe80::1%25]:4318"} {
		if _, err := collectorEndpoint(Config{BaseURL: base}); err == nil {
			t.Fatalf("%s must stay refused", base)
		}
	}
}

func mustRequest(t *testing.T, u *url.URL) *http.Request {
	t.Helper()
	req, err := http.NewRequest("POST", u.String(), nil)
	if err != nil {
		t.Fatal(err)
	}
	return req
}

// The import alone turns capture on too when OTEL_EXPORTER_OTLP_HEADERS holds the key of another tool, without a warning.
func TestArmIgnoresTheOTLPHeaderVariables(t *testing.T) {
	ownedRegressionSetup(t)
	clearAmbient(t)
	t.Setenv("FI_BASE_URL", "https://api.futureagi.com")
	t.Setenv("FI_API_KEY", ambientAPI)
	t.Setenv("FI_SECRET_KEY", ambientSecret)
	t.Setenv("OTEL_EXPORTER_OTLP_HEADERS", "X-Api-Key=other-value-0004")
	var logs bytes.Buffer
	previous := log.Writer()
	log.SetOutput(&logs)
	baseTransport := http.DefaultTransport
	agent.Lock()
	agent.armed = nil
	warning = sync.Once{}
	agent.Unlock()
	t.Cleanup(func() { log.SetOutput(previous); http.DefaultTransport = baseTransport; warning = sync.Once{} })
	arm()
	agent.Lock()
	armed := agent.armed
	agent.armed = nil
	agent.Unlock()
	if armed == nil || http.DefaultTransport == baseTransport {
		t.Fatal("capture is off")
	}
	if out := logs.String(); strings.Contains(out, "instrumentation unavailable") || strings.Contains(out, "other-value-0004") {
		t.Fatalf("unexpected log line: %q", out)
	}
}
