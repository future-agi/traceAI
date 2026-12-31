package ai.traceai;

import io.opentelemetry.sdk.trace.export.SpanExporter;

/** The exporter of {@link TraceAI}, for the other parts of traceAI that own an OpenTelemetry SDK. */
public final class CollectorExporter {
    private CollectorExporter() {
    }

    /**
     * An OTLP/HTTP exporter that sends the key pair to an approved target only.
     * @param target the target that {@link TracesUrl#check} or {@link KeyTransport#check} approved
     * @param apiKey the API key
     * @param secretKey the secret key
     * @param projectName the project that the spans belong to
     * @return the exporter; the caller closes it
     */
    public static SpanExporter create(KeyTransport.Target target, String apiKey, String secretKey, String projectName) {
        return new KeyedOtlpSpanExporter(target, apiKey, secretKey, projectName);
    }
}
