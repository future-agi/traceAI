package ai.traceai;

import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.ContextKey;
import io.opentelemetry.sdk.trace.ReadableSpan;
import io.opentelemetry.sdk.trace.samplers.Sampler;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Map;
import java.util.Objects;

/**
 * Deterministic contact-consistent sampling primitives shared across TraceAI SDKs.
 *
 * <p>Hashes a contact/session identifier with SHA-256 and takes the unsigned big-endian
 * first 8 bytes modulo {@link #SAMPLE_BUCKET_MODULUS} (10,000), yielding a bucket in
 * {@code [0, 9999]} with 0.01% granularity.</p>
 */
public final class ContactSampling {

    public static final String SAMPLE_BUCKET_ATTRIBUTE = "fi.sample.bucket";
    public static final AttributeKey<Long> SAMPLE_BUCKET_KEY =
            AttributeKey.longKey(SAMPLE_BUCKET_ATTRIBUTE);
    public static final int SAMPLE_BUCKET_MODULUS = 10_000;
    public static final String DEFAULT_CONTACT_ATTRIBUTE = "session.id";

    private ContactSampling() {
        throw new UnsupportedOperationException("Utility class");
    }

    /**
     * Computes a deterministic integer bucket in {@code [0, 9999]} for {@code contactId}.
     */
    public static int contactSampleBucket(String contactId) {
        return contactSampleBucket(contactId, "");
    }

    /**
     * Computes a deterministic integer bucket in {@code [0, 9999]} for {@code contactId}
     * with an optional salt prefix ({@code salt + ":" + contactId}).
     */
    public static int contactSampleBucket(String contactId, String salt) {
        Objects.requireNonNull(contactId, "contactId must not be null");
        String effectiveSalt = salt == null ? "" : salt;
        String payload = effectiveSalt.isEmpty() ? contactId : effectiveSalt + ":" + contactId;
        byte[] digest = sha256(payload);
        long high64 = 0L;
        for (int i = 0; i < 8; i++) {
            high64 = (high64 << 8) | (digest[i] & 0xFFL);
        }
        return (int) Long.remainderUnsigned(high64, SAMPLE_BUCKET_MODULUS);
    }

    /**
     * Returns a {@code ParentBased} sampler rooted at {@link ContactSampler} so child spans
     * inherit their root span's contact-consistent decision.
     */
    public static Sampler parentBasedContactSampler(double rate) {
        return Sampler.parentBased(new ContactSampler(rate));
    }

    /**
     * Returns a {@code ParentBased} sampler rooted at a configured {@link ContactSampler}.
     */
    public static Sampler parentBasedContactSampler(
            double rate,
            String contactAttribute,
            String salt,
            boolean fallbackToTraceId,
            boolean stampBucket,
            ContextKey<String> contextKey) {
        return Sampler.parentBased(
                new ContactSampler(
                        rate, contactAttribute, salt, fallbackToTraceId, stampBucket, contextKey));
    }

    static double validateRate(double rate) {
        if (!Double.isFinite(rate) || rate < 0.0 || rate > 1.0) {
            throw new IllegalArgumentException(
                    "rate must be a finite number between 0.0 and 1.0, got: " + rate);
        }
        return rate;
    }

    static int rateThreshold(double rate) {
        if (rate <= 0.0) {
            return 0;
        }
        if (rate >= 1.0) {
            return SAMPLE_BUCKET_MODULUS;
        }
        return (int) Math.round(rate * SAMPLE_BUCKET_MODULUS);
    }

    static String normalizeContactAttribute(String contactAttribute) {
        if (contactAttribute == null || contactAttribute.trim().isEmpty()) {
            return DEFAULT_CONTACT_ATTRIBUTE;
        }
        return contactAttribute.trim();
    }

    static String extractContactId(
            Context parentContext,
            Attributes attributes,
            String contactAttribute,
            ContextKey<String> contextKey) {
        String fromAttrs = extractFromAttributes(attributes, contactAttribute);
        if (fromAttrs != null) {
            return fromAttrs;
        }
        if (parentContext != null && contextKey != null) {
            String fromOtelCtx = parentContext.get(contextKey);
            if (fromOtelCtx != null && !fromOtelCtx.trim().isEmpty()) {
                return fromOtelCtx.trim();
            }
        }
        Map<String, String> threadAttrs = ContextAttributes.getAttributesFromContext();
        String fromThread = threadAttrs.get(contactAttribute);
        if (fromThread != null && !fromThread.trim().isEmpty()) {
            return fromThread.trim();
        }
        return null;
    }

    /** The contact of the span itself, or else the one its local parent span carries. */
    static String extractContactIdOrParents(
            Context parentContext,
            Attributes attributes,
            String contactAttribute,
            ContextKey<String> contextKey) {
        String own = extractContactId(parentContext, attributes, contactAttribute, contextKey);
        if (own != null) {
            return own;
        }
        ReadableSpan parent = localParent(parentContext);
        return parent == null ? null : extractFromAttributes(parent.toSpanData().getAttributes(), contactAttribute);
    }

    /** The bucket stamped on the local parent span, or null. */
    static Long parentBucket(Context parentContext) {
        ReadableSpan parent = localParent(parentContext);
        Long bucket = parent == null ? null : parent.getAttribute(SAMPLE_BUCKET_KEY);
        return isValidBucket(bucket) ? bucket : null;
    }

    /** The parent span when this process recorded it; null for a root span or a remote parent. */
    private static ReadableSpan localParent(Context parentContext) {
        return parentContext != null && Span.fromContext(parentContext) instanceof ReadableSpan parent ? parent : null;
    }

    static String extractFromAttributes(Attributes attributes, String contactAttribute) {
        if (attributes == null || attributes.isEmpty()) {
            return null;
        }
        String strVal = attributes.get(AttributeKey.stringKey(contactAttribute));
        if (strVal != null && !strVal.trim().isEmpty()) {
            return strVal.trim();
        }
        for (Map.Entry<AttributeKey<?>, Object> entry : attributes.asMap().entrySet()) {
            if (contactAttribute.equals(entry.getKey().getKey()) && entry.getValue() != null) {
                String text = entry.getValue().toString().trim();
                if (!text.isEmpty()) {
                    return text;
                }
            }
        }
        return null;
    }

    static boolean isValidBucket(Long value) {
        return value != null && value >= 0L && value < SAMPLE_BUCKET_MODULUS;
    }

    private static byte[] sha256(String input) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return md.digest(input.getBytes(StandardCharsets.UTF_8));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 MessageDigest unavailable", e);
        }
    }
}
