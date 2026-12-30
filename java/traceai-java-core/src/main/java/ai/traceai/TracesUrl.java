package ai.traceai;

import java.util.function.Function;

/**
 * The address of the trace collector in the environment, the same rule in every traceAI module.
 *
 * <p>{@code FI_TRACES_URL} names the collector when it has a different address from the platform API in
 * {@code FI_BASE_URL}, as on self-hosted Docker installs. A blank value counts as not set.</p>
 */
public final class TracesUrl {
    /** The variable that names the trace collector. */
    public static final String VARIABLE = "FI_TRACES_URL";
    private static final String PATH = "/tracer/v1/traces";

    private TracesUrl() {
    }

    /**
     * The base URL that spans are sent to: {@code FI_TRACES_URL}, else {@code FI_BASE_URL}.
     * @param environment reads one variable
     * @return the base URL, to which the traces path is added, or null when neither variable is set
     */
    public static String fromEnvironment(Function<String, String> environment) {
        String traces = base(environment.apply(VARIABLE));
        return traces != null ? traces : environment.apply("FI_BASE_URL");
    }

    /**
     * The base URL of a {@code FI_TRACES_URL} value, which may hold the full address with the traces path.
     * @param value the value, may be null
     * @return the base URL, or null when the value is not set or blank
     */
    public static String base(String value) {
        if (value == null || value.isBlank()) return null;
        String url = withoutTrailingSlashes(value.trim());
        return url.endsWith(PATH) ? withoutTrailingSlashes(url.substring(0, url.length() - PATH.length())) : url;
    }

    private static String withoutTrailingSlashes(String url) {
        int end = url.length();
        while (end > 0 && url.charAt(end - 1) == '/') end--;
        return url.substring(0, end);
    }
}
