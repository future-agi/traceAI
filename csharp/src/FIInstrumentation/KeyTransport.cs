using System.Text.RegularExpressions;

namespace FIInstrumentation;

/// <summary>A request that carries Future AGI keys was refused. The message names no value and no host.</summary>
public sealed class FiKeyRefusedException : InvalidOperationException
{
    /// <summary>FI_HOST_MISMATCH, FI_EMPTY_AUTHORITY, FI_TARGET_UNREADABLE, FI_PLAINTEXT_FI_HOST or FI_PLAINTEXT_NOT_ALLOWED.</summary>
    public string Code { get; }
    internal FiKeyRefusedException(string code, string message) : base(message) => Code = code;
}

/// <summary>What <see cref="FiKeyTransport.Decide"/> decided for one request.</summary>
/// <param name="Keys">The request carries Future AGI keys.</param>
/// <param name="Tls">The request is encrypted.</param>
/// <param name="PlaintextOptIn">The request carries keys in plaintext to a host that is not loopback.</param>
/// <param name="Endpoint">The endpoint to use: the target, with the scheme made https for a Future AGI host.</param>
public sealed record FiKeyDecision(bool Keys, bool Tls, bool PlaintextOptIn, bool FiHost, string Endpoint, string Origin);

/// <summary>
/// The one decision for every request that can carry Future AGI keys, taken on the target as written and the host the
/// transport will connect to (the two must agree), before any key header is attached:
/// <list type="bullet">
/// <item>a literal loopback host (localhost, 127.0.0.1, ::1, exactly as written) may use plaintext;</item>
/// <item>a Future AGI host (*.futureagi.com, one trailing dot allowed) always uses TLS: gRPC, and HTTP on the default port, are made https; plaintext HTTP on another port is refused;</item>
/// <item>a target whose written and parsed host disagree is refused: a backslash or %5C in the authority, an @ in the path, query or fragment, an empty authority, or a host name whose Host and IdnHost differ (non-ASCII letters, full-width dots);</item>
/// <item>any other host may use plaintext, with one warning per process; FI_ALLOW_INSECURE_HTTP=1 or the option leaves the warning out, FI_ALLOW_INSECURE_HTTP=0 refuses plaintext;</item>
/// <item>a request to loopback is sent with proxies off, every other one keeps the normal proxy behaviour, and no redirect takes the keys to another host (see <see cref="CreateHttpClient"/> and <see cref="CollectorRedirects"/>).</item>
/// </list>
/// </summary>
public static class FiKeyTransport
{
    private static readonly Regex FiHost = new(@"(^|\.)futureagi\.com$", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
    private static readonly HashSet<string> LoopbackHosts = new(StringComparer.Ordinal) { "localhost", "127.0.0.1", "[::1]", "::1" };
    private static int s_warned;
    private static readonly object Gate = new();

    private const string MismatchMessage = "The endpoint names its host in a way parsers read differently (a backslash or %5C in the authority, an @ in the path, query or fragment, or a host name that is not plain ASCII), so no Future AGI key is sent to it. Write the endpoint as scheme://host[:port]/path.";
    private const string EmptyAuthorityMessage = "The endpoint has an empty host, so no Future AGI key is sent to it. Write the endpoint as scheme://host[:port]/path.";
    private const string UnreadableMessage = "The endpoint is not an http or https URL, so no Future AGI key is sent to it. Write the endpoint as scheme://host[:port]/path.";
    private const string PlaintextFiMessage = "Future AGI keys are sent only over TLS: use an https:// endpoint for a Future AGI host.";
    private const string PlaintextNotAllowedMessage = "FI_ALLOW_INSECURE_HTTP switches http:// off, so no Future AGI key is sent to this endpoint. Use https://, or for a self-hosted collector without TLS set FI_ALLOW_INSECURE_HTTP=1, RegisterOptions.AllowInsecureHttp or AutoOptions.AllowInsecureHttp.";
    private const string PlaintextWarning = "starts with http://, so your Future AGI keys and traces travel without encryption. Use https:// if your collector supports it; a later version may refuse http://. Set FI_ALLOW_INSECURE_HTTP=1 (or AllowInsecureHttp in the options) to hide this warning, or =0 to refuse http://.";
    private const string FutureAgiHttpWarning = "The Future AGI address starts with http://. It is used as https://, so the keys and traces are encrypted. Write https:// in your settings.";

    /// <summary>Whether <paramref name="projectName"/> can stand in a header as it is: printable ASCII without a comma, which separates the headers in OtlpExporterOptions.Headers.</summary>
    internal static bool IsPlainHeaderText(string projectName) => projectName.All(c => c is >= ' ' and <= '~' and not ',');

    /// <summary>The percent-encoded name for OtlpExporterOptions.Headers. It is encoded twice, because the exporter decodes that text once; the resource of the spans has the name as it is.</summary>
    internal static string EncodedHeaderText(string projectName) => Uri.EscapeDataString(Uri.EscapeDataString(projectName));

    /// <summary>Whether <paramref name="host"/> (any case, one trailing dot allowed) is futureagi.com or one of its subdomains.</summary>
    public static bool IsFiHostName(string host) => FiHost.IsMatch(Comparable(host));

    private static string Comparable(string host)
    {
        var h = host.Trim().ToLowerInvariant();
        if (h.StartsWith('[') && h.EndsWith(']')) h = h[1..^1];
        return h.EndsWith('.') ? h[..^1] : h;
    }

    private static readonly Regex Special = new("^(?:https?|wss?|ftp|file)$", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private sealed record Parts(string Scheme, string Authority, string Rest, string RawAuthority);

    private static Parts? WrittenParts(string endpoint)
    {
        var text = endpoint.Trim();
        var m = Regex.Match(text, @"^([A-Za-z][A-Za-z0-9+.\-]*)://");
        if (!m.Success) return null;
        var scheme = m.Groups[1].Value;
        text = text[m.Length..];
        var special = Special.IsMatch(scheme);
        var end = text.IndexOfAny(special ? new[] { '/', '?', '#', '\\' } : new[] { '/', '?', '#' });
        var authority = end < 0 ? text : text[..end];
        var raw = text.IndexOfAny(new[] { '/', '?', '#' });
        return new Parts(scheme, authority, end < 0 ? "" : text[end..], raw < 0 ? text : text[..raw]);
    }

    /// <summary>The host as written (userinfo, port, path, query and fragment removed, lower case, IPv6 brackets kept), or null.</summary>
    internal static string? WrittenHost(string endpoint)
    {
        var parts = WrittenParts(endpoint);
        if (parts == null) return null;
        var hostport = parts.Authority[(parts.Authority.LastIndexOf('@') + 1)..];
        if (hostport.StartsWith('['))
        {
            var close = hostport.IndexOf(']');
            return close < 0 ? null : hostport[..(close + 1)].ToLowerInvariant();
        }
        var colon = hostport.LastIndexOf(':');
        var host = colon < 0 ? hostport : hostport[..colon];
        return host.Length == 0 ? null : host.ToLowerInvariant();
    }

    /// <summary>True only for the literal loopback spellings, as written, when the host the transport connects to is the same host.</summary>
    internal static bool IsLiteralLoopback(string endpoint, Uri parsed)
    {
        var written = WrittenHost(endpoint);
        return written != null && LoopbackHosts.Contains(written) && Comparable(written) == Comparable(parsed.Host);
    }

    /// <summary>
    /// Decides one request. <paramref name="keys"/> says whether the outgoing set carries a Future AGI key (either of the pair counts).
    /// Throws <see cref="FiKeyRefusedException"/>, naming no value, when the keys may not go to that destination.
    /// </summary>
    public static FiKeyDecision Decide(string target, bool grpc, bool keys, bool allowInsecureHttp = false)
    {
        if (!keys) return new FiKeyDecision(false, target.TrimStart().StartsWith("https:", StringComparison.OrdinalIgnoreCase), false, false, target, "");
        var parts = WrittenParts(target);
        if (parts == null) throw new FiKeyRefusedException("FI_TARGET_UNREADABLE", UnreadableMessage);
        // The written form decides first: an empty authority and a host a second parser reads differently are named for what they are,
        // whether or not .NET happens to parse the same text.
        if (parts.Authority.Length == 0) throw new FiKeyRefusedException("FI_EMPTY_AUTHORITY", EmptyAuthorityMessage);
        var ambiguous = Regex.IsMatch(parts.RawAuthority, @"\\|%5c", RegexOptions.IgnoreCase) || parts.Rest.Contains('@');
        if (ambiguous) throw new FiKeyRefusedException("FI_HOST_MISMATCH", MismatchMessage);
        if (!Uri.TryCreate(target.Trim(), UriKind.Absolute, out var uri) || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
            throw new FiKeyRefusedException("FI_TARGET_UNREADABLE", UnreadableMessage);
        // The checks below read uri.Host; the transport connects to uri.IdnHost. For a name they must be the same text: a homograph or a
        // full-width dot is refused, never judged on IdnHost alone. IP literals (zone ids included) have no such form.
        if (uri.HostNameType == UriHostNameType.Dns && !string.Equals(uri.Host, uri.IdnHost, StringComparison.Ordinal))
            throw new FiKeyRefusedException("FI_HOST_MISMATCH", MismatchMessage);
        var written = WrittenHost(target);
        var fiParsed = IsFiHostName(uri.Host);
        var fiWritten = written != null && IsFiHostName(written);
        if (fiParsed != fiWritten || written == null) throw new FiKeyRefusedException("FI_HOST_MISMATCH", MismatchMessage);
        var origin = $"{uri.Scheme}://{Comparable(uri.Host)}:{uri.Port}";
        var tls = uri.Scheme == Uri.UriSchemeHttps;
        var endpoint = target;
        if (fiParsed)
        {
            // A Future AGI host always uses TLS and no option changes that: gRPC, and HTTP on the default port, are made https.
            if (!tls && !grpc)
            {
                if (!uri.IsDefaultPort) throw new FiKeyRefusedException("FI_PLAINTEXT_FI_HOST", PlaintextFiMessage);
                WarnOnce(FutureAgiHttpWarning);
            }
            if (!tls) { endpoint = new UriBuilder(uri) { Scheme = Uri.UriSchemeHttps, Port = uri.IsDefaultPort ? -1 : uri.Port }.Uri.ToString(); tls = true; origin = $"https://{Comparable(uri.Host)}:{(uri.IsDefaultPort ? 443 : uri.Port)}"; }
            return new FiKeyDecision(true, true, false, true, endpoint, origin);
        }
        if (tls) return new FiKeyDecision(true, true, false, false, endpoint, origin);
        if (IsLiteralLoopback(target, uri)) return new FiKeyDecision(true, false, false, false, endpoint, origin);
        if (!allowInsecureHttp)
        {
            var setting = Environment.GetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP")?.Trim().ToLowerInvariant();
            if (setting is "0" or "false" or "no" or "off") throw new FiKeyRefusedException("FI_PLAINTEXT_NOT_ALLOWED", PlaintextNotAllowedMessage);
            if (setting != "1") WarnOnce($"The trace collector address {origin} {PlaintextWarning}");
        }
        return new FiKeyDecision(true, false, true, false, endpoint, origin);
    }

    private static void WarnOnce(string message)
    {
        lock (Gate)
        {
            if (s_warned == 1) return;
            s_warned = 1;
        }
        try { Console.Error.WriteLine("[traceAI] " + message); } catch { }
    }

    /// <summary>
    /// An HTTP client for a request that carries keys: it never follows a redirect (a 3xx answer is a failed export and nothing
    /// goes to the redirect target) and, for a plaintext request to loopback, it uses no proxy.
    /// </summary>
    public static HttpClient CreateHttpClient(FiKeyDecision decision) => new(CreateHandler(decision), disposeHandler: true);

    /// <summary>The handler behind <see cref="CreateHttpClient"/>: no redirect, and no proxy for a plaintext request to loopback. Any other request keeps the normal proxy behaviour.</summary>
    internal static SocketsHttpHandler CreateHandler(FiKeyDecision decision)
    {
        var handler = new SocketsHttpHandler { AllowAutoRedirect = false };
        // A proxy cannot reach the loopback of this machine.
        if (decision.Keys && !decision.Tls && !decision.PlaintextOptIn) handler.UseProxy = false;
        return handler;
    }

    /// <summary>A client for a request that may carry keys, built from the decision (keys or not, no redirect is ever followed).</summary>
    public static Func<HttpClient> HttpClientFactory(FiKeyDecision decision) => () => CreateHttpClient(decision);

    /// <summary>The same factory with the exporter's timeout applied to each client (the exporter's own default factory sets it; a custom one must).</summary>
    public static Func<HttpClient> HttpClientFactory(FiKeyDecision decision, int timeoutMilliseconds) => () =>
    {
        var client = CreateHttpClient(decision);
        client.Timeout = TimeSpan.FromMilliseconds(timeoutMilliseconds);
        return client;
    };
}
