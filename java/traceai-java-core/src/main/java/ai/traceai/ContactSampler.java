package ai.traceai;

import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.SpanContext;
import io.opentelemetry.api.trace.SpanKind;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.ContextKey;
import io.opentelemetry.sdk.trace.data.LinkData;
import io.opentelemetry.sdk.trace.samplers.Sampler;
import io.opentelemetry.sdk.trace.samplers.SamplingDecision;
import io.opentelemetry.sdk.trace.samplers.SamplingResult;

import java.util.List;

/**
 * Head sampler that makes a consistent keep/drop decision per contact or session.
 *
 * <p>Resolves {@code contactAttribute} (default {@code "session.id"}) from span start
 * attributes, an optional OpenTelemetry {@link ContextKey}, or {@link ContextAttributes},
 * hashes it into {@code 0..9999}, and keeps every trace whose bucket is strictly below
 * {@code round(rate * 10_000)}.</p>
 *
 * <p>A span without a contact follows the decision of its local parent, so a trace whose root
 * alone names the contact is kept or dropped as a whole. A root without a contact uses its
 * trace ID when {@code fallbackToTraceId} is on.</p>
 */
public final class ContactSampler implements Sampler {

    private final double rate;
    private final int threshold;
    private final String contactAttribute;
    private final String salt;
    private final boolean fallbackToTraceId;
    private final boolean stampBucket;
    private final ContextKey<String> contextKey;

    public ContactSampler(double rate) {
        this(rate, ContactSampling.DEFAULT_CONTACT_ATTRIBUTE, "", true, true, null);
    }

    public ContactSampler(
            double rate,
            String contactAttribute,
            String salt,
            boolean fallbackToTraceId,
            boolean stampBucket,
            ContextKey<String> contextKey) {
        this.rate = ContactSampling.validateRate(rate);
        this.threshold = ContactSampling.rateThreshold(this.rate);
        this.contactAttribute = ContactSampling.normalizeContactAttribute(contactAttribute);
        this.salt = salt == null ? "" : salt;
        this.fallbackToTraceId = fallbackToTraceId;
        this.stampBucket = stampBucket;
        this.contextKey = contextKey;
    }

    public double getRate() {
        return rate;
    }

    public String getContactAttribute() {
        return contactAttribute;
    }

    @Override
    public SamplingResult shouldSample(
            Context parentContext,
            String traceId,
            String name,
            SpanKind spanKind,
            Attributes attributes,
            List<LinkData> parentLinks) {
        String contactId = ContactSampling.extractContactId(
                parentContext, attributes, contactAttribute, contextKey);
        SpanContext parent = parentContext == null
                ? SpanContext.getInvalid() : Span.fromContext(parentContext).getSpanContext();
        boolean followsParent = contactId == null && parent.isValid() && !parent.isRemote();
        Long parentBucket = followsParent ? ContactSampling.parentBucket(parentContext) : null;
        Integer bucket = null;
        if (contactId != null) {
            bucket = ContactSampling.contactSampleBucket(contactId, salt);
        } else if (parentBucket != null) {
            bucket = parentBucket.intValue();
        } else if (fallbackToTraceId && traceId != null && !traceId.isEmpty()) {
            bucket = ContactSampling.contactSampleBucket(traceId, salt);
        }

        SamplingDecision decision;
        if (threshold >= ContactSampling.SAMPLE_BUCKET_MODULUS) {
            decision = SamplingDecision.RECORD_AND_SAMPLE;
        } else if (followsParent) {
            decision = threshold > 0 && parent.isSampled()
                    ? SamplingDecision.RECORD_AND_SAMPLE : SamplingDecision.DROP;
        } else if (threshold <= 0 || bucket == null) {
            decision = SamplingDecision.DROP;
        } else if (bucket < threshold) {
            decision = SamplingDecision.RECORD_AND_SAMPLE;
        } else {
            decision = SamplingDecision.DROP;
        }

        if (decision == SamplingDecision.DROP) {
            return SamplingResult.drop();
        }
        if (stampBucket && bucket != null) {
            return SamplingResult.create(
                    decision, Attributes.of(ContactSampling.SAMPLE_BUCKET_KEY, bucket.longValue()));
        }
        return SamplingResult.create(decision);
    }

    @Override
    public String getDescription() {
        return "ContactSampler{rate=" + rate + ", contactAttribute='" + contactAttribute + "'}";
    }
}
