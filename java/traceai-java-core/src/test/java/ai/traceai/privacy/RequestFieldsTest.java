package ai.traceai.privacy;

import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.sdk.testing.junit5.OpenTelemetryExtension;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.RegisterExtension;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.Duration;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;

class RequestFieldsTest {
    @RegisterExtension
    static final OpenTelemetryExtension otel = OpenTelemetryExtension.create();

    @ParameterizedTest
    @CsvSource(delimiter = '|', quoteCharacter = '~', value = {
        "{\"model\":\"m\",\"api_key\":\"tok\"}|{\"model\":\"m\"}",
        "{\"model\":\"m\",\"apiKey\":\"tok\",\"X-Api-Key\":\"tok\",\"extra_headers\":{\"a\":\"tok\"},\"extra_query\":{\"k\":\"tok\"}}|{\"model\":\"m\"}",
        "{\"httpOptions\":{\"headers\":{\"a\":\"tok\"}},\"seed\":1.0}|{\"seed\":1.0}",
        "{\"mcp_servers\":[{\"type\":\"url\",\"url\":\"https://u:tok@mcp.example/sse?key=tok\",\"name\":\"m\",\"authorization_token\":\"tok\"}]}|{\"mcp_servers\":[{\"type\":\"url\",\"url\":\"https://mcp.example/sse\",\"name\":\"m\"}]}",
        "{\"tools\":[{\"type\":\"mcp\",\"server_url\":\"https://mcp.example/sse?key=tok\",\"headers\":{\"X\":\"tok\"},\"authorization\":\"tok\"}]}|{\"tools\":[{\"type\":\"mcp\",\"server_url\":\"https://mcp.example/sse\"}]}",
        "{\"data_sources\":[{\"parameters\":{\"index\":\"i\",\"authentication\":{\"type\":\"api_key\",\"key\":\"tok\"}}}]}|{\"data_sources\":[{\"parameters\":{\"index\":\"i\"}}]}",
        "{\"connectors\":[{\"id\":\"web\",\"user_access_token\":\"tok\",\"options\":{\"api_key\":\"tok\",\"site\":\"x\"}}]}|{\"connectors\":[{\"id\":\"web\",\"options\":{\"site\":\"x\"}}]}"})
    void settingsThatCanHoldCredentialsAreLeftOut(String recorded, String expected) {
        assertThat(RequestFields.withoutCredentials(recorded)).isEqualTo(expected);
    }

    @ParameterizedTest
    @ValueSource(strings = {
        "{\"model\":\"m\",\"max_tokens\":5,\"messages\":[{\"role\":\"user\",\"content\":\"my \\\"api_key\\\": is\"}]}",
        // Content of the call: messages, inputs and the arguments of tool calls.
        "{\"messages\":[{\"role\":\"assistant\",\"content\":[{\"type\":\"tool_use\",\"input\":{\"headers\":{\"a\":\"b\"},\"password\":\"p\"}}]}]}",
        "{\"input\":{\"api_key\":\"x\"},\"output\":[{\"headers\":{\"a\":\"b\"}}]}",
        // The parameters of a tool: names, not values.
        "{\"tools\":[{\"name\":\"call\",\"input_schema\":{\"type\":\"object\",\"properties\":{\"api_key\":{\"type\":\"string\"},\"headers\":{\"type\":\"object\"},\"password\":{\"type\":\"string\"}},\"required\":[\"api_key\"]}}]}",
        // The address of a picture is content; only the address of an MCP server is shortened.
        "{\"tools\":[{\"type\":\"web\",\"url\":\"https://x.example/?key=1\",\"server_url\":\"https://x.example/?key=1\"}]}",
        "{\"logprobs\":[{\"token\":\"a\"}],\"api_key\":null}", "plain text with \"api_key\"", "{\"api_key\":\"cut of", ""})
    void everythingElseIsRecordedAsItIs(String recorded) {
        assertThat(RequestFields.withoutCredentials(recorded)).isSameAs(recorded);
        assertThat(RequestFields.withoutCredentials(null)).isNull();
    }

    @Test
    void rawInputAndOutputOfEveryWrapperGoThroughIt() {
        FITracer tracer = new FITracer(otel.getOpenTelemetry().getTracer("t"));
        Object request = Map.of("model", "m", "api_key", "tok-1", "tools", List.of(Map.of("type", "mcp", "authorization", "tok-2")));
        for (boolean bounded : new boolean[] {false, true}) {
            otel.clearSpans();
            var span = tracer.startSpan("s", FISpanKind.LLM);
            if (bounded) {
                tracer.setBoundedRawInput(span, request);
                tracer.setBoundedRawOutput(span, request);
            } else {
                tracer.setRawInput(span, request);
                tracer.setRawOutput(span, request);
            }
            span.end();
            var attributes = otel.getSpans().get(0).getAttributes();
            for (String key : List.of("fi.raw_input", "fi.raw_output")) {
                assertThat(attributes.get(AttributeKey.stringKey(key))).contains("\"model\":\"m\"").doesNotContain("tok-");
            }
        }
    }

    @Test
    void longRequestsAreReadInBoundedTime() {
        String text = "{\"api_key\":\"tok\",\"x\":\"" + "\\\"headers ".repeat(300_000) + "\"}";
        assertTimeoutPreemptively(Duration.ofSeconds(10), () ->
            assertThat(RequestFields.withoutCredentials(text)).doesNotContain("tok").contains("headers"));
    }
}
