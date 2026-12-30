package ai.traceai;

import static org.assertj.core.api.Assertions.assertThat;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.sdk.testing.junit5.OpenTelemetryExtension;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.RegisterExtension;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

class FITracerToolCallMessageTest {
    @RegisterExtension
    static final OpenTelemetryExtension otel = OpenTelemetryExtension.create();

    private static final String ARGUMENTS = "{\"city\":\"private-city\"}";

    private String attribute(TraceConfig config, String key, Map<String, Object> message) {
        otel.clearSpans();
        FITracer tracer = new FITracer(otel.getOpenTelemetry().getTracer("t"), config);
        var span = tracer.startSpan("model", FISpanKind.LLM);
        tracer.setInputMessages(span, List.of(message));
        tracer.setOutputMessage(span, message);
        span.end();
        return otel.getSpans().get(0).getAttributes().get(AttributeKey.stringKey(key));
    }

    private static Map<String, Object> toolTurn(String text) {
        return FITracer.toolCallMessage("assistant", text, List.of(FITracer.toolCall("call-1", "get_weather", ARGUMENTS)));
    }

    @Test
    void aToolCallKeepsTheShapeOfTheChatApi() {
        String json = attribute(TraceConfig.builder().build(), "gen_ai.output.messages", toolTurn(null));
        JsonObject message = JsonParser.parseString(json).getAsJsonArray().get(0).getAsJsonObject();
        JsonObject call = message.getAsJsonArray("tool_calls").get(0).getAsJsonObject();
        assertThat(message.get("role").getAsString()).isEqualTo("assistant");
        assertThat(message.has("content")).isFalse();
        assertThat(call.get("id").getAsString()).isEqualTo("call-1");
        assertThat(call.get("type").getAsString()).isEqualTo("function");
        assertThat(call.getAsJsonObject("function").get("name").getAsString()).isEqualTo("get_weather");
        assertThat(call.getAsJsonObject("function").get("arguments").getAsString()).isEqualTo(ARGUMENTS);
    }

    @Test
    void theOutputValueIsTheTextOrElseTheToolCalls() {
        assertThat(attribute(TraceConfig.builder().build(), "output.value", toolTurn("Let me look"))).isEqualTo("Let me look");
        assertThat(attribute(TraceConfig.builder().build(), "output.value", toolTurn(""))).contains("get_weather", "private-city");
        assertThat(attribute(TraceConfig.builder().build(), "output.value",
            FITracer.toolCallMessage("assistant", "", List.of()))).isEmpty();
    }

    @ParameterizedTest
    @ValueSource(strings = {"hideInputs", "hideOutputs", "hideInputMessages", "hideOutputMessages"})
    void everyContentSettingHidesTheArguments(String setting) {
        TraceConfig.Builder config = TraceConfig.builder();
        switch (setting) {
            case "hideInputs" -> config.hideInputs(true);
            case "hideOutputs" -> config.hideOutputs(true);
            case "hideInputMessages" -> config.hideInputMessages(true);
            default -> config.hideOutputMessages(true);
        }
        for (String key : List.of("gen_ai.input.messages", "gen_ai.output.messages", "output.value")) {
            assertThat(String.valueOf(attribute(config.build(), key, toolTurn(null)))).doesNotContain("private-city");
        }
    }
}
