namespace FIInstrumentation;

/// <summary>
/// Follows a redirect of the collector with HTTP 307 or 308, which keep the method and the body, on the same host, on any port, never from
/// https to http. Any other redirect is a failed export, with one line on the error output that says why. The host of the next request is
/// copied from the approved address, not from the answer, so the keys never go to another host.
/// </summary>
internal sealed class CollectorRedirects(HttpMessageHandler inner) : DelegatingHandler(inner)
{
    private const int MaxRedirects = 20;
    private static readonly HashSet<string> s_reported = [];

    /// <summary>As <see cref="FiKeyTransport.HttpClientFactory(FiKeyDecision, int)"/>, for a client that follows these redirects.</summary>
    internal static Func<HttpClient> HttpClientFactory(FiKeyDecision decision, int timeoutMilliseconds) => () =>
        new HttpClient(new CollectorRedirects(FiKeyTransport.CreateHandler(decision)), disposeHandler: true)
        {
            Timeout = TimeSpan.FromMilliseconds(timeoutMilliseconds),
        };

    // The OpenTelemetry exporter sends synchronously where the platform can, so both forms are needed.
    protected override HttpResponseMessage Send(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var collector = request.RequestUri!;
        for (var redirects = 0; ; redirects++)
        {
            var response = base.Send(request, cancellationToken);
            if (NextAddress(collector, request.RequestUri!, response, redirects) is not { } next) return response;
            response.Dispose();
            request.RequestUri = next;
        }
    }

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var collector = request.RequestUri!;
        for (var redirects = 0; ; redirects++)
        {
            var response = await base.SendAsync(request, cancellationToken).ConfigureAwait(false);
            if (NextAddress(collector, request.RequestUri!, response, redirects) is not { } next) return response;
            response.Dispose();
            request.RequestUri = next;
        }
    }

    /// <summary>Where to send the request next, or null when this answer is the final one.</summary>
    private static Uri? NextAddress(Uri collector, Uri from, HttpResponseMessage response, int redirects)
    {
        var status = (int)response.StatusCode;
        if (status is < 300 or > 399) return null;
        var redirect = $"the redirect (HTTP {status}) ";
        if (status is not (307 or 308)) return Refuse(collector, redirect + "is not followed, only 307 and 308 are");
        if (redirects == MaxRedirects) return Refuse(collector, "the collector redirects without end");
        // The text of the header: read as a Uri, a path such as "/other" is a file on Linux and macOS.
        var location = response.Headers.TryGetValues("Location", out var values) ? values.First() : "";
        if (location.Length == 0 || !Uri.TryCreate(from, location, out var to) || (to.Scheme != Uri.UriSchemeHttp && to.Scheme != Uri.UriSchemeHttps))
            return Refuse(collector, redirect + "names no valid address");
        if (!string.Equals(to.IdnHost, from.IdnHost, StringComparison.OrdinalIgnoreCase)) return Refuse(collector, redirect + "leads to another host");
        if (from.Scheme == Uri.UriSchemeHttps && to.Scheme != Uri.UriSchemeHttps) return Refuse(collector, redirect + "leads from https to http");
        return new UriBuilder(from) { Scheme = to.Scheme, Port = to.Port, Path = to.AbsolutePath, Query = to.Query }.Uri;
    }

    private static Uri? Refuse(Uri collector, string reason)
    {
        var line = $"[traceAI] Spans were not sent: {reason}. Set the final address as the endpoint. Collector: {collector.Scheme}://{collector.Host}:{collector.Port}";
        // Every batch gets the same answer: each cause is written once in a process.
        lock (s_reported)
        {
            if (!s_reported.Add(line)) return null;
        }
        try { Console.Error.WriteLine(line); } catch { }
        return null;
    }
}
