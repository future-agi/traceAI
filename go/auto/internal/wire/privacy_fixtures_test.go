package wire

import (
	"bytes"
	_ "embed"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"testing"
)

//go:embed privacy-fixtures.json
var privacyFixturesJSON []byte

// The fixture models a single export, not SDK capture. Use the same emit
// functions as the typed OTel view on the walk's final native value.
func privacyExportWalk(value any, path string, secrets []string, budget *privacyBudget, depth int, inherited mediaHint, hints privacyHints, framed bool) any {
	return emitFixture(privacyWalk(value, path, secrets, budget, depth, inherited, hints, framed))
}

func emitFixture(value any) any {
	switch x := value.(type) {
	case string:
		return ExportString(x)
	case []any:
		out := make([]any, len(x))
		for i := range x {
			out[i] = emitFixture(x[i])
		}
		return out
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, v := range x {
			name := ExportKey(k)
			if _, collision := out[name]; collision {
				out[name] = CredentialRedacted
			} else {
				out[name] = emitFixture(v)
			}
		}
		return out
	default:
		return value
	}
}

type privacyFixture struct {
	Name  string
	Input struct {
		Site, Path string
		Value      any
		Siblings   map[string]any
		Secrets    []string `json:"known_secrets"`
	}
	Expected           any
	ExpectedByLanguage map[string]any `json:"expected_by_language"`
}

func (f privacyFixture) goExpected() any {
	if value, ok := f.ExpectedByLanguage["go"]; ok {
		return value
	}
	return f.Expected
}

func readPrivacyFixtures(t *testing.T) []privacyFixture {
	t.Helper()
	var bundle struct {
		Version        int
		CatalogVersion int `json:"catalog_version"`
		Cases          []privacyFixture
	}
	if err := json.Unmarshal(privacyFixturesJSON, &bundle); err != nil {
		t.Fatal(err)
	}
	var catalog struct{ Version int }
	if err := json.Unmarshal(PrivacyCatalogJSON, &catalog); err != nil {
		t.Fatal(err)
	}
	if bundle.Version != 1 || catalog.Version != 4 || bundle.CatalogVersion != catalog.Version || len(bundle.Cases) == 0 {
		t.Fatalf("unsupported/empty privacy fixtures: bundle %d for catalog %d, embedded catalog %d", bundle.Version, bundle.CatalogVersion, catalog.Version)
	}
	return bundle.Cases
}

func TestPrivacyFixtures(t *testing.T) {
	for _, fixture := range readPrivacyFixtures(t) {
		t.Run(fixture.Name, func(t *testing.T) {
			in := fixture.Input
			budget := newPrivacyBudget()
			got := privacyExportWalk(in.Value, in.Path, in.Secrets, budget, 0, mediaHint{}, indexHints(in.Siblings, "", nil), in.Site != "free_text_urls")
			if expected := fixture.goExpected(); !reflect.DeepEqual(got, expected) {
				t.Fatalf("site %s path %q: got %s; want %s", in.Site, in.Path, dump(got), dump(expected))
			}
			again := privacyExportWalk(got, in.Path, in.Secrets, newPrivacyBudget(), 0, mediaHint{}, indexHints(in.Siblings, "", nil), in.Site != "free_text_urls")
			if !reflect.DeepEqual(got, again) {
				t.Fatalf("not idempotent: %s -> %s", dump(got), dump(again))
			}
		})
	}
}

func TestPrivacyCatalogByteIdentity(t *testing.T) {
	_, file, _, _ := runtime.Caller(0)
	spec := filepath.Join(filepath.Dir(file), "../../../../spec/auto-instrumentation")
	for name, shipped := range map[string][]byte{"privacy.json": PrivacyCatalogJSON, "privacy-fixtures.json": privacyFixturesJSON} {
		expected, err := os.ReadFile(filepath.Join(spec, name))
		if os.IsNotExist(err) {
			t.Skip("spec checkout unavailable in standalone module")
		}
		if err != nil {
			t.Fatal(err)
		}
		if !bytes.Equal(shipped, expected) {
			t.Errorf("%s differs from spec; sync shipping copy", name)
		}
	}
}
