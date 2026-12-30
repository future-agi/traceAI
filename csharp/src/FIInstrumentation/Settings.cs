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

    /// <summary>
    /// The base URL in FI_TRACES_URL, which names the trace collector when its address is not FI_BASE_URL, as on
    /// self-hosted Docker installs. The variable may hold the full address with the traces path. Null when it is not
    /// set or blank.
    /// </summary>
    public static string? GetTracesUrl()
    {
        const string path = "/tracer/v1/traces";
        var url = Environment.GetEnvironmentVariable("FI_TRACES_URL")?.Trim().TrimEnd('/');
        if (string.IsNullOrEmpty(url)) return null;
        return url.EndsWith(path, StringComparison.Ordinal) ? url[..^path.Length].TrimEnd('/') : url;
    }

    public static string GetGrpcEndpoint() =>
        Environment.GetEnvironmentVariable("FI_GRPC_URL") ?? DefaultGrpcUrl;

    /// <summary>
    /// The gRPC address that spans are sent to: FI_GRPC_URL, else the Future AGI cloud when FI_TRACES_URL and
    /// FI_BASE_URL name no other host. Null when they do: the gRPC address of that host is not known.
    /// </summary>
    internal static string? FindGrpcEndpoint()
    {
        var grpc = Environment.GetEnvironmentVariable("FI_GRPC_URL");
        if (!string.IsNullOrWhiteSpace(grpc)) return grpc;
        var url = GetTracesUrl() ?? Environment.GetEnvironmentVariable("FI_BASE_URL");
        if (string.IsNullOrWhiteSpace(url)) return DefaultGrpcUrl;
        return Uri.TryCreate(url.Trim(), UriKind.Absolute, out var uri)
            && uri.IdnHost.TrimEnd('.').Equals(new Uri(DefaultBaseUrl).Host, StringComparison.OrdinalIgnoreCase)
            ? DefaultGrpcUrl : null;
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
