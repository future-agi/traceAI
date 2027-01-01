package ai.traceai;

import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.api.GlobalOpenTelemetry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

import static org.assertj.core.api.Assertions.assertThat;

/** Every project name reaches the collector: as it is in the resource of the spans, percent-encoded in the header when it is not plain ASCII. */
class ProjectNameHeaderTest {
    @BeforeEach @AfterEach void reset() { TraceAI.shutdown(); GlobalOpenTelemetry.resetForTest(); }

    @ParameterizedTest
    @CsvSource({"support 100% <a>, support 100% <a>", "Prüfung 1, Pr%C3%BCfung%201", "Prüfung 😀, Pr%C3%BCfung%20%F0%9F%98%80",
        "项目, %E9%A1%B9%E7%9B%AE", "'two\nlines', two%0Alines"})
    void theSpansArriveWithTheProjectName(String project, String header) throws Exception {
        List<String> headers = new CopyOnWriteArrayList<>();
        List<String> bodies = new CopyOnWriteArrayList<>();
        HttpServer collector = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        collector.createContext("/", exchange -> {
            try (exchange) {
                headers.add(exchange.getRequestHeaders().getFirst("fi-project-name"));
                bodies.add(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
                exchange.sendResponseHeaders(200, -1);
            }
        });
        collector.start();
        try {
            TraceAI.init(TraceConfig.builder().baseUrl("http://127.0.0.1:" + collector.getAddress().getPort())
                .apiKey("synthetic-api-key").secretKey("synthetic-secret-key").projectName(project).build());
            TraceAI.getTracer().startSpan("probe", FISpanKind.CHAIN).end();
            TraceAI.shutdown();
        } finally {
            collector.stop(0);
        }
        assertThat(headers).containsExactly(header);
        assertThat(bodies).singleElement().asString().contains("project_name", project, "probe");
    }
}
