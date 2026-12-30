package ai.traceai;

import ai.traceai.privacy.KnownSecrets;

import java.io.PrintWriter;
import java.io.StringWriter;
import java.io.UncheckedIOException;
import java.net.ConnectException;
import java.net.URI;
import java.util.concurrent.CompletionException;
import java.util.concurrent.TimeUnit;
import java.util.logging.Level;
import java.util.logging.Logger;

/**
 * Says in the log why spans did not reach the collector.
 *
 * <p>The lines go to {@code java.util.logging}, as those of the OpenTelemetry exporters do, so they also show in an
 * application without an SLF4J provider. They name the collector's scheme, host and port, never its path and never a
 * header; a known secret is replaced. After five lines in one minute, one line a minute is written.</p>
 */
final class ExportFailureLog {
    private static final Logger LOG = Logger.getLogger(KeyedOtlpSpanExporter.class.getName());
    private static final long MINUTE = TimeUnit.MINUTES.toNanos(1);
    private final String collector;
    private int limit = 5, written;
    private long minuteStart = System.nanoTime();

    ExportFailureLog(URI endpoint) {
        this.collector = endpoint.getScheme() + "://" + endpoint.getRawAuthority();
    }

    /** The request did not get an answer. */
    void notSent(Throwable failure) {
        Throwable cause = failure;
        while ((cause instanceof CompletionException || cause instanceof UncheckedIOException) && cause.getCause() != null) cause = cause.getCause();
        if (cause instanceof IllegalArgumentException) {
            // The message of the JDK client quotes the header value it refuses.
            write(Level.SEVERE, "The request could not be built (" + cause.getClass().getSimpleName()
                + "). Check that the API key, the secret key and the project name hold only characters allowed in an HTTP header", null);
            return;
        }
        KnownSecrets.Snapshot known = KnownSecrets.process().snapshot();
        StringWriter trace = new StringWriter();
        cause.printStackTrace(new PrintWriter(trace, true));
        boolean clean = !known.isUnavailable() && trace.toString().equals(known.scrub(trace.toString()));
        String error = known.isUnavailable() ? cause.getClass().getSimpleName() : known.scrub(describe(cause));
        write(Level.SEVERE, "The request could not be executed. Full error message: "
            + (cause instanceof ConnectException ? "Failed to connect to " + collector + " (" + error + ")" : error + ". Collector: " + collector), clean ? cause : null);
    }

    /** The collector answered, but did not accept the spans. */
    void rejected(int status) {
        write(Level.WARNING, "Server responded with HTTP status code " + status + ". Collector: " + collector, null);
    }

    /** The collector answered with a redirect that is not followed. */
    void refused(KeyTransport.Refused reason) {
        write(Level.WARNING, reason.getMessage() + ". Set the final address as the base URL. Collector: " + collector, null);
    }

    /** Each exception of the chain with its message: the JDK client's own exceptions often have none. */
    private static String describe(Throwable failure) {
        StringBuilder text = new StringBuilder();
        String last = "";
        Throwable next = failure;
        for (int depth = 0; next != null && depth < 5; depth++, next = next.getCause()) {
            String message = next.getMessage() == null ? "" : next.getMessage().trim();
            String part = message.isEmpty() ? next.getClass().getSimpleName() : next.getClass().getSimpleName() + ": " + message;
            if (part.equals(last)) continue;
            text.append(text.length() == 0 ? "" : ", caused by ").append(part);
            last = part;
        }
        return text.toString();
    }

    private void write(Level level, String reason, Throwable failure) {
        boolean lastOfMany;
        synchronized (this) {
            long now = System.nanoTime();
            if (now - minuteStart >= MINUTE) { minuteStart = now; written = 0; }
            if (written >= limit) return;
            lastOfMany = ++written == 5;
            if (lastOfMany) limit = 1;
        }
        LOG.log(level, "Failed to export spans. " + reason + (lastOfMany ? ". From now on one such line is written a minute" : ""), failure);
    }
}
