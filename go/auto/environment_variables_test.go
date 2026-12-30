package auto

import (
	"encoding/json"
	"os"
	"testing"
)

type environmentVariable struct{ Name, Value string }

// Which environment variables the agent reads as secrets when it starts, from
// the cases all agents share. A secret is replaced in exported text, every other
// value stays readable.
func TestEnvironmentVariablesThatAreSecrets(t *testing.T) {
	raw, err := os.ReadFile("../../spec/auto-instrumentation/environment-variables.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases struct {
		Secret    []environmentVariable `json:"secret"`
		NotSecret []environmentVariable `json:"not_secret"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	if len(cases.Secret) == 0 || len(cases.NotSecret) == 0 {
		t.Fatal("no cases")
	}
	check := func(v environmentVariable, want string) {
		t.Run(v.Name+"="+v.Value, func(t *testing.T) {
			t.Setenv(v.Name, v.Value)
			seedSecrets(Config{})
			if got := processSecrets.snapshot().replace("open " + v.Value + " now"); got != "open "+want+" now" {
				t.Errorf("exported %q", got)
			}
		})
	}
	for _, v := range cases.Secret {
		check(v, "<redacted>")
	}
	for _, v := range cases.NotSecret {
		check(v, v.Value)
	}
}
