package ai.traceai;

import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.ContextKey;
import io.opentelemetry.sdk.common.CompletableResultCode;
import io.opentelemetry.sdk.trace.ReadWriteSpan;
import io.opentelemetry.sdk.trace.ReadableSpan;
import io.opentelemetry.sdk.trace.SpanProcessor;

/**
 * Stamps {@code fi.sample.bucket} on every recording span on start so an external
 * OpenTelemetry Collector can apply contact-consistent {@code numeric_attribute}
 * tail-sampling policies. A span without a contact takes the contact, or else the bucket, of
 * its local parent before the trace ID is used.
 */
public final class SampleBucketSpanProcessor implements SpanProcessor {

    private final String contactAttribute;
    private final String salt;
    private final boolean fallbackToTraceId;
    private final ContextKey<String> contextKey;

    public SampleBucketSpanProcessor() {
        this(ContactSampling.DEFAULT_CONTACT_ATTRIBUTE, "", true, null);
    }

    public SampleBucketSpanProcessor(
            String contactAttribute,
            String salt,
            boolean fallbackToTraceId,
            ContextKey<String> contextKey) {
        this.contactAttribute = ContactSampling.normalizeContactAttribute(contactAttribute);
        this.salt = salt == null ? "" : salt;
        this.fallbackToTraceId = fallbackToTraceId;
        this.contextKey = contextKey;
    }

    @Override
    public void onStart(Context parentContext, ReadWriteSpan span) {
        if (!span.isRecording()) {
            return;
        }
        Attributes existingAttrs = span.toSpanData().getAttributes();
        if (existingAttrs.get(ContactSampling.SAMPLE_BUCKET_KEY) != null) {
            return;
        }
        String contactId = ContactSampling.extractContactIdOrParents(
                parentContext, existingAttrs, contactAttribute, contextKey);
        if (contactId != null) {
            span.setAttribute(
                    ContactSampling.SAMPLE_BUCKET_KEY,
                    (long) ContactSampling.contactSampleBucket(contactId, salt));
            return;
        }
        Long parentBucket = ContactSampling.parentBucket(parentContext);
        if (parentBucket != null) {
            span.setAttribute(ContactSampling.SAMPLE_BUCKET_KEY, parentBucket);
        } else if (fallbackToTraceId) {
            SpanContext spanContext = span.getSpanContext();
            if (spanContext != null && spanContext.isValid()) {
                span.setAttribute(
                        ContactSampling.SAMPLE_BUCKET_KEY,
                        (long) ContactSampling.contactSampleBucket(spanContext.getTraceId(), salt));
            }
        }
    }

    @Override
    public boolean isStartRequired() {
        return true;
    }

    @Override
    public void onEnd(ReadableSpan span) {
        // No-op: bucket is stamped on start.
    }

    @Override
    public boolean isEndRequired() {
        return false;
    }

    @Override
    public CompletableResultCode shutdown() {
        return CompletableResultCode.ofSuccess();
    }

    @Override
    public CompletableResultCode forceFlush() {
        return CompletableResultCode.ofSuccess();
    }
}
