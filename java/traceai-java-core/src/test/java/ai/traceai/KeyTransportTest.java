package ai.traceai;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.net.URI;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** One cell per rule of the key-transport decision. */
class KeyTransportTest {
    private static final Map<String, String> NONE = Map.of();
    private static final Map<String, String> OPT_IN = Map.of("FI_ALLOW_INSECURE_HTTP", "1");
    private static final Map<String, String> OPT_OUT = Map.of("FI_ALLOW_INSECURE_HTTP", "0");
    private PrintStream originalErr;
    private ByteArrayOutputStream err;

    @BeforeEach void capture() {
        KeyTransport.resetWarningForTest();
        originalErr = System.err; err = new ByteArrayOutputStream(); System.setErr(new PrintStream(err, true));
    }
    @AfterEach void restore() { System.setErr(originalErr); KeyTransport.resetWarningForTest(); }

    private static void refused(String url) { refused(url, NONE, false); }
    private static void refused(String url, Map<String, String> settings, boolean explicit) {
        assertThatThrownBy(() -> KeyTransport.check(url, true, settings, explicit))
            .isInstanceOf(KeyTransport.Refused.class)
            .hasMessageNotContaining("evil").hasMessageNotContaining("futureagi");
    }

    @ParameterizedTest
    @ValueSource(strings = {"http://localhost:8080", "http://127.0.0.1:4318/base", "http://[::1]:4318", "http://localhost"})
    void literalLoopbackMayUsePlaintextWithoutOptIn(String url) {
        KeyTransport.Target target = KeyTransport.check(url, true, NONE, false);
        assertThat(target.plaintext()).isTrue();
        assertThat(err.toString()).isEmpty();
    }

    @Test void loopbackSpelledAnyOtherWayIsAnotherHost() {
        for (String url : new String[] {"http://LOCALHOST:1", "http://localhost.:1", "http://127.0.0.2:1", "http://0.0.0.0:1", "http://[0:0:0:0:0:0:0:1]:1"}) {
            assertThat(KeyTransport.check(url, true, NONE, false).plaintext()).isTrue();
            refused(url, OPT_OUT, false);
        }
        assertThat(err.toString()).contains("without encryption");
    }

    @Test void futureAgiIsAlwaysSentToOverHttps() {
        for (Map<String, String> settings : List.of(NONE, OPT_IN, OPT_OUT)) {
            for (String url : new String[] {"http://api.futureagi.com", "http://api.futureagi.com./", "http://API.FutureAGI.com", "http://api.futureagi.com:80"}) {
                KeyTransport.Target target = KeyTransport.check(url, true, settings, false);
                assertThat(target.plaintext()).isFalse();
                assertThat(target.endpoint("/t").toString().toLowerCase()).matches("https://api\\.futureagi\\.com\\.?/t");
            }
            refused("http://api.futureagi.com:8080", settings, true);
        }
        assertThat(err.toString().trim().lines()).hasSize(1).allMatch(line -> line.contains("used as https://"));
    }

    @Test void futureAgiOverTlsIsAllowedIncludingTrailingDot() {
        assertThat(KeyTransport.check("https://api.futureagi.com", true, NONE, false).plaintext()).isFalse();
        assertThat(KeyTransport.check("https://api.futureagi.com.", true, NONE, false).plaintext()).isFalse();
    }

    @Test void lookAlikeOfFutureAgiIsAnOrdinaryHost() {
        assertThat(KeyTransport.check("http://api.futureagi.com.evil.example", true, NONE, false).plaintext()).isTrue();
        assertThat(KeyTransport.check("http://notfutureagi.com", true, NONE, false).plaintext()).isTrue();
        assertThat(KeyTransport.check("https://futureagi.com.evil.example", true, NONE, false).plaintext()).isFalse();
    }

    @ParameterizedTest
    @ValueSource(strings = {
        "http://localhost\\@evil.example/", "https://api.futureagi.com\\@evil.example/",
        "http://localhost%5C@evil.example/", "https://api.futureagi.com%5c@evil.example",
        "http://localhost:80@evil.example/", "https://api.futureagi.com@evil.example",
        "http://localhost@127.0.0.1", "http://127.0.0.1:x@evil.example", "http://API.FutureAGI.com.:p@evil.example",
        "https://api%2Efutureagi.com@evil.example", "http://[::1]@evil.example",
        "http:///evil.example", "https:///api.futureagi.com", "http://", "https://:443",
        "http://localhost/\\@evil.example", "http://local host", "ftp://localhost", "localhost:4318", ""})
    void ambiguousOrDisagreeingTargetsAreRefused(String url) {
        refused(url, OPT_IN, true);
        refused(url);
    }

    @Test void selfHostedPlaintextWorksAndWarnsOncePerProcess() {
        assertThat(KeyTransport.check("http://collector.internal:4318", true, NONE, false).plaintext()).isTrue();
        assertThat(KeyTransport.check("http://other.internal", true, Map.of("FI_ALLOW_INSECURE_HTTP", ""), false).plaintext()).isTrue();
        assertThat(KeyTransport.check("http://10.0.0.5:4318", true, null, false).plaintext()).isTrue();
        String output = err.toString();
        assertThat(output.trim().lines()).hasSize(1);
        assertThat(output).contains("without encryption", "https://", "FI_ALLOW_INSECURE_HTTP=1", "later version may refuse")
            .doesNotContain("collector.internal").doesNotContain("other.internal");
    }

    @Test void theSettingOrTheOptionHidesTheWarning() {
        assertThat(KeyTransport.check("http://collector.internal:4318", true, OPT_IN, false).plaintext()).isTrue();
        assertThat(KeyTransport.check("http://collector.internal:4318", true, OPT_OUT, true).plaintext()).isTrue();
        assertThat(err.toString()).isEmpty();
    }

    @ParameterizedTest
    @ValueSource(strings = {"0", " 0 ", "false", "No", "OFF"})
    void theSettingCanRefuseSelfHostedPlaintext(String value) {
        refused("http://collector.internal:4318", Map.of("FI_ALLOW_INSECURE_HTTP", value), false);
        assertThat(KeyTransport.check("http://localhost:4318", true, Map.of("FI_ALLOW_INSECURE_HTTP", value), false).plaintext()).isTrue();
    }

    @ParameterizedTest
    @ValueSource(strings = {"user:pass", "john.doe:password", "token", "user:", ":pass", "", "a.b:80", "user:pass@x", "me@example.com:p%40ss", "me%40futureagi.com:x",
        "user:p%zz", "j\u00f6rg:p\u00e4ss", "otel_user", "evil.example"})
    void userInformationIsLeftOut(String user) {
        assertThat(KeyTransport.check("http://" + user + "@collector.internal:4318/base", true, OPT_IN, false).endpoint("/t").toString())
            .isEqualTo("http://collector.internal:4318/base/t");
        assertThat(KeyTransport.check("http://" + user + "@otel_collector:4318", true, OPT_IN, false).endpoint("/t").toString()).isEqualTo("http://otel_collector:4318/t");
        assertThat(KeyTransport.check("https://" + user + "@api.futureagi.com", true, NONE, false).endpoint("/t").toString()).isEqualTo("https://api.futureagi.com/t");
        refused("http://" + user + "@collector.internal:4318", OPT_OUT, false);
        refused("http://" + user + "@", OPT_IN, true);
    }

    @Test void aPlainNameAndPasswordIsLeftOut() {
        assertThat(KeyTransport.check("http://user:p%40ss@collector.internal:4318/base?x=1", true, OPT_IN, false).endpoint("/t").toString())
            .isEqualTo("http://collector.internal:4318/base/t");
        assertThat(KeyTransport.check("https://user:pass@[fe80::1]:4318", true, NONE, false).endpoint("/t").toString()).isEqualTo("https://[fe80::1]:4318/t");
        for (String url : new String[] {"http://user:pa%5Css@collector.evil", "http://user:pass\\@collector.evil", "http://us er@collector.evil"})
            refused(url, OPT_IN, true);
    }

    @Test void aHostNameWithAnUnderscoreIsReadAsWritten() {
        assertThat(KeyTransport.check("http://otel_collector:4318/base/", true, OPT_IN, false).endpoint("/t").toString()).isEqualTo("http://otel_collector:4318/base/t");
        assertThat(KeyTransport.check("https://otel_collector", true, NONE, false).endpoint("/t").toString()).isEqualTo("https://otel_collector/t");
        refused("http://otel_collector:4318", OPT_OUT, false);
        refused("http://otel_collector%5c@evil.example", OPT_IN, true);
    }

    @Test void selfHostedTlsNeedsNoOptIn() {
        assertThat(KeyTransport.check("https://collector.internal:4318/base/", true, NONE, false).endpoint("/tracer/v1/traces").toString())
            .isEqualTo("https://collector.internal:4318/base/tracer/v1/traces");
    }

    @Test void anIncompleteKeyPairNeverGoesAnywhere() {
        assertThatThrownBy(() -> KeyTransport.check("https://api.futureagi.com", false, NONE, false)).isInstanceOf(KeyTransport.Refused.class);
        assertThatThrownBy(() -> KeyTransport.check("http://127.0.0.1:1", false, NONE, false)).isInstanceOf(KeyTransport.Refused.class);
    }

    @Test void theEndpointIsOnExactlyTheApprovedHost() {
        assertThat(KeyTransport.check("http://127.0.0.1:4318?x=1#frag", true, NONE, false).endpoint("/tracer/v1/traces").toString())
            .isEqualTo("http://127.0.0.1:4318/tracer/v1/traces");
        assertThat(KeyTransport.check("http://[::1]:4318/", true, NONE, false).endpoint("/t").toString()).isEqualTo("http://[::1]:4318/t");
    }

    @Test void aRedirectStatusIsARefusal() {
        for (int status : new int[] {301, 302, 303, 307, 308})
            assertThatThrownBy(() -> KeyTransport.checkStatus(status)).isInstanceOf(KeyTransport.Refused.class);
        KeyTransport.checkStatus(200); KeyTransport.checkStatus(204); KeyTransport.checkStatus(500);
    }

    @ParameterizedTest
    @CsvSource({"http://c.example/t, https://c.example/t2, https://c.example/t2", "http://c.example:8080/t, HTTPS://C.example:8443/t, https://c.example:8443/t",
        "https://c.example/a/t, ../b/t?x=1, https://c.example/b/t?x=1", "http://otel_collector:4318/t, http://otel_collector:4319/t/, http://otel_collector:4319/t/",
        "http://[::1]:4318/t, http://[::1]:4319, http://[::1]:4319/", "http://otel_collector/t, /u, http://otel_collector/u", "http://c.example/a/t, ?x=1, http://c.example/a/t?x=1"})
    void aRedirectOnTheSameHostIsFollowed(URI from, String location, URI to) {
        assertThat(KeyTransport.redirect(from, new KeyTransport.Answer(308, location, new byte[0]))).isEqualTo(to);
    }

    @ParameterizedTest
    @CsvSource({"307, https://evil.example/t, leads to another host", "307, https://c.example.evil.example/t, leads to another host", "307, https://a:b@c.example/t, leads to another host",
        "307, https://c.example@evil.example/t, leads to another host", "307, http://c.example/t, leads from https to http", "307, https://evil.example\\@c.example/t, names no valid address",
        "307, , names no valid address", "307, ftp://c.example/t, names no valid address", "307, mailto:c.example, names no valid address", "302, https://c.example/t, is not followed"})
    void anyOtherRedirectIsRefusedWithTheReason(int status, String location, String reason) {
        assertThatThrownBy(() -> KeyTransport.redirect(URI.create("https://c.example/t"), new KeyTransport.Answer(status, location, new byte[0])))
            .isInstanceOf(KeyTransport.Refused.class).hasMessageContaining("(HTTP " + status + ") " + reason).hasMessageNotContaining("example");
    }

    /**
     * Loopback is the host as written: these spellings are never loopback, whatever a URL parser makes of them. A spelling this JDK's URL
     * parser reads as a host (2130706433, 0177.0.0.1) is a plaintext non-loopback target, and one it cannot read as a host (127.1,
     * 0x7f.0.0.1, 127.0.0.1.) is refused as ambiguous. A refusal names no value.
     */
    @ParameterizedTest
    @ValueSource(strings = {"http://127.1:4318", "http://0x7f.0.0.1:4318", "http://2130706433:4318", "http://0177.0.0.1:4318", "http://127.0.0.1.:4318"})
    void numericAndTrailingDotLoopbackSpellingsAreOtherHosts(String url) {
        refused(url, OPT_OUT, false);
        boolean readAsHost = url.contains("2130706433") || url.contains("0177.0.0.1");
        if (readAsHost) {
            assertThat(KeyTransport.check(url, true, NONE, false).plaintext()).isTrue();
            assertThat(err.toString()).contains("without encryption");
        } else {
            refused(url);
            refused(url, OPT_IN, false);
            refused(url, NONE, true);
        }
    }
}
