package ai.traceai;

import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.api.trace.StatusCode;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.ContextKey;
import io.opentelemetry.sdk.common.CompletableResultCode;
import io.opentelemetry.sdk.trace.ReadWriteSpan;
import io.opentelemetry.sdk.trace.ReadableSpan;
import io.opentelemetry.sdk.trace.SpanProcessor;
import io.opentelemetry.sdk.trace.data.SpanData;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Objects;
import java.util.WeakHashMap;

/**
 * Wraps a single destination {@link SpanProcessor} to filter spans by contact bucket
 * without affecting sibling exporters attached to the same {@code SdkTracerProvider}.
 *
 * <p>Preserves contact-consistent decisions even when {@code stampBucket} is {@code false}
 * by remembering per-span buckets in a bounded lock-guarded FIFO map between {@link #onStart}
 * and {@link #onEnd}. A span without a contact takes the contact, or else the bucket, of its local
 * parent before the trace ID is used, so a trace is kept or dropped as a whole when only its root
 * names the contact. This also holds for a parent that has already ended, as in background work.</p>
 *
 * <p>Set the contact when the root span starts, or right after. Spans that ended before the root got
 * its contact were already kept or dropped by the trace ID. A root that gets its contact after it
 * started keeps the {@code fi.sample.bucket} of its trace ID; its children carry the contact's.</p>
 */
public final class ContactFilteringSpanProcessor implements SpanProcessor {

    static final int MAX_INFLIGHT_BUCKETS = 65_536;

    private final SpanProcessor delegate;
    private final double rate;
    private final int threshold;
    private final String contactAttribute;
    private final String salt;
    private final boolean keepErrors;
    private final boolean fallbackToTraceId;
    private final boolean stampBucket;
    private final ContextKey<String> contextKey;

    private final Object bucketLock = new Object();
    private final Map<SpanKey, Integer> inflightBuckets =
            new LinkedHashMap<SpanKey, Integer>(256, 0.75f, false) {
                @Override
                protected boolean removeEldestEntry(Map.Entry<SpanKey, Integer> eldest) {
                    return size() > MAX_INFLIGHT_BUCKETS;
                }
            };
    /**
     * The buckets of ended spans for later children, for the settings where the bucket stamped on the parent does not tell.
     * An entry goes when nothing in the application refers to its span any more.
     */
    private final Map<ReadableSpan, Integer> endedBuckets = new WeakHashMap<>();

    public ContactFilteringSpanProcessor(SpanProcessor delegate, double rate) {
        this(
                delegate,
                rate,
                ContactSampling.DEFAULT_CONTACT_ATTRIBUTE,
                "",
                true,
                true,
                true,
                null);
    }

    public ContactFilteringSpanProcessor(
            SpanProcessor delegate,
            double rate,
            String contactAttribute,
            String salt,
            boolean keepErrors,
            boolean fallbackToTraceId,
            boolean stampBucket,
            ContextKey<String> contextKey) {
        this.delegate = Objects.requireNonNull(delegate, "delegate must not be null");
        this.rate = ContactSampling.validateRate(rate);
        this.threshold = ContactSampling.rateThreshold(this.rate);
        this.contactAttribute = ContactSampling.normalizeContactAttribute(contactAttribute);
        this.salt = salt == null ? "" : salt;
        this.keepErrors = keepErrors;
        this.fallbackToTraceId = fallbackToTraceId;
        this.stampBucket = stampBucket;
        this.contextKey = contextKey;
    }

    @Override
    public void onStart(Context parentContext, ReadWriteSpan span) {
        if (span.isRecording()) {
            Attributes attrs = span.toSpanData().getAttributes();
            String contactId = ContactSampling.extractContactId(
                    parentContext, attrs, contactAttribute, contextKey);
            if (contactId == null) {
                contactId = ContactSampling.parentContactId(parentContext, contactAttribute);
            }
            Integer bucket = contactId != null
                    ? Integer.valueOf(ContactSampling.contactSampleBucket(contactId, salt)) : parentBucket(parentContext);
            if (bucket == null && fallbackToTraceId) {
                SpanContext spanContext = span.getSpanContext();
                if (spanContext != null && spanContext.isValid()) {
                    bucket = ContactSampling.contactSampleBucket(spanContext.getTraceId(), salt);
                }
            }
            if (bucket != null) {
                rememberBucket(span.getSpanContext(), bucket);
                if (stampBucket && attrs.get(ContactSampling.SAMPLE_BUCKET_KEY) == null) {
                    span.setAttribute(ContactSampling.SAMPLE_BUCKET_KEY, bucket.longValue());
                }
            }
        }
        if (delegate.isStartRequired()) {
            delegate.onStart(parentContext, span);
        }
    }

    @Override
    public boolean isStartRequired() {
        return true;
    }

    @Override
    public void onEnd(ReadableSpan span) {
        Integer remembered = popRememberedBucket(span);
        if (shouldExport(span, remembered) && delegate.isEndRequired()) {
            delegate.onEnd(span);
        }
    }

    @Override
    public boolean isEndRequired() {
        return true;
    }

    @Override
    public CompletableResultCode shutdown() {
        synchronized (bucketLock) {
            inflightBuckets.clear();
            endedBuckets.clear();
        }
        return delegate.shutdown();
    }

    @Override
    public CompletableResultCode forceFlush() {
        return delegate.forceFlush();
    }

    Integer resolveSpanBucket(ReadableSpan span, Integer remembered) {
        SpanData data = span.toSpanData();
        Attributes attrs = data.getAttributes();
        String rawContact = ContactSampling.extractFromAttributes(attrs, contactAttribute);
        if (rawContact != null) {
            return ContactSampling.contactSampleBucket(rawContact, salt);
        }
        if (remembered != null) {
            return remembered;
        }
        if (trustsStampedBucket()) {
            Long existing = attrs.get(ContactSampling.SAMPLE_BUCKET_KEY);
            if (ContactSampling.isValidBucket(existing)) {
                return existing.intValue();
            }
        }
        if (fallbackToTraceId) {
            SpanContext spanContext = span.getSpanContext();
            if (spanContext != null && spanContext.isValid()) {
                return ContactSampling.contactSampleBucket(spanContext.getTraceId(), salt);
            }
        }
        return null;
    }

    private boolean shouldExport(ReadableSpan span, Integer remembered) {
        if (keepErrors) {
            SpanData data = span.toSpanData();
            if (data.getStatus() != null && data.getStatus().getStatusCode() == StatusCode.ERROR) {
                return true;
            }
        }
        if (threshold >= ContactSampling.SAMPLE_BUCKET_MODULUS) {
            return true;
        }
        if (threshold <= 0) {
            return false;
        }
        Integer bucket = resolveSpanBucket(span, remembered);
        return bucket != null && bucket < threshold;
    }

    /** A stamped bucket has this filter's meaning only for the default contact attribute and no salt. */
    private boolean trustsStampedBucket() {
        return salt.isEmpty() && ContactSampling.DEFAULT_CONTACT_ATTRIBUTE.equals(contactAttribute);
    }

    /** The bucket of the local parent span: remembered, else the one stamped on it. */
    private Integer parentBucket(Context parentContext) {
        if (parentContext == null) {
            return null;
        }
        Span parentSpan = Span.fromContext(parentContext);
        SpanContext parent = parentSpan.getSpanContext();
        Integer remembered;
        synchronized (bucketLock) {
            remembered = inflightBuckets.get(new SpanKey(parent.getTraceId(), parent.getSpanId()));
            if (remembered == null && parentSpan instanceof ReadableSpan ended) {
                remembered = endedBuckets.get(ended);
            }
        }
        if (remembered != null || !trustsStampedBucket()) {
            return remembered;
        }
        Long stamped = ContactSampling.parentBucket(parentContext);
        return stamped == null ? null : stamped.intValue();
    }

    /** Spans that started and have not ended yet. */
    int inflightCount() {
        synchronized (bucketLock) {
            return inflightBuckets.size();
        }
    }

    /** Ended spans whose bucket is still remembered. */
    int endedCount() {
        synchronized (bucketLock) {
            return endedBuckets.size();
        }
    }

    private void rememberBucket(SpanContext spanContext, int bucket) {
        if (spanContext == null || !spanContext.isValid()) {
            return;
        }
        SpanKey key = new SpanKey(spanContext.getTraceId(), spanContext.getSpanId());
        synchronized (bucketLock) {
            inflightBuckets.put(key, bucket);
        }
    }

    private Integer popRememberedBucket(ReadableSpan span) {
        SpanContext spanContext = span.getSpanContext();
        if (spanContext == null || !spanContext.isValid()) {
            return null;
        }
        SpanKey key = new SpanKey(spanContext.getTraceId(), spanContext.getSpanId());
        synchronized (bucketLock) {
            Integer bucket = inflightBuckets.remove(key);
            if (bucket != null && !(stampBucket && trustsStampedBucket())) {
                endedBuckets.put(span, bucket);
            }
            return bucket;
        }
    }

    private record SpanKey(String traceId, String spanId) {}
}
