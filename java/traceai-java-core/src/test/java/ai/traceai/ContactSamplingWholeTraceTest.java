package ai.traceai;

import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.Scope;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import io.opentelemetry.sdk.trace.samplers.Sampler;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;

/** A trace is kept or dropped as a whole, also when only its root names the contact. */
class ContactSamplingWholeTraceTest {
    private static final int TRACES = 60;
    private static final int HALF = ContactSampling.SAMPLE_BUCKET_MODULUS / 2;

    private final InMemorySpanExporter exporter = InMemorySpanExporter.create();

    private static void threeLevels(Tracer tracer, int count, boolean contactAtStart) {
        for (int i = 0; i < count; i++) {
            var builder = tracer.spanBuilder("root");
            if (contactAtStart) {
                builder.setAttribute("session.id", "root-only-" + i);
            }
            Span root = builder.startSpan();
            if (!contactAtStart) {
                root.setAttribute("session.id", "root-only-" + i);
            }
            Span child = tracer.spanBuilder("child").setParent(Context.current().with(root)).startSpan();
            tracer.spanBuilder("grandchild").setParent(Context.current().with(child)).startSpan().end();
            child.end();
            root.end();
        }
    }

    private Map<String, List<SpanData>> traces() {
        return exporter.getFinishedSpanItems().stream().collect(Collectors.groupingBy(SpanData::getTraceId));
    }

    private static int expectedKept(int count) {
        return (int) IntStream.range(0, count)
                .filter(i -> ContactSampling.contactSampleBucket("root-only-" + i) < HALF).count();
    }

    private ContactFilteringSpanProcessor filter(double rate, boolean fallbackToTraceId, boolean stampBucket) {
        return new ContactFilteringSpanProcessor(SimpleSpanProcessor.create(exporter), rate,
                ContactSampling.DEFAULT_CONTACT_ATTRIBUTE, "", true, fallbackToTraceId, stampBucket, null);
    }

    @ParameterizedTest
    @CsvSource({"true,true", "true,false", "false,true", "false,false"})
    void filterKeepsOrDropsWholeTracesWhenOnlyTheRootNamesTheContact(boolean fallbackToTraceId, boolean stampBucket) {
        try (var provider = SdkTracerProvider.builder()
                .addSpanProcessor(filter(0.5, fallbackToTraceId, stampBucket)).build()) {
            threeLevels(provider.get("test"), TRACES, false);
            assertThat(traces()).hasSize(expectedKept(TRACES));
            assertThat(traces().values()).allSatisfy(trace -> assertThat(trace).hasSize(3));
        }
    }

    @Test
    void filterFollowsAParentThatHasAlreadyEnded() {
        try (var provider = SdkTracerProvider.builder().addSpanProcessor(filter(0.5, true, true)).build()) {
            Tracer tracer = provider.get("test");
            for (int i = 0; i < TRACES; i++) {
                Span root = tracer.spanBuilder("root").setAttribute("session.id", "root-only-" + i).startSpan();
                Span child = tracer.spanBuilder("child").setParent(Context.current().with(root)).startSpan();
                child.end();
                tracer.spanBuilder("late").setParent(Context.current().with(child)).startSpan().end();
                root.end();
            }
            assertThat(traces()).hasSize(expectedKept(TRACES));
            assertThat(traces().values()).allSatisfy(trace -> assertThat(trace).hasSize(3));
        }
    }

    @Test
    void bucketProcessorStampsDescendantsWithTheContactBucketOfTheRoot() {
        try (var provider = SdkTracerProvider.builder()
                .addSpanProcessor(new SampleBucketSpanProcessor())
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            threeLevels(provider.get("test"), 10, true);
            assertThat(traces()).hasSize(10);
            for (List<SpanData> trace : traces().values()) {
                SpanData root = trace.stream().filter(s -> s.getName().equals("root")).findFirst().orElseThrow();
                String contact = ContactSampling.extractFromAttributes(root.getAttributes(), "session.id");
                assertThat(trace).hasSize(3).allSatisfy(s ->
                        assertThat(s.getAttributes().get(ContactSampling.SAMPLE_BUCKET_KEY))
                                .isEqualTo((long) ContactSampling.contactSampleBucket(contact)));
            }
        }
    }

    @Test
    void bucketProcessorGivesOneBucketToATraceWhoseRootGetsTheContactLate() {
        try (var provider = SdkTracerProvider.builder()
                .addSpanProcessor(new SampleBucketSpanProcessor())
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            threeLevels(provider.get("test"), 10, false);
            assertThat(traces()).hasSize(10).allSatisfy((traceId, trace) ->
                    assertThat(trace).hasSize(3).allSatisfy(s ->
                            assertThat(s.getAttributes().get(ContactSampling.SAMPLE_BUCKET_KEY))
                                    .isEqualTo((long) ContactSampling.contactSampleBucket(traceId))));
        }
    }

    @Test
    void bucketProcessorWithoutFallbackUsesTheLateContactOfTheParent() {
        try (var provider = SdkTracerProvider.builder()
                .addSpanProcessor(new SampleBucketSpanProcessor("session.id", "", false, null))
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            threeLevels(provider.get("test"), 1, false);
            long expected = ContactSampling.contactSampleBucket("root-only-0");
            assertThat(exporter.getFinishedSpanItems()).hasSize(3).allSatisfy(s ->
                    assertThat(s.getAttributes().get(ContactSampling.SAMPLE_BUCKET_KEY))
                            .isEqualTo(s.getName().equals("root") ? null : Long.valueOf(expected)));
        }
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void aContactSamplerOnItsOwnDecidesOnATraceWithALateContactByTheTraceId(boolean fallbackToTraceId) {
        var sampler = new ContactSampler(0.5, null, "", fallbackToTraceId, true, null);
        try (var provider = SdkTracerProvider.builder().setSampler(sampler)
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            threeLevels(provider.get("test"), TRACES, false);
            assertThat(traces().isEmpty()).isEqualTo(!fallbackToTraceId);
            assertThat(traces().values()).allSatisfy(trace -> assertThat(trace).hasSize(3));
        }
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void aParentBasedContactSamplerKeepsOrDropsWholeTraces(boolean fallbackToTraceId) {
        var sampler = Sampler.parentBased(new ContactSampler(0.5, null, "", fallbackToTraceId, true, null));
        try (var provider = SdkTracerProvider.builder().setSampler(sampler)
                .addSpanProcessor(SimpleSpanProcessor.create(exporter)).build()) {
            threeLevels(provider.get("test"), TRACES, true);
            assertThat(traces()).hasSize(expectedKept(TRACES));
            assertThat(traces().values()).allSatisfy(trace -> assertThat(trace).hasSize(3));
        }
    }

    @Test
    void traceIdFallbackStaysOnByDefault() {
        try (var provider = SdkTracerProvider.builder()
                .addSpanProcessor(new ContactFilteringSpanProcessor(SimpleSpanProcessor.create(exporter), 0.5)).build()) {
            Tracer tracer = provider.get("test");
            for (int i = 0; i < 40; i++) {
                Span root = tracer.spanBuilder("root").startSpan();
                try (Scope ignored = root.makeCurrent()) {
                    tracer.spanBuilder("child").startSpan().end();
                }
                root.end();
            }
            assertThat(traces()).isNotEmpty().hasSizeLessThan(40);
            assertThat(traces()).allSatisfy((traceId, trace) -> {
                assertThat(ContactSampling.contactSampleBucket(traceId)).isLessThan(HALF);
                assertThat(trace).hasSize(2);
            });
        }
    }

    @ParameterizedTest
    @ValueSource(doubles = {0.0, 0.5})
    void filteredSpansAreNotKeptInMemory(double rate) {
        ContactFilteringSpanProcessor filter = filter(rate, true, true);
        try (var provider = SdkTracerProvider.builder().addSpanProcessor(filter).build()) {
            Tracer tracer = provider.get("test");
            threeLevels(tracer, 200, false);
            assertThat(filter.inflightCount()).isZero();
            Span open = tracer.spanBuilder("still-open").startSpan();
            assertThat(filter.inflightCount()).isEqualTo(1);
            open.end();
            assertThat(filter.inflightCount()).isZero();
        }
    }
}
