package ai.traceai;

import io.opentelemetry.exporter.internal.otlp.traces.TraceRequestMarshaler;
import io.opentelemetry.exporter.otlp.internal.OtlpUserAgent;
import io.opentelemetry.sdk.common.CompletableResultCode;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.SpanExporter;

import javax.net.ssl.SSLException;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpTimeoutException;
import java.time.Duration;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;

/**
 * OTLP/HTTP protobuf exporter for the FI key pair. The target was approved by {@link KeyTransport}, which
 * also decides whether a redirect is followed.
 */
final class KeyedOtlpSpanExporter implements SpanExporter {
    private static final Duration TIMEOUT = Duration.ofSeconds(30);
    private static final int TRIES = 5;
    private static final int MAX_REDIRECTS = 20;
    /** The answers after which a batch is sent again: those of the OpenTelemetry exporter, and 408, which its HTTP client repeats. */
    private static final Set<Integer> SEND_AGAIN = Set.of(408, 429, 502, 503, 504);
    private final URI endpoint;
    private final ExportFailureLog failures;
    private final HttpClient client;
    private final java.util.concurrent.ExecutorService executor = KeyTransport.newExecutor();
    private final KeyTransport.Sends sends = new KeyTransport.Sends();
    private final Duration waitLimit;
    private final Map<String, String> headers = new LinkedHashMap<>();
    /** Writes why the last try failed, while its batch is sent again; null otherwise. */
    private volatile Runnable lastFailure;

    KeyedOtlpSpanExporter(KeyTransport.Target target, String apiKey, String secretKey, String projectName) {
        this(target, apiKey, secretKey, headerText(projectName), Duration.ofSeconds(10));
    }

    /** A header holds ASCII only, so any other name is percent-encoded there; the resource of the spans has the name as it is. */
    private static String headerText(String projectName) {
        return projectName.chars().allMatch(c -> c >= 32 && c < 127) ? projectName
            : java.net.URLEncoder.encode(projectName, java.nio.charset.StandardCharsets.UTF_8).replace("+", "%20");
    }

    KeyedOtlpSpanExporter(KeyTransport.Target target, String apiKey, String secretKey, String projectName, Duration waitLimit) {
        this.endpoint = target.endpoint("/tracer/v1/traces");
        this.failures = new ExportFailureLog(endpoint);
        this.waitLimit = waitLimit;
        this.client = KeyTransport.client(target, TIMEOUT, executor);
        headers.put("Content-Type", "application/x-protobuf");
        headers.put("X-Api-Key", apiKey);
        if (secretKey != null) headers.put("X-Secret-Key", secretKey);
        headers.put("fi-project-name", projectName);
        headers.put("User-Agent", userAgent());
    }

    @Override public CompletableResultCode export(Collection<SpanData> spans) {
        CompletableResultCode result = new CompletableResultCode();
        if (!sends.begin()) { result.fail(); return result; }
        try {
            ByteArrayOutputStream body = new ByteArrayOutputStream();
            TraceRequestMarshaler.create(spans).writeBinaryTo(body);
            executor.execute(() -> {
                // The send ends before its result completes: a callback of the result may call shutdown() and must not wait for this send.
                boolean ok = false;
                try {
                    KeyTransport.Answer answer = send(body.toByteArray());
                    ok = answer.status() >= 200 && answer.status() < 300;
                    if (!ok) failures.rejected(answer.status(), answer.body());
                } catch (KeyTransport.Refused redirect) {
                    failures.refused(redirect);
                } catch (Throwable failure) {
                    failures.notSent(failure);
                } finally { lastFailure = null; sends.end(); }
                if (ok) result.succeed(); else result.fail();
            });
        } catch (Throwable failure) {
            sends.end();
            failures.notSent(failure);
            result.fail();
        }
        return result;
    }

    /**
     * Posts a batch and gives the last answer. A batch that did not get through is sent again as by the OpenTelemetry
     * exporter since 1.41: {@link #TRIES} tries in all, with a growing pause, and nothing after {@link #TIMEOUT}.
     */
    private KeyTransport.Answer send(byte[] body) throws Throwable {
        long end = System.nanoTime() + TIMEOUT.toNanos();
        // Ten seconds for an answer, as the HTTP client of that exporter waits, and time to upload a large batch on a slow line.
        long answerLimit = TimeUnit.SECONDS.toNanos(10 + body.length / 100_000);
        double pause = TimeUnit.SECONDS.toNanos(1);
        for (int attempt = 1; ; attempt++) {
            KeyTransport.Answer answer = null;
            Throwable failure = null;
            try {
                answer = post(body, answerLimit, end);
            } catch (ExecutionException e) {
                failure = e.getCause() instanceof UncheckedIOException unchecked ? unchecked.getCause() : e.getCause();
            }
            boolean again = failure == null ? SEND_AGAIN.contains(answer.status()) : failure instanceof IOException && !(failure instanceof SSLException);
            long wait = (long) (pause * ThreadLocalRandom.current().nextDouble(0.8, 1.2));
            if (!again || attempt == TRIES || wait >= end - System.nanoTime()) {
                if (failure != null) throw failure;
                return answer;
            }
            KeyTransport.Answer refusal = answer;
            Throwable error = failure;
            if (error == null) lastFailure = () -> failures.rejected(refusal.status(), refusal.body());
            // A timeout says no more than the line for a request that still runs.
            else if (!(error instanceof HttpTimeoutException)) lastFailure = () -> failures.notSent(error);
            TimeUnit.NANOSECONDS.sleep(wait);
            pause = Math.min(pause * 1.5, TimeUnit.SECONDS.toNanos(5));
        }
    }

    /** One try: posts the batch, follows the redirects that {@link KeyTransport#redirect} allows, and gives the final answer. */
    private KeyTransport.Answer post(byte[] body, long answerLimit, long end) throws ExecutionException, InterruptedException {
        URI target = endpoint;
        for (int redirects = 0; ; redirects++) {
            long limit = Math.max(TimeUnit.MILLISECONDS.toNanos(1), Math.min(answerLimit, end - System.nanoTime()));
            KeyTransport.Answer answer = KeyTransport.ask(client, executor, target, Duration.ofNanos(limit), headers, body).get();
            if (answer.status() < 300 || answer.status() > 399) return answer;
            if (redirects == MAX_REDIRECTS) throw new KeyTransport.Refused("the collector redirects without end");
            target = KeyTransport.redirect(target, answer);
        }
    }

    private static String userAgent() {
        try { return OtlpUserAgent.getUserAgent(); }
        // OpenTelemetry before 1.31, which an application may bring, has this internal class elsewhere.
        catch (LinkageError absent) { return "OTel-OTLP-Exporter-Java"; }
    }

    /** Succeeds only when no send is in flight after the wait limit, and the exporter is still open. */
    @Override public CompletableResultCode flush() {
        if (sends.closed()) return CompletableResultCode.ofFailure();
        return sends.awaitIdle(waitLimit) ? CompletableResultCode.ofSuccess() : CompletableResultCode.ofFailure();
    }

    /**
     * For TraceAI when it stops waiting: says in the log when a send is still in flight, with the reason of the last try that failed. A
     * batch processor that waits for that send does not reach {@link #shutdown()} in time.
     */
    void logUnanswered() {
        if (!sends.awaitIdle(Duration.ZERO)) failures.unanswered(lastFailure);
    }

    /** Refuses further exports, waits for a send in flight up to the wait limit (failure when one still runs), then releases the client. */
    @Override public CompletableResultCode shutdown() {
        sends.close();
        boolean idle = sends.awaitIdle(waitLimit);
        KeyTransport.release(client, executor);
        return idle ? CompletableResultCode.ofSuccess() : CompletableResultCode.ofFailure();
    }
}
