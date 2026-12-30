package ai.traceai.auto;

import ai.traceai.KeyTransport;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;

/** The agent refuses, at startup and without installing an exporter, a target that may not receive the keys. The OTLP header variables change nothing. */
class KeyTransportAgentAmbientTest {
    static final String API = "agent-api-value-0001", SECRET = "agent-secret-value-0002";
    PrintStream originalErr; ByteArrayOutputStream err;

    @BeforeEach void setUp() { KeyTransport.resetWarningForTest(); originalErr = System.err; err = new ByteArrayOutputStream(); System.setErr(new PrintStream(err, true)); }
    @AfterEach void tearDown() { System.setErr(originalErr); KeyTransport.resetWarningForTest(); }

    static AutoConfig config(String base, Map<String, Object> extra, Map<String, String> env) {
        Map<String, Object> options = new LinkedHashMap<>(Map.of("api_key", API, "secret_key", SECRET, "base_url", base));
        options.putAll(extra);
        return AutoConfig.resolve(options, env);
    }
    static void refused(AutoConfig config) {
        KeyTransport.Refused refusal = assertThrows(KeyTransport.Refused.class, config::checkKeyTransport);
        for (String value : List.of(API, SECRET)) assertFalse(refusal.getMessage().contains(value), refusal.getMessage());
    }

    /** The variables are for the application's other exporters: the agent starts, says nothing, and sends exactly the headers it sends without them. */
    @Test void theExportIsTheSameWhateverTheOtlpHeaderVariablesHold() throws Exception {
        Map<String, List<String>> without = exportHeaders(Map.of());
        assertEquals(List.of(API), without.get("X-api-key"));
        assertEquals(List.of(SECRET), without.get("X-secret-key"));
        for (String variable : List.of("OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS")) {
            for (String value : List.of("x-api-key=other-vendor,x-secret-key=other-secret", "X%2DApi%2DKey=other", "X-Api-Key=" + API + ",X-Secret-Key=" + SECRET, "x-trace=" + SECRET, "authorization: Bearer abc", "x-a=%zz"))
                assertEquals(without, exportHeaders(Map.of(variable, value)), variable + "=" + value);
        }
        assertEquals("", err.toString());
    }

    /** Starts the agent with {@code env} and gives the request headers of one export, without the length of the body, which holds times and IDs. */
    static Map<String, List<String>> exportHeaders(Map<String, String> env) throws Exception {
        List<Map<String, List<String>>> seen = new java.util.concurrent.CopyOnWriteArrayList<>();
        var server = com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            try (exchange) {
                Map<String, List<String>> headers = new java.util.TreeMap<>(exchange.getRequestHeaders());
                headers.keySet().removeAll(List.of("Content-length", "Host"));
                seen.add(headers);
                exchange.getRequestBody().readAllBytes();
                exchange.sendResponseHeaders(200, -1);
            }
        });
        server.start();
        try {
            Map<String, String> options = Map.of("api_key", API, "secret_key", SECRET, "base_url", "http://127.0.0.1:" + server.getAddress().getPort());
            TraceAIAuto.resetForTest();
            TraceAIAuto.start(options, noInstrumentation(), env);
            assertTrue(TraceAIAuto.runtimeInstalled(), "the agent is off with " + env);
            assertTrue(new OtlpJsonExporter(AutoConfig.resolve(options, env)).export(KeyTransportAgentTest.spans()).isSuccess());
        } finally { TraceAIAuto.resetForTest(); server.stop(0); }
        assertEquals(1, seen.size());
        return seen.get(0);
    }

    @Test void theTargetIsCheckedAtStartup() {
        refused(config("http://api.futureagi.com:8080", Map.of("allow_insecure_http", "1"), Map.of("FI_ALLOW_INSECURE_HTTP", "1")));
        refused(config("http://collector.internal:4318", Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", "0")));
        assertDoesNotThrow(() -> config("http://collector.internal:4318", Map.of(), Map.of()).checkKeyTransport());
        assertDoesNotThrow(() -> config("http://otel_collector:4318", Map.of(), Map.of()).checkKeyTransport());
        assertDoesNotThrow(() -> config("http://api.futureagi.com", Map.of(), Map.of()).checkKeyTransport());
    }

    @Test void theConfigFileCanRefusePlaintextToo(@org.junit.jupiter.api.io.TempDir java.nio.file.Path directory) throws Exception {
        java.nio.file.Path file = directory.resolve("futureagi.toml");
        java.nio.file.Files.writeString(file, "allow_insecure_http = false\n");
        refused(config("http://collector.internal:4318", Map.of("config_file", file.toString()), Map.of()));
        assertDoesNotThrow(() -> config("http://collector.internal:4318", Map.of("config_file", file.toString()), Map.of("FI_ALLOW_INSECURE_HTTP", "1")).checkKeyTransport());
    }

    @Test void aRefusedStartupInstallsNoExporterAndWarnsWithoutValues() {
        TraceAIAuto.resetForTest(); // the agent state is static: start from none, whatever ran before
        assertFalse(TraceAIAuto.runtimeInstalled());
        TraceAIAuto.start(Map.of("api_key", API, "secret_key", SECRET, "base_url", "http://api.futureagi.com:8080/other"), null, Map.of());
        assertFalse(TraceAIAuto.runtimeInstalled(), "an exporter was installed for a refused configuration");
        assertEquals("disabled (key transport refused)", TraceAIAuto.statusOf("wire"), "the startup reached the key-transport gate, so the absence of an exporter is the refusal's");
        for (String value : List.of(API, SECRET, "other")) assertFalse(err.toString().contains(value));
    }

    @Test void aStartupRefusedBecausePlaintextIsOffNamesTheSetting() {
        TraceAIAuto.resetForTest();
        TraceAIAuto.start(Map.of("api_key", API, "secret_key", SECRET, "base_url", "http://collector.internal:4318"), null, Map.of("FI_ALLOW_INSECURE_HTTP", "0"));
        assertFalse(TraceAIAuto.runtimeInstalled());
        assertTrue(err.toString().contains("FI_ALLOW_INSECURE_HTTP"), err.toString());
        for (String value : List.of(API, SECRET, "collector.internal")) assertFalse(err.toString().contains(value));
    }

    @Test void numericAndTrailingDotLoopbackSpellingsAreOtherHostsInTheAgentToo() {
        for (String host : List.of("127.1", "0x7f.0.0.1", "2130706433", "0177.0.0.1", "127.0.0.1.")) {
            String base = "http://" + host + ":4318";
            refused(config(base, Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", "0")));
            boolean readAsHost = host.equals("2130706433") || host.equals("0177.0.0.1");
            if (readAsHost) {
                assertDoesNotThrow(() -> config(base, Map.of("allow_insecure_http", "1"), Map.of()).checkKeyTransport(), host);
                assertDoesNotThrow(() -> config(base, Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", "1")).checkKeyTransport(), host);
            } else {
                refused(config(base, Map.of("allow_insecure_http", "1"), Map.of()));
                refused(config(base, Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", "1")));
            }
        }
    }

    /** Only a value that says no refuses plaintext; true and 1 leave the warning out. The option in code comes before the environment. */
    @Test void theSettingHidesTheWarningOrRefusesPlaintext() {
        String base = "http://collector.internal:4318";
        for (Object hides : List.of(Boolean.TRUE, "1", "true"))
            assertDoesNotThrow(() -> config(base, Map.of("allow_insecure_http", hides), Map.of("FI_ALLOW_INSECURE_HTTP", "0")).checkKeyTransport(), String.valueOf(hides));
        assertFalse(err.toString().contains("without encryption"));
        for (Object refuses : List.of(Boolean.FALSE, "0", "false", "no", "off"))
            refused(config(base, Map.of("allow_insecure_http", refuses), Map.of("FI_ALLOW_INSECURE_HTTP", "1")));
        for (String value : List.of("", "2"))
            assertDoesNotThrow(() -> config(base, Map.of(), Map.of("FI_ALLOW_INSECURE_HTTP", value)).checkKeyTransport(), value);
        assertTrue(err.toString().contains("without encryption"));
    }

    @Test void controlTheSameStartupWithoutARefusalInstallsAnExporter() {
        try {
            TraceAIAuto.resetForTest();
            assertFalse(TraceAIAuto.runtimeInstalled(), "the state is reset before the case");
            TraceAIAuto.start(Map.of("api_key", API, "secret_key", SECRET, "base_url", "https://api.futureagi.com"), noInstrumentation(), Map.of());
            assertTrue(TraceAIAuto.runtimeInstalled(), "without a refusal the same startup installs its exporter, so the refused case is not vacuous");
        } finally { TraceAIAuto.resetForTest(); }
    }

    /** An Instrumentation that accepts transformers and does nothing, so the control starts the agent without attaching to this JVM. */
    static java.lang.instrument.Instrumentation noInstrumentation() {
        return (java.lang.instrument.Instrumentation)java.lang.reflect.Proxy.newProxyInstance(KeyTransportAgentAmbientTest.class.getClassLoader(), new Class<?>[] {java.lang.instrument.Instrumentation.class},
            (proxy, method, arguments) -> {
                Class<?> type = method.getReturnType();
                if (type == boolean.class) return method.getName().equals("isRetransformClassesSupported") || method.getName().equals("isModifiableClass");
                if (type == Class[].class) return new Class<?>[0];
                if (type == long.class) return 0L;
                return null;
            });
    }
}
