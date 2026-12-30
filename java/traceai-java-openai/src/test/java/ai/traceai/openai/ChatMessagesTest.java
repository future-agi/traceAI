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
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.RegisterExtension;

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

    @Test void embeddingSpanNamesTheRequestedModel() throws Exception {
        try (var server = new OpenAILoopback("application/json", OpenAILoopback.EMBEDDING)) {
            client(server).createEmbedding(EmbeddingCreateParams.builder().model("embedding-model")
                .input(EmbeddingCreateParams.Input.ofString("text")).build());
        }
        assertThat(attribute("gen_ai.request.model")).isEqualTo("embedding-model");
    }
}
