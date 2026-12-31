package ai.traceai.privacy;

import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.common.AttributesBuilder;
import io.opentelemetry.api.trace.Span;

import java.io.PrintWriter;
import java.io.StringWriter;
import java.util.Objects;

/** Records exception events whose message and stack trace hold no credentials; see {@link CredentialText}. */
public final class ErrorEvents {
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
}
