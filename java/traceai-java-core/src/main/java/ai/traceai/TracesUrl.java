package ai.traceai;

import java.util.Map;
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
     * The base URL of a {@code FI_TRACES_URL} value, which may hold the full address: a path that ends with
     * {@code /tracer/v1/traces}, or with {@code /v1/traces} as in OpenTelemetry settings, loses that ending. A path in
     * front of it and a query stay.
     * @param value the value, may be null
     * @return the base URL, or null when the value is not set or blank
     */
    public static String base(String value) {
        if (value == null || value.isBlank()) return null;
        String address = value.trim();
        if (address.indexOf('#') >= 0) address = address.substring(0, address.indexOf('#'));
        String query = query(address);
        String url = withoutTrailingSlashes(address.substring(0, address.length() - query.length()));
        // Only the path is read: in http://tracer/v1/traces, "tracer" is the host.
        int host = url.indexOf("://"), path = host < 0 ? -1 : url.indexOf('/', host + 3);
        for (String ending : new String[] {PATH, "/v1/traces"}) {
            if (path >= 0 && url.substring(path).endsWith(ending)) {
                url = withoutTrailingSlashes(url.substring(0, url.length() - ending.length()));
                break;
            }
        }
        return url + query;
    }

    /**
     * The address that spans are posted to: the traces path goes behind the path of {@code baseUrl}, in front of a query.
     * @param baseUrl the base URL
     * @return the full address
     */
    public static String endpoint(String baseUrl) {
        String query = query(baseUrl);
        return withoutTrailingSlashes(baseUrl.substring(0, baseUrl.length() - query.length())) + PATH + query;
    }

    /**
     * {@link KeyTransport#check} for a base URL that may come from {@code FI_TRACES_URL}. When it does, its query is kept
     * and a refusal names the variable.
     * @param url the base URL
     * @param variable the value of {@code FI_TRACES_URL}, may be null
     * @param completePair true only when both halves of the key pair are present
     * @param settings the settings to read FI_ALLOW_INSECURE_HTTP from; may be null
     * @param explicitInsecure the explicit option form of FI_ALLOW_INSECURE_HTTP=1
     * @return the approved target
     */
    public static KeyTransport.Target check(String url, String variable, boolean completePair, Map<String, String> settings, boolean explicitInsecure) {
        if (url == null || !url.equals(base(variable))) return KeyTransport.check(url, completePair, settings, explicitInsecure);
        try {
            return check(url, completePair, settings, explicitInsecure);
        } catch (KeyTransport.Refused refused) {
            throw new KeyTransport.Refused(VARIABLE, refused);
        }
    }

    /**
     * {@link KeyTransport#check}, and the query of the address stays behind the path of every endpoint.
     * @param url the base URL
     * @param completePair true only when both halves of the key pair are present
     * @param settings the settings to read FI_ALLOW_INSECURE_HTTP from; may be null
     * @param explicitInsecure the explicit option form of FI_ALLOW_INSECURE_HTTP=1
     * @return the approved target
     */
    public static KeyTransport.Target check(String url, boolean completePair, Map<String, String> settings, boolean explicitInsecure) {
        KeyTransport.Target target = KeyTransport.check(url, completePair, settings, explicitInsecure);
        return target.withQuery(query(url.indexOf('#') < 0 ? url : url.substring(0, url.indexOf('#'))));
    }

    /** The query of an address with its question mark, or an empty text. */
    private static String query(String address) {
        int start = address.indexOf('?');
        return start < 0 ? "" : address.substring(start);
    }

    private static String withoutTrailingSlashes(String url) {
        int end = url.length();
        while (end > 0 && url.charAt(end - 1) == '/') end--;
        return url.substring(0, end);
    }
}
