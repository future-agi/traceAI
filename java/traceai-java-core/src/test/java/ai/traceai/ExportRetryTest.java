package ai.traceai;

import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.api.GlobalOpenTelemetry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

import static org.assertj.core.api.Assertions.assertThat;

/** A batch that did not get through is sent again, with the client name of the OpenTelemetry exporter. */
class ExportRetryTest {
    private final List<byte[]> bodies = new CopyOnWriteArrayList<>();
    private final List<Long> times = new CopyOnWriteArrayList<>();
    private final List<String> agents = new CopyOnWriteArrayList<>();
    private HttpServer server;

    @BeforeEach void setUp() { TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); }
    @AfterEach void tearDown() { TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); server.stop(0); }

    /** The collector gives {@code failing} for the first {@code times} requests, then 200; 0 closes the connection without an answer. */
    private void exportOneSpan(int failing, int failures) throws Exception {
        server = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        server.createContext("/", exchange -> {
            try (exchange) {
                times.add(System.nanoTime());
                bodies.add(exchange.getRequestBody().readAllBytes());
                agents.add(exchange.getRequestHeaders().getFirst("User-Agent"));
                boolean fails = bodies.size() <= failures;
                if (!fails || failing != 0) exchange.sendResponseHeaders(fails ? failing : 200, -1);
            }
        });
        server.start();
        TraceAI.init(TraceConfig.builder().baseUrl("http://127.0.0.1:" + server.getAddress().getPort())
            .apiKey("synthetic-api-key").secretKey("synthetic-secret-key").projectName("p").exportIntervalMs(60000).build());
        TraceAI.getTracer().startSpan("probe", FISpanKind.CHAIN).end();
        TraceAI.shutdown();
    }

    @ParameterizedTest @ValueSource(ints = {0, 408, 429, 502, 503, 504})
    void aBatchIsSentAgainAfterAShortOutage(int failing) throws Exception {
        exportOneSpan(failing, 1);
        assertThat(bodies).hasSize(2);
        assertThat(bodies.get(1)).isEqualTo(bodies.get(0));
        assertThat((times.get(1) - times.get(0)) / 1_000_000).as("pause in ms").isGreaterThanOrEqualTo(700);
    }

    @ParameterizedTest @ValueSource(ints = {400, 401, 404, 500})
    void aBatchThatIsRefusedIsNotSentAgain(int failing) throws Exception {
        exportOneSpan(failing, 1);
        assertThat(bodies).hasSize(1);
    }

    @Test void fiveTriesAreMadeWithAGrowingPause() throws Exception {
        exportOneSpan(503, 9);
        assertThat(bodies).hasSize(5);
        assertThat((times.get(4) - times.get(3)) / 1_000_000).as("last pause in ms").isGreaterThanOrEqualTo(2500);
    }

    @Test void theClientNameIsThatOfTheOpenTelemetryExporter() throws Exception {
        exportOneSpan(200, 0);
        assertThat(agents).hasSize(1);
        assertThat(agents.get(0)).startsWith("OTel-OTLP-Exporter-Java/1.");
    }
}
