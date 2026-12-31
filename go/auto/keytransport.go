package auto

import (
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync/atomic"

	"golang.org/x/net/http/httpproxy"
)

// Transport rules for the FI API key and secret. Every key-carrying send goes
// through keyTransport (at activation, on the written FI_BASE_URL, and again on
// each request the exporter transport actually sends) before a key header can
// leave the process. No error here echoes a configured value or a key.
//
//  1. Literal loopback (localhost, 127.0.0.1, ::1) may use plaintext.
//  2. Future AGI hosts always use TLS: collectorEndpoint makes an http:// address on
//     the default port https://, and any other plaintext send to them is refused.
//  3. The host as written must agree with the host Go parsed, else refused.
//  4. Any other host may use plaintext, with one warning per process, without values.
//     FI_ALLOW_INSECURE_HTTP=1 leaves the warning out, 0 refuses plaintext.
//  5. A send uses the environment proxy, except to loopback. For https that is a
//     CONNECT tunnel, with the host verified against the written name.
//  6. A 3xx answer to a key-carrying send is refused.
//  7. Ambient OTLP headers (OTEL_EXPORTER_OTLP_HEADERS, OTEL_EXPORTER_OTLP_TRACES_HEADERS) that name a
//     Future AGI key header or carry a Future AGI key value refuse the configuration.

// insecureWarned is set by the first http:// address that logs the one warning.
var insecureWarned atomic.Bool

func warnInsecureOnce(message string) {
	if insecureWarned.CompareAndSwap(false, true) {
		log.Print("traceai auto: " + message)
	}
}

// dialAddressHook maps the address the transport asks for to the one dialed. It is unset (the identity) in production; tests
// store a function to model a name that resolves somewhere other than loopback, which the dial guard must refuse. An atomic
// pointer, so a test storing it cannot race an exporter goroutine reading it.
var dialAddressHook atomic.Pointer[func(string) string]

func dialAddress(addr string) string {
	if f := dialAddressHook.Load(); f != nil {
		return (*f)(addr)
	}
	return addr
}

var errKeyTransport = errors.New("traceai auto: refusing to send Future AGI keys over this transport")

func refuse(why string) error { return fmt.Errorf("%w (%s)", errKeyTransport, why) }

// writtenHost is the host exactly as written in the URL string: no case,
// numeric-form or trailing-dot normalization. ok is false for a form whose
// reading could differ between parsers (backslash, userinfo, control bytes).
func writtenHost(raw string) (host string, ok bool) {
	i := strings.Index(raw, "://")
	if i < 0 {
		return "", false
	}
	rest := raw[i+3:]
	if end := strings.IndexAny(rest, "/?#"); end >= 0 {
		rest = rest[:end]
	}
	if rest == "" || strings.ContainsAny(rest, "\\@ \t\r\n") {
		return "", false
	}
	for _, r := range rest {
		if r < 0x21 || r == 0x7f {
			return "", false
		}
	}
	if strings.HasPrefix(rest, "[") {
		end := strings.Index(rest, "]")
		if end < 0 {
			return "", false
		}
		// A zone is written %25<zone>; url.Hostname decodes that one escape, so the written host is read the same way. Any
		// other percent escape stays as written and disagrees with the parsed host.
		return strings.Replace(rest[1:end], "%25", "%", 1), true
	}
	if c := strings.LastIndex(rest, ":"); c >= 0 {
		rest = rest[:c]
	}
	return rest, true
}

func literalLoopback(host string) bool {
	return host == "localhost" || host == "127.0.0.1" || host == "::1"
}

// futureAGIHost applies the single-trailing-dot and case rule to the written host.
func futureAGIHost(host string) bool {
	h := strings.ToLower(strings.TrimSuffix(host, "."))
	return h == "futureagi.com" || strings.HasSuffix(h, ".futureagi.com")
}

// keyTransport decides whether FI keys may be sent to written (the target as
// configured) whose parsed form is u.
func keyTransport(written string, u *url.URL) error {
	host, ok := writtenHost(written)
	if !ok || u == nil || u.User != nil {
		return refuse("unreadable target")
	}
	if !strings.EqualFold(host, u.Hostname()) {
		return refuse("written and parsed host differ")
	}
	switch u.Scheme {
	case "https":
		return nil
	case "http":
	default:
		return refuse("unsupported scheme")
	}
	switch {
	case futureAGIHost(host):
		return refuse("Future AGI requires TLS")
	case literalLoopback(host):
		return nil
	}
	switch strings.ToLower(strings.TrimSpace(os.Getenv("FI_ALLOW_INSECURE_HTTP"))) {
	case "0", "false", "no", "off":
		return refuse("plaintext target; FI_ALLOW_INSECURE_HTTP switches http:// off")
	case "1":
		return nil
	}
	warnInsecureOnce("the trace collector address starts with http://, so your Future AGI keys and traces travel without encryption. " +
		"Use https:// if your collector supports it; a later version may refuse http://. " +
		"Set FI_ALLOW_INSECURE_HTTP=1 to hide this warning, or =0 to refuse http://.")
	return nil
}

// futureAGIOverTLS makes the http:// address of a Future AGI host https://, so
// that it works and the keys stay encrypted. It returns the address as written
// and parsed; one on another port, or one that keyTransport must judge, is
// returned unchanged.
func futureAGIOverTLS(written string, u *url.URL) (string, *url.URL) {
	host, ok := writtenHost(written)
	if !ok || u.Scheme != "http" || !futureAGIHost(host) || !strings.EqualFold(host, u.Hostname()) || (u.Port() != "" && u.Port() != "80") {
		return written, u
	}
	secure := *u
	secure.Scheme, secure.Host = "https", u.Hostname()
	warnInsecureOnce("the Future AGI address starts with http://. It is used as https://, so the keys and traces are encrypted. Write https:// in your settings.")
	return secure.String(), &secure
}

// requestTransport applies keyTransport to a request about to be sent.
func requestTransport(req *http.Request) error {
	host := req.URL.Host
	// The parser decoded the zone escape once already; written as it was configured, the host carries it encoded, so that
	// the decision reads the zone exactly once here as well (a zone starting with "25" is written %2525x).
	if strings.HasPrefix(host, "[") {
		if end := strings.Index(host, "]"); end > 0 {
			host = strings.Replace(host[:end], "%", "%25", 1) + host[end:]
		}
	}
	return keyTransport(req.URL.Scheme+"://"+host, req.URL)
}

// exporterProxy is the exporter transport's proxy choice, read from the environment per request (HTTP_PROXY,
// HTTPS_PROXY, NO_PROXY), as net/http does it: a loopback address is never proxied. The keys of an https request travel
// inside TLS, end to end, through a CONNECT tunnel; the certificate is still verified against the written host. Go does
// not read ALL_PROXY.
func exporterProxy(req *http.Request) (*url.URL, error) {
	return httpproxy.FromEnvironment().ProxyFunc()(req.URL)
}

// checkDialAddress makes the connected peer agree with a loopback claim.
func checkDialAddress(written, addr string) error {
	if !literalLoopback(written) {
		return nil
	}
	h, _, err := net.SplitHostPort(addr)
	if err != nil {
		return refuse("unreadable peer")
	}
	if ip := net.ParseIP(h); ip == nil || !ip.IsLoopback() {
		return refuse("connected peer is not loopback")
	}
	return nil
}

// ambientHeaderKeys refuses a configuration whose ambient OTLP headers name a Future AGI key header (X-Api-Key, X-Secret-Key,
// any case, percent-decoded) or carry a Future AGI key value (this configuration's keys and FI_API_KEY / FI_SECRET_KEY, as written
// or percent-decoded). Other headers, other vendors' keys and other credential variables are not judged. The error names no value.
func ambientHeaderKeys(c Config) error {
	var keys []string
	for _, v := range []string{c.APIKey, c.SecretKey, os.Getenv("FI_API_KEY"), os.Getenv("FI_SECRET_KEY")} {
		if len(strings.TrimSpace(v)) >= 8 {
			keys = append(keys, v, strings.TrimSpace(v))
		}
	}
	for _, name := range []string{"OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS"} {
		raw := os.Getenv(name)
		if strings.TrimSpace(raw) == "" {
			continue
		}
		forms := []string{raw}
		if d, err := url.PathUnescape(raw); err == nil {
			forms = append(forms, d)
		}
		if d, err := url.QueryUnescape(raw); err == nil {
			forms = append(forms, d)
		}
		for _, pair := range strings.Split(raw, ",") {
			key, value, _ := strings.Cut(pair, "=")
			for _, n := range []string{key, unescapeHeader(key)} {
				if l := strings.ToLower(strings.TrimSpace(n)); l == "x-api-key" || l == "x-secret-key" {
					return refuse("ambient OTLP headers name a Future AGI key header")
				}
			}
			// Each pair is decoded on its own, as the OpenTelemetry environment parser does: an escape that cannot be
			// decoded in one pair does not hide a key value in another.
			forms = append(forms, value, strings.TrimSpace(value), unescapeHeader(value), unescapeHeader(strings.TrimSpace(value)))
		}
		for _, form := range forms {
			for _, key := range keys {
				if strings.Contains(form, key) {
					return refuse("ambient OTLP headers carry a Future AGI key")
				}
			}
		}
	}
	return nil
}

func unescapeHeader(s string) string {
	if d, err := url.PathUnescape(s); err == nil {
		return d
	}
	return s
}
