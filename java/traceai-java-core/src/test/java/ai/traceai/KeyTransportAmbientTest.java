package ai.traceai;

import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.net.InetSocketAddress;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.CopyOnWriteArrayList;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** OTEL_EXPORTER_OTLP_HEADERS and OTEL_EXPORTER_OTLP_TRACES_HEADERS are for the application's other exporters: they change nothing here. */
class KeyTransportAmbientTest {
    private static final String API = "synthetic-api-value-0001", SECRET = "synthetic-secret-value-0002";
    private PrintStream originalErr;
    private ByteArrayOutputStream err;

    @BeforeEach void capture() { KeyTransport.resetWarningForTest(); originalErr = System.err; err = new ByteArrayOutputStream(); System.setErr(new PrintStream(err, true)); }
    @AfterEach void restore() { System.setErr(originalErr); KeyTransport.resetWarningForTest(); }

    /** The request headers of one export with {@code env}, without the length of the body, which holds times and IDs. */
    private static Map<String, List<String>> exportHeaders(Map<String, String> env) throws Exception {
        List<Map<String, List<String>>> seen = new CopyOnWriteArrayList<>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            try (exchange) {
                Map<String, List<String>> headers = new TreeMap<>(exchange.getRequestHeaders());
                headers.keySet().removeAll(List.of("Content-length", "Host"));
                seen.add(headers);
                exchange.getRequestBody().readAllBytes();
                exchange.sendResponseHeaders(200, -1);
            }
        });
        server.start();
        try {
            TraceAI.shutdown();
            TraceAI.initWithEnvironment(TraceConfig.builder().baseUrl("http://127.0.0.1:" + server.getAddress().getPort()).apiKey(API).secretKey(SECRET)
                .projectName("p").exportIntervalMs(60000).build(), env);
            TraceAI.getTracer().startSpan("probe", FISpanKind.CHAIN).end();
            TraceAI.shutdown();
        } finally { server.stop(0); }
        assertThat(seen).hasSize(1);
        return seen.get(0);
    }

    @ParameterizedTest
    @ValueSource(strings = {"x-api-key=other-vendor,x-secret-key=other-secret", "X%2DApi%2DKey=other,authorization=Bearer%20other", "X-Api-Key=" + API + ",X-Secret-Key=" + SECRET,
        "x-trace-token=" + SECRET, "authorization: Bearer abc", "x-a=%zz", "=value", "x-a=1,,x-b"})
    void theExportIsTheSameWhateverTheOtlpHeaderVariablesHold(String value) throws Exception {
        Map<String, List<String>> without = exportHeaders(Map.of());
        assertThat(without).containsEntry("X-api-key", List.of(API)).containsEntry("X-secret-key", List.of(SECRET));
        assertThat(exportHeaders(Map.of("OTEL_EXPORTER_OTLP_HEADERS", value))).isEqualTo(without);
        assertThat(exportHeaders(Map.of("OTEL_EXPORTER_OTLP_TRACES_HEADERS", value))).isEqualTo(without);
    }

    @Test void zoneLiteralsAreNeverLoopback() {
        assertThat(KeyTransport.check("https://[fe80::1%25en0]:4318", true, Map.of(), false).plaintext()).isFalse();
        assertThatThrownBy(() -> KeyTransport.check("http://[fe80::1%25eth0]:4318", true, Map.of("FI_ALLOW_INSECURE_HTTP", "0"), false)).isInstanceOf(KeyTransport.Refused.class)
            .hasMessageContaining("FI_ALLOW_INSECURE_HTTP");
        KeyTransport.Target target = KeyTransport.check("http://[fe80::1%25eth0]:4318", true, Map.of(), false);
        assertThat(target.plaintext()).isTrue();
        assertThat(err.toString()).contains("without encryption");
        assertThat(target.endpoint("/x").toString()).startsWith("http://[fe80::1%25eth0]:4318");
        // Anything else about a zone stays ambiguous.
        for (String url : new String[] {"https://[fe80::1%eth0]:4318", "https://[fe80::1%41]:4318", "https://[fe80::1%25]:4318", "https://[fe80::1%25e/h]:4318", "https://fe80::1%25eth0:4318"})
            assertThatThrownBy(() -> KeyTransport.check(url, true, Map.of(), false)).isInstanceOf(KeyTransport.Refused.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"http://localhost/@evil.example", "http://localhost/%5C@evil.example", "http://localhost?@evil", "http://localhost/a%5cb", "http://localhost/a\\b", "http://localhost/x?y=@z",
        "https://api.futureagi.com/%5C", "https://api.futureagi.com/a@b"})
    void anAtSignOrBackslashAnywhereInThePathOrQueryIsRefused(String url) {
        assertThatThrownBy(() -> KeyTransport.check(url, true, Map.of(), false)).isInstanceOf(KeyTransport.Refused.class).hasMessageNotContaining("evil");
    }
}
