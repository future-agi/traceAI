package ai.traceai.privacy;

import ai.traceai.FISpanKind;
import ai.traceai.FITracer;
import ai.traceai.TraceConfig;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.sdk.testing.junit5.OpenTelemetryExtension;
import io.opentelemetry.sdk.trace.data.SpanData;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.RegisterExtension;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;

class CredentialTextTest {
    private static final String TAIL = "Synthetic0123456789Synthetic0123456789";

    @RegisterExtension
    static final OpenTelemetryExtension otel = OpenTelemetryExtension.create();

    @ParameterizedTest
    @ValueSource(strings = {"sk-", "sk-proj-", "sk-ant-api03-", "sk-or-v1-", "sk_live_", "ghp_", "github_pat_", "xoxb-"})
    void replacesKeyShapes(String prefix) {
        assertThat(CredentialText.replace("Incorrect API key provided: " + prefix + TAIL + ". Check it."))
            .isEqualTo("Incorrect API key provided: <redacted>. Check it.");
        assertThat(CredentialText.replace("{\"key\":\"" + prefix + TAIL + "\"}")).isEqualTo("{\"key\":\"<redacted>\"}");
        assertThat(CredentialText.replace("line\\n" + prefix + TAIL)).isEqualTo("line\\n<redacted>");
    }

    @Test
    void replacesCloudKeysTokensAndPrivateKeys() {
        assertThat(CredentialText.replace("key AIza" + "A".repeat(35) + " bad")).isEqualTo("key <redacted> bad");
        assertThat(CredentialText.replace("id AKIA" + "A".repeat(16))).isEqualTo("id <redacted>");
        assertThat(CredentialText.replace("Authorization: Bearer " + TAIL)).isEqualTo("Authorization: Bearer <redacted>");
        assertThat(CredentialText.replace("t eyJ" + TAIL + "." + TAIL + "." + TAIL)).isEqualTo("t <redacted>");
        assertThat(CredentialText.replace("-----BEGIN PRIVATE KEY-----\n" + TAIL + "\n-----END PRIVATE KEY-----"))
            .isEqualTo("<redacted>");
    }

    @ParameterizedTest
    @ValueSource(strings = {"", "model gpt-4o-mini not found", "task-force-assembled-for-the-meeting", "ask-me-anything-please-now",
        "Rate limit reached for req_0123456789abcdef", "bearer of bad news", "sk-****abcd",
        "No module named sk-learn-contrib-extensions", "see eyJ.a.b"})
    void keepsOrdinaryText(String text) {
        assertThat(CredentialText.replace(text)).isSameAs(text);
    }

    @Test
    void acceptsNull() {
        assertThat(CredentialText.replace(null)).isNull();
    }

    @Test
    void readsLongTextInBoundedTime() {
        for (String part : new String[] {"sk-", "eyJ", "eyJ-", "eyJaaaaaaaaaaaa.", "Bearer ", "-----BEGIN PRIVATE KEY-----"}) {
            String text = part.repeat(200_000 / part.length());
            assertTimeoutPreemptively(Duration.ofSeconds(5), () -> CredentialText.replace(text));
        }
    }

    @Test
    void replacesAWholeKeyHoweverLongItIs() {
        String token = "eyJ" + "a".repeat(2_000) + "." + "b".repeat(9_000) + "." + "c".repeat(1_000);
        assertThat(CredentialText.replace("token " + token + " expired")).isEqualTo("token <redacted> expired");
        assertThat(CredentialText.replace("Bearer " + token + " expired")).isEqualTo("Bearer <redacted> expired");
        assertThat(CredentialText.replace("sk-" + "a".repeat(5_000) + " x")).isEqualTo("<redacted> x");
        assertThat(CredentialText.replace("AIza" + "A".repeat(40) + " x")).isEqualTo("<redacted> x");
    }

    @ParameterizedTest
    @ValueSource(strings = {"gsk_", "xai-", "hf_", "r8_", "csk-", "fw_", "pplx-", "tgp_v1_", "pa-"})
    void replacesMoreProviderKeys(String prefix) {
        String key = prefix + "Synthetic0123456789Synthetic0123456789Synthetic";
        assertThat(CredentialText.replace("bad key " + key + ".")).isEqualTo("bad key <redacted>.");
    }

    @Test
    void aSpanThatIsNotRecordingFormatsNoError() {
        RuntimeException error = new RuntimeException("x") {
            @Override
            public void printStackTrace(java.io.PrintWriter writer) {
                throw new AssertionError("formatted");
            }
        };
        new FITracer(otel.getOpenTelemetry().getTracer("t"), TraceConfig.builder().build()).setError(Span.getInvalid(), error);
    }

    @Test
    void errorDetailsHoldNoKey() {
        RuntimeException error = new RuntimeException("401: sk-" + TAIL, new IllegalStateException("cause sk-ant-" + TAIL));
        FITracer tracer = new FITracer(otel.getOpenTelemetry().getTracer("t"), TraceConfig.builder().build());
        Span span = tracer.startSpan("chat", FISpanKind.LLM);
        tracer.setError(span, error);
        span.end();

        SpanData data = otel.getSpans().get(0);
        assertThat(data.getStatus().getDescription()).isEqualTo("401: <redacted>");
        assertThat(data.getAttributes().get(AttributeKey.stringKey("error.message"))).isEqualTo("401: <redacted>");
        assertThat(data.getEvents()).hasSize(1);
        assertThat(data.getEvents().get(0).getName()).isEqualTo("exception");
        Attributes event = data.getEvents().get(0).getAttributes();
        assertThat(event.get(AttributeKey.stringKey("exception.type"))).isEqualTo("java.lang.RuntimeException");
        assertThat(event.get(AttributeKey.stringKey("exception.message"))).isEqualTo("401: <redacted>");
        assertThat(event.get(AttributeKey.stringKey("exception.stacktrace")))
            .contains("Caused by: java.lang.IllegalStateException: cause <redacted>", "CredentialTextTest").doesNotContain(TAIL);
        assertThat(error).hasMessage("401: sk-" + TAIL);
    }
}
