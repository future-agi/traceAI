package ai.traceai;

import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.ContextKey;
import io.opentelemetry.context.Scope;
import io.opentelemetry.sdk.testing.exporter.InMemorySpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.SimpleSpanProcessor;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class ContactSamplingTest {

    @Test
    void contactSampleBucketMatchesCrossLanguageSha256GoldenVectors() {
        assertThat(ContactSampling.contactSampleBucket("contact-alpha")).isEqualTo(8896);
        assertThat(ContactSampling.contactSampleBucket("contact-alpha", "experiment-a"))
                .isEqualTo(7164);
        // First byte of SHA-256("hb-0") has high bit set (>= 0x80), verifying unsigned modulo.
        assertThat(ContactSampling.contactSampleBucket("hb-0")).isEqualTo(5055);
    }

    @ParameterizedTest
    @ValueSource(doubles = {-0.01, 1.01, Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY})
    void invalidSamplingRatesAreRejected(double badRate) {
        assertThatThrownBy(() -> new ContactSampler(badRate))
                .isInstanceOf(IllegalArgumentException.class);
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        assertThatThrownBy(() -> new ContactFilteringSpanProcessor(SimpleSpanProcessor.create(exporter), badRate))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void contactSamplerKeepsAllOrNoTracesPerContactAndStampsBucket() throws Exception {
        double rate = 0.25;
        int threshold = (int) Math.round(rate * ContactSampling.SAMPLE_BUCKET_MODULUS);
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        SdkTracerProvider provider = SdkTracerProvider.builder()
                .setSampler(ContactSampling.parentBasedContactSampler(rate))
                .addSpanProcessor(SimpleSpanProcessor.create(exporter))
                .build();
        Tracer tracer = provider.get("test.contact.sampler");
        AttributeKey<String> tagKey = AttributeKey.stringKey("contact_tag");

        Set<String> keptContacts = new HashSet<>();
        Set<String> droppedContacts = new HashSet<>();

        for (int i = 0; i < 40; i++) {
            String cid = "session-" + i;
            if (ContactSampling.contactSampleBucket(cid) < threshold) {
                keptContacts.add(cid);
            } else {
                droppedContacts.add(cid);
            }
            for (int turn = 0; turn < 3; turn++) {
                try (AutoCloseable ignored = ContextAttributes.usingSession(cid)) {
                    Span root = tracer.spanBuilder("root-" + turn)
                            .setAttribute(tagKey, cid)
                            .startSpan();
                    try (Scope rootScope = root.makeCurrent()) {
                        Span child = tracer.spanBuilder("child-" + turn).startSpan();
                        child.end();
                    } finally {
                        root.end();
                    }
                }
            }
        }

        assertThat(keptContacts).isNotEmpty();
        assertThat(droppedContacts).isNotEmpty();

        List<SpanData> finished = exporter.getFinishedSpanItems();
        List<SpanData> roots = finished.stream()
                .filter(s -> s.getName().startsWith("root-"))
                .collect(Collectors.toList());
        List<SpanData> children = finished.stream()
                .filter(s -> s.getName().startsWith("child-"))
                .collect(Collectors.toList());

        Set<String> seenKept = roots.stream()
                .map(s -> s.getAttributes().get(tagKey))
                .collect(Collectors.toSet());
        assertThat(seenKept).isEqualTo(keptContacts);
        assertThat(seenKept).doesNotContainAnyElementsOf(droppedContacts);
        assertThat(roots).hasSize(keptContacts.size() * 3);
        assertThat(children).hasSize(keptContacts.size() * 3);
        for (SpanData root : roots) {
            String cid = root.getAttributes().get(tagKey);
            assertThat(root.getAttributes().get(ContactSampling.SAMPLE_BUCKET_KEY))
                    .isEqualTo((long) ContactSampling.contactSampleBucket(cid));
        }

        provider.close();
    }

    @Test
    void contactSamplerPreservesCallerAttributesWhenStampBucketIsFalse() throws Exception {
        InMemorySpanExporter exporter = InMemorySpanExporter.create();
        SdkTracerProvider provider = SdkTracerProvider.builder()
                .setSampler(new ContactSampler(
                        1.0, ContactSampling.DEFAULT_CONTACT_ATTRIBUTE, "", true, false, null))
                .addSpanProcessor(SimpleSpanProcessor.create(exporter))
                .build();
        Tracer tracer = provider.get("test.preserve.attrs");
        AttributeKey<String> customKey = AttributeKey.stringKey("custom.key");

        try (AutoCloseable ignored = ContextAttributes.usingSession("sess-preserve")) {
            Span span = tracer.spanBuilder("op")
                    .setAttribute(customKey, "val")
                    .startSpan();
            span.end();
        }

        List<SpanData> spans = exporter.getFinishedSpanItems();
        assertThat(spans).hasSize(1);
        assertThat(spans.get(0).getAttributes().get(customKey)).isEqualTo("val");
        assertThat(spans.get(0).getAttributes().get(ContactSampling.SAMPLE_BUCKET_KEY)).isNull();
        provider.close();
    }

    @Test
    void dualExporterFilteringPreservesPrimaryStreamAndRetainsErrors() throws Exception {
        InMemorySpanExporter fullExporter = InMemorySpanExporter.create();
        InMemorySpanExporter filteredExporter = InMemorySpanExporter.create();
        double rate = 0.10;
        int threshold = (int) Math.round(rate * ContactSampling.SAMPLE_BUCKET_MODULUS);

        String keptCid = null;
        String droppedCid = null;
        for (int i = 0; i < 500 && (keptCid == null || droppedCid == null); i++) {
            String cid = "c-" + i;
            if (keptCid == null && ContactSampling.contactSampleBucket(cid) < threshold) {
                keptCid = cid;
            } else if (droppedCid == null && ContactSampling.contactSampleBucket(cid) >= threshold) {
                droppedCid = cid;
            }
        }
        assertThat(keptCid).isNotNull();
        assertThat(droppedCid).isNotNull();

        SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(new SampleBucketSpanProcessor())
                .addSpanProcessor(SimpleSpanProcessor.create(fullExporter))
                .addSpanProcessor(new ContactFilteringSpanProcessor(
                        SimpleSpanProcessor.create(filteredExporter), rate))
                .build();
        Tracer tracer = provider.get("test.dual.exporter");

        try (AutoCloseable ignored = ContextAttributes.usingSession(keptCid)) {
            tracer.spanBuilder("kept-ok").startSpan().end();
        }
        try (AutoCloseable ignored = ContextAttributes.usingSession(droppedCid)) {
            tracer.spanBuilder("dropped-ok").startSpan().end();
            Span errSpan = tracer.spanBuilder("dropped-err").startSpan();
            errSpan.setStatus(StatusCode.ERROR, "boom");
            errSpan.end();
        }

        assertThat(fullExporter.getFinishedSpanItems())
                .extracting(SpanData::getName)
                .containsExactly("kept-ok", "dropped-ok", "dropped-err");
        assertThat(filteredExporter.getFinishedSpanItems())
                .extracting(SpanData::getName)
                .containsExactly("kept-ok", "dropped-err");
        assertThat(fullExporter.getFinishedSpanItems())
                .allSatisfy(s -> assertThat(s.getAttributes().get(ContactSampling.SAMPLE_BUCKET_KEY)).isNotNull());

        assertThat(provider.forceFlush().isSuccess()).isTrue();
        provider.close();
    }

    @Test
    void filteringProcessorStampBucketFalsePreservesOtelContextConsistencyWithoutSiblingMutation() {
        InMemorySpanExporter fullExporter = InMemorySpanExporter.create();
        InMemorySpanExporter filteredExporter = InMemorySpanExporter.create();
        ContextKey<String> sessionCtxKey = ContextKey.named("session.id");
        double rate = 0.25;
        int threshold = (int) Math.round(rate * ContactSampling.SAMPLE_BUCKET_MODULUS);

        SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(SimpleSpanProcessor.create(fullExporter))
                .addSpanProcessor(new ContactFilteringSpanProcessor(
                        SimpleSpanProcessor.create(filteredExporter),
                        rate,
                        ContactSampling.DEFAULT_CONTACT_ATTRIBUTE,
                        "",
                        false,
                        true,
                        false,
                        sessionCtxKey))
                .build();
        Tracer tracer = provider.get("test.no.stamp");
        AttributeKey<String> cidKey = AttributeKey.stringKey("cid");

        Set<String> keptContacts = new HashSet<>();
        Set<String> droppedContacts = new HashSet<>();
        for (int i = 0; i < 30; i++) {
            String cid = "ctx-only-" + i;
            if (ContactSampling.contactSampleBucket(cid) < threshold) {
                keptContacts.add(cid);
            } else {
                droppedContacts.add(cid);
            }
            Context ctx = Context.current().with(sessionCtxKey, cid);
            for (int turn = 0; turn < 3; turn++) {
                try (Scope ignored = ctx.makeCurrent()) {
                    tracer.spanBuilder("s-" + turn).setAttribute(cidKey, cid).startSpan().end();
                }
            }
        }

        assertThat(keptContacts).isNotEmpty();
        assertThat(droppedContacts).isNotEmpty();
        assertThat(fullExporter.getFinishedSpanItems()).hasSize(90);
        assertThat(fullExporter.getFinishedSpanItems())
                .allSatisfy(s -> assertThat(s.getAttributes().get(ContactSampling.SAMPLE_BUCKET_KEY)).isNull());
        Set<String> seen = filteredExporter.getFinishedSpanItems().stream()
                .map(s -> s.getAttributes().get(cidKey))
                .collect(Collectors.toSet());
        assertThat(seen).isEqualTo(keptContacts);
        assertThat(filteredExporter.getFinishedSpanItems()).hasSize(keptContacts.size() * 3);
        provider.close();
    }

    @Test
    void filteringProcessorRejectsOutOfRangePreexistingBucketAndRespectsCustomSalt() throws Exception {
        InMemorySpanExporter filteredExporter = InMemorySpanExporter.create();
        double rate = 0.25;
        int threshold = (int) Math.round(rate * ContactSampling.SAMPLE_BUCKET_MODULUS);
        String salt = "custom-salt-v2";

        String droppedUnderDefaultKeptUnderSalt = null;
        String droppedUnderSalt = null;
        for (int i = 0; i < 2000 && (droppedUnderDefaultKeptUnderSalt == null || droppedUnderSalt == null); i++) {
            String cid = "u-" + i;
            int defaultBucket = ContactSampling.contactSampleBucket(cid);
            int saltedBucket = ContactSampling.contactSampleBucket(cid, salt);
            if (droppedUnderDefaultKeptUnderSalt == null && defaultBucket >= threshold && saltedBucket < threshold) {
                droppedUnderDefaultKeptUnderSalt = cid;
            } else if (droppedUnderSalt == null && saltedBucket >= threshold) {
                droppedUnderSalt = cid;
            }
        }
        assertThat(droppedUnderDefaultKeptUnderSalt).isNotNull();
        assertThat(droppedUnderSalt).isNotNull();

        SdkTracerProvider provider = SdkTracerProvider.builder()
                .addSpanProcessor(new SampleBucketSpanProcessor("user.id", "", true, null))
                .addSpanProcessor(new ContactFilteringSpanProcessor(
                        SimpleSpanProcessor.create(filteredExporter),
                        rate,
                        "user.id",
                        salt,
                        false,
                        true,
                        false,
                        null))
                .build();
        Tracer tracer = provider.get("test.salt.bounds");

        // Pre-stamped default bucket >= threshold must not override custom salt bucket < threshold.
        try (AutoCloseable ignored = ContextAttributes.usingUser(droppedUnderDefaultKeptUnderSalt)) {
            tracer.spanBuilder("kept-under-salt").startSpan().end();
        }
        // Out-of-range negative bucket must be ignored when custom salt filtering is active.
        tracer.spanBuilder("out-of-range-neg")
                .setAttribute(AttributeKey.stringKey("user.id"), droppedUnderSalt)
                .setAttribute(ContactSampling.SAMPLE_BUCKET_KEY, -1L)
                .startSpan()
                .end();
        // Out-of-range high bucket must not drop a kept contact.
        tracer.spanBuilder("out-of-range-high")
                .setAttribute(AttributeKey.stringKey("user.id"), droppedUnderDefaultKeptUnderSalt)
                .setAttribute(ContactSampling.SAMPLE_BUCKET_KEY, (long) ContactSampling.SAMPLE_BUCKET_MODULUS)
                .startSpan()
                .end();

        assertThat(filteredExporter.getFinishedSpanItems())
                .extracting(SpanData::getName)
                .containsExactly("kept-under-salt", "out-of-range-high");
        provider.close();
    }
}
