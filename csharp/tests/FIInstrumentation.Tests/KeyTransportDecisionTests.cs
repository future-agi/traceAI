namespace FIInstrumentation.Tests;

/// <summary>The one decision (FiKeyTransport.Decide) and its handler, without any network.</summary>
public class KeyTransportDecisionTests : IDisposable
{
    private static readonly string[] Names = { "FI_ALLOW_INSECURE_HTTP", "FI_API_KEY", "FI_SECRET_KEY" };
    private readonly string?[] _env = Names.Select(Environment.GetEnvironmentVariable).ToArray();
    public KeyTransportDecisionTests() { foreach (var n in Names) Environment.SetEnvironmentVariable(n, null); }
    public void Dispose() { for (var i = 0; i < Names.Length; i++) Environment.SetEnvironmentVariable(Names[i], _env[i]); }

    [Theory]
    [InlineData("https://api.futureagi.com", false, true, false, "https://api.futureagi.com")]
    [InlineData("http://127.0.0.1:4318", false, false, false, "http://127.0.0.1:4318")]
    [InlineData("http://localhost:4318", false, false, false, "http://localhost:4318")]
    [InlineData("http://[::1]:4318", false, false, false, "http://[::1]:4318")]
    public void TheDecisionForAllowedTargets(string target, bool grpc, bool tls, bool optIn, string expectedEndpoint)
    {
        var decision = FiKeyTransport.Decide(target, grpc, keys: true);
        Assert.Equal(tls, decision.Tls);
        Assert.Equal(optIn, decision.PlaintextOptIn);
        Assert.StartsWith(expectedEndpoint, decision.Endpoint, StringComparison.OrdinalIgnoreCase);
    }

    [Theory]
    [InlineData("http://grpc.futureagi.com:4317")]
    [InlineData("http://grpc.futureagi.com.:4317")]
    public void AGrpcFutureAgiHostAlwaysUsesTls(string target)
    {
        var decision = FiKeyTransport.Decide(target, grpc: true, keys: true, allowInsecureHttp: true);
        Assert.True(decision.Tls);
        Assert.StartsWith("https://", decision.Endpoint);
        Assert.False(decision.PlaintextOptIn);
    }

    [Theory]
    [InlineData("127.1")]
    [InlineData("0x7f.0.0.1")]
    [InlineData("2130706433")]
    [InlineData("127.0.0.1.")]
    public void OnlyTheLiteralLoopbackSpellingsAreLoopback(string host)
    {
        Assert.True(FiKeyTransport.Decide($"http://{host}:4318", grpc: false, keys: true).PlaintextOptIn);
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
        Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide($"http://{host}:4318", grpc: false, keys: true));
    }

    [Theory]
    [InlineData("http://api.futureagi.com/tracer/v1/traces")]
    [InlineData("http://api.futureagi.com:80/tracer/v1/traces")]
    [InlineData("http://API.FutureAGI.com/tracer/v1/traces")]
    public void AnHttpAddressOfAFutureAgiHostIsUsedAsHttps(string target)
    {
        foreach (var setting in new[] { null, "0", "1" })
        {
            Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", setting);
            var decision = FiKeyTransport.Decide(target, grpc: false, keys: true);
            Assert.True(decision.Tls);
            Assert.Equal("https://api.futureagi.com/tracer/v1/traces", decision.Endpoint);
        }
        Assert.Equal("FI_PLAINTEXT_FI_HOST", Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide("http://api.futureagi.com:8080", false, true, allowInsecureHttp: true)).Code);
    }

    [Theory]
    [InlineData("http://collector.example:4318")]
    [InlineData("http://otel_collector:4318")]
    [InlineData("http://user:pass@collector.example:4318")]
    [InlineData("http://10.0.0.5:4318")]
    public void ASelfHostedPlaintextTargetIsAllowedWithOneWarning(string target)
    {
        var errors = Captured(() => { FiKeyTransport.Decide(target, false, true); Assert.True(FiKeyTransport.Decide(target, false, true).PlaintextOptIn); });
        Assert.Single(errors.Split('\n', StringSplitOptions.RemoveEmptyEntries));
        Assert.Contains("without encryption", errors);
        Assert.Contains("a later version may refuse", errors);
        Assert.DoesNotContain("pass", errors);
    }

    [Fact]
    public void TheSettingOrTheOptionLeavesTheWarningOut()
    {
        Assert.Empty(Captured(() => FiKeyTransport.Decide("http://collector.example:4318", false, true, allowInsecureHttp: true)));
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "1");
        Assert.Empty(Captured(() => FiKeyTransport.Decide("http://collector.example:4318", false, true)));
    }

    private static string Captured(Action run)
    {
        var field = typeof(FiKeyTransport).GetField("s_warned", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!;
        var saved = Console.Error; var errors = new StringWriter(); Console.SetError(errors); field.SetValue(null, 0);
        try { run(); return errors.ToString(); }
        finally { Console.SetError(saved); field.SetValue(null, 0); }
    }

    [Theory]
    [InlineData("http://api.futureagi.com\\@collector.example", "FI_HOST_MISMATCH")]
    [InlineData("http://collector.example%5C@api.futureagi.com", "FI_HOST_MISMATCH")]
    [InlineData("http://collector.example/x@api.futureagi.com", "FI_HOST_MISMATCH")]
    [InlineData("http://localhost\\@collector.example:4318", "FI_HOST_MISMATCH")]
    [InlineData("https://api.futureagi.com\\@collector.example", "FI_HOST_MISMATCH")]
    [InlineData("http:///api.futureagi.com", "FI_EMPTY_AUTHORITY")]
    [InlineData("https:///api.futureagi.com/", "FI_EMPTY_AUTHORITY")]
    [InlineData("https://\\api.futureagi.com/", "FI_EMPTY_AUTHORITY")]
    public void AnAmbiguousTargetIsRefusedWithItsOwnCode(string target, string code)
    {
        foreach (var optIn in new[] { false, true })
            Assert.Equal(code, Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide(target, false, true, allowInsecureHttp: optIn)).Code);
    }

    [Fact]
    public void NoKeysNoDecision()
    {
        var decision = FiKeyTransport.Decide("http://collector.example:4318", grpc: false, keys: false);
        Assert.False(decision.Keys);
    }

    [Fact]
    public void TheRefusalsNameNoValue()
    {
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
        foreach (var target in new[] { "http://api.futureagi.com:8080", "http://collector.example:4318", "http:///x", "http://api.futureagi.com\\@collector.example" })
        {
            var error = Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide(target, grpc: false, keys: true));
            Assert.DoesNotContain("futureagi", error.Message);
            Assert.DoesNotContain("collector.example", error.Message);
            Assert.Matches("^FI_", error.Code);
        }
    }

    [Fact]
    public void AKeyCarryingClientNeverFollowsRedirectsAndKeepsTheNormalProxyBehaviour()
    {
        var https = FiKeyTransport.Decide("https://collector.example:4318", false, true);
        var http = FiKeyTransport.Decide("http://collector.example:4318", false, true, allowInsecureHttp: true);
        var tls = FiKeyTransport.CreateHandler(https); var plain = FiKeyTransport.CreateHandler(http);
        Assert.False(tls.AllowAutoRedirect); Assert.False(plain.AllowAutoRedirect);
        Assert.True(tls.UseProxy);
        Assert.True(plain.UseProxy);
    }

    [Theory]
    [InlineData("http://127.0.0.1:4318")]
    [InlineData("http://localhost:4318")]
    [InlineData("http://[::1]:4318")]
    public void ALoopbackClientUsesNoProxy(string target)
    {
        foreach (var option in new[] { false, true })
        {
            var decision = FiKeyTransport.Decide(target, false, true, allowInsecureHttp: option);
            Assert.False(decision.Tls);
            Assert.False(FiKeyTransport.CreateHandler(decision).UseProxy);
            Assert.False(FiKeyTransport.CreateHandler(decision).AllowAutoRedirect);
        }
    }

    [Fact]
    public void AClientForARequestWithNoKeysIsNotChangedByTheProxyRule()
    {
        Assert.True(FiKeyTransport.CreateHandler(FiKeyTransport.Decide("http://collector.example:4318", false, false)).UseProxy);
    }

    [Theory]
    [InlineData(1500)]
    [InlineData(2000)]
    [InlineData(10000)]
    public void TheClientFactoryKeepsTheExporterTimeout(int milliseconds)
    {
        var decision = FiKeyTransport.Decide("https://collector.example:4318", false, true);
        using var client = FiKeyTransport.HttpClientFactory(decision, milliseconds)();
        Assert.Equal(TimeSpan.FromMilliseconds(milliseconds), client.Timeout);
    }

    [Theory]
    [InlineData("https://\u0430pi.futureagi.com/tracer/v1/traces")]
    [InlineData("https://api.futureagi.com\u0430/")]
    [InlineData("https://\uFF41pi.futureagi.com/tracer/v1/traces")]
    [InlineData("https://api\u3002futureagi\u3002com/tracer/v1/traces")]
    [InlineData("https://api\uFF0Efutureagi.com/")]
    [InlineData("https://collector\u3002example:4318/")]
    [InlineData("https://m\u00FCnchen.example/")]
    public void ATargetWhoseHostAndIdnHostDiffersIsRefusedWithoutNamingIt(string target)
    {
        var refused = Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide(target, false, true));
        Assert.Equal("FI_HOST_MISMATCH", refused.Code);
        Assert.DoesNotContain("futureagi", refused.Message); Assert.DoesNotContain("example", refused.Message);
        Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide(target, true, true, allowInsecureHttp: true));
        // With no keys on the request nothing is decided.
        Assert.False(FiKeyTransport.Decide(target, false, false).Keys);
    }

    [Theory]
    [InlineData("https://api.futureagi.com/tracer/v1/traces")]
    [InlineData("https://API.FutureAGI.com./x")]
    [InlineData("https://collector.example:4318/")]
    [InlineData("https://xn--mnchen-3ya.example/")]
    public void PlainAsciiHostsAreDecidedAsBefore(string target) => Assert.True(FiKeyTransport.Decide(target, false, true).Tls);

    [Theory]
    [InlineData("http://[fe80::1%25eth0]:4318")]
    [InlineData("http://[::1%25lo]:4318")]
    public void AZoneLiteralIsNotLoopbackAndCanBeRefused(string target)
    {
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
        Assert.Equal("FI_PLAINTEXT_NOT_ALLOWED", Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide(target, false, true)).Code);
    }

    [Theory]
    [InlineData("http://[fe80::1%25eth0]:4318")]
    [InlineData("http://[::1%25lo]:4318")]
    public void AZoneLiteralIsAPlaintextNonLoopbackTargetWithOneWarning(string target)
    {
        FiKeyDecision? decision = null;
        var errors = Captured(() => { decision = FiKeyTransport.Decide(target, false, true); FiKeyTransport.Decide(target, false, true); });
        Assert.True(decision!.Keys); Assert.False(decision.Tls); Assert.True(decision.PlaintextOptIn);
        Assert.Single(errors.Split('\n').Where(l => l.Contains("without encryption")));
    }

    [Fact]
    public void TheWarningAndTheRefusalNameTheSettingsTheCodeReads()
    {
        var text = Captured(() => FiKeyTransport.Decide("http://collector.example:4318", false, true));
        Assert.Contains("AllowInsecureHttp", text); Assert.Contains("FI_ALLOW_INSECURE_HTTP=1", text);
        Environment.SetEnvironmentVariable("FI_ALLOW_INSECURE_HTTP", "0");
        var refusal = Assert.Throws<FiKeyRefusedException>(() => FiKeyTransport.Decide("http://collector.example:4318", false, true)).Message;
        Assert.Contains("RegisterOptions.AllowInsecureHttp", refusal); Assert.Contains("AutoOptions.AllowInsecureHttp", refusal); Assert.Contains("FI_ALLOW_INSECURE_HTTP", refusal);
    }
}
