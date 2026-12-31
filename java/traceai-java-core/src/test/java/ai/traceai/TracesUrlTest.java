package ai.traceai;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class TracesUrlTest {
    private static String configured(Map<String, String> environment) {
        return TraceConfig.builder().build(environment::get).getBaseUrl();
    }

    @ParameterizedTest
    @ValueSource(strings = {"http://localhost:8100", "http://localhost:8100/", " http://localhost:8100 ",
        "http://localhost:8100/tracer/v1/traces", "http://localhost:8100/tracer/v1/traces/"})
    void namesTheCollectorWithOrWithoutTheTracesPath(String value) {
        assertThat(configured(Map.of("FI_TRACES_URL", value))).isEqualTo("http://localhost:8100");
        assertThat(configured(Map.of("FI_TRACES_URL", value, "FI_BASE_URL", "http://localhost:8000")))
            .isEqualTo("http://localhost:8100");
    }

    @ParameterizedTest
    @CsvSource({
        "http://localhost:8100/v1/traces, http://localhost:8100/tracer/v1/traces",
        "http://localhost:8100/v1/traces/, http://localhost:8100/tracer/v1/traces",
        "http://localhost:8100/otel/v1/traces, http://localhost:8100/otel/tracer/v1/traces",
        "http://localhost:8100/otel/tracer/v1/traces/, http://localhost:8100/otel/tracer/v1/traces",
        "http://localhost:8100/v1/tracesx, http://localhost:8100/v1/tracesx/tracer/v1/traces",
        "http://localhost:8100/v1/traces?tenant=a/b, http://localhost:8100/tracer/v1/traces?tenant=a/b",
        "http://localhost:8100/?tenant=a#top, http://localhost:8100/tracer/v1/traces?tenant=a",
        // The host has the name of the path.
        "https://tracer/v1/traces, https://tracer/tracer/v1/traces",
        "https://v1/traces, https://v1/traces/tracer/v1/traces"})
    void theFullAddressOfTheCollectorMayBeWritten(String value, String endpoint) {
        String base = configured(Map.of("FI_TRACES_URL", value, "FI_BASE_URL", "http://localhost:8000"));
        assertThat(TracesUrl.check(base, value, true, Map.of(), false).endpoint("/tracer/v1/traces").toString()).isEqualTo(endpoint);
        assertThat(TracesUrl.endpoint(base)).isEqualTo(endpoint);
    }

    @Test
    void anotherSettingIsUsedAsItIsWritten() {
        String base = configured(Map.of("FI_BASE_URL", "http://localhost:8000/v1/traces?x=1"));
        assertThat(base).isEqualTo("http://localhost:8000/v1/traces?x=1");
        assertThat(TracesUrl.check(base, null, true, Map.of(), false).endpoint("/tracer/v1/traces").toString())
            .isEqualTo("http://localhost:8000/v1/traces/tracer/v1/traces");
    }

    @ParameterizedTest
    @ValueSource(strings = {"collector:4318", "not an address", "ftp://collector/v1/traces", "http://collector:4318/v1/traces"})
    void aRefusedAddressNamesItsVariableAndNotTheValue(String value) {
        Map<String, String> environment = Map.of("FI_TRACES_URL", value, "FI_ALLOW_INSECURE_HTTP", "0");
        TraceConfig config = TraceConfig.builder().apiKey("synthetic-api-key").secretKey("synthetic-secret-key").build(environment::get);
        assertThatThrownBy(() -> TraceAI.initWithEnvironment(config, environment)).isInstanceOf(KeyTransport.Refused.class)
            .hasMessageStartingWith("FI_TRACES_URL: ").hasMessageNotContaining("collector").hasMessageNotContaining("FI_BASE_URL");
        TraceConfig keyAlone = TraceConfig.builder().apiKey("synthetic-api-key").build(environment::get);
        assertThatThrownBy(() -> TraceAI.initWithEnvironment(keyAlone, environment)).isInstanceOf(KeyTransport.Refused.class)
            .hasMessageStartingWith("FI_TRACES_URL: ").hasMessageNotContaining("collector").hasMessageNotContaining("FI_BASE_URL");
        TraceConfig code = TraceConfig.builder().baseUrl("ftp://code").apiKey("synthetic-api-key").secretKey("synthetic-secret-key").build(environment::get);
        assertThatThrownBy(() -> TraceAI.initWithEnvironment(code, environment)).isInstanceOf(KeyTransport.Refused.class)
            .hasMessageNotContaining("FI_TRACES_URL");
    }

    @ParameterizedTest
    @ValueSource(strings = {"synthetic-secret-key", ""})
    void theQueryArrivesWithBothKeysAndWithTheApiKeyAlone(String secretKey) throws Exception {
        java.util.List<String> requests = new java.util.concurrent.CopyOnWriteArrayList<>();
        var collector = com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1", 0), 0);
        collector.createContext("/", exchange -> {
            try (exchange) {
                requests.add(exchange.getRequestURI().toString());
                exchange.getRequestBody().readAllBytes();
                exchange.sendResponseHeaders(200, -1);
            }
        });
        collector.start();
        TraceAI.shutdown();
        try {
            Map<String, String> environment = Map.of("FI_TRACES_URL", "http://127.0.0.1:" + collector.getAddress().getPort() + "/in?token=abc");
            TraceAI.initWithEnvironment(TraceConfig.builder().apiKey("synthetic-api-key").secretKey(secretKey).build(environment::get), environment);
            TraceAI.getTracer().startSpan("probe", FISpanKind.CHAIN).end();
        } finally {
            TraceAI.shutdown();
            collector.stop(0);
        }
        assertThat(requests).containsExactly("/in/tracer/v1/traces?token=abc");
    }

    @Test
    void keepsAPathOfItsOwn() {
        assertThat(configured(Map.of("FI_TRACES_URL", "https://host/collector/"))).isEqualTo("https://host/collector");
    }

    @ParameterizedTest
    @ValueSource(strings = {"", "  "})
    void aBlankValueIsNotSet(String value) {
        assertThat(configured(Map.of("FI_TRACES_URL", value, "FI_BASE_URL", "http://localhost:8000/")))
            .isEqualTo("http://localhost:8000/");
        assertThat(configured(Map.of("FI_TRACES_URL", value))).isNull();
    }

    @Test
    void aBaseUrlInCodeComesFirst() {
        assertThat(TraceConfig.builder().baseUrl("http://code").build(Map.of("FI_TRACES_URL", "http://traces")::get).getBaseUrl())
            .isEqualTo("http://code");
    }
}
