package ai.traceai;

import io.opentelemetry.sdk.trace.export.SpanExporter;

import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;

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
        // A header holds ASCII only; the resource of the spans has the name as it is.
        boolean ascii = projectName.chars().allMatch(c -> c >= 32 && c < 127);
        return new KeyedOtlpSpanExporter(target, apiKey, secretKey,
            ascii ? projectName : URLEncoder.encode(projectName, StandardCharsets.UTF_8).replace("+", "%20"));
    }
}
