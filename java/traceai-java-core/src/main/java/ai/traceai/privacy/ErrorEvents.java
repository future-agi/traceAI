package ai.traceai.privacy;

import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.common.AttributesBuilder;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.sdk.trace.data.EventData;

import java.io.PrintWriter;
import java.io.StringWriter;
import java.util.List;
import java.util.Objects;

/** Records exception events whose message and stack trace hold no credentials; see {@link CredentialText}. */
public final class ErrorEvents {
    private static final List<AttributeKey<String>> ERROR_TEXTS = List.of(AttributeKey.stringKey("error.message"),
        AttributeKey.stringKey("exception.message"), AttributeKey.stringKey("exception.stacktrace"));

    private ErrorEvents() {
    }

    /**
     * Records the exception like {@link Span#recordException(Throwable, Attributes)}. Only when its text holds a
     * credential is the event written here, with the credential replaced. Nothing is formatted for a span that is
     * not recording.
     * @param span the span
     * @param error the exception
     * @param additional more attributes for the event
     */
    public static void record(Span span, Throwable error, Attributes additional) {
        if (!span.isRecording()) return;
        StringWriter trace = new StringWriter();
        error.printStackTrace(new PrintWriter(trace, true));
        String text = trace.toString();
        String stacktrace = CredentialText.replace(text);
        String message = CredentialText.replace(error.getMessage());
        if (stacktrace.equals(text) && Objects.equals(message, error.getMessage())) {
            if (additional.isEmpty()) {
                span.recordException(error);
            } else {
                span.recordException(error, additional);
            }
            return;
        }
        String type = error.getClass().getCanonicalName(); // the name recordException uses
        AttributesBuilder attributes = Attributes.builder()
            .put(AttributeKey.stringKey("exception.type"), type != null ? type : error.getClass().getName())
            .put(AttributeKey.stringKey("exception.stacktrace"), stacktrace);
        if (message != null) attributes.put(AttributeKey.stringKey("exception.message"), message);
        span.addEvent("exception", attributes.putAll(additional).build());
    }

    /**
     * For events that another library recorded: the event with the credentials in its error text replaced, or the
     * same instance when there is none.
     * @param event a recorded event
     * @return the event to export
     */
    public static EventData withoutCredentials(EventData event) {
        Attributes attributes = withoutCredentials(event.getAttributes());
        return attributes == event.getAttributes() ? event
            : EventData.create(event.getEpochNanos(), event.getName(), attributes, event.getTotalAttributeCount());
    }

    /**
     * The attributes with the credentials in {@code error.message}, {@code exception.message} and
     * {@code exception.stacktrace} replaced, or the same instance when there is none.
     * @param attributes the attributes of a span or an event
     * @return the attributes to export
     */
    public static Attributes withoutCredentials(Attributes attributes) {
        AttributesBuilder changed = null;
        for (AttributeKey<String> key : ERROR_TEXTS) {
            String text = attributes.get(key);
            String replaced = CredentialText.replace(text);
            if (Objects.equals(text, replaced)) continue;
            if (changed == null) changed = attributes.toBuilder();
            changed.put(key, replaced);
        }
        return changed == null ? attributes : changed.build();
    }
}
