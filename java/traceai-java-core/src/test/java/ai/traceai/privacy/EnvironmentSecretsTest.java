package ai.traceai.privacy;

import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import ai.traceai.TraceConfig;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.List;
import java.util.Map;

import static io.opentelemetry.api.common.AttributeKey.stringArrayKey;
import static io.opentelemetry.api.common.AttributeKey.stringKey;
import static org.assertj.core.api.Assertions.assertThat;

class EnvironmentSecretsTest {
    private static final String KEY = "0123456789abcdef0123456789abcdef";

    @AfterEach
    void restore() {
        EnvironmentSecrets.setProcessForTest(null);
    }

    @ParameterizedTest
    @ValueSource(strings = {"AZURE_OPENAI_API_KEY", "AZURE_SEARCH_API_KEY", "AZURE_SEARCH_ADMIN_KEY", "CO_API_KEY",
        "COHERE_API_KEY", "OPENAI_API_KEY", "PINECONE_API_KEY", "AWS_SECRET_ACCESS_KEY"})
    void replacesTheValueOfAKeyVariable(String name) {
        assertThat(EnvironmentSecrets.from(Map.of(name, " " + KEY + "\n")).replace("key " + KEY + " rejected"))
            .isEqualTo("key <redacted> rejected");
    }

    @Test
    void keepsOtherVariablesAndShortValues() {
        EnvironmentSecrets secrets = EnvironmentSecrets.from(Map.of("OPENAI_API_KEY", "not-needed", "MODEL_KEY", KEY));
        assertThat(secrets.isEmpty()).isTrue();
        String text = "key " + KEY + " is not-needed";
        assertThat(secrets.replace(text)).isSameAs(text);
        assertThat(secrets.replace(null)).isNull();
    }

    @Test
    void aKeyThatContainsAnotherIsReplacedWhole() {
        EnvironmentSecrets secrets = EnvironmentSecrets.from(Map.of("OPENAI_API_KEY", KEY, "GROQ_API_KEY", KEY + "tail"));
        assertThat(secrets.replace("a " + KEY + "tail b " + KEY)).isEqualTo("a <redacted> b <redacted>");
    }

    @ParameterizedTest
    @CsvSource(delimiter = '|', value = {
        "0000000000000000|{\"order_id\": \"0000000000000000007\", \"trace\": \"00000000000000000000000000000007\"}",
        "0000000000000000|order 0000000000000000",
        "AAAAAAAAAAAAAAAA|iVBORw0KGgoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAB",
        "1234567890123456|card 1234567890123456",
        "abc1abc1abc1abc1abc1|abc1abc1abc1abc1abc1",
        "your-api-key-here|MISTRAL_API_KEY=\"your-api-key-here\"",
        "sk-no-key-required|start the server with sk-no-key-required",
        "acme-internal-llm-gateway|acme-internal-llm-gateway.example.com is up",
        "http://localhost:11434|GET http://localhost:11434/api/tags",
        "/run/secrets/openai_api_key_2|cannot read /run/secrets/openai_api_key_2",
        "~/keys/openai-2026.txt|cannot read ~/keys/openai-2026.txt",
        "../keys/openai-2026.txt|cannot read ../keys/openai-2026.txt",
        "C:\\keys\\openai2026.txt|cannot read C:\\keys\\openai2026.txt",
        "set me 1 before use please|set me 1 before use please"})
    void aValueThatIsNoKeyIsNotReplaced(String value, String text) {
        EnvironmentSecrets.setProcessForTest(Map.of("OPENAI_API_KEY", value));
        assertThat(EnvironmentSecrets.process().isEmpty()).isTrue();
        assertThat(CredentialText.replace(text)).isEqualTo(text);
    }

    @ParameterizedTest
    @ValueSource(strings = {"(%s)", "\"%s\"", "key=%s&x=1", "\\n%s\\n", "%%20%s%%20", "\\u201c%s\\u201d", "\\x1b%s.",
        "_%s_", "\u4e2d%s\u4e2d", "Bearer %s", "%s"})
    void aKeyIsReplacedWhereItStandsOnItsOwn(String around) {
        String aws = "/Zq7mPlain+Key/WithoutAShape91xAbCdEfGh3";
        EnvironmentSecrets secrets = EnvironmentSecrets.from(Map.of("OPENAI_API_KEY", KEY, "AWS_SECRET_ACCESS_KEY", aws));
        assertThat(secrets.replace(String.format(around, KEY))).isEqualTo(String.format(around, "<redacted>"));
        assertThat(secrets.replace(String.format(around, aws))).isEqualTo(String.format(around, "<redacted>"));
    }

    @Test
    void aLongerWordThatContainsAKeyIsNotReplaced() {
        EnvironmentSecrets secrets = EnvironmentSecrets.from(Map.of("OPENAI_API_KEY", KEY));
        for (String word : List.of("a" + KEY, KEY + "7", "x" + KEY + "y")) {
            assertThat(secrets.replace(word)).isEqualTo(word);
        }
    }

    @Test
    void errorTextHoldsNoConfiguredKey() {
        EnvironmentSecrets.setProcessForTest(Map.of("AZURE_OPENAI_API_KEY", KEY));
        assertThat(CredentialText.replace("Access denied for " + KEY)).isEqualTo("Access denied for <redacted>");
    }

    @Test
    void exportedSpansHoldNoConfiguredKey() {
        EnvironmentSecrets.setProcessForTest(Map.of("AZURE_OPENAI_API_KEY", KEY));
        InMemorySpanExporter memory = InMemorySpanExporter.create();
        SdkTracerProvider provider = SdkTracerProvider.builder()
            .addSpanProcessor(SimpleSpanProcessor.create(SecretReplacingSpanExporter.wrap(memory))).build();
        FITracer tracer = new FITracer(provider.get("t"), TraceConfig.builder().build());
        Span span = tracer.startSpan("chat", FISpanKind.LLM);
        span.setAttribute("url.full", "https://host/?code=" + KEY);
        span.setAttribute(stringArrayKey("list"), List.of("a", KEY));
        tracer.setError(span, new IllegalStateException("Access denied for " + KEY));
        span.end();

        SpanData data = memory.getFinishedSpanItems().get(0);
        assertThat(data.getAttributes().toString() + data.getEvents() + data.getStatus()).doesNotContain(KEY);
        assertThat(data.getAttributes().get(stringKey("url.full"))).isEqualTo("https://host/?code=<redacted>");
        assertThat(data.getAttributes().get(stringArrayKey("list"))).containsExactly("a", "<redacted>");
        assertThat(data.getStatus().getDescription()).isEqualTo("Access denied for <redacted>");
        provider.close();
    }
}
