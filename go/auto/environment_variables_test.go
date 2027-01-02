package auto

import (
	"encoding/json"
	"os"
	"testing"

	"github.com/future-agi/traceAI/go/auto/internal/wire"
)

// Which environment variables the agent reads as secrets when it starts, from
// the cases all agents share.
func TestEnvironmentVariablesThatAreSecrets(t *testing.T) {
	raw, err := os.ReadFile("../../spec/auto-instrumentation/environment-variables.json")
	if err != nil {
		t.Fatal(err)
	}
	type variable struct{ Name, Value string }
	var cases struct {
		Secret    []variable `json:"secret"`
		NotSecret []variable `json:"not_secret"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	if len(cases.Secret) == 0 || len(cases.NotSecret) == 0 {
		t.Fatal("no cases")
	}
	for _, v := range cases.Secret {
		if !wire.SecretVariable(v.Name, v.Value) {
			t.Errorf("%s=%s is not read as a secret", v.Name, v.Value)
		}
	}
	for _, v := range cases.NotSecret {
		if wire.SecretVariable(v.Name, v.Value) {
			t.Errorf("%s=%s is read as a secret", v.Name, v.Value)
		}
	}
}

// Seeding registers what the predicate names. The values are used by this test
// only: the registry is one for the whole process.
func TestTheCurrentFolderStaysReadable(t *testing.T) {
	const folder, secret = "/home/me/folder-of-this-test", "synthetic-key-of-this-test"
	t.Setenv("PWD", folder)
	t.Setenv("EXAMPLE_API_KEY", secret)
	seedSecrets(Config{})
	want := "open " + folder + "/main.go with <redacted>"
	if got := processSecrets.snapshot().replace("open " + folder + "/main.go with " + secret); got != want {
		t.Errorf("exported %q, want %q", got, want)
	}
}
