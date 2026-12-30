package ai.traceai;

import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.api.GlobalOpenTelemetry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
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

    private String answering(int status) throws IOException {
        server = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        server.createContext("/", exchange -> {
            try (exchange) {
                exchange.getRequestBody().readAllBytes();
                exchange.getResponseHeaders().set("Location", "http://elsewhere.example/");
                exchange.sendResponseHeaders(status, -1);
            }
        });
        server.start();
        return "127.0.0.1:" + server.getAddress().getPort();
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

    @Test void aKnownSecretInTheErrorIsReplacedAndItsStackTraceLeftOut() {
        ai.traceai.privacy.KnownSecrets.process().register(API_KEY);
        ExportFailureLog failures = new ExportFailureLog(java.net.URI.create("https://collector.example:4318/tracer/v1/traces"));
        failures.notSent(new java.util.concurrent.CompletionException(new IOException("answered " + API_KEY, new IllegalStateException())));
        assertThat(records).hasSize(1);
        assertThat(records.get(0).getMessage()).isEqualTo("Failed to export spans. The request could not be executed. Full error message: "
            + "IOException: answered <redacted>, caused by IllegalStateException. Collector: https://collector.example:4318");
        assertThat(records.get(0).getThrown()).isNull();
    }

    @Test void manyFailuresWriteFiveLines() {
        ExportFailureLog failures = new ExportFailureLog(java.net.URI.create("https://collector.example/tracer/v1/traces"));
        for (int i = 0; i < 50; i++) failures.rejected(503);
        assertThat(records).hasSize(5);
        assertThat(records.get(3).getMessage()).doesNotContain("From now on");
        assertThat(records.get(4).getMessage()).endsWith("From now on one such line is written a minute");
    }
}
