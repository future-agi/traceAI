package ai.traceai.openai;

import static org.assertj.core.api.Assertions.assertThat;

import ai.traceai.FITracer;
import ai.traceai.TraceConfig;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.openai.client.okhttp.OpenAIOkHttpClient;
import com.openai.models.ChatCompletionCreateParams;
import com.openai.models.ChatCompletionMessageParam;
import com.openai.models.ChatCompletionSystemMessageParam;
import com.openai.models.ChatCompletionUserMessageParam;
import com.openai.models.EmbeddingCreateParams;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.sdk.testing.junit5.OpenTelemetryExtension;
import java.nio.charset.StandardCharsets;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.RegisterExtension;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

class ChatMessagesTest {
    @RegisterExtension
    static final OpenTelemetryExtension otel = OpenTelemetryExtension.create();

    private static final String TOOL_CALL = "{\"id\":\"call-1\",\"type\":\"function\",\"function\":"
        + "{\"name\":\"get_weather\",\"arguments\":\"{\\\"city\\\":\\\"Paris\\\"}\"}}";
    private static final String TOOL_RESPONSE = "{\"id\":\"c\",\"object\":\"chat.completion\",\"created\":1,\"model\":\"m\",\"choices\":"
        + "[{\"index\":0,\"message\":{\"role\":\"assistant\",\"content\":null,\"refusal\":null,\"tool_calls\":[" + TOOL_CALL + "]},"
        + "\"finish_reason\":\"tool_calls\",\"logprobs\":null}]}";
    private static final String TOOL_STREAM = chunk("{\"role\":\"assistant\",\"content\":null,\"tool_calls\":[{\"index\":0,\"id\":\"call-1\","
            + "\"type\":\"function\",\"function\":{\"name\":\"get_weather\",\"arguments\":\"\"}}]}", "null")
        + chunk("{\"tool_calls\":[{\"index\":0,\"function\":{\"arguments\":\"{\\\"city\\\":\"}}]}", "null")
        + chunk("{\"tool_calls\":[{\"index\":0,\"function\":{\"arguments\":\"\\\"Paris\\\"}\"}}]}", "null")
        + chunk("{}", "\"tool_calls\"") + "data: [DONE]\n\n";

    private static String chunk(String delta, String finishReason) {
        return "data: {\"id\":\"c\",\"object\":\"chat.completion.chunk\",\"created\":1,\"model\":\"m\",\"choices\":[{\"index\":0,\"delta\":"
            + delta + ",\"finish_reason\":" + finishReason + "}]}\n\n";
    }

    private static ChatCompletionCreateParams params() {
        return ChatCompletionCreateParams.builder().model("m").temperature(0.5)
            .addMessage(ChatCompletionMessageParam.ofChatCompletionSystemMessageParam(ChatCompletionSystemMessageParam.builder()
                .role(ChatCompletionSystemMessageParam.Role.SYSTEM)
                .content(ChatCompletionSystemMessageParam.Content.ofTextContent("be short")).build()))
            .addMessage(ChatCompletionMessageParam.ofChatCompletionUserMessageParam(ChatCompletionUserMessageParam.builder()
                .role(ChatCompletionUserMessageParam.Role.USER)
                .content(ChatCompletionUserMessageParam.Content.ofTextContent("weather?")).build()))
            .build();
    }

    private static FITracer tracer(TraceConfig.Builder config) {
        return new FITracer(otel.getOpenTelemetry().getTracer("test"), config.build());
    }

    private static TracedOpenAIClient client(OpenAILoopback server) {
        return new TracedOpenAIClient(OpenAIOkHttpClient.builder().apiKey("synthetic").baseUrl(server.url()).maxRetries(0).build(),
            tracer(TraceConfig.builder()));
    }

    private static String attribute(String key) {
        return otel.getSpans().get(0).getAttributes().get(AttributeKey.stringKey(key));
    }

    private static JsonArray messages(String key) {
        return JsonParser.parseString(attribute(key)).getAsJsonArray();
    }

    private static void assertToolCallRecorded() {
        JsonObject message = messages("gen_ai.output.messages").get(0).getAsJsonObject();
        assertThat(message.getAsJsonArray("tool_calls").get(0)).isEqualTo(JsonParser.parseString(TOOL_CALL));
        assertThat(attribute("output.value")).contains("get_weather", "Paris");
    }

    @Test void facadeRecordsRolesTextAndToolCalls() throws Exception {
        try (var server = new OpenAILoopback("application/json", TOOL_RESPONSE)) {
            client(server).createChatCompletion(params());
        }
        assertThat(messages("gen_ai.input.messages")).isEqualTo(JsonParser.parseString(
            "[{\"role\":\"system\",\"content\":\"be short\"},{\"role\":\"user\",\"content\":\"weather?\"}]"));
        assertThat(attribute("input.value")).contains("be short", "weather?");
        assertToolCallRecorded();
    }

    @Test void facadeStreamAssemblesToolCallsAndRecordsParameters() throws Exception {
        try (var server = new OpenAILoopback("text/event-stream", TOOL_STREAM);
             var stream = client(server).streamChatCompletionResponse(params())) {
            assertThat(stream.stream().count()).isEqualTo(4);
        }
        assertToolCallRecorded();
        assertThat(otel.getSpans().get(0).getAttributes().get(AttributeKey.doubleKey("gen_ai.request.temperature"))).isEqualTo(0.5);
    }

    @Test void transportRecordsToolCallsOfAnswersAndStreams() {
        OpenAITrace answer = new OpenAITrace(tracer(TraceConfig.builder()), "chat");
        answer.response(TOOL_RESPONSE.getBytes(StandardCharsets.UTF_8));
        answer.end(true);
        assertToolCallRecorded();
        otel.clearSpans();
        OpenAITrace stream = new OpenAITrace(tracer(TraceConfig.builder()), "chat");
        TOOL_STREAM.lines().filter(line -> line.startsWith("data: ")).forEach(line -> stream.event(line.substring(6)));
        stream.end(true);
        assertToolCallRecorded();
    }

    @Test void hiddenInputsAlsoHideToolArguments() {
        OpenAITrace trace = new OpenAITrace(tracer(TraceConfig.builder().hideInputs(true)), "chat");
        trace.response(TOOL_RESPONSE.getBytes(StandardCharsets.UTF_8));
        trace.end(true);
        assertThat(attribute("gen_ai.output.messages")).contains("get_weather").doesNotContain("Paris");
        assertThat(attribute("output.value")).doesNotContain("Paris");
    }

    private static final String HISTORY = "{\"role\":\"user\",\"content\":\"weather?\"},{\"role\":\"assistant\",\"content\":null,"
        + "\"tool_calls\":[" + TOOL_CALL + ",{\"id\":\"call-2\",\"type\":\"custom\",\"custom\":{\"name\":\"run_sql\",\"input\":\"from Paris\"}}]},"
        + "{\"role\":\"assistant\",\"content\":null,\"function_call\":{\"name\":\"old_style\",\"arguments\":\"Paris\"}}";

    @ParameterizedTest
    @ValueSource(strings = {"hideInputs", "hideOutputs", "hideInputMessages", "hideOutputMessages"})
    void everyHideSettingCoversToolArgumentsInTheRequest(String setting) throws Exception {
        for (String body : List.of("{\"model\":\"m\",\"messages\":[" + HISTORY + "]}",
                "{\"model\":\"m\",\"input\":[{\"role\":\"user\",\"content\":\"weather?\"},"
                    + "{\"type\":\"function_call\",\"name\":\"get_weather\",\"arguments\":\"Paris\"},"
                    + "{\"type\":\"custom_tool_call\",\"name\":\"run_sql\",\"input\":\"from Paris\"}]}")) {
            otel.clearSpans();
            OpenAITrace trace = new OpenAITrace(tracer(hiding(setting)), "chat");
            trace.request(body.getBytes(StandardCharsets.UTF_8));
            trace.end(true);
            assertThat(otel.getSpans().get(0).getAttributes().toString()).doesNotContain("Paris");
            if (setting.startsWith("hideOutput")) {
                assertThat(attribute("input.value")).contains("weather?", "get_weather", "run_sql");
            }
        }
    }

    private static TraceConfig.Builder hiding(String setting) {
        return switch (setting) {
            case "hideInputs" -> TraceConfig.builder().hideInputs(true);
            case "hideOutputs" -> TraceConfig.builder().hideOutputs(true);
            case "hideInputMessages" -> TraceConfig.builder().hideInputMessages(true);
            default -> TraceConfig.builder().hideOutputMessages(true);
        };
    }

    @Test void requestValueIsUnchangedWhenNothingIsHidden() {
        OpenAITrace trace = new OpenAITrace(tracer(TraceConfig.builder()), "chat");
        trace.request(("{\"model\":\"m\",\"messages\":[" + HISTORY + "]}").getBytes(StandardCharsets.UTF_8));
        trace.end(true);
        assertThat(attribute("input.value")).isEqualTo(JsonParser.parseString("[" + HISTORY + "]").toString());
    }

    @Test void customToolCallKeepsItsInputOnlyWhenNothingIsHidden() {
        String answer = TOOL_RESPONSE.replace(TOOL_CALL,
            "{\"id\":\"call-2\",\"type\":\"custom\",\"custom\":{\"name\":\"run_sql\",\"input\":\"from Paris\"}}");
        for (boolean hide : new boolean[] {false, true}) {
            otel.clearSpans();
            OpenAITrace trace = new OpenAITrace(tracer(TraceConfig.builder().hideInputs(hide)), "chat");
            trace.response(answer.getBytes(StandardCharsets.UTF_8));
            trace.end(true);
            for (String key : List.of("gen_ai.output.messages", "output.value")) {
                assertThat(attribute(key)).contains("run_sql");
                assertThat(attribute(key).contains("Paris")).isEqualTo(!hide);
            }
        }
    }

    @Test void laterChunksWithEmptyIdAndNameKeepTheFirstOnes() {
        StreamedToolCalls calls = new StreamedToolCalls();
        for (String delta : List.of("{\"index\":0,\"id\":\"call-1\",\"type\":\"function\",\"function\":{\"name\":\"get_weather\",\"arguments\":\"\"}}",
                "{\"index\":0,\"id\":\"\",\"function\":{\"name\":\"\",\"arguments\":\"{\\\"city\\\":\\\"Paris\\\"}\"}}")) {
            assertThat(calls.add(JsonParser.parseString("[" + delta + "]"))).isTrue();
        }
        assertThat(calls.toJson().get(0)).isEqualTo(JsonParser.parseString(TOOL_CALL));
    }

    @Test void argumentsBeyondTheLimitAreAPrefix() {
        StreamedToolCalls calls = new StreamedToolCalls();
        String start = "a".repeat(31_990);
        boolean[] complete = new boolean[3];
        String[] parts = {start, "b".repeat(20), "c"};
        for (int i = 0; i < parts.length; i++) {
            complete[i] = calls.add(JsonParser.parseString("[{\"index\":0,\"function\":{\"arguments\":\"" + parts[i] + "\"}}]"));
        }
        assertThat(complete).containsExactly(true, false, false);
        assertThat(calls.toJson().get(0).getAsJsonObject().getAsJsonObject("function").get("arguments").getAsString())
            .isEqualTo(start + "b".repeat(10));
    }

    @Test void embeddingSpanNamesTheRequestedModel() throws Exception {
        try (var server = new OpenAILoopback("application/json", OpenAILoopback.EMBEDDING)) {
            client(server).createEmbedding(EmbeddingCreateParams.builder().model("embedding-model")
                .input(EmbeddingCreateParams.Input.ofString("text")).build());
        }
        assertThat(attribute("gen_ai.request.model")).isEqualTo("embedding-model");
    }
}
