using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;

namespace FIInstrumentation.Tests;

/// <summary>
/// What a key-carrying send does on the wire, through TraceAI.Register against local listeners: on the target as written and the host the transport
/// connects to: a Future AGI host is TLS only; an ambiguous host is refused; any other host may be plaintext, with one warning unless it is
/// loopback; loopback is reached without a proxy; no key-carrying request follows a redirect.
/// </summary>
public class KeyTransportSendTests : IDisposable
{
    private readonly string?[] _env = new[] { "FI_ALLOW_INSECURE_HTTP", "FI_API_KEY", "FI_SECRET_KEY", "FI_BASE_URL", "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS" }
        .Select(Environment.GetEnvironmentVariable).ToArray();
    private static readonly string[] Names = { "FI_ALLOW_INSECURE_HTTP", "FI_API_KEY", "FI_SECRET_KEY", "FI_BASE_URL", "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS" };
    private readonly IWebProxy _proxy = HttpClient.DefaultProxy;
    private readonly TextWriter _error = Console.Error;

    public KeyTransportSendTests() { TraceAI.Shutdown(); foreach (var n in Names) Environment.SetEnvironmentVariable(n, null); ResetWarning(); }
    public void Dispose()
    {
        TraceAI.Shutdown();
        for (var i = 0; i < Names.Length; i++) Environment.SetEnvironmentVariable(Names[i], _env[i]);
        HttpClient.DefaultProxy = _proxy; Console.SetError(_error); ResetWarning();
    }
    private static void ResetWarning() => typeof(TraceAI).Assembly.GetType("FIInstrumentation.FiKeyTransport")?.GetField("s_warned", BindingFlags.Static | BindingFlags.NonPublic)?.SetValue(null, 0);

    /// <summary>A loopback HTTP listener that records what it receives, optionally answering with a redirect.</summary>
    private sealed class Sink : IDisposable
    {
        private readonly HttpListener _listener = new();
        public readonly int Port;
        public readonly List<(string Method, string Path, string? ApiKey, string? SecretKey)> Requests = new();
        /// <summary>The headers of each request in one text, without the size and the trace of the request itself.</summary>
        public readonly List<string> Headers = new();
        public readonly List<string> Bodies = new();
        public Sink(string? redirectTo = null, int redirectStatus = 302, string hostPrefix = "127.0.0.1")
        {
            using var probe = new TcpListener(IPAddress.Loopback, 0); probe.Start(); Port = ((IPEndPoint)probe.LocalEndpoint).Port; probe.Stop();
            _listener.Prefixes.Add($"http://{hostPrefix}:{Port}/"); _listener.Start();
            _ = Task.Run(async () =>
            {
                while (_listener.IsListening)
                {
                    HttpListenerContext c;
                    try { c = await _listener.GetContextAsync(); } catch { return; }
                    using var body = new MemoryStream();
                    await c.Request.InputStream.CopyToAsync(body);
                    lock (Requests)
                    {
                        Bodies.Add(Encoding.UTF8.GetString(body.ToArray()));
                        Requests.Add((c.Request.HttpMethod, c.Request.Url!.AbsolutePath, c.Request.Headers["X-Api-Key"], c.Request.Headers["X-Secret-Key"]));
                        Headers.Add(string.Join("\n", c.Request.Headers.AllKeys.Where(k => k is not ("Content-Length" or "traceparent")).Order(StringComparer.OrdinalIgnoreCase)
                            .Select(k => $"{k}: {c.Request.Headers[k]}")));
                    }
                    if (redirectTo != null) { c.Response.StatusCode = redirectStatus; c.Response.Headers["Location"] = redirectTo; } else c.Response.StatusCode = 200;
                    c.Response.Close();
                }
            });
        }
        public int Count { get { lock (Requests) return Requests.Count; } }
        public void Dispose() { _listener.Stop(); _listener.Close(); }
    }

    /// <summary>A TCP listener that only counts connections (it stands in for a proxy).</summary>
    private sealed class Listener : IDisposable
    {
        private readonly TcpListener _tcp = new(IPAddress.Loopback, 0);
        public int Connections; public readonly List<string> FirstLines = new();
        public int Port => ((IPEndPoint)_tcp.LocalEndpoint).Port;
        public Listener()
        {
            _tcp.Start();
            _ = Task.Run(async () =>
            {
                while (true)
                {
                    TcpClient client;
                    try { client = await _tcp.AcceptTcpClientAsync(); } catch { return; }
                    Interlocked.Increment(ref Connections);
                    try { var buffer = new byte[512]; var n = await client.GetStream().ReadAsync(buffer); lock (FirstLines) FirstLines.Add(Encoding.ASCII.GetString(buffer, 0, n).Split('\r')[0]); } catch { }
                    client.Dispose();
                }
            });
        }
        public void Dispose() => _tcp.Stop();
    }

    private static void RegisterAndSend(string endpoint, bool grpc = false, string project = "key-transport")
    {
        var tracer = TraceAI.Register(o =>
        {
            o.ProjectName = project; o.Verbose = false; o.Batch = false; o.SetGlobalTracerProvider = false;
            if (grpc) o.Transport = FIInstrumentation.Types.Transport.Grpc;
            o.Endpoint = endpoint; o.ApiKey = "synthetic-fi-key-0001"; o.SecretKey = "synthetic-fi-secret-0001";
        });
        using (var span = tracer.ActivitySource.StartActivity("one")) { span?.SetTag("k", "v"); }
        TraceAI.Shutdown();
    }

    [Fact]
    public void LiteralLoopbackPlaintextCarriesKeysWithNoOptIn()
    {
        using var sink = new Sink();
        RegisterAndSend($"http://127.0.0.1:{sink.Port}");
        Assert.Equal("synthetic-fi-key-0001", Assert.Single(sink.Requests).ApiKey);
    }

    [Theory]
    [InlineData("support <a>", "support <a>")]
    [InlineData("Prüfung 1", "Pr%C3%BCfung%201")]
    [InlineData("Prüfung 😀", "Pr%C3%BCfung%20%F0%9F%98%80")]
    [InlineData("项目", "%E9%A1%B9%E7%9B%AE")]
    [InlineData("two\nlines", "two%0Alines")]
    [InlineData("search, chat", "search%2C%20chat")]
    public void TheSpansArriveWithTheProjectName(string project, string header)
    {
        using var sink = new Sink();
        RegisterAndSend($"http://127.0.0.1:{sink.Port}", project: project);
        Assert.Equal(1, sink.Count);
        Assert.Contains($"fi-project-name: {header}", sink.Headers[0].Split('\n'));
        Assert.Contains("project_name", sink.Bodies[0]); Assert.Contains(project, sink.Bodies[0]);
    }

    [Theory]
    [InlineData("http://api.futureagi.com:8080")]
    [InlineData("http://api.futureagi.com.:4318/")]
    [InlineData("http://API.FUTUREAGI.COM:8080")]
    [InlineData("http://eu.futureagi.com:443")]
    public void APlaintextFutureAgiHostOnAnotherPortIsRefusedBeforeAnyRequest(string endpoint)
    {
        Assert.Equal("FI_PLAINTEXT_FI_HOST", Assert.Throws<FiKeyRefusedException>(() => RegisterAndSend(endpoint)).Code);
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
        TraceAI.Shutdown();
        Assert.Equal("FI_PLAINTEXT_FI_HOST", Assert.Throws<FiKeyRefusedException>(() => RegisterAndSend(endpoint)).Code);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void LoopbackPlaintextIsDirectWhenAProxyIsConfigured(bool optIn)
    {
        using var sink = new Sink(); using var proxy = new Listener();
        HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
        if (optIn) Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
        RegisterAndSend($"http://127.0.0.1:{sink.Port}");
        Assert.Equal(1, sink.Count);
        Assert.Equal(0, proxy.Connections);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void AGrpcPlaintextSendToLoopbackIsDirectWhenAProxyIsConfigured(bool optIn)
    {
        using var target = new Listener(); using var proxy = new Listener();
        HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
        if (optIn) Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
        var endpoint = $"http://127.0.0.1:{target.Port}";
        try { RegisterAndSend(endpoint, grpc: true); } catch (FiKeyRefusedException) { throw; } catch { /* the listener never speaks gRPC; a failed export is not the point */ }
        Assert.True(target.Connections >= 1, "the gRPC connection went to the target");
        Assert.Equal(0, proxy.Connections);
    }

    [Theory]
    [InlineData("http://api.futureagi.com\\@collector.example", "FI_HOST_MISMATCH")]
    [InlineData("http://collector.example%5C@api.futureagi.com", "FI_HOST_MISMATCH")]
    [InlineData("http://collector.example/x@api.futureagi.com", "FI_HOST_MISMATCH")]
    [InlineData("http://localhost\\@collector.example:4318", "FI_HOST_MISMATCH")]
    [InlineData("http:///api.futureagi.com", "FI_EMPTY_AUTHORITY")]
    public void AnAmbiguousTargetIsRefused(string endpoint, string code)
    {
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
        Assert.Equal(code, Assert.Throws<FiKeyRefusedException>(() => RegisterAndSend(endpoint)).Code);
    }

    [Fact]
    public void ASelfHostedPlaintextTargetCanBeRefused()
    {
        // 127.1 is not the literal loopback (a parser reads it as 127.0.0.1), and still reaches this machine.
        using var sink = new Sink();
        var endpoint = $"http://127.1:{sink.Port}";
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
        Assert.Equal("FI_PLAINTEXT_NOT_ALLOWED", Assert.Throws<FiKeyRefusedException>(() => RegisterAndSend(endpoint)).Code);
        Assert.Equal(0, sink.Count);
    }

    [Fact]
    public void ASelfHostedPlaintextTargetIsSentToWithOneWarningThatNamesTheSettingAndTheOrigin()
    {
        using var sink = new Sink();
        var errors = new StringWriter(); Console.SetError(errors);
        RegisterAndSend($"http://127.1:{sink.Port}");
        RegisterAndSend($"http://127.1:{sink.Port}");
        Assert.Equal(2, sink.Count);
        var warnings = errors.ToString().Split('\n').Where(l => l.Contains("FI_ALLOW_INSECURE_HTTP")).ToArray();
        Assert.Single(warnings);
        Assert.Contains($"http://127.0.0.1:{sink.Port}", warnings[0]);
        Assert.DoesNotContain("synthetic", errors.ToString());
    }

    [Fact]
    public void ASelfHostedPlaintextTargetIsReachedThroughTheConfiguredProxy()
    {
        using var proxy = new Listener();
        HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
        RegisterAndSend("http://collector.invalid:4318");
        Assert.True(proxy.Connections >= 1, "the http request goes to the proxy");
        lock (proxy.FirstLines) Assert.Contains(proxy.FirstLines, l => l.StartsWith("POST http://collector.invalid:4318/tracer/v1/traces"));
    }

    [Fact]
    public void AnHttpsSendKeepsTheNormalProxyBehaviour()
    {
        using var proxy = new Listener();
        HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
        RegisterAndSend("https://collector.example:4318");
        Assert.True(proxy.Connections >= 1, "the https request goes to the proxy (a CONNECT tunnel)");
        lock (proxy.FirstLines) Assert.Contains(proxy.FirstLines, l => l.StartsWith("CONNECT collector.example:4318"));
    }

    [Theory]
    [InlineData(false, 302, "127.0.0.1")]
    [InlineData(true, 302, "127.0.0.1")]
    [InlineData(false, 307, "localhost")]
    [InlineData(true, 307, "localhost")]
    [InlineData(false, 308, "localhost")]
    [InlineData(true, 308, "localhost")]
    public void ARedirectIsNotFollowedAndNothingGoesToItsTarget(bool plaintextOptIn, int redirectStatus, string targetHost)
    {
        using var target = new Sink(hostPrefix: targetHost);
        using var first = new Sink(redirectTo: $"http://{targetHost}:{target.Port}/redirected", redirectStatus: redirectStatus);
        if (plaintextOptIn) Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
        var endpoint = plaintextOptIn ? $"http://127.1:{first.Port}" : $"http://127.0.0.1:{first.Port}";
        RegisterAndSend(endpoint);
        Assert.Equal(1, first.Count);
        Assert.Equal("synthetic-fi-key-0001", first.Requests[0].ApiKey);
        Assert.Equal("synthetic-fi-secret-0001", first.Requests[0].SecretKey);
        Assert.Equal(0, target.Count);
        Assert.DoesNotContain(target.Requests, r => r.ApiKey != null || r.SecretKey != null);

        // Confirm directly via the guarded HttpClient that the 3xx response is returned unfollowed (failed export) with zero traffic to target.
        var decision = FiKeyTransport.Decide(endpoint, grpc: false, keys: true, allowInsecureHttp: plaintextOptIn);
        using var client = FiKeyTransport.CreateHttpClient(decision);
        using var req = new HttpRequestMessage(HttpMethod.Post, $"{endpoint}/tracer/v1/traces") { Content = new ByteArrayContent(Array.Empty<byte>()) };
        req.Headers.Add("x-api-key", "test-key");
        req.Headers.Add("x-secret-key", "test-secret");
        using var resp = client.Send(req);
        Assert.Equal(redirectStatus, (int)resp.StatusCode);
        Assert.False(resp.IsSuccessStatusCode);
        Assert.Equal(0, target.Count);
    }

    [Theory]
    [InlineData(307)]
    [InlineData(308)]
    public void ARedirectToAnotherPortOfTheSameHostIsFollowed(int redirectStatus)
    {
        using var target = new Sink();
        using var first = new Sink(redirectTo: $"http://127.0.0.1:{target.Port}/moved/v1/traces?tenant=a", redirectStatus: redirectStatus);
        RegisterAndSend($"http://127.0.0.1:{first.Port}", project: "redirected");
        Assert.Equal(1, first.Count);
        Assert.Equal(("POST", "/moved/v1/traces", "synthetic-fi-key-0001", "synthetic-fi-secret-0001"), Assert.Single(target.Requests));
        Assert.Contains("redirected", target.Bodies[0]);
        Assert.Equal(first.Bodies[0], target.Bodies[0]);
    }

    [Fact]
    public void AnotherRedirectWritesOneLineForAllBatches()
    {
        using var target = new Sink(hostPrefix: "localhost");
        using var first = new Sink(redirectTo: $"http://localhost:{target.Port}/moved", redirectStatus: 307);
        var errors = new StringWriter(); Console.SetError(errors);
        RegisterAndSend($"http://127.0.0.1:{first.Port}");
        RegisterAndSend($"http://127.0.0.1:{first.Port}");
        Assert.Equal(2, first.Count);
        Assert.Equal(0, target.Count);
        var line = Assert.Single(errors.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries), l => l.Contains("redirect"));
        Assert.Equal($"[traceAI] Spans were not sent: the redirect (HTTP 307) leads to another host. Set the final address as the endpoint. Collector: http://127.0.0.1:{first.Port}", line.TrimEnd());
    }

    [Fact]
    public void ARedirectWithoutEndStops()
    {
        using var first = new Sink(redirectTo: "/again", redirectStatus: 307);
        var errors = new StringWriter(); Console.SetError(errors);
        RegisterAndSend($"http://127.0.0.1:{first.Port}");
        Assert.Equal(21, first.Count);
        Assert.Contains("the collector redirects without end", errors.ToString());
    }

    [Theory]
    [InlineData("x-api-key=other-tool-key-synthetic-0001")]
    [InlineData("X-Secret-Key=other-tool-secret-synthetic-0001,authorization=Bearer%20x")]
    [InlineData("x%2Dapi%2Dkey=other-tool-key-synthetic-0001")]
    [InlineData("a=b%2Cx-secret-key%3Dv")]
    [InlineData("x-api-key=synthetic-fi-key-0001,x-secret-key=synthetic-fi-secret-0001")]
    [InlineData("x-trace=synthetic-fi-secret-0001")]
    [InlineData("authorization: Bearer abc")]
    [InlineData("%E0%A4%A,k%3D,=,nameless")]
    public void TheHeaderVariablesOfAnotherToolDoNotChangeTheExport(string headers)
    {
        using var sink = new Sink();
        RegisterAndSend($"http://127.0.0.1:{sink.Port}");
        foreach (var variable in new[] { "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS" })
        {
            TraceAI.Shutdown();
            Environment.SetEnvironmentVariable(variable, headers);
            RegisterAndSend($"http://127.0.0.1:{sink.Port}");
            Environment.SetEnvironmentVariable(variable, null);
        }
        Assert.Equal(3, sink.Count);
        lock (sink.Requests)
        {
            Assert.Contains("X-Api-Key: synthetic-fi-key-0001", sink.Headers[0]);
            Assert.All(sink.Headers, sent => Assert.Equal(sink.Headers[0], sent));
        }
    }
}
