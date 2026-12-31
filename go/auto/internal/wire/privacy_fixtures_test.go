package wire

import (
	"bytes"
	_ "embed"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"
)

//go:embed privacy-fixtures.json
var privacyFixturesJSON []byte

// The fixture models a single export, not SDK capture. Use the same emit
// functions as the typed OTel view on the walk's final native value.
func privacyExportWalk(value any, path string, secrets []string, budget *privacyBudget, depth int, inherited mediaHint, hints privacyHints, framed bool) any {
	base := privacyWalk(value, path, secrets, budget, depth, inherited, hints, framed)
	return budget.emitRoot(base, IndexKnownValues(orderedSecrets(secrets)), false)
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
	textRuleOn(t)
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

// Pin the authored spelling rows at both export sites independently of when
// the generated bundle is installed. Each expected value is also re-exported.
func TestPrivacyEscapedSpellings(t *testing.T) {
	const r, fable, bs, slash = CredentialRedacted, "FABLE/123", `\`, `\/`
	const a, high, low = bs + "u0041", bs + "uD83D", bs + "uDE80"
	const hit = "F" + a + "BLE" + slash + "123"
	const url = `go https:\/\/h.invalid\/p?`
	depthName := func(n int) string { return url + strings.Repeat("0"+bs+"u002e", n) + "field=demo now" }
	for _, c := range []struct{ label, secret, input, want string }{
		{"mixed-escape", fable, `pre "` + hit + `" post`, `pre "` + r + `" post`},
		{"backslash-quoted", fable, `pre \"FABLE\/123\" post`, `pre \"` + r + `\" post`},
		{"unicode-escape", fable, "xF" + a + "BLE/123y", "x" + r + "y"},
		{"surrogate-pair", "FABLE" + string(rune(0x1f680)) + "123", "xFABLE" + high + low + "123y", "x" + r + "y"},
		{"quote-backslash", `FABLE"\123`, `xFABLE\"\\123y`, "x" + r + "y"},
		{"public-escape-beside-hit", fable, `"a\/b" ` + hit, `"a\/b" ` + r},
		{"unpaired-high-surrogate", fable, "x" + high + bs + "u0046ABLE" + slash + "123y", "x" + high + r + "y"},
		{"unpaired-low-surrogate", fable, "x" + low + hit + "y", "x" + low + r + "y"},
		{"invalid-escape", fable, `x\q` + hit + "y", `x\q` + r + "y"},
		{"truncated-escape", fable, `x\u12` + hit + "y", `x\u12` + r + "y"},
		{"userinfo", "", `go https:\/\/user:pass@host/ now`, `go https:\/\/` + r + `@host/ now`},
		{"userinfo-escaped-colon-at", "", `go HTTPS:\/\/al` + bs + "u003Apw" + bs + `u0040h.invalid\/p now`, `go HTTPS:\/\/` + r + bs + `u0040h.invalid\/p now`},
		{"query-value", "", url + "s" + bs + "u0076=demo&model=ok#f", url + "s" + bs + "u0076=" + r + "&model=ok#f"},
		{"control-double-escaped", fable, `a FABLE\\/123 b F` + bs + a + "BLE/123 c", ""},
		{"control-case", fable, `fABLE\/123 and F` + bs + "u0061BLE/123", ""},
		{"control-double-escaped-url", "", `go https:\\/\\/user:pass@host/ now`, ""},
		{"control-userinfo-name-only", "", `go https:\/\/name@h.invalid\/p now`, ""},
		{"control-plain-backslashes", fable, `C:\temp\new folder\q.txt and https:\/\/example.invalid\/docs?page=2`, ""},
		{"control-budget-at-max", "", depthName(privacyRules.Limits.Depth - 1), ""},
		{"budget-over-max", "", depthName(privacyRules.Limits.Depth), r},
	} {
		var secrets []string
		if c.secret != "" {
			secrets = []string{c.secret}
		}
		want := c.want
		if want == "" {
			want = c.input
		}
		for _, site := range []string{"prose", "json"} {
			t.Run("escaped-spelling-"+c.label+"-"+site, func(t *testing.T) {
				var input, expected any = c.input, want
				if site == "json" {
					input = map[string]any{"message": c.input}
					if c.label != "budget-over-max" {
						expected = map[string]any{"message": want}
					}
				}
				checkSpellingExport(t, input, expected, secrets, site == "json")
			})
		}
	}
	t.Run("escaped-spelling-map-key", func(t *testing.T) {
		checkSpellingExport(t, map[string]any{hit + " note": "keep", "model": "keep"},
			map[string]any{r + " note": "keep", "model": "keep"}, []string{fable}, true)
	})
}

// Pin the joined-edit and overlap-union rows (escaped-spelling-joined-…) of the reference at both export sites independently of
// when the generated bundle is installed. Each expected value is exported again (checkSpellingExport): the second export is
// byte-identical.
func TestPrivacyEscapedSpellingsJoined(t *testing.T) {
	textRuleOn(t)
	const r, bs = CredentialRedacted, `\`
	const long, short = "ABCDEFGHIJ", "J0123456"
	const pathURL = "https://h.invalid/ABCDEFGHIJ0123456/password=TAILP/b"
	for _, c := range []struct {
		label, input, want string
		secrets            []string
	}{
		// Joined edits: an escaped spelling that a raw replacement overlaps is one placeholder with it.
		{"end", bs + "u0041BCDEFGHIJ0123456 x", r + " x", []string{long, short}},
		{"start", "56789ABCDEFGH" + bs + "u0049J x", r + " x", []string{long, "56789ABC"}},
		{"inside", "x " + bs + "u0041BCDEFGHIJK" + bs + "u004C y", "x " + r + " y", []string{"ABCDEFGHIJKL", "CDEFGHIJ"}},
		{"two-escaped", bs + "u0041BCDEFGHIJKLMNO" + bs + "u0050 z", r + " z", []string{"ABCDEFGH", "EFGHIJKL", "IJKLMNOP"}},
		{"control-adjacent", bs + "u0041BCDEFGHIJKLMNOP z", r + r + " z", []string{"ABCDEFGH", "IJKLMNOP"}},
		{"control-no-backslash", long + " then " + short + " x", r + " then " + r + " x", []string{long, short}},
		// The overlap union: each run of overlapping occurrences is one placeholder; runs that only touch stay apart.
		{"raw-overlap", "ABCDEFGHIJ0123456 x", r + " x", []string{long, short}},
		{"raw-three", "ABCDEFGHIJKLMNOPQRST z", r + " z", []string{"ABCDEFGH", "FGHIJKLMNO", "MNOPQRST"}},
		{"raw-self", "ABABABABAB q", r + " q", []string{"ABABABAB"}},
		{"pair-protect-1", "D1XDZ11Bauth=TAILV6", r + "th=" + r, []string{"XDZ11Bau", "D1XDZ11B"}},
		{"pair-protect-2", "note YXXBDC1api_key: TAILV43 tail", "note " + r + " " + r, []string{"api_key:", "YXXBDC1ap"}},
		{"raw-escaped", "ABCDEFGHIJKLMNO" + bs + "u0050QRST z", r + " z", []string{"ABCDEFGHIJ", "HIJKLMNO", "MNOPQRST"}},
		{"control-raw-touching", "ABCDEFGHIJK0123456 x", r + r + " x", []string{long, "K0123456"}},
		// Exact-run mapping: URL path-pair rewrites record source positions, so only the secret run is redacted.
		{"url-path-run", "see " + pathURL + " next", "see https://h.invalid/" + r + "/password=" + r, []string{long, short}},
	} {
		for _, site := range []string{"prose", "json"} {
			t.Run("escaped-spelling-joined-"+c.label+"-"+site, func(t *testing.T) {
				var input, expected any = c.input, c.want
				if site == "json" {
					input = map[string]any{"message": c.input}
					expected = map[string]any{"message": c.want}
				}
				checkSpellingExport(t, input, expected, c.secrets, site == "json")
			})
		}
	}
	// The same URL as the whole text in prose, and as a whole URL value at a JSON site.
	t.Run("escaped-spelling-joined-url-whole-value-run-prose", func(t *testing.T) {
		checkSpellingExport(t, pathURL, "https://h.invalid/"+r+"/password="+r, []string{long, short}, false)
	})
	t.Run("escaped-spelling-joined-url-whole-value-run-json", func(t *testing.T) {
		checkSpellingExport(t, map[string]any{"url": pathURL}, map[string]any{"url": "https://h.invalid/" + r + "/password=" + r + "/b"}, []string{long, short}, true)
	})
	t.Run("escaped-spelling-joined-map-key", func(t *testing.T) {
		checkSpellingExport(t, map[string]any{bs + "u0041BCDEFGHIJ0123456 x": "keep", "model": "keep"},
			map[string]any{r + " x": "keep", "model": "keep"}, []string{long, short}, true)
	})
	t.Run("escaped-spelling-joined-raw-overlap-map-key", func(t *testing.T) {
		checkSpellingExport(t, map[string]any{"ABCDEFGHIJ0123456 x": "keep", "model": "keep"},
			map[string]any{r + " x": "keep", "model": "keep"}, []string{long, short}, true)
	})
	// A second export may hide more, never less: the pair rule read "monkey" (an excluded name) before the union shortened it to
	// "key", which the second export reads as a credential name.
	t.Run("overlap-union-monotonic-second-export", func(t *testing.T) {
		secrets := []string{"ABCDEFGH", "DEFGHmon"}
		once := privacyExportWalk("ABCDEFGHmonkey=val", "", secrets, newPrivacyBudget(), 0, mediaHint{}, nil, false)
		twice := privacyExportWalk(once, "", secrets, newPrivacyBudget(), 0, mediaHint{}, nil, false)
		if once != r+"key=val" || twice != r+"key="+r {
			t.Fatalf("exports %q then %q", once, twice)
		}
	})
	t.Run("secret-ending-at-pair-separator", func(t *testing.T) {
		eq := bs + "u003d"
		for _, tc := range []struct {
			name, input, want string
			secrets           []string
			framed            bool
		}{
			{"equals-included", "password=TOPSECRET", r + r, []string{"password="}, false},
			{"equals-before", "password=TOPSECRET", r + "=" + r, []string{"password"}, false},
			{"equals-spaced", "password = TOPSECRET", r + " " + r, []string{"password ="}, false},
			{"equals-suffix-name", "api_key_ABCDEFGH=TOPSECRET", "api_key_" + r + "=" + r, []string{"ABCDEFGH"}, false},
			{"equals-quoted", `cfg "password"=TOPSECRET`, "cfg " + r + r, []string{`"password"=`}, false},
			{"equals-percent", "cfg api_key%3DTOPSECRET", "cfg " + r + r, []string{"api_key%3D"}, false},
			{"equals-crossing", "password=TOPSECRET", r, []string{"password=TOP"}, false},
			{"equals-overlap", "a=1 password=TOPSECRET", "a=1 " + r, []string{"password=", "d=TOPSEC"}, false},
			{"escaped-before", "password" + eq + "TOPSECRET", r + eq + r, []string{"password"}, false},
			{"escaped-included", "password" + eq + "TOPSECRET", r + r, []string{"password" + eq}, false},
			{"whole-url", "https://e.invalid/?q=password=TOPSECRET", "https://e.invalid/?q=" + r + r, []string{"password="}, true},
			{"control-non-credential", "model_name=keepvalue", r + "keepvalue", []string{"model_name="}, false},
		} {
			t.Run(tc.name, func(t *testing.T) {
				checkSpellingExport(t, tc.input, tc.want, tc.secrets, tc.framed)
			})
		}
	})
}

// The registered masker's entry point: the registered values are the occurrences the union reads, and the masker's writes are
// carried by position. Each expected value is exported again.
func TestPrivacyOverlapUnionMasker(t *testing.T) {
	const r = CredentialRedacted
	for _, c := range []struct {
		input, want string
		registered  []string
	}{
		{"ABABABABAB q", r + " q", []string{"ABABABAB"}},
		{"ABCDEFGHIJ0123456 x", r + " x", []string{"ABCDEFGHIJ", "J0123456"}},
		{`ABCDEFGHIJ0123456 x`, r + " x", []string{"ABCDEFGHIJ", "J0123456"}},
	} {
		mask := func(s string) string {
			for _, secret := range c.registered {
				s = strings.ReplaceAll(s, secret, r)
			}
			return s
		}
		v := c.input
		for pass := 1; pass <= 2; pass++ {
			base := PrivacyAttributeStringWithMasker("message", v, mask, c.registered...)
			v = (PrivacyEmitter{Registered: c.registered}).String(base)
			if v != c.want {
				t.Fatalf("%q export %d: %q; want %q", c.input, pass, v, c.want)
			}
		}
	}
}

func checkSpellingExport(t *testing.T, input, expected any, secrets []string, framed bool) {
	t.Helper()
	for pass := 1; pass <= 2; pass++ {
		input = privacyExportWalk(input, "", secrets, newPrivacyBudget(), 0, mediaHint{}, nil, framed)
		if !reflect.DeepEqual(input, expected) {
			t.Fatalf("export %d: got %s; want %s", pass, dump(input), dump(expected))
		}
	}
}

func TestSpellingOwnership(t *testing.T) {
	textRuleOn(t)
	const r, bs = CredentialRedacted, `\`
	const url = `https:\/\/`
	const name = "s" + bs + "u0076="
	const hit = `FABLE\/123`
	for _, c := range []struct {
		name, text, want string
		secrets          []string
	}{
		{"overlapping userinfo and two URLs", url + "u:pw" + bs + `u0040h.invalid\/p ` + url + "h/?" + name + "demo&n=ok",
			url + r + `\/p ` + url + "h/?" + name + r + "&n=ok", []string{"pw@h.invalid"}},
		{"overlapping occurrences", strings.Repeat(bs+"u0041", 9), r, []string{"AAAAAAAA"}},
		{"all short controls", `pre A\b\f\n\r\t\/Z post`, "pre " + r + " post", []string{"A\b\f\n\r\t/Z"}},
		{"omission inside value", url + "h/?" + name + "X<omitted: media>", url + "h/?" + name + r + "<omitted: media>", nil},
		{"media query value", url + "h/?v=" + bs + "u0069VBORw0KGgo=", url + "h/?v=<omitted: 12 base64 chars>", nil},
		{"second question", url + "h/?q=pub?%74oken=" + bs + "u0058&n=1", url + "h/?q=pub?%74oken=" + r + "&n=1", nil},
		{"escaped separator and marker", "log password" + bs + "u003d" + hit + " tail, model=ok", "log password" + bs + "u003d" + r + ", model=ok", []string{"FABLE/123"}},
		{"literal separator and new piece tail", `log "token=` + hit + `" tail, model=ok`, `log "token=` + r + `, model=ok`, []string{"FABLE/123"}},
		{"marker blocks secret", `foo\/bar<redacted>end`, `foo\/bar<redacted>end`, []string{"foo/bar<redacted>end"}},
		{"no decoded prose heuristics", "p" + bs + "u0077d=x and sk-" + bs + "u0061bcdefghijklmnop", "p" + bs + "u0077d=x and sk-" + bs + "u0061bcdefghijklmnop", nil},
	} {
		t.Run(c.name, func(t *testing.T) {
			emit := PrivacyEmitter{Registered: c.secrets}
			got := emit.String(c.text)
			if got != c.want || emit.String(got) != got {
				t.Fatalf("first export %q; want stable %q", got, c.want)
			}
		})
	}
	t.Run("native collision", func(t *testing.T) {
		checkSpellingExport(t, map[string]any{hit: "one", r: "two"}, map[string]any{r: r}, []string{"FABLE/123"}, true)
	})
	t.Run("document collision and sibling", func(t *testing.T) {
		checkSpellingExport(t, `{"FABLE\\/123":"one","<redacted>":"two","public":"a  b"}`,
			`{"<redacted>":"<redacted>","public":"a  b"}`, []string{"FABLE/123"}, true)
	})
	t.Run("discarded document member", func(t *testing.T) {
		checkSpellingExport(t, `{"m":"FABLE\\/123","m":"public"}`, `{"m":"public"}`, []string{"FABLE/123"}, true)
	})
	t.Run("unchanged document whitespace", func(t *testing.T) {
		const doc = ` { "m" : "public\\/text", "n": 1.00 } `
		checkSpellingExport(t, doc, doc, []string{"FABLE/123"}, true)
	})
}

// Use the masker entry point, not fixture admission: a process snapshot can
// contain eight bytes that are fewer than eight runes. The same immutable list
// must reach both the piece decoder and emit; no second admission or decoding.
func TestSpellingMaskerSnapshot(t *testing.T) {
	const secret = "ééé/1"
	registered := []string{secret}
	mask := strings.NewReplacer(secret, CredentialRedacted).Replace
	const quoted = `pre \"ééé\/1\" post`
	const bare = `pre ééé\/1 post`
	for _, c := range []struct{ input, want string }{
		{quoted, `pre \"` + CredentialRedacted + `\" post`},
		{bare, `pre ` + CredentialRedacted + ` post`},
	} {
		v := c.input
		for pass := 1; pass <= 2; pass++ {
			base := PrivacyAttributeStringWithMasker("message", v, mask, registered...)
			v = (PrivacyEmitter{Registered: registered}).String(base)
			if v != c.want {
				t.Fatalf("export %d: %q; want %q", pass, v, c.want)
			}
		}
	}
}

func TestSpellingReadBounds(t *testing.T) {
	const copies = 10000
	const region = `https:\q\u12 `
	s := strings.Repeat(region, copies)
	calls := 0
	view := scanSpellingView(s, func(window string) (rune, int, bool) {
		calls++
		if len(window) > 12 || calls > 2*copies {
			t.Fatal("scalar reader revisited a region or received an unbounded suffix")
		}
		return readSpelling(window)
	})
	if calls != 2*copies || view.text != s || len(view.source) != len(s)+1 {
		t.Fatal("invalid regions did not keep their source positions")
	}
	budget := newPrivacyBudget()
	budget.bytes = len(s)
	if got := budget.emitRoot(s, IndexKnownValues([]string{"NOT-PRESENT"}), false); got != s || budget.bytes != 0 {
		t.Fatal("one mapped pass should fit the exact byte budget")
	}
	budget.bytes = len(s) - 1
	if got := budget.emitRoot(map[string]any{"message": s}, nil, false); got != CredentialRedacted {
		t.Fatal("text exhaustion must redact the enclosing value")
	}
	left := len(s)
	emit := PrivacyEmitter{TakeText: func(size int) bool {
		left -= size
		return left >= 0
	}}
	if got := emit.Value([]any{s, s}); got != CredentialRedacted || left != -len(s) {
		t.Fatal("outer budget must be shared by siblings and discard the whole value")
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
