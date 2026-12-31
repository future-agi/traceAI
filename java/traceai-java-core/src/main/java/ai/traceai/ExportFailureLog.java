package ai.traceai;

import ai.traceai.privacy.KnownSecrets;

import java.io.PrintWriter;
import java.io.StringWriter;
import java.io.UncheckedIOException;
import java.net.ConnectException;
import java.net.URI;
import java.net.http.HttpTimeoutException;
import java.nio.BufferUnderflowException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CompletionException;
import java.util.concurrent.TimeUnit;
import java.util.logging.Level;
import java.util.logging.Logger;

/**
 * Says in the log why spans did not reach the collector.
 *
 * <p>The lines go to {@code java.util.logging}, as those of the OpenTelemetry exporters do, so they also show in an
 * application without an SLF4J provider. They name the collector's scheme, host and port, and the message it sent with a
 * refusal, never the path of the address and never a header; a known secret is replaced. As in those exporters, after five
 * lines in one minute one line a minute is written.</p>
 */
final class ExportFailureLog {
    private static final Logger LOG = Logger.getLogger(KeyedOtlpSpanExporter.class.getName());
    private static final long MINUTE = TimeUnit.MINUTES.toNanos(1);
    private static final int MAX_MESSAGE = 1000;
    private final String collector;
    private int limit = 5, written;
    private long minuteStart = System.nanoTime();
    private boolean closed;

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

    /** The collector answered, but did not accept the spans; {@code answer} is the body it sent. */
    void rejected(int status, byte[] answer) {
        String message = shown(statusMessage(answer));
        write(Level.WARNING, "Server responded with HTTP status code " + status
            + (message.isEmpty() ? "" : ". Error message: " + message) + ". Collector: " + collector, null);
    }

    /** The collector answered with a redirect that is not followed. */
    void refused(KeyTransport.Refused reason) {
        write(Level.WARNING, reason.getMessage() + ". Set the final address as the base URL. Collector: " + collector, null);
    }

    /**
     * TraceAI stops waiting for an answer. {@code lastFailure} writes why an earlier try of the batch failed, or is null. How the request
     * ends after this line is not written any more.
     */
    void unanswered(Runnable lastFailure) {
        if (lastFailure != null) lastFailure.run();
        else write(Level.SEVERE, "The request could not be executed. Full error message: timeout, the request was still running when TraceAI was shut down. Collector: " + collector, null);
        synchronized (this) { closed = true; }
    }

    /**
     * The message (field 2) of a {@code google.rpc.Status} in protobuf, which a collector sends with a refusal. Empty when the
     * answer is something else, such as text, JSON or a page of a proxy.
     */
    private static String statusMessage(byte[] answer) {
        ByteBuffer in = ByteBuffer.wrap(answer);
        try {
            while (in.hasRemaining()) {
                long tag = varint(in);
                switch ((int) tag & 7) {
                    case 0 -> varint(in);
                    case 1 -> in.getLong();
                    case 5 -> in.getInt();
                    case 2 -> {
                        long length = varint(in);
                        if (length < 0) return "";
                        if (length > in.remaining()) {
                            // Only the first bytes of an answer are read. The start of a long message is still shown; the end of what
                            // was read, which could hold a part of a secret, is far behind what is shown.
                            if (tag >>> 3 != 2 || in.remaining() < 32 * MAX_MESSAGE) return "";
                            length = in.remaining();
                        }
                        byte[] value = new byte[(int) length];
                        in.get(value);
                        if (tag >>> 3 == 2) return new String(value, StandardCharsets.UTF_8);
                    }
                    default -> { return ""; }
                }
            }
        } catch (BufferUnderflowException notAStatus) { return ""; }
        return "";
    }

    private static long varint(ByteBuffer in) {
        long value = 0;
        for (int shift = 0; ; shift += 7) {
            byte next = in.get();
            value |= (long) (next & 0x7f) << shift;
            if (next >= 0 || shift == 63) return value;
        }
    }

    /** Text of another server as one short line without a known secret. */
    private static String shown(String text) {
        KnownSecrets.Snapshot known = KnownSecrets.process().snapshot();
        if (known.isUnavailable()) return "";
        return known.cap(known.scrub(text), MAX_MESSAGE).replaceAll("[\\s\\p{Cc}\\p{Cf}\\p{Zl}\\p{Zp}]+", " ").trim();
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
            // Below a timeout come only the steps in which the JDK client then closed the connection.
            if (next instanceof HttpTimeoutException) break;
        }
        return text.toString();
    }

    private void write(Level level, String reason, Throwable failure) {
        boolean tooMany = false;
        synchronized (this) {
            if (closed) return;
            long now = System.nanoTime();
            if (now - minuteStart >= MINUTE) { minuteStart = now; written = 0; }
            if (written == limit) {
                if (limit == 1) return;
                tooMany = true;
                limit = 1;
                written = 0;
                minuteStart = now;
            }
            written++;
        }
        if (tooMany) LOG.log(level, "Too many log messages detected. Will only log once per minute from now on.");
        LOG.log(level, "Failed to export spans. " + reason, failure);
    }
}
