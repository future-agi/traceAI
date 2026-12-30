using FIInstrumentation.Types;

namespace FIInstrumentation.Tests;

/// <summary>Which address the environment names for HTTP and for gRPC. Nothing here leaves the machine.</summary>
public class CollectorAddressTests : IDisposable
{
    private static readonly string[] Names = ["FI_TRACES_URL", "FI_BASE_URL", "FI_GRPC_URL"];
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
    public void TheTracesUrlNamesTheHttpCollector(string? traces, string? baseUrl, string expected)
    {
        Environment.SetEnvironmentVariable("FI_TRACES_URL", traces);
        Environment.SetEnvironmentVariable("FI_BASE_URL", baseUrl);
        Assert.Equal(expected, Settings.GetCollectorEndpoint());
    }

    [Theory]
    [InlineData(null, null, null, "https://grpc.futureagi.com")]
    [InlineData(null, "https://api.futureagi.com", null, "https://grpc.futureagi.com")]
    [InlineData(null, "https://API.futureagi.com/", null, "https://grpc.futureagi.com")]
    [InlineData(null, "https://eu.api.futureagi.com", null, null)]
    [InlineData(null, "http://localhost:8000", null, null)]
    [InlineData("http://localhost:8100", null, null, null)]
    [InlineData("http://localhost:8100", "https://api.futureagi.com", null, null)]
    [InlineData(null, "localhost:8000", null, null)]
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
        Environment.SetEnvironmentVariable("FI_BASE_URL", "http://localhost:1");
        var error = new StringWriter();
        var output = new StringWriter();
        Console.SetError(error);
        Console.SetOut(output);

        var ran = false;
        Register(null).Trace("one", FISpanKind.Chain, _ => { ran = true; });
        TraceAI.Shutdown();

        Assert.True(ran);
        var line = Assert.Single(error.ToString().Split('\n', StringSplitOptions.RemoveEmptyEntries));
        Assert.Contains("FI_GRPC_URL", line);
        Assert.Contains("HTTP", line);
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

    private static FITracer Register(string? endpoint) => TraceAI.Register(options =>
    {
        options.ProjectName = "collector-address";
        options.Transport = Transport.Grpc;
        options.Endpoint = endpoint;
        options.ApiKey = "synthetic-fi-key-0001";
        options.SecretKey = "synthetic-fi-secret-0001";
        options.SetGlobalTracerProvider = false;
    });
}
