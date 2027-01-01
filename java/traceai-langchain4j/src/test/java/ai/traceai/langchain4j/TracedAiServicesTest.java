package ai.traceai.langchain4j;

import ai.traceai.FITracer;
import ai.traceai.TraceConfig;
import dev.langchain4j.service.TokenStream;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Flow;

import static org.assertj.core.api.Assertions.*;

class TracedAiServicesTest {
    interface AsyncService { CompletableFuture<String> chat(String input); }
    interface SyncService { String chat(String input); }
    interface ReactiveService { Flow.Publisher<String> chat(String input); }
    interface TokenService { TokenStream chat(String input); }
    interface TwoInputs { String chat(String question, int limit); }
    interface ObjectService { Object chat(Object input); }

    private final InMemorySpanExporter exporter = InMemorySpanExporter.create();
    private final SdkTracerProvider provider = SdkTracerProvider.builder()
            .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build();
    private final FITracer tracer = new FITracer(provider.get("test"), TraceConfig.builder()
            .hideInputs(true).hideOutputs(true).hideErrorDetails(true).build());
    @AfterEach void close() { provider.close(); }

    @Test void waitsForCompletionOnAnotherThreadAndPreservesFutureIdentity() throws Exception {
        CompletableFuture<String> result = new CompletableFuture<>();
        AsyncService service = TracedAiServices.create(AsyncService.class, input -> result, tracer);
        assertThat(service.chat("private-input")).isSameAs(result);
        assertThat(exporter.getFinishedSpanItems()).isEmpty();
        Thread worker = new Thread(() -> result.complete("private-output"));
        worker.start();
        worker.join();
        assertThat(exporter.getFinishedSpanItems()).singleElement().satisfies(span -> {
            assertThat(span.getStatus().getStatusCode()).isEqualTo(StatusCode.OK);
            assertThat(span.getAttributes().toString()).doesNotContain("private-");
        });
    }

    @Test void asynchronousFailureAndCancellationAreNotReportedAsSuccess() {
        for (boolean cancel : new boolean[]{false, true}) {
            CompletableFuture<String> result = new CompletableFuture<>();
            AsyncService service = TracedAiServices.create(AsyncService.class, input -> result, tracer);
            service.chat("private-input");
            if (cancel) result.cancel(false);
            else result.completeExceptionally(new IllegalStateException("private-error"));
        }
        assertThat(exporter.getFinishedSpanItems()).hasSize(2).allSatisfy(span -> {
            assertThat(span.getStatus().getStatusCode()).isEqualTo(StatusCode.ERROR);
            assertThat(span.getAttributes().toString()).doesNotContain("private-");
        });
    }

    @Test void hiddenParametersDoNotLeakThroughCustomAttributes() {
        SyncService service = TracedAiServices.create(SyncService.class, input -> "private-output", tracer);
        assertThat(service.chat("private-input")).isEqualTo("private-output");
        assertThat(exporter.getFinishedSpanItems()).singleElement().satisfies(span ->
                assertThat(span.getAttributes().toString()).doesNotContain("private-"));
    }

    @Test void streamingCallsAreTracedWithoutReadingTheStream() {
        FITracer visible = new FITracer(provider.get("test"), TraceConfig.builder().build());
        Flow.Publisher<String> publisher = subscriber -> { throw new AssertionError("Must not subscribe"); };
        ReactiveService service = TracedAiServices.create(ReactiveService.class, input -> publisher, visible);
        assertThat(service.chat("hello")).isSameAs(publisher);

        TokenStream tokens = org.mockito.Mockito.mock(TokenStream.class);
        TokenService live = TracedAiServices.create(TokenService.class, input -> tokens, visible);
        assertThat(live.chat("hello")).isSameAs(tokens);

        assertThat(exporter.getFinishedSpanItems()).extracting(span -> span.getName())
                .containsExactly("AiService.ReactiveService.chat", "AiService.TokenService.chat");
        assertThat(exporter.getFinishedSpanItems()).allSatisfy(span -> {
            assertThat(span.getStatus().getStatusCode()).isEqualTo(StatusCode.OK);
            assertThat(attribute(span, "input.value")).endsWith("=hello");
        });
    }

    @Test void everyInputHasItsOwnAttribute() {
        FITracer visible = new FITracer(provider.get("test"), TraceConfig.builder().build());
        TwoInputs service = TracedAiServices.create(TwoInputs.class, (question, limit) -> "answer", visible);
        service.chat("hello", 3);
        SpanData span = exporter.getFinishedSpanItems().get(0);
        List<String> values = new ArrayList<>();
        span.getAttributes().forEach((key, value) -> {
            if (key.getKey().startsWith("langchain4j.param.")) values.add(String.valueOf(value));
        });
        assertThat(values).containsExactlyInAnyOrder("hello", "3");
        assertThat(attribute(span, "input.value")).contains("hello", "3");
    }

    @Test void hiddenMessagesLeaveAMark() {
        FITracer hiding = new FITracer(provider.get("test"),
                TraceConfig.builder().hideInputMessages(true).hideOutputMessages(true).build());
        Object unreadable = new Object() {
            @Override public String toString() { throw new AssertionError("Hidden values are not read"); }
        };
        ObjectService service = TracedAiServices.create(ObjectService.class, input -> unreadable, hiding);
        assertThat(service.chat(unreadable)).isSameAs(unreadable);
        SpanData span = exporter.getFinishedSpanItems().get(0);
        assertThat(attribute(span, "input.value")).isEqualTo("__REDACTED__");
        assertThat(attribute(span, "output.value")).isEqualTo("__REDACTED__");
        assertThat(span.getAttributes().toString()).doesNotContain("langchain4j.param");
    }

    private static String attribute(SpanData span, String key) {
        return span.getAttributes().get(AttributeKey.stringKey(key));
    }
}
