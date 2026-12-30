package auto

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"regexp"
	"sync"

	"github.com/future-agi/traceAI/go/auto/internal/wire"
)

// A session, user or conversation id that holds a credential becomes a marker of its own: <API_KEY: and 12 hexadecimal digits.
// The credential is hidden, and two sessions stay two sessions. The digits are the first of HMAC-SHA256 over the id, made with
// the secret key the agent sends with, so nobody without that key can compare a guess. Every traceAI agent writes the same
// marker for the same key and id.
const identifierPurpose = "traceai-id-marker-v1:"

var identifierMark = regexp.MustCompile(`^<API_KEY:[0-9a-f]{12}>$`)

// processKey makes the markers of a process that has no key to send with.
var processKey = sync.OnceValue(func() []byte {
	key := make([]byte, 32)
	_, _ = rand.Read(key) // never fails (crypto/rand)
	return key
})

func identifierMarker(id string, c Config) string {
	key := []byte(c.SecretKey)
	if len(key) == 0 {
		key = []byte(c.APIKey)
	}
	if len(key) == 0 {
		key = processKey()
	}
	digest := hmac.New(sha256.New, key)
	digest.Write([]byte(identifierPurpose + id))
	return "<API_KEY:" + hex.EncodeToString(digest.Sum(nil)[:6]) + ">"
}

// identifierName reports the ids that Future AGI groups spans by, besides the session id of ContextWithSessionID.
func identifierName(key string) bool {
	return key == "user.id" || key == "gen_ai.conversation.id" || key == "conversation.id"
}

// captureIdentifier is captureString for an id.
func captureIdentifier(id string, c Config) string {
	switch {
	case identifierMark.MatchString(id):
		return id
	case wire.HoldsCredentialShape(id):
		return identifierMarker(id, c)
	}
	return captureString(id, c)
}

// marked is the marker of an id that holds a known secret or a known shape of a credential, and a marker as it is.
func (s *spanSanitizer) marked(id string) (string, bool) {
	s.spend(1, len(id), 0)
	switch {
	case identifierMark.MatchString(id):
		return id, true
	case wire.HoldsCredentialShape(id) || s.secrets.replace(id) != id:
		return identifierMarker(id, s.config), true
	}
	return "", false
}

// identifier decides for the attributes that Future AGI groups spans by. It reports false when the attribute is read like any
// other one.
func (s *spanSanitizer) identifier(key, id string) (string, bool) {
	if identifierName(key) {
		return s.marked(id)
	}
	if key != "session.id" || s.session == nil {
		return "", false
	}
	value, own := s.sessionID(id)
	if own {
		if marker, ok := s.marked(id); ok {
			return marker, true
		}
	}
	return value, own
}
