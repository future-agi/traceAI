package ai.traceai.spring.autoconfigure;

import com.sun.net.httpserver.HttpServer;
import io.opentelemetry.proto.collector.trace.v1.ExportTraceServiceRequest;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.CopyOnWriteArrayList;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * What the starter sends under the hide settings. Each case is a child JVM ({@link NoExportChild}) whose real environment holds the
 * FI_HIDE_* variables; a traceai.hide-* property of the application wins over its variable.
 */
class HideSettingsEnvironmentTest {
    private final List<String> received = new CopyOnWriteArrayList<>();
    private HttpServer collector;

    @BeforeEach
    void start() throws Exception {
        collector = HttpServer.create(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), 0), 0);
        collector.createContext("/", exchange -> {
            try (exchange) {
                received.add(ExportTraceServiceRequest.parseFrom(exchange.getRequestBody()).toString());
                exchange.sendResponseHeaders(200, -1);
            }
        });
        collector.start();
    }

    @AfterEach
    void stop() {
        collector.stop(0);
    }

    /** The last four columns: whether the input value, the output value, the input message and the output message are sent. */
    @ParameterizedTest
    @CsvSource(nullValues = "-", value = {
        "-,                               -,                                 true,  true,  true,  true",
        "FI_HIDE_INPUTS=true,             -,                                 false, true,  false, true",
        "FI_HIDE_OUTPUTS=true,            -,                                 true,  false, true,  false",
        "FI_HIDE_INPUT_MESSAGES=true,     -,                                 false, true,  false, true",
        "FI_HIDE_OUTPUT_MESSAGES=true,    -,                                 true,  false, true,  false",
        "-,                               traceai.hide-inputs=true,          false, true,  false, true",
        "-,                               traceai.hide-output-messages=true, true,  false, true,  false",
        "FI_HIDE_INPUTS=true,             traceai.hide-inputs=false,         true,  true,  true,  true",
        "FI_HIDE_INPUTS=true,             traceai.hide-outputs=true,         false, false, false, false",
    })
    void theVariableDecidesUnlessThePropertyIsSet(String variable, String property, boolean input, boolean output, boolean inputMessage,
                                                  boolean outputMessage) throws Exception {
        Map<String, String> env = new TreeMap<>(Map.of("FI_BASE_URL", "http://127.0.0.1:" + collector.getAddress().getPort(),
            "FI_API_KEY", "synthetic-api-key", "FI_SECRET_KEY", "synthetic-secret-key"));
        if (variable != null) env.put(variable.split("=")[0], variable.split("=")[1]);

        String log = property == null ? NoExportEnvironmentTest.run(env) : NoExportEnvironmentTest.run(env, property);

        String sent = String.join("\n", received);
        assertThat(sent).as(log).contains("probe");
        assertThat(sent.contains("SEED-INPUT-VALUE")).as("input value").isEqualTo(input);
        assertThat(sent.contains("SEED-OUTPUT-VALUE")).as("output value").isEqualTo(output);
        assertThat(sent.contains("SEED-INPUT-MESSAGE")).as("input message").isEqualTo(inputMessage);
        assertThat(sent.contains("SEED-OUTPUT-MESSAGE")).as("output message").isEqualTo(outputMessage);
    }
}
