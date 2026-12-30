package auto

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestTracesURLNamesTheCollector(t *testing.T) {
	file := filepath.Join(t.TempDir(), "futureagi.toml")
	if err := os.WriteFile(file, []byte("base_url = \"https://file\"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("FI_CONFIG_FILE", file)
	const collector = "http://localhost:8100/tracer/v1/traces"
	for _, tc := range []struct{ name, traces, base, want string }{
		{"only the traces URL", "http://localhost:8100", "", collector},
		{"before the base URL", " http://localhost:8100/ ", "http://localhost:8000", collector},
		{"full address", "http://localhost:8100/tracer/v1/traces", "http://localhost:8000", collector},
		{"full address and slash", "http://localhost:8100/tracer/v1/traces/", "", collector},
		{"OpenTelemetry address", "http://localhost:8100/v1/traces", "http://localhost:8000", collector},
		{"OpenTelemetry address and slash", "http://localhost:8100/v1/traces/", "", collector},
		{"path in front", "http://localhost:8100/otel/v1/traces", "", "http://localhost:8100/otel/tracer/v1/traces"},
		{"path in front of the full address", "http://localhost:8100/otel/tracer/v1/traces/", "", "http://localhost:8100/otel/tracer/v1/traces"},
		{"another path", "http://localhost:8100/v1/tracesx", "", "http://localhost:8100/v1/tracesx/tracer/v1/traces"},
		{"query", "http://localhost:8100/v1/traces?tenant=a/b", "", collector + "?tenant=a/b"},
		{"query without a path", "http://localhost:8100/?tenant=a", "", collector + "?tenant=a"},
		{"host with the name of the path", "https://tracer/v1/traces", "", "https://tracer/tracer/v1/traces"},
		{"host v1", "https://v1/traces", "", "https://v1/traces/tracer/v1/traces"},
		{"blank is not set", "  ", "http://localhost:8000", "http://localhost:8000/tracer/v1/traces"},
		{"blank and the config file", "", "", "https://file/tracer/v1/traces"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("FI_TRACES_URL", tc.traces)
			t.Setenv("FI_BASE_URL", tc.base)
			if tc.base == "" {
				os.Unsetenv("FI_BASE_URL")
			}
			c, err := readConfig()
			if err != nil {
				t.Fatal(err)
			}
			u, err := collectorEndpoint(c)
			if err != nil {
				t.Fatal(err)
			}
			if u.String() != tc.want {
				t.Fatalf("collector = %s, want %s", u, tc.want)
			}
		})
	}
}

func TestAnUnusableAddressNamesItsVariable(t *testing.T) {
	t.Setenv("FI_CONFIG_FILE", filepath.Join(t.TempDir(), "none.toml"))
	t.Setenv("FI_ALLOW_INSECURE_HTTP", "0")
	for _, address := range []string{"collector:4318", "ftp://collector/v1/traces", "http://john:s3cret@collector:4318", "http://collector:4318/v1/traces"} {
		for _, name := range []string{"FI_TRACES_URL", "FI_BASE_URL"} {
			t.Setenv("FI_TRACES_URL", "")
			t.Setenv("FI_BASE_URL", "http://localhost:1")
			t.Setenv(name, address)
			c, err := readConfig()
			if err != nil {
				t.Fatal(err)
			}
			_, err = collectorEndpoint(c)
			other := map[string]string{"FI_TRACES_URL": "FI_BASE_URL", "FI_BASE_URL": "FI_TRACES_URL"}[name]
			if err == nil || !strings.Contains(err.Error(), name) || strings.Contains(err.Error(), other) || strings.Contains(err.Error(), "collector") {
				t.Errorf("%s=%s: %v", name, address, err)
			}
			if shown := maskReportConfig(c).BaseURL; strings.Contains(shown, "s3cret") || strings.Contains(shown, other) {
				t.Errorf("%s=%s: report shows %s", name, address, shown)
			}
		}
	}
}

func TestBaseURLInCodeComesBeforeTheTracesURL(t *testing.T) {
	t.Setenv("FI_CONFIG_FILE", filepath.Join(t.TempDir(), "none.toml"))
	t.Setenv("FI_TRACES_URL", "http://localhost:8100")
	c, err := readConfig(func(c *Config) { c.BaseURL = "http://code" })
	if err != nil {
		t.Fatal(err)
	}
	if c.BaseURL != "http://code" {
		t.Fatalf("base URL = %s", c.BaseURL)
	}
}
