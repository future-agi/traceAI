package ai.traceai;

import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.api.GlobalOpenTelemetry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

import static org.assertj.core.api.Assertions.assertThat;

/** A redirect on the same host is followed, any other one is not. */
class ExportRedirectTest {
    private final List<String> requests = new CopyOnWriteArrayList<>();
    private final List<byte[]> bodies = new CopyOnWriteArrayList<>();
    private HttpServer collector, second;

    @BeforeEach void setUp() throws IOException {
        TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest();
        collector = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        second = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
    }
    @AfterEach void tearDown() { TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); collector.stop(0); second.stop(0); }

    /** The path /tracer/v1/traces of the collector answers with the redirect; everything else on both servers takes the spans. */
    private void exportOneSpan(int status, String location) {
        int port = second.getAddress().getPort();
        for (HttpServer server : List.of(collector, second)) {
            server.createContext("/", exchange -> {
                try (exchange) {
                    bodies.add(exchange.getRequestBody().readAllBytes());
                    boolean redirects = server == collector && exchange.getRequestURI().getPath().equals("/tracer/v1/traces");
                    requests.add((server == collector ? "first " : "second ") + exchange.getRequestMethod() + " " + exchange.getRequestURI()
                        + " " + exchange.getRequestHeaders().getFirst("X-Secret-Key"));
                    if (redirects) exchange.getResponseHeaders().set("Location", location.replace("SECOND", String.valueOf(port)));
                    exchange.sendResponseHeaders(redirects ? status : 200, -1);
                }
            });
            server.start();
        }
        TraceAI.init(TraceConfig.builder().baseUrl("http://127.0.0.1:" + collector.getAddress().getPort())
            .apiKey("synthetic-api-key").secretKey("synthetic-secret-key").projectName("p").exportIntervalMs(60000).build());
        TraceAI.getTracer().startSpan("probe", FISpanKind.CHAIN).end();
        TraceAI.shutdown();
    }

    @ParameterizedTest
    @CsvSource({"307, /v2/traces?a=1, first POST /v2/traces?a=1", "308, http://127.0.0.1:SECOND/v2/traces, second POST /v2/traces", "307, HTTP://127.0.0.1:SECOND, second POST /"})
    void aRedirectOnTheSameHostDeliversTheSpans(int status, String location, String last) {
        exportOneSpan(status, location);
        assertThat(requests).containsExactly("first POST /tracer/v1/traces synthetic-secret-key", last + " synthetic-secret-key");
        assertThat(bodies.get(1)).isNotEmpty().isEqualTo(bodies.get(0));
    }

    @ParameterizedTest
    @CsvSource({"307, http://localhost:SECOND/x", "308, //localhost:SECOND/x", "307, http://localhost:SECOND\\@127.0.0.1/x", "307, http://127.0.0.1@localhost:SECOND/x",
        "307, http://127.0.0.1:SECOND\\@localhost:SECOND/x", "301, http://127.0.0.1:SECOND/x", "302, http://127.0.0.1:SECOND/x", "303, http://127.0.0.1:SECOND/x"})
    void anyOtherRedirectIsNotFollowed(int status, String location) {
        exportOneSpan(status, location);
        assertThat(requests).hasSize(1);
    }
}
