using FIInstrumentation.Types;

namespace FIInstrumentation.Tests;

/// <summary>Which address the environment names for HTTP and for gRPC. Nothing here leaves the machine.</summary>
public class CollectorAddressTests : IDisposable
{
    private static readonly string[] Names = ["FI_TRACES_URL", "FI_BASE_URL", "FI_GRPC_URL", "FI_API_KEY", "FI_SECRET_KEY"];
    private readonly string?[] _env = Names.Select(Environment.GetEnvironmentVariable).ToArray();
    private readonly TextWriter _error = Console.Error;
    private readonly TextWriter _out = Console.Out;

    public CollectorAddressTests()
    {
        TraceAI.Shutdown();
        foreach (var name in Names) Environment.SetEnvironmentVariable(name, null);
    }

    public void Dispose()
    {
        TraceAI.Shutdown();
        for (var i = 0; i < Names.Length; i++) Environment.SetEnvironmentVariable(Names[i], _env[i]);
        Console.SetError(_error);
        Console.SetOut(_out);
    }

    [Theory]
    [InlineData(null, null, "https://api.futureagi.com")]
    [InlineData(null, "http://localhost:8000", "http://localhost:8000")]
    [InlineData("http://localhost:8100", null, "http://localhost:8100")]
    [InlineData(" http://localhost:8100/ ", "http://localhost:8000", "http://localhost:8100")]
    [InlineData("http://localhost:8100/tracer/v1/traces", "http://localhost:8000", "http://localhost:8100")]
    [InlineData("http://localhost:8100/tracer/v1/traces/", null, "http://localhost:8100")]
    [InlineData("https://host/collector", null, "https://host/collector")]
    [InlineData("  ", "http://localhost:8000", "http://localhost:8000")]
    [InlineData("http://localhost:8100/v1/traces", "http://localhost:8000", "http://localhost:8100")]
    [InlineData("http://localhost:8100/v1/traces/", null, "http://localhost:8100")]
    [InlineData("http://localhost:8100/otel/v1/traces", null, "http://localhost:8100/otel")]
    [InlineData("http://localhost:8100/otel/tracer/v1/traces/", null, "http://localhost:8100/otel")]
    [InlineData("http://localhost:8100/v1/tracesx", null, "http://localhost:8100/v1/tracesx")]
    [InlineData("http://localhost:8100/v1/traces?tenant=a/b", null, "http://localhost:8100?tenant=a/b")]
    [InlineData("http://tracer/v1/traces", null, "http://tracer")]
    [InlineData("http://v1/traces", null, "http://v1/traces")]
    // An address with a traces path in FI_BASE_URL is used as it is written.
    [InlineData(null, "http://localhost:8000/v1/traces", "http://localhost:8000/v1/traces")]
    public void TheTracesUrlNamesTheHttpCollector(string? traces, string? baseUrl, string expected)
    {
        Environment.SetEnvironmentVariable("FI_TRACES_URL", traces);
        Environment.SetEnvironmentVariable("FI_BASE_URL", baseUrl);
        Assert.Equal(expected, Settings.GetCollectorEndpoint());
        Assert.Equal(expected, Settings.FindCollectorEndpoint());
    }

    [Theory]
    [InlineData(null, " ", null, null, null)]
    [InlineData(" ", " ", null, null, null)]
    [InlineData("http://localhost:8100", " ", null, "http://localhost:8100", null)]
    [InlineData("https://api.futureagi.com", " ", null, "https://api.futureagi.com", "https://grpc.futureagi.com")]
    [InlineData(null, " ", "http://localhost:4317", null, "http://localhost:4317")]
    [InlineData(" ", null, null, "https://api.futureagi.com", "https://grpc.futureagi.com")]
    [InlineData(null, null, " ", "https://api.futureagi.com", null)]
    [InlineData(null, "http://localhost:8000", " ", "http://localhost:8000", null)]
    public void ABlankVariableNamesNoCollector(string? traces, string? baseUrl, string? grpc, string? http, string? expectedGrpc)
    {
        Environment.SetEnvironmentVariable("FI_TRACES_URL", traces);
        Environment.SetEnvironmentVariable("FI_BASE_URL", baseUrl);
        Environment.SetEnvironmentVariable("FI_GRPC_URL", grpc);
        Assert.Equal(http, Settings.FindCollectorEndpoint());
        Assert.Equal(expectedGrpc, Settings.FindGrpcEndpoint());
    }

    [Theory]
    [InlineData("FI_BASE_URL", Transport.Http)]
    [InlineData("FI_GRPC_URL", Transport.Grpc)]
    public void ABlankVariableSendsNothingAndSaysSoOnce(string variable, Transport transport)
    {
        Environment.SetEnvironmentVariable(variable, " ");
        var error = new StringWriter();
        var output = new StringWriter();
        Console.SetError(error);
        Console.SetOut(output);

        var ran = 0;
        for (var i = 0; i < 2; i++)
        {
            Register(null, transport).Trace("one", FISpanKind.Chain, _ => { ran++; });
            TraceAI.Shutdown();
        }

        Assert.Equal(2, ran);
        var line = Assert.Single(error.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries));
        Assert.Equal($"[traceAI] {variable} is set but empty, so no traces are sent. Give it the address of your Future AGI server, "
            + "or remove it to send to the Future AGI cloud.", line.Trim());
        Assert.DoesNotContain("futureagi.com", output.ToString());
        Assert.Contains("-> no export", output.ToString());
    }

    [Theory]
    [InlineData("http://localhost:8100", "http://localhost:8100/tracer/v1/traces")]
    [InlineData("http://localhost:8100/", "http://localhost:8100/tracer/v1/traces")]
    [InlineData("http://localhost:8100/otel?tenant=a/b", "http://localhost:8100/otel/tracer/v1/traces?tenant=a/b")]
    [InlineData("http://localhost:8100/?tenant=a#top", "http://localhost:8100/tracer/v1/traces?tenant=a")]
    public void TheTracesPathGoesInFrontOfAQuery(string baseUrl, string expected) => Assert.Equal(expected, Settings.TracesAddress(baseUrl));

    [Theory]
    [InlineData(null, null, null, "https://grpc.futureagi.com")]
    [InlineData(null, "https://api.futureagi.com", null, "https://grpc.futureagi.com")]
    [InlineData(null, "https://API.futureagi.com/", null, "https://grpc.futureagi.com")]
    [InlineData(null, "https://api-eu.futureagi.com", null, null)]
    [InlineData(null, "http://localhost:8000", null, null)]
    [InlineData("http://localhost:8100", null, null, null)]
    [InlineData("http://localhost:8100", "https://api.futureagi.com", null, null)]
    [InlineData("https://api.futureagi.com", "http://localhost:8000", null, null)]
    [InlineData(null, "api.futureagi.com.", null, "https://grpc.futureagi.com")]
    [InlineData(null, "api.futureagi.com:443/x", null, "https://grpc.futureagi.com")]
    [InlineData(null, "localhost:8000", null, null)]
    [InlineData(null, "http://", null, null)]
    [InlineData(null, "http://localhost:8000", "http://localhost:4317", "http://localhost:4317")]
    public void TheCloudGrpcAddressIsUsedOnlyWhenNoOtherHostIsNamed(string? traces, string? baseUrl, string? grpc, string? expected)
    {
        Environment.SetEnvironmentVariable("FI_TRACES_URL", traces);
        Environment.SetEnvironmentVariable("FI_BASE_URL", baseUrl);
        Environment.SetEnvironmentVariable("FI_GRPC_URL", grpc);
        Assert.Equal(expected, Settings.FindGrpcEndpoint());
    }

    [Fact]
    public void RegisterStartsWithOneWarningAndNoGrpcExportWhenOnlyAnotherBaseUrlIsNamed()
    {
        Environment.SetEnvironmentVariable("FI_BASE_URL", "http://Collector.invalid:1");
        var error = new StringWriter();
        var output = new StringWriter();
        Console.SetError(error);
        Console.SetOut(output);

        var ran = 0;
        for (var i = 0; i < 2; i++)
        {
            Register(null).Trace("one", FISpanKind.Chain, _ => { ran++; });
            TraceAI.Shutdown();
        }

        Assert.Equal(2, ran);
        var line = Assert.Single(error.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries));
        Assert.Equal("[traceAI] gRPC export is off: FI_BASE_URL or FI_TRACES_URL names another host (collector.invalid) and FI_GRPC_URL is not set. "
            + "No spans are sent over gRPC. Set FI_GRPC_URL to the gRPC address of your Future AGI server, or use HTTP export, which works without it.", line.Trim());
        Assert.DoesNotContain("grpc.futureagi.com", output.ToString());
    }

    [Fact]
    public void AnEndpointInCodeIsUsedForGrpc()
    {
        Environment.SetEnvironmentVariable("FI_BASE_URL", "http://localhost:1");
        var error = new StringWriter();
        var output = new StringWriter();
        Console.SetError(error);
        Console.SetOut(output);
        Register("http://127.0.0.1:4317");

        Assert.Empty(error.ToString());
        Assert.Contains("-> http://127.0.0.1:4317", output.ToString());
    }

    [Theory]
    [InlineData("collector:4318", null, null, "FI_TRACES_URL: ")]
    [InlineData("not an address", "http://localhost:8000", null, "FI_TRACES_URL: ")]
    [InlineData("ftp://collector", null, null, "FI_TRACES_URL: ")]
    [InlineData(null, "collector:4318", null, "FI_BASE_URL: ")]
    [InlineData("http://localhost:8100", null, "collector:4318", "")]
    public void ARefusedAddressIsNamedByItsVariable(string? traces, string? baseUrl, string? endpoint, string named)
    {
        Environment.SetEnvironmentVariable("FI_TRACES_URL", traces);
        Environment.SetEnvironmentVariable("FI_BASE_URL", baseUrl);

        var refused = Assert.Throws<FiKeyRefusedException>(() => Register(endpoint, Transport.Http));

        Assert.Equal("FI_TARGET_UNREADABLE", refused.Code);
        Assert.StartsWith(named + "The endpoint is not an http or https URL", refused.Message);
        Assert.DoesNotContain(traces ?? baseUrl!, refused.Message);
    }

    [Fact]
    public void ARefusedGrpcAddressIsNamedByItsVariable()
    {
        Environment.SetEnvironmentVariable("FI_GRPC_URL", "collector:4317");

        var refused = Assert.Throws<FiKeyRefusedException>(() => Register(null));

        Assert.StartsWith("FI_GRPC_URL: The endpoint is not an http or https URL", refused.Message);
        Assert.DoesNotContain("collector:4317", refused.Message);
    }

    [Theory]
    [InlineData("collector:4318", null, "FI_TRACES_URL: ")]
    [InlineData("not an address", "http://localhost:8000", "FI_TRACES_URL: ")]
    [InlineData(null, "collector:4318", "FI_BASE_URL: ")]
    public void RegisterFromEnvironmentNamesTheVariableOfARefusedAddress(string? traces, string? baseUrl, string named)
    {
        SetEnvironment(traces, baseUrl);

        var refused = Assert.Throws<FiKeyRefusedException>(() => TraceAI.RegisterFromEnvironment());

        Assert.Equal("FI_TARGET_UNREADABLE", refused.Code);
        Assert.StartsWith(named + "The endpoint is not an http or https URL", refused.Message);
        Assert.DoesNotContain(traces ?? baseUrl!, refused.Message);
    }

    [Theory]
    [InlineData(null, null, "https://api.futureagi.com")]
    [InlineData(null, "http://localhost:8000", "http://localhost:8000")]
    [InlineData("http://localhost:8100/tracer/v1/traces", "http://localhost:8000", "http://localhost:8100")]
    public void RegisterFromEnvironmentUsesTheAddressInTheEnvironment(string? traces, string? baseUrl, string expected)
    {
        SetEnvironment(traces, baseUrl);
        var output = new StringWriter();
        Console.SetOut(output);

        TraceAI.RegisterFromEnvironment();

        Assert.EndsWith("-> " + expected, output.ToString().Trim());
    }

    private static void SetEnvironment(string? traces, string? baseUrl)
    {
        Environment.SetEnvironmentVariable("FI_TRACES_URL", traces);
        Environment.SetEnvironmentVariable("FI_BASE_URL", baseUrl);
        Environment.SetEnvironmentVariable("FI_API_KEY", "synthetic-fi-key-0001");
        Environment.SetEnvironmentVariable("FI_SECRET_KEY", "synthetic-fi-secret-0001");
    }

    private static FITracer Register(string? endpoint,Transport transport = Transport.Grpc) => TraceAI.Register(options =>
    {
        options.ProjectName = "collector-address";
        options.Transport = transport;
        options.Endpoint = endpoint;
        options.ApiKey = "synthetic-fi-key-0001";
        options.SecretKey = "synthetic-fi-secret-0001";
        options.SetGlobalTracerProvider = false;
    });
}
