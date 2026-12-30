package ai.traceai;

import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.api.GlobalOpenTelemetry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.logging.Handler;
import java.util.logging.Level;
import java.util.logging.LogRecord;
import java.util.logging.Logger;

import static org.assertj.core.api.Assertions.assertThat;

/** The log says why spans did not reach the collector, on java.util.logging, and never holds a key. */
class ExportFailureLogTest {
    private static final String API_KEY = "synthetic-api-key", SECRET_KEY = "synthetic-secret-key";
    private final Logger logger = Logger.getLogger("ai.traceai");
    private final List<LogRecord> records = new CopyOnWriteArrayList<>();
    private final Handler handler = new Handler() {
        @Override public void publish(LogRecord record) { records.add(record); }
        @Override public void flush() { }
        @Override public void close() { }
    };
    private HttpServer server;

    @BeforeEach void setUp() { TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); logger.addHandler(handler); }
    @AfterEach void tearDown() {
        TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); logger.removeHandler(handler);
        if (server != null) server.stop(0);
    }

    private String answering(int status) throws IOException { return answering(status, new byte[0]); }
    private String answering(int status, byte[] body) throws IOException {
        return serving(exchange -> {
            try (exchange) {
                exchange.getRequestBody().readAllBytes();
                exchange.getResponseHeaders().set("Location", "http://elsewhere.example/");
                exchange.sendResponseHeaders(status, body.length == 0 ? -1 : body.length);
                exchange.getResponseBody().write(body);
            }
        });
    }
    private String serving(HttpHandler handler) throws IOException {
        server = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        server.createContext("/", handler);
        server.start();
        return "127.0.0.1:" + server.getAddress().getPort();
    }
    /** A google.rpc.Status in protobuf: code 8, the message, and one more field after it. */
    private static byte[] status(String message) {
        byte[] text = message.getBytes(StandardCharsets.UTF_8);
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.writeBytes(new byte[] {0x08, 0x08, 0x12});
        int length = text.length;
        for (; length > 0x7f; length >>>= 7) out.write(length & 0x7f | 0x80);
        out.write(length);
        out.writeBytes(text);
        out.writeBytes(new byte[] {0x1a, 0x01, 0x00});
        return out.toByteArray();
    }
    private static String closedPort() throws IOException {
        try (ServerSocket socket = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) { return "127.0.0.1:" + socket.getLocalPort(); }
    }
    private LogRecord exportOneSpan(String url, String apiKey) {
        TraceAI.init(TraceConfig.builder().baseUrl(url).apiKey(apiKey).secretKey(SECRET_KEY).projectName("p").exportIntervalMs(60000).build());
        TraceAI.getTracer().startSpan("probe", FISpanKind.CHAIN).end();
        TraceAI.shutdown();
        List<LogRecord> failures = records.stream().filter(record -> record.getMessage().startsWith("Failed to export spans.")).toList();
        assertThat(failures).hasSize(1);
        assertThat(failures.get(0).getMessage()).doesNotContain(API_KEY, SECRET_KEY);
        return failures.get(0);
    }

    @Test void aCollectorThatIsDownIsNamedWithTheReason() throws Exception {
        String address = closedPort();
        LogRecord record = exportOneSpan("http://" + address + "/path-" + API_KEY, API_KEY);
        assertThat(record.getLevel()).isEqualTo(Level.SEVERE);
        assertThat(record.getMessage()).contains("The request could not be executed. Full error message: Failed to connect to http://" + address + " (ConnectException")
            .doesNotContain("path-");
        assertThat(record.getThrown()).isInstanceOf(java.net.ConnectException.class);
    }

    @Test void anAnswerThatRefusesTheSpansIsNamedWithItsStatus() throws Exception {
        String address = answering(401);
        LogRecord record = exportOneSpan("http://" + address, API_KEY);
        assertThat(record.getLevel()).isEqualTo(Level.WARNING);
        assertThat(record.getMessage()).contains("Server responded with HTTP status code 401", "Collector: http://" + address);
    }

    @Test void theMessageOfTheCollectorIsShown() throws Exception {
        String address = answering(429, status("quota exceeded: 1000 spans a month"));
        assertThat(exportOneSpan("http://" + address, API_KEY).getMessage()).isEqualTo("Failed to export spans. Server responded with HTTP status code 429. "
            + "Error message: quota exceeded: 1000 spans a month. Collector: http://" + address);
    }

    @Test void theMessageIsOneShortLineWithoutAKey() throws Exception {
        String address = answering(400, status("key " + API_KEY + " refused\r\nSEVERE: \u001b[2Ja\u202eline of its own " + "x".repeat(200_000)));
        assertThat(exportOneSpan("http://" + address, API_KEY).getMessage()).hasSizeLessThan(1200)
            .contains("Error message: key <redacted> refused SEVERE: [2Ja line of its own xxx", "x...[truncated]. Collector: http://" + address)
            .doesNotContain("\n", "\r", "\u001b", "\u202e");
    }

    @Test void anAnswerThatIsNoStatusIsNotShown() throws Exception {
        String large = "<html>" + "a page of a proxy ".repeat(20_000) + "</html>";
        for (String body : List.of("Unauthorized", "{\"error\":\"authentication failed\"}", large)) {
            records.clear();
            String address = answering(401, body.getBytes(StandardCharsets.UTF_8));
            assertThat(exportOneSpan("http://" + address, API_KEY).getMessage())
                .isEqualTo("Failed to export spans. Server responded with HTTP status code 401. Collector: http://" + address);
            server.stop(0);
        }
        ExportFailureLog failures = new ExportFailureLog(java.net.URI.create("https://collector.example/tracer/v1/traces"));
        records.clear();
        byte[] whole = status("a message that is cut off");
        failures.rejected(400, java.util.Arrays.copyOf(whole, 12));
        failures.rejected(400, new byte[] {0x12, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1});
        failures.rejected(400, new byte[] {0x12, -1, -1, -1, -1, 0x07});
        assertThat(records).hasSize(3).allSatisfy(record -> assertThat(record.getMessage()).doesNotContain("Error message"));
    }

    @Test void aRefusalWhoseBodyStopsHalfWayIsStillWritten() throws Exception {
        CountDownLatch done = new CountDownLatch(1);
        String address = serving(exchange -> {
            try (exchange) {
                exchange.getRequestBody().readAllBytes();
                exchange.sendResponseHeaders(500, 100);
                exchange.getResponseBody().write(status("next hop is down"));
                exchange.getResponseBody().flush();
                done.await(30, TimeUnit.SECONDS);
            } catch (InterruptedException stopped) { Thread.currentThread().interrupt(); }
        });
        try { assertThat(exportOneSpan("http://" + address, API_KEY).getMessage()).contains("HTTP status code 500. Error message: next hop is down. Collector"); }
        finally { done.countDown(); }
    }

    @Test void aCollectorThatDoesNotAnswerBeforeTheShutdownIsNamedOnce() throws Exception {
        CountDownLatch answer = new CountDownLatch(1);
        String address = serving(exchange -> {
            try (exchange) {
                exchange.getRequestBody().readAllBytes();
                answer.await(60, TimeUnit.SECONDS);
                exchange.sendResponseHeaders(503, -1);
            } catch (InterruptedException stopped) { Thread.currentThread().interrupt(); }
        });
        try {
            LogRecord record = exportOneSpan("http://" + address, API_KEY);
            assertThat(record.getLevel()).isEqualTo(Level.SEVERE);
            assertThat(record.getMessage()).endsWith("Full error message: timeout, the request was still running when TraceAI was shut down. Collector: http://" + address);
        } finally { answer.countDown(); }
        Thread.sleep(1000);
        assertThat(records.stream().filter(record -> record.getMessage().startsWith("Failed to export spans."))).hasSize(1);
    }

    /** The shutdown gives up while the batch is sent again: the line has the reason of the first try, not "timeout". */
    @Test void theReasonOfTheLastTryIsWrittenWhenTheShutdownDoesNotWaitForTheNextOne() throws Exception {
        CountDownLatch second = new CountDownLatch(1), done = new CountDownLatch(1);
        java.util.concurrent.atomic.AtomicInteger requests = new java.util.concurrent.atomic.AtomicInteger();
        String address = serving(exchange -> {
            try (exchange) {
                exchange.getRequestBody().readAllBytes();
                if (requests.incrementAndGet() > 1) { second.countDown(); done.await(30, TimeUnit.SECONDS); }
                byte[] body = status("server busy");
                exchange.sendResponseHeaders(503, body.length);
                exchange.getResponseBody().write(body);
            } catch (InterruptedException stopped) { Thread.currentThread().interrupt(); }
        });
        var memory = io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter.create();
        try (var provider = io.opentelemetry.sdk.trace.SdkTracerProvider.builder()
                .addSpanProcessor(io.opentelemetry.sdk.trace.export.SimpleSpanProcessor.create(memory)).build()) {
            provider.get("test").spanBuilder("probe").startSpan().end();
            var exporter = new KeyedOtlpSpanExporter(KeyTransport.check("http://" + address, true, java.util.Map.of(), false),
                API_KEY, SECRET_KEY, "p", java.time.Duration.ofMillis(100));
            exporter.export(memory.getFinishedSpanItems());
            assertThat(second.await(10, TimeUnit.SECONDS)).isTrue();
            assertThat(records).as("nothing is written while the batch is sent again").isEmpty();
            exporter.logUnanswered();
            exporter.shutdown();
        } finally { done.countDown(); }
        assertThat(records).hasSize(1);
        assertThat(records.get(0).getMessage()).isEqualTo(
            "Failed to export spans. Server responded with HTTP status code 503. Error message: server busy. Collector: http://" + address);
    }

    @Test void theMessageIsReadForAHostNameWithAnUnderscoreToo() throws Exception {
        String proxyHost = System.getProperty("http.proxyHost"), proxyPort = System.getProperty("http.proxyPort");
        String address = answering(413, status("payload too large"));
        System.setProperty("http.proxyHost", "127.0.0.1");
        System.setProperty("http.proxyPort", address.substring(address.indexOf(':') + 1));
        try {
            assertThat(exportOneSpan("http://otel_collector.invalid:4318", API_KEY).getMessage())
                .contains("HTTP status code 413. Error message: payload too large. Collector: http://otel_collector.invalid:4318");
        } finally { restore("http.proxyHost", proxyHost); restore("http.proxyPort", proxyPort); }
    }
    private static void restore(String name, String value) {
        if (value == null) System.clearProperty(name); else System.setProperty(name, value);
    }

    @Test void aRedirectThatIsNotFollowedIsNamedWithTheReason() throws Exception {
        LogRecord record = exportOneSpan("http://" + answering(307), API_KEY);
        assertThat(record.getMessage()).contains("the redirect (HTTP 307) leads to another host. Set the final address as the base URL").doesNotContain("elsewhere");
    }

    @Test void aKeyThatIsNoHeaderValueIsNotWritten() throws Exception {
        LogRecord record = exportOneSpan("http://" + closedPort(), API_KEY + "\n");
        assertThat(record.getLevel()).isEqualTo(Level.SEVERE);
        assertThat(record.getMessage()).contains("The request could not be built", "the API key");
        assertThat(record.getThrown()).isNull();
    }

    @Test void aTimeoutIsNamedWithoutTheStepsBelowIt() {
        ExportFailureLog failures = new ExportFailureLog(java.net.URI.create("https://collector.example/tracer/v1/traces"));
        Exception timeout = new java.net.http.HttpTimeoutException("request timed out");
        failures.notSent(timeout.initCause(new IOException("connection closed locally")));
        assertThat(records.get(0).getMessage()).isEqualTo("Failed to export spans. The request could not be executed. Full error message: "
            + "HttpTimeoutException: request timed out. Collector: https://collector.example");
    }

    @Test void aKnownSecretInTheErrorIsReplacedAndItsStackTraceLeftOut() {
        ai.traceai.privacy.KnownSecrets.process().register(API_KEY);
        ExportFailureLog failures = new ExportFailureLog(java.net.URI.create("https://collector.example:4318/tracer/v1/traces"));
        failures.notSent(new java.util.concurrent.CompletionException(new IOException("answered " + API_KEY, new IllegalStateException())));
        assertThat(records).hasSize(1);
        assertThat(records.get(0).getMessage()).isEqualTo("Failed to export spans. The request could not be executed. Full error message: "
            + "IOException: answered <redacted>, caused by IllegalStateException. Collector: https://collector.example:4318");
        assertThat(records.get(0).getThrown()).isNull();
    }

    @Test void manyFailuresAreWrittenAsByTheOpenTelemetryExporter() {
        ExportFailureLog failures = new ExportFailureLog(java.net.URI.create("https://collector.example/tracer/v1/traces"));
        for (int i = 0; i < 50; i++) failures.rejected(503, new byte[0]);
        assertThat(records).hasSize(7);
        assertThat(records.get(5).getMessage()).isEqualTo("Too many log messages detected. Will only log once per minute from now on.");
        assertThat(records.get(6).getMessage()).isEqualTo(records.get(0).getMessage()).startsWith("Failed to export spans.");
    }
}
