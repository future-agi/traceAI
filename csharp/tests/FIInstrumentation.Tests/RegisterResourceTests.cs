using System.Net;
using System.Net.Sockets;
using System.Text;
using FIInstrumentation.Types;

namespace FIInstrumentation.Tests;

/// <summary>What Register puts on the resource, read from the bytes a loopback collector receives.</summary>
[Collection("Sampler environment")]
public class RegisterResourceTests : IDisposable
{
    public RegisterResourceTests() => TraceAI.Shutdown();

    public void Dispose() => TraceAI.Shutdown();

    private static async Task<string> Export(Action<RegisterOptions> configure)
    {
        using var probe = new TcpListener(IPAddress.Loopback, 0);
        probe.Start();
        var port = ((IPEndPoint)probe.LocalEndpoint).Port;
        probe.Stop();
        using var listener = new HttpListener();
        listener.Prefixes.Add($"http://127.0.0.1:{port}/");
        listener.Start();
        var received = Task.Run(async () =>
        {
            var context = await listener.GetContextAsync();
            using var body = new MemoryStream();
            await context.Request.InputStream.CopyToAsync(body);
            context.Response.StatusCode = 200;
            context.Response.Close();
            return Encoding.UTF8.GetString(body.ToArray());
        });
        var tracer = TraceAI.Register(options =>
        {
            options.ProjectName = "resource-test";
            options.Endpoint = $"http://127.0.0.1:{port}";
            options.ApiKey = "test-api-key";
            options.SecretKey = "test-secret-key";
            options.Verbose = false;
            configure(options);
        });
        tracer.Chain("span", _ => { });
        TraceAI.Shutdown();
        return await received.WaitAsync(TimeSpan.FromSeconds(20));
    }

    [Fact]
    public async Task Register_SendsEvalTagsAndMetadata()
    {
        var body = await Export(options =>
        {
            options.ProjectVersionName = "v1";
            options.EvalTags = new()
            {
                new EvalTag(EvalSpanKind.Llm, EvalName.Toxicity)
                {
                    CustomEvalName = "my_toxicity",
                    Model = ModelChoices.TuringLarge,
                    Mapping = new() { ["output"] = "output.value" },
                },
            };
            options.Metadata = new() { ["team"] = "search", ["attempt"] = 2 };
        });

        Assert.Contains("eval_tags", body);
        Assert.Contains("[{\"type\":\"OBSERVATION_SPAN_TYPE\",\"value\":\"LLM\",\"eval_name\":\"toxicity\",\"model\":\"turing_large\","
            + "\"custom_eval_name\":\"my_toxicity\",\"mapping\":{\"output\":\"output.value\"}}]", body);
        Assert.Contains("{\"team\":\"search\",\"attempt\":2}", body);
    }

    [Fact]
    public async Task Register_NamesEveryEvalTagAndSendsEachNameOnce()
    {
        var body = await Export(options => options.EvalTags = new()
        {
            new EvalTag(EvalSpanKind.Llm, EvalName.Toxicity),
            null!,
            new EvalTag(EvalSpanKind.Llm, EvalName.Tone),
            new EvalTag(EvalSpanKind.Agent, EvalName.Tone),
        });

        Assert.Contains("[{\"type\":\"OBSERVATION_SPAN_TYPE\",\"value\":\"LLM\",\"eval_name\":\"toxicity\",\"custom_eval_name\":\"toxicity\"},"
            + "{\"type\":\"OBSERVATION_SPAN_TYPE\",\"value\":\"LLM\",\"eval_name\":\"tone\",\"custom_eval_name\":\"tone\"}]", body);
    }

    [Fact]
    public async Task Register_LeavesOutWhatCannotBeSentAndKeepsWorking()
    {
        var cycle = new Dictionary<string, object>();
        cycle["self"] = cycle;
        var body = await Export(options =>
        {
            options.ProjectType = ProjectType.Observe;
            options.EvalTags = new() { new EvalTag(EvalSpanKind.Llm, EvalName.Toxicity) };
            options.Metadata = new() { ["owner"] = cycle };
        });

        Assert.Contains("resource-test", body);
        Assert.DoesNotContain("eval_tags", body);
        Assert.DoesNotContain("metadata", body);
    }

    [Fact]
    public async Task Register_WithoutEvalTagsOrMetadata_SendsNeither()
    {
        var body = await Export(options => options.EvalTags = new());

        Assert.Contains("resource-test", body);
        Assert.DoesNotContain("eval_tags", body);
        Assert.DoesNotContain("metadata", body);
    }
}
