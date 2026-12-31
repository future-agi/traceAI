package auto

import (
	"os"
	"path/filepath"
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
