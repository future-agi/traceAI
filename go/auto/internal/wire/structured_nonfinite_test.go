package wire

import (
	"strings"
	"testing"
)

// A structured string is what Python's json.loads accepts, NaN, Infinity, -Infinity and numbers outside the float64 range
// included. A credential-named member's value is replaced whether its name is written plainly or with a JSON escape, and
// everything else stays as it was written.
func TestStructuredJSONAcceptsNonFiniteNumbers(t *testing.T) {
	for _, name := range []string{"pwd", `\u0070wd`, "password", `\u0070assword`, "token", `\u0074oken`, "api_key", `\u0061pi_key`} {
		for _, value := range []string{"NaN", "Infinity", "-Infinity", "1E+400", "-1E+400", "[NaN]", `{"y":Infinity}`, `{ "y" : 1.50 }`} {
			for _, framed := range []bool{true, false} {
				in := `{"` + name + `":"S3KRET","x":` + value + `}`
				want := `{"` + name + `":"<redacted>","x":` + value + `}`
				for pass := 1; pass <= 2; pass++ {
					got, _ := privacyWalk(in, "", nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed).(string)
					if got != want {
						t.Fatalf("pass %d, framed %v: got %q; want %q", pass, framed, got, want)
					}
					in = got
				}
			}
		}
	}
}

// The value of a credential-named member whose name is written with a JSON escape is replaced even when the text is no complete
// JSON value.
func TestEscapedCredentialMemberInUnparsedJSON(t *testing.T) {
	for i, value := range []string{
		`{"\u0070wd":"S3KRET","x":`,
		`{"\u0070assword":S3KRET,"y":1`,
		`{"api\u005fkey":"S3KRET"`,
		`{"\u0074oken":{"a":"S3KRET"},"z":[1,`,
		`{"x":nan,"\u0070wd":"S3KRET"}`,
		`{"x":NaNx,"\u0070wd":"S3KRET"}`,
	} {
		for _, framed := range []bool{true, false} {
			got := privacyWalk(value, "", nil, newPrivacyBudget(), 0, mediaHint{}, nil, framed)
			if text, _ := got.(string); strings.Contains(text, "S3KRET") {
				t.Fatalf("case %d framed=%v: %q", i, framed, text)
			}
		}
	}
}
