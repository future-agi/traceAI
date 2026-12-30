using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using FIInstrumentation;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Trace;
using Xunit;

namespace TraceAI.AutoInstrumentation.Tests;

/// <summary>
/// The Future AGI route the agent builds is decided in one place (FiKeyTransport.Decide) before any key header is attached: a Future AGI host is
/// TLS only; an ambiguous host is refused; any other host may be plaintext, with one warning unless it is loopback; loopback is reached
/// without a proxy; no key-carrying request follows a redirect (either transport the agent uses).
/// </summary>
public class KeyTransportAutoTests : InitIsolation
{
    private static readonly string[] Names = { "FI_ALLOW_INSECURE_HTTP", "FI_API_KEY", "FI_SECRET_KEY", "FI_BASE_URL", "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS" };
    private readonly string?[] _env = Names.Select(Environment.GetEnvironmentVariable).ToArray();
    private readonly IWebProxy _proxy = HttpClient.DefaultProxy;
    private readonly TextWriter _error = Console.Error;
    public KeyTransportAutoTests() { foreach (var n in Names) Environment.SetEnvironmentVariable(n, null); ResetWarning(); }
    private void Restore()
    {
        for (var i = 0; i < Names.Length; i++) Environment.SetEnvironmentVariable(Names[i], _env[i]);
        HttpClient.DefaultProxy = _proxy; Console.SetError(_error); ResetWarning();
    }
    private static void ResetWarning() => typeof(FiKeyTransport).GetField("s_warned", BindingFlags.Static | BindingFlags.NonPublic)!.SetValue(null, 0);
    private static AutoConfig Config(string? baseUrl, bool? allow = null, BaseExporter<Activity>? exporter = null) => new(new AutoOptions {
        ApiKey = "synthetic-fi-key-0001", SecretKey = "synthetic-fi-secret-0001", BaseUrl = baseUrl, AllowInsecureHttp = allow, Exporter = exporter,
        ConfigFile = Path.Combine(WireFixtureTests.Repo, "csharp", "absent.toml") });

    private sealed class Sink : IDisposable
    {
        private readonly HttpListener _listener = new();
        public readonly int Port;
        public int Count; public string? FirstApiKey; public string? FirstSecretKey;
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
                    using (var drain = new MemoryStream()) await c.Request.InputStream.CopyToAsync(drain);
                    if (Interlocked.Increment(ref Count) == 1) { FirstApiKey = c.Request.Headers["X-Api-Key"]; FirstSecretKey = c.Request.Headers["X-Secret-Key"]; }
                    if (redirectTo != null) { c.Response.StatusCode = redirectStatus; c.Response.Headers["Location"] = redirectTo; } else c.Response.StatusCode = 200;
                    c.Response.Close();
                }
            });
        }
        public void Dispose() { _listener.Stop(); _listener.Close(); }
    }
    private sealed class Listener : IDisposable
    {
        private readonly TcpListener _tcp = new(IPAddress.Loopback, 0);
        public int Connections; public readonly List<string> FirstLines = new();
        private readonly List<TcpClient> _held = new();
        public int Port => ((IPEndPoint)_tcp.LocalEndpoint).Port;
        public Listener(bool answer = true)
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
                    // A silent collector keeps the connection open and never answers.
                    if (answer) client.Dispose(); else lock (FirstLines) _held.Add(client);
                }
            });
        }
        public void Dispose() { _tcp.Stop(); lock (FirstLines) foreach (var c in _held) c.Dispose(); }
    }

    /// <summary>One span through the route the agent builds, on the transport the agent selects (the native SDK or the compatibility encoder).</summary>
    private static string Send(AutoConfig config, bool compatibility)
    {
        var privacy = new AutoProcessor(config);
        var options = Agent.FiRouteOptions(config);
        var exporter = new TrackingOtlpExporter(options, privacy, new ExportCompletion(), compatibility);
        using var provider = Sdk.CreateTracerProviderBuilder().AddSource(TraceAIAuto.Source.Name).AddProcessor(privacy)
            .AddProcessor(new SimpleActivityExportProcessor(exporter)).Build();
        using (TraceAIAuto.Source.StartActivity("one", ActivityKind.Client, default(ActivityContext), new ActivityTagsCollection { ["traceai.capture.layer"] = "wire" })) { }
        return exporter.LastResult;
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void LiteralLoopbackPlaintextCarriesKeysWithNoOptIn(bool compatibility)
    {
        try
        {
            using var sink = new Sink();
            Send(Config($"http://127.0.0.1:{sink.Port}"), compatibility);
            Assert.Equal(1, sink.Count); Assert.Equal("synthetic-fi-key-0001", sink.FirstApiKey);
        }
        finally { Restore(); }
    }

    [Theory]
    [InlineData("http://api.futureagi.com:8080")]
    [InlineData("http://api.futureagi.com.:4318/")]
    [InlineData("http://EU.FutureAGI.com:8080")]
    public void APlaintextFutureAgiHostOnAnotherPortIsRefusedWithAndWithoutTheOptIn(string baseUrl)
    {
        try
        {
            Assert.Equal("https://api.futureagi.com/tracer/v1/traces", Agent.FiRouteOptions(Config("http://api.futureagi.com")).Endpoint.ToString());
            Assert.Equal("FI_PLAINTEXT_FI_HOST", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config(baseUrl))).Code);
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
            Assert.Equal("FI_PLAINTEXT_FI_HOST", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config(baseUrl))).Code);
            Assert.Equal("FI_PLAINTEXT_FI_HOST", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config(baseUrl, allow: true))).Code);
        }
        finally { Restore(); }
    }

    [Fact]
    public void ABaseUrlWithAnAtAfterTheHostPartIsRefusedByTheDecision()
    {
        try
        {
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
            Assert.Equal("FI_HOST_MISMATCH", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config("http://collector.example/x@api.futureagi.com", allow: true))).Code);
        }
        finally { Restore(); }
    }

    // The agent's configuration already rejects these spellings (a backslash, a percent-encoded backslash before an @, an empty host) as an
    // invalid collector URL, so no route is built; the decision's own codes for them are asserted in the core tests.
    [Theory]
    [InlineData("http://api.futureagi.com\\@collector.example")]
    [InlineData("http://collector.example%5C@api.futureagi.com")]
    [InlineData("http://localhost\\@collector.example:4318")]
    [InlineData("http:///api.futureagi.com")]
    public void AnUnreadableBaseUrlIsRejectedByTheConfigurationBeforeAnyRoute(string baseUrl)
    {
        try
        {
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
            var refused = Assert.Throws<CollectorAddressException>(() => Agent.FiRouteOptions(Config(baseUrl, allow: true)));
            Assert.DoesNotContain("collector.example", refused.Message);
        }
        finally { Restore(); }
    }

    [Fact]
    public void ASelfHostedPlaintextBaseUrlWorksWithOneWarningAndCanBeRefused()
    {
        try
        {
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
            Assert.Equal("FI_PLAINTEXT_NOT_ALLOWED", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config("http://collector.example:4318"))).Code);
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", null);
            var errors = new StringWriter(); Console.SetError(errors); ResetWarning();
            Agent.FiRouteOptions(Config("http://collector.example:4318"));
            Agent.FiRouteOptions(Config("http://other.example:4318"));
            var warnings = errors.ToString().Split('\n').Where(l => l.Contains("FI_ALLOW_INSECURE_HTTP")).ToArray();
            Assert.Single(warnings); Assert.Contains("http://collector.example:4318", warnings[0]); Assert.DoesNotContain("synthetic", errors.ToString());
        }
        finally { Restore(); }
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void ASelfHostedPlaintextRouteIsReachedThroughTheConfiguredProxy(bool compatibility)
    {
        try
        {
            using var proxy = new Listener();
            HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
            Send(Config("http://collector.invalid:4318", allow: true), compatibility);
            Assert.True(proxy.Connections >= 1);
            lock (proxy.FirstLines) Assert.Contains(proxy.FirstLines, l => l.StartsWith("POST http://collector.invalid:4318/"));
        }
        finally { Restore(); }
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void AnHttpsRouteKeepsTheNormalProxyBehaviour(bool compatibility)
    {
        try
        {
            using var proxy = new Listener();
            HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
            Send(Config("https://collector.example:4318"), compatibility);
            Assert.True(proxy.Connections >= 1);
            lock (proxy.FirstLines) Assert.Contains(proxy.FirstLines, l => l.StartsWith("CONNECT collector.example:4318"));
        }
        finally { Restore(); }
    }

    [Theory]
    [InlineData(false, false, 302, "127.0.0.1")]
    [InlineData(true, false, 302, "127.0.0.1")]
    [InlineData(false, true, 302, "127.0.0.1")]
    [InlineData(true, true, 302, "127.0.0.1")]
    [InlineData(false, false, 307, "localhost")]
    [InlineData(true, false, 307, "localhost")]
    [InlineData(false, true, 307, "localhost")]
    [InlineData(true, true, 307, "localhost")]
    [InlineData(false, false, 308, "localhost")]
    [InlineData(true, false, 308, "localhost")]
    [InlineData(false, true, 308, "localhost")]
    [InlineData(true, true, 308, "localhost")]
    public void ARedirectIsNotFollowedAndNothingGoesToItsTarget(bool compatibility, bool plaintextOptIn, int redirectStatus, string targetHost)
    {
        try
        {
            using var target = new Sink(hostPrefix: targetHost);
            using var first = new Sink(redirectTo: $"http://{targetHost}:{target.Port}/redirected", redirectStatus: redirectStatus);
            var outcome = Send(plaintextOptIn ? Config($"http://127.1:{first.Port}", allow: true) : Config($"http://127.0.0.1:{first.Port}"), compatibility);
            Assert.Equal("failed", outcome);
            Assert.Equal(1, first.Count);
            Assert.Equal("synthetic-fi-key-0001", first.FirstApiKey);
            Assert.Equal("synthetic-fi-secret-0001", first.FirstSecretKey);
            Assert.Equal(0, target.Count);
            Assert.Null(target.FirstApiKey);
            Assert.Null(target.FirstSecretKey);
        }
        finally { Restore(); }
    }

    [Theory]
    [InlineData(false, false)]
    [InlineData(true, false)]
    [InlineData(false, true)]
    [InlineData(true, true)]
    public void LiteralLoopbackPlaintextGoesDirectWhenAProxyIsConfigured(bool compatibility, bool optIn)
    {
        try
        {
            using var sink = new Sink(); using var proxy = new Listener();
            HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
            if (optIn) Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
            Send(Config($"http://127.0.0.1:{sink.Port}", allow: optIn ? true : null), compatibility);
            Assert.Equal(1, sink.Count); Assert.Equal(0, proxy.Connections);
        }
        finally { Restore(); }
    }

    [Theory]
    [InlineData("http://127.0.0.1:4318", false)]
    [InlineData("http://[::1]:4318", false)]
    [InlineData("http://localhost:4318", false)]
    [InlineData("http://127.0.0.1:4318", true)]
    [InlineData("http://[::1]:4318", true)]
    public void TheRouteClientForAnyPlaintextKeyCarryingTargetUsesNoProxy(string baseUrl, bool optIn)
    {
        try
        {
            var options = Agent.FiRouteOptions(Config(baseUrl, allow: optIn ? true : null));
            using var client = options.HttpClientFactory();
            // The handler behind the client: no proxy for a plaintext request that carries keys, and no redirect.
            var handler = Assert.IsType<SocketsHttpHandler>(typeof(HttpMessageInvoker).GetField("_handler", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(client));
            Assert.False(handler.UseProxy); Assert.False(handler.AllowAutoRedirect);
            Assert.Equal(2000, options.TimeoutMilliseconds);
            Assert.Equal(TimeSpan.FromMilliseconds(2000), client.Timeout);
        }
        finally { Restore(); }
    }

    [Fact]
    public void ACollectorThatNeverAnswersEndsTheNativeExportWithinTheConfiguredTimeout()
    {
        try
        {
            using var silent = new Listener(answer: false);
            var watch = Stopwatch.StartNew();
            Send(Config($"http://127.0.0.1:{silent.Port}"), compatibility: false);
            watch.Stop();
            Assert.True(silent.Connections >= 1, "the export reached the collector");
            Assert.True(watch.Elapsed < TimeSpan.FromSeconds(2 + 4), $"the export hung for {watch.Elapsed}");
        }
        finally { Restore(); }
    }

    [Fact]
    public void AnotherVendorsCredentialInTheAmbientHeadersDoesNotRefuseTheSuppliedExporter()
    {
        try
        {
            Environment.SetEnvironmentVariable("X_VENDOR_API_KEY", "vendor-key-synthetic-0002");
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", "x-vendor-team=vendor-key-synthetic-0002");
            using var agent = new Agent(Config(null, exporter: new NullExporter()));
            // A value the wire layer happened to observe on a request is not a Future AGI secret either.
            KnownSecrets.Register("wire-observed-synthetic-0009");
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", "x-vendor-team=wire-observed-synthetic-0009");
            using var second = new Agent(Config(null, exporter: new NullExporter()));
        }
        finally { Environment.SetEnvironmentVariable("X_VENDOR_API_KEY", null); Restore(); }
    }

    [Fact]
    public void AFutureAgiKeyValueInTheAmbientHeadersRefusesTheSuppliedExporter()
    {
        try
        {
            Environment.SetEnvironmentVariable("FI_SECRET_KEY", "synthetic-fi-secret-0001");
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", "x-trace-token=synthetic-fi-secret-0001");
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => new Agent(Config(null, exporter: new NullExporter()))).Code);
            Environment.SetEnvironmentVariable("FI_SECRET_KEY", null);
            // The same value supplied through the options, not the environment.
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => new Agent(Config(null, exporter: new NullExporter()))).Code);
        }
        finally { Restore(); }
    }

    private sealed class NullExporter : BaseExporter<Activity> { public override ExportResult Export(in Batch<Activity> batch) => ExportResult.Success; }

    [Theory]
    [InlineData("x-api-key=ambient-key-synthetic-0001")]
    [InlineData("X-Secret-Key=ambient-secret-synthetic-0001,authorization=Bearer%20x")]
    public void AnExporterTheCallerSuppliesIsRefusedWhenTheAmbientHeadersCarryAKeyHeader(string headers)
    {
        try
        {
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", headers);
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => new Agent(Config(null, exporter: new NullExporter()))).Code);
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", null);
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_TRACES_HEADERS", headers);
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => new Agent(Config(null, exporter: new NullExporter()))).Code);
        }
        finally { Restore(); }
    }

    [Fact]
    public void AKnownSecretInAnAmbientHeaderRefusesTheSuppliedExporterAndAnUnrelatedHeaderDoesNot()
    {
        try
        {
            TraceAIAuto.RegisterSecret("registered-secret-synthetic-0004");
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", "x-trace-token=registered-secret-synthetic-0004");
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => new Agent(Config(null, exporter: new NullExporter()))).Code);
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", "authorization=Bearer%20other-backend-token");
            using var agent = new Agent(Config(null, exporter: new NullExporter()));
        }
        finally { Restore(); }
    }

    [Fact]
    public void TheTracesUrlMayHoldTheFullAddressAndIsNamedWhenItIsRefused()
    {
        var traces = Environment.GetEnvironmentVariable("FI_TRACES_URL");
        try
        {
            Environment.SetEnvironmentVariable("FI_TRACES_URL", "http://127.0.0.1:4318/otel/v1/traces?tenant=a");
            Assert.Equal("http://127.0.0.1:4318/otel/tracer/v1/traces?tenant=a", Agent.FiRouteOptions(Config(null)).Endpoint.ToString());
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
            Environment.SetEnvironmentVariable("FI_TRACES_URL", "http://collector.example:4318/v1/traces");
            var refused = Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config(null)));
            Assert.StartsWith("FI_TRACES_URL: ", refused.Message); Assert.DoesNotContain("collector.example", refused.Message);
            Assert.DoesNotContain("FI_TRACES_URL", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config("http://collector.example:4318"))).Message);
        }
        finally { Environment.SetEnvironmentVariable("FI_TRACES_URL", traces); Restore(); }
    }

    [Fact]
    public void InitReportsARefusedRouteWithTheSettingToChangeAndNoValue()
    {
        try
        {
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
            var errors = new StringWriter(); Console.SetError(errors);
            TraceAIAuto.Init(o => { o.ApiKey = "synthetic-fi-key-0001"; o.SecretKey = "synthetic-fi-secret-0001"; o.BaseUrl = "http://collector.example:4318"; o.ConfigFile = Path.Combine(WireFixtureTests.Repo, "csharp", "absent.toml"); });
            var text = errors.ToString();
            Assert.Contains("FI_ALLOW_INSECURE_HTTP", text);
            Assert.DoesNotContain("synthetic", text); Assert.DoesNotContain("collector.example", text);
        }
        finally { Restore(); }
    }

    /// <summary>A raw loopback HTTP listener on one address family (HttpListener cannot take an IPv6 prefix): it counts requests and answers 200.</summary>
    private sealed class V6Sink : IDisposable
    {
        private readonly TcpListener _tcp;
        public readonly int Port; public int Count;
        public V6Sink(string host)
        {
            _tcp = new TcpListener(host.Contains(':') ? IPAddress.IPv6Loopback : IPAddress.Loopback, 0); _tcp.Start(); Port = ((IPEndPoint)_tcp.LocalEndpoint).Port;
            _ = Task.Run(async () =>
            {
                while (true)
                {
                    TcpClient client;
                    try { client = await _tcp.AcceptTcpClientAsync(); } catch { return; }
                    try
                    {
                        var stream = client.GetStream(); var buffer = new byte[4096]; var n = await stream.ReadAsync(buffer);
                        if (n > 0) Interlocked.Increment(ref Count);
                        await stream.WriteAsync(Encoding.ASCII.GetBytes("HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"));
                    }
                    catch { }
                    client.Dispose();
                }
            });
        }
        public void Dispose() => _tcp.Stop();
    }

    [Theory]
    [InlineData("localhost", false)]
    [InlineData("localhost", true)]
    [InlineData("::1", false)]
    [InlineData("::1", true)]
    public void AnAgentRouteToALoopbackNameNeverGoesThroughAConfiguredProxy(string host, bool compatibility)
    {
        try
        {
            if (host == "::1" && !Socket.OSSupportsIPv6) return;
            using var proxy = new Listener();
            using var target = new V6Sink(host == "localhost" ? "127.0.0.1" : host);
            HttpClient.DefaultProxy = new WebProxy($"http://127.0.0.1:{proxy.Port}", BypassOnLocal: false);
            Send(Config($"http://{(host.Contains(':') ? "[" + host + "]" : host)}:{target.Port}"), compatibility);
            Assert.Equal(0, proxy.Connections);
            Assert.True(target.Count >= 1, "the request reached the target directly");
        }
        finally { Restore(); }
    }

    [Theory]
    [InlineData("OTEL_EXPORTER_OTLP_HEADERS", "x-api-key=ambient-key-synthetic-0001")]
    [InlineData("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "X-Secret-Key=ambient-secret-synthetic-0001")]
    [InlineData("OTEL_EXPORTER_OTLP_HEADERS", "x%2Dapi%2Dkey=ambient-key-synthetic-0001")]
    [InlineData("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "x-trace%3Dsynthetic%2Dfi%2Dkey%2D0001")]
    [InlineData("OTEL_EXPORTER_OTLP_HEADERS", "x-trace=synthetic-fi-secret-0001")]
    public void TheAgentsOwnFutureAgiRouteIsRefusedWhenTheAmbientHeadersCarryAKey(string variable, string headers)
    {
        try
        {
            Environment.SetEnvironmentVariable(variable, headers);
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config("https://collector.example:4318"))).Code);
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => new Agent(Config(null))).Code);
            Environment.SetEnvironmentVariable(variable, "authorization=Bearer%20other-backend-token");
            using var agent = new Agent(Config(null));
        }
        finally { Restore(); }
    }

    [Fact]
    public void ARegisteredSecretInTheAmbientHeadersRefusesTheAgentsOwnRouteAndInitContinuesWithoutTracing()
    {
        try
        {
            TraceAIAuto.RegisterSecret("registered-secret-synthetic-0004");
            Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_HEADERS", "x-trace=registered-secret-synthetic-0004");
            Assert.Equal("FI_AMBIENT_KEY_HEADERS", Assert.Throws<FiKeyRefusedException>(() => Agent.FiRouteOptions(Config("https://collector.example:4318"))).Code);
            var errors = new StringWriter(); Console.SetError(errors);
            TraceAIAuto.Init(o => { o.ApiKey = "synthetic-fi-key-0001"; o.SecretKey = "synthetic-fi-secret-0001"; o.ConfigFile = Path.Combine(WireFixtureTests.Repo, "csharp", "absent.toml"); });
            Assert.Contains("OTEL_EXPORTER_OTLP_HEADERS", errors.ToString());
            Assert.DoesNotContain("registered-secret", errors.ToString()); Assert.DoesNotContain("synthetic", errors.ToString());
        }
        finally { Restore(); }
    }
}
