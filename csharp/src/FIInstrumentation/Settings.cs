namespace FIInstrumentation;

/// <summary>
/// Environment variable helpers for FI configuration.
/// </summary>
public static class Settings
{
    public const string DefaultBaseUrl = "https://api.futureagi.com";
    public const string DefaultGrpcUrl = "https://grpc.futureagi.com";
    public const string DefaultProjectName = "DEFAULT_PROJECT_NAME";
    public const string DefaultProjectVersionName = "DEFAULT_PROJECT_VERSION_NAME";

    /// <summary>
    /// The base URL that spans are sent to over HTTP: FI_TRACES_URL, else FI_BASE_URL, else the Future AGI cloud.
    /// </summary>
    public static string GetCollectorEndpoint() =>
        GetTracesUrl() ?? Environment.GetEnvironmentVariable("FI_BASE_URL") ?? DefaultBaseUrl;

    /// <summary>The address that spans are sent to over HTTP. Null when a variable is blank: see <see cref="BlankAddress"/>.</summary>
    internal static string? FindCollectorEndpoint() => BlankAddress(grpc: false) == null ? GetCollectorEndpoint() : null;

    /// <summary>
    /// The variable that is set but empty where the address should stand, or null. Which collector it was meant to name is
    /// not known, so the spans are sent nowhere, and not to the Future AGI cloud. The same rule as in the startup hook. A
    /// blank FI_TRACES_URL counts as not set, because FI_BASE_URL then names the collector.
    /// </summary>
    internal static string? BlankAddress(bool grpc)
    {
        if (grpc)
        {
            if (!string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("FI_GRPC_URL")) || OtherHost() != null) return null;
            if (IsBlank("FI_GRPC_URL")) return "FI_GRPC_URL";
        }
        return GetTracesUrl() == null && IsBlank("FI_BASE_URL") ? "FI_BASE_URL" : null;
    }

    private static bool IsBlank(string name) =>
        Environment.GetEnvironmentVariable(name) is { } value && string.IsNullOrWhiteSpace(value);

    /// <summary>
    /// The base URL in FI_TRACES_URL, which names the trace collector when its address is not FI_BASE_URL, as on
    /// self-hosted Docker installs. The variable may hold the full address: a path that ends with /tracer/v1/traces, or
    /// with /v1/traces as in OpenTelemetry settings, loses that ending. A path in front of it and a query stay. Null when
    /// it is not set or blank.
    /// </summary>
    public static string? GetTracesUrl()
    {
        var (url, query) = SplitQuery(Environment.GetEnvironmentVariable("FI_TRACES_URL")?.Trim() ?? "");
        url = url.TrimEnd('/');
        if (url.Length == 0) return null;
        // Only the path is read: in http://tracer/v1/traces, "tracer" is the host.
        var host = url.IndexOf("://", StringComparison.Ordinal);
        var path = host < 0 ? -1 : url.IndexOf('/', host + 3);
        if (path >= 0)
        {
            foreach (var ending in new[] { TracesPath, "/v1/traces" })
            {
                if (!url[path..].EndsWith(ending, StringComparison.Ordinal)) continue;
                url = url[..^ending.Length].TrimEnd('/');
                break;
            }
        }
        return url + query;
    }

    private const string TracesPath = "/tracer/v1/traces";

    /// <summary>The address that spans are posted to for a base URL: the traces path goes behind its path, in front of a query.</summary>
    internal static string TracesAddress(string baseUrl)
    {
        var (url, query) = SplitQuery(baseUrl);
        return url.TrimEnd('/') + TracesPath + query;
    }

    /// <summary>The address without query and fragment, and the query with its question mark. A fragment is never sent.</summary>
    private static (string Url, string Query) SplitQuery(string address)
    {
        var fragment = address.IndexOf('#');
        if (fragment >= 0) address = address[..fragment];
        var query = address.IndexOf('?');
        return query < 0 ? (address, "") : (address[..query], address[query..]);
    }

    public static string GetGrpcEndpoint() =>
        Environment.GetEnvironmentVariable("FI_GRPC_URL") ?? DefaultGrpcUrl;

    /// <summary>
    /// The gRPC address that spans are sent to: FI_GRPC_URL, else the Future AGI cloud when FI_BASE_URL and
    /// FI_TRACES_URL name no other host. Null when one does: the gRPC address of that host is not known, and
    /// its spans and keys must not go to another host. The same rule as in the Python and TypeScript packages. Null
    /// also when a variable is blank: see <see cref="BlankAddress"/>.
    /// </summary>
    internal static string? FindGrpcEndpoint()
    {
        var address = Environment.GetEnvironmentVariable("FI_GRPC_URL");
        if (!string.IsNullOrWhiteSpace(address)) return address;
        return OtherHost() == null && BlankAddress(grpc: true) == null ? DefaultGrpcUrl : null;
    }

    /// <summary>The host of the first address in the environment that is not the default one, in lower case.</summary>
    internal static string? OtherHost()
    {
        foreach (var name in new[] { "FI_BASE_URL", "FI_TRACES_URL" })
        {
            var address = Environment.GetEnvironmentVariable(name)?.Trim();
            if (string.IsNullOrEmpty(address)) continue;
            var host = Uri.TryCreate(address.Contains("//") ? address : "https://" + address, UriKind.Absolute, out var uri)
                ? uri.Host.ToLowerInvariant() : "";
            if (host.TrimEnd('.') != "api.futureagi.com") return host.Length > 0 ? host : "an address that cannot be read";
        }
        return null;
    }

    public static string GetProjectName() =>
        Environment.GetEnvironmentVariable("FI_PROJECT_NAME") ?? DefaultProjectName;

    public static string GetProjectVersionName() =>
        Environment.GetEnvironmentVariable("FI_PROJECT_VERSION_NAME") ?? DefaultProjectVersionName;

    public static string? GetApiKey() =>
        Environment.GetEnvironmentVariable("FI_API_KEY");

    public static string? GetSecretKey() =>
        Environment.GetEnvironmentVariable("FI_SECRET_KEY");

    public static Dictionary<string, string>? GetAuthHeaders()
    {
        var apiKey = GetApiKey();
        var secretKey = GetSecretKey();

        if (string.IsNullOrEmpty(apiKey) && string.IsNullOrEmpty(secretKey))
            return null;

        var headers = new Dictionary<string, string>();
        if (!string.IsNullOrEmpty(apiKey))
            headers["X-Api-Key"] = apiKey;
        if (!string.IsNullOrEmpty(secretKey))
            headers["X-Secret-Key"] = secretKey;

        return headers;
    }

    /// <summary>
    /// Parse W3C Baggage-style header string into key-value pairs.
    /// Format: "key1=value1,key2=value2"
    /// </summary>
    public static Dictionary<string, string> ParseHeaders(string headerString)
    {
        var result = new Dictionary<string, string>();
        if (string.IsNullOrWhiteSpace(headerString))
            return result;

        foreach (var pair in headerString.Split(','))
        {
            var parts = pair.Trim().Split('=', 2);
            if (parts.Length == 2)
                result[parts[0].Trim()] = parts[1].Trim();
        }

        return result;
    }
}
