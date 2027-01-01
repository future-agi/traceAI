using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using FIInstrumentation;
using FIInstrumentation.Context;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;
using TraceAI.AutoInstrumentation.Wire;
using Xunit;

namespace TraceAI.AutoInstrumentation.Tests;

public class LateProcessorAndExporterOwnershipTests
{
    private const string Url="https://api.openai.com/v1/chat/completions";
    private static AutoOptions Options(BaseExporter<Activity>? exporter=null) => new() { ApiKey="explicit-api-key",SecretKey="explicit-secret-key",Exporter=exporter };
    [Theory]
    [InlineData(10)] [InlineData(64)] [InlineData(65)] [InlineData(70)] [InlineData(1024)]
    public void DeepSerializedOutputFailsClosedForCredentialsAndMedia(int depth)
    {
        string payload=new('A',512);
        string content="{\"api_key\":\"DEEP_PRIVATE_KEY\",\"data\":\""+payload+"\"}";
        for(int i=0;i<depth;i++) content="{\"nested\":"+content+"}";
        var request=new RequestData { Url=Url,Body="{\"messages\":[]}"u8.ToArray() };
        var response=new ResponseData { Status=200,Body=JsonSerializer.SerializeToUtf8Bytes(new { choices=new[] { new { message=new { role="assistant",content } } } }) };
        var result=WireCore.Build(WireCore.Match("POST",Url)!,request,response);
        Assert.NotNull(result); Assert.True(result.Attributes.ContainsKey("output.value"));
        var attributes=WireCore.J(result.Attributes);
        Assert.DoesNotContain("DEEP_PRIVATE_KEY",attributes); Assert.DoesNotContain(payload,attributes);
        Assert.DoesNotContain("DEEP_PRIVATE_KEY",WirePrivacy.ScrubString(content));
        Assert.DoesNotContain(payload,WirePrivacy.ScrubString(content));
        if(depth==10) Assert.Contains("<omitted: 512 base64 chars>",attributes);
    }
    private sealed class LateProcessor(Action<Activity> enrich) : BaseProcessor<Activity>
    {
        public override void OnEnd(Activity activity) => enrich(activity);
    }
    [Theory]
    [InlineData(false,false)] [InlineData(false,true)] [InlineData(true,false)] [InlineData(true,true)]
    public async Task LateApplicationProcessorsCannotBypassWireExportPrivacy(bool builtIn,bool addEvent)
    {
        await using var server=new MockServer("{\"choices\":[{\"message\":{\"role\":\"assistant\",\"content\":\"safe\"}}]}"u8.ToArray(),"application/json");
        var exporter=new MemoryExporter(); var options=Options(builtIn?null:exporter); options.BaseUrl=server.Url;
        // Error details stay on so the status description shows that echoes are still scrubbed.
        options.TraceConfig=new TraceConfig { HideInputs=true,HideErrorDetails=false };
        using var agent=new Agent(new AutoConfig(options));
        using var host=Sdk.CreateTracerProviderBuilder().AddSource(TraceAIAuto.Source.Name).AddProcessor(new LateProcessor(activity=> {
            activity.SetTag("input.value","LATE_PRIVATE_INPUT");
            activity.SetTag("metadata",new[] { "ECHO_REQUEST_SECRET", "{\"api_key\":\"LATE_PRIVATE_KEY\"}" });
            activity.SetStatus(ActivityStatusCode.Error,"bad ECHO_REQUEST_SECRET");
            if(addEvent) activity.AddEvent(new ActivityEvent("late",tags:new ActivityTagsCollection { ["input.value"]="LATE_PRIVATE_EVENT" }));
        })).Build();
        using var client=new HttpClient(); client.DefaultRequestHeaders.Add("Authorization","Token ECHO_REQUEST_SECRET");
        using var response=await client.PostAsync(server.Url+"v1/chat/completions",new StringContent("{\"messages\":[]}",Encoding.UTF8,"application/json"));
        await response.Content.ReadAsStringAsync(); Assert.True(agent.Flush(3000));
        if(builtIn)
        {
            var spans=server.Exports.SelectMany(Otlp.Spans).ToArray();
            var span=Assert.Single(spans); Assert.Equal(TraceConfig.RedactedValue,span.Attributes["input.value"]);
            Assert.DoesNotContain("ECHO_REQUEST_SECRET",WireCore.J(span.Attributes)); Assert.DoesNotContain("LATE_PRIVATE_KEY",WireCore.J(span.Attributes));
            Assert.DoesNotContain("LATE_PRIVATE_EVENT",Encoding.UTF8.GetString(Assert.Single(server.Exports)));
        }
        else
        {
            var span=Assert.Single(exporter.Spans); Assert.Equal(TraceConfig.RedactedValue,span.GetTagItem("input.value"));
            Assert.DoesNotContain("ECHO_REQUEST_SECRET",WireCore.J(span.GetTagItem("metadata"))); Assert.DoesNotContain("LATE_PRIVATE_KEY",WireCore.J(span.GetTagItem("metadata")));
            Assert.Equal("bad <redacted>",span.StatusDescription);
            if(addEvent) Assert.Equal(TraceConfig.RedactedValue,Assert.Single(span.Events).Tags.Single().Value);
        }
    }
    [Fact]
    public void NativeConsolidatedMessagesHonorTextOnlyHideFlags()
    {
        var exporter=new MemoryExporter(); var options=Options(exporter); options.TraceConfig=new TraceConfig { HideInputText=true,HideOutputText=true };
        using var agent=new Agent(new AutoConfig(options)); using var source=new ActivitySource("OpenAI.Consolidated.Privacy");
        using(var activity=source.StartActivity("chat"))
        {
            Assert.NotNull(activity);
            activity.SetTag("gen_ai.input.messages","[{\"role\":\"user\",\"content\":\"PRIVATE_INPUT\"}]");
            activity.SetTag("gen_ai.output.messages","[{\"role\":\"assistant\",\"content\":\"PRIVATE_OUTPUT\"}]");
        }
        Assert.True(agent.Flush(1000)); var span=Assert.Single(exporter.Spans);
        Assert.Equal(TraceConfig.RedactedValue,span.GetTagItem("gen_ai.input.messages")); Assert.Equal(TraceConfig.RedactedValue,span.GetTagItem("gen_ai.output.messages"));
    }
    [Theory]
    [InlineData(false,false)] [InlineData(false,true)] [InlineData(true,false)] [InlineData(true,true)]
    public void NativeSuppressionIsRememberedWhenTheScopeEndsBeforeTheActivity(bool legacy,bool stopInside)
    {
        var exporter=new MemoryExporter(); using var agent=new Agent(new AutoConfig(Options(exporter)));
        using var host=Sdk.CreateTracerProviderBuilder().AddSource("OpenAI.Suppression.Privacy").Build();
        // Force another listener to record even when the OTel sampler respects its suppression scope.
        using var listener=new ActivityListener { ShouldListenTo=s=>s.Name=="OpenAI.Suppression.Privacy",Sample=(ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded };
        ActivitySource.AddActivityListener(listener); using var source=new ActivitySource("OpenAI.Suppression.Privacy"); Activity activity;
        using(legacy?(IDisposable)new SuppressTracing():SuppressInstrumentationScope.Begin())
        {
            activity=source.StartActivity("chat")!; Assert.NotNull(activity); activity.SetTag("input.value","SUPPRESSED_PRIVATE");
            if(stopInside) activity.Stop();
        }
        activity.Dispose(); Assert.True(agent.Flush(1000)); Assert.Empty(exporter.Spans);
        using(var visible=source.StartActivity("chat")) Assert.NotNull(visible);
        Assert.True(agent.Flush(1000)); Assert.Single(exporter.Spans);
    }
    [Fact]
    public async Task BorrowedOtlpExporterReceivesAndRefreshesTheAgentResource()
    {
        await using var server=new MockServer([],"application/json");
        using var exporter=new OtlpTraceExporter(new OtlpExporterOptions { Endpoint=new Uri(server.Url+"tracer/v1/traces"),Protocol=OtlpExportProtocol.HttpProtobuf });
        for(int i=0;i<2;i++)
        {
            var options=Options(exporter); options.ProjectName="verify-project-"+i; options.ProjectVersionId="verify-version-"+i;
            using var agent=new Agent(new AutoConfig(options)); using(var activity=TraceAIAuto.Source.StartActivity("borrowed-"+i)) Assert.NotNull(activity);
            Assert.True(agent.Flush(3000));
        }
        var spans=server.Exports.SelectMany(Otlp.Spans).ToArray(); Assert.Equal(2,spans.Length);
        for(int i=0;i<2;i++)
        {
            var resource=spans[i].Resource; Assert.Equal("verify-project-"+i,resource["project_name"]); Assert.Equal("observe",resource["project_type"]);
            Assert.Equal("DEFAULT_PROJECT_VERSION_NAME",resource["project_version_name"]); Assert.Equal("verify-version-"+i,resource["project_version_id"]);
            Assert.Equal("[]",resource["eval_tags"]); Assert.Equal("{}",resource["metadata"]); Assert.Equal("fi",resource["semantic_convention"]);
        }
    }
    [Fact]
    public void BorrowedExporterKeepsItsExistingApplicationProviderAssociation()
    {
        var exporter=new MemoryExporter(); using var host=Sdk.CreateTracerProviderBuilder().AddSource("Host.Borrowed").AddProcessor(new SimpleActivityExportProcessor(exporter)).Build();
        using(var agent=new Agent(new AutoConfig(Options(exporter))))
        {
            using(var activity=TraceAIAuto.Source.StartActivity("agent")) Assert.NotNull(activity);
            Assert.True(agent.Flush(1000)); Assert.Same(host,exporter.ParentProvider);
        }
        using var source=new ActivitySource("Host.Borrowed"); using(var activity=source.StartActivity("host")) Assert.NotNull(activity);
        Assert.Equal(2,exporter.Spans.Count); Assert.Same(host,exporter.ParentProvider);
    }
    /// <summary>An in-memory exporter that records, at each export, the resource it reads from its provider. It assigns no field
    /// during Export (the queue is shared), so what it records is what the exporter itself saw.</summary>
    private sealed class ResourceRecordingExporter : BaseExporter<Activity>
    {
        internal readonly ConcurrentQueue<Dictionary<string,object>> Seen=new();
        public override ExportResult Export(in Batch<Activity> batch)
        {
            Seen.Enqueue((ParentProvider?.GetResource()??Resource.Empty).Attributes.ToDictionary(pair=>pair.Key,pair=>pair.Value));
            return ExportResult.Success;
        }
    }
    [Fact]
    public void BorrowedNonOtlpExporterReadsTheSweptResourceAndCallerProvidersStayUnchanged()
    {
        // A credential pair written with a JSON-escaped '=' (a backslash and u003d, not the character '=').
        const string raw="log password\\u003dTAILV then more";
        // The base resource privacy leaves it as it is: only the export sweep hides its value.
        var probe=new AutoProcessor(new AutoConfig(Options()));
        Assert.Equal(raw,probe.SanitizeResource(new Resource([new("project_version_name",raw)])).Attributes.Single(pair=>pair.Key=="project_version_name").Value);

        // The agent's own provider: the caller's exporter reads the final (swept) resource from it.
        var exporter=new ResourceRecordingExporter(); var options=Options(exporter); options.ProjectVersionName=raw;
        using(var agent=new Agent(new AutoConfig(options)))
        {
            using(var activity=TraceAIAuto.Source.StartActivity("resource")) Assert.NotNull(activity);
            Assert.True(agent.Flush(3000));
        }
        Assert.NotEmpty(exporter.Seen);
        Assert.All(exporter.Seen,seen=> {
            Assert.Equal("log password\\u003d<redacted>",seen["project_version_name"]);
            Assert.DoesNotContain("TAILV",string.Join(" ",seen.Values),StringComparison.Ordinal);
        });

        // A supplied provider is the caller's: its resource and the exporter's association with it are never changed.
        var hostExporter=new ResourceRecordingExporter();
        using var host=Sdk.CreateTracerProviderBuilder().AddSource(TraceAIAuto.Source.Name)
            .SetResourceBuilder(ResourceBuilder.CreateEmpty().AddAttributes(new Dictionary<string,object> { ["deployment.note"]=raw })).Build();
        var supplied=Options(hostExporter); supplied.Provider=host;
        using(var agent=new Agent(new AutoConfig(supplied)))
        {
            using(var activity=TraceAIAuto.Source.StartActivity("resource")) Assert.NotNull(activity);
            Assert.True(agent.Flush(3000));
        }
        Assert.NotEmpty(hostExporter.Seen);
        Assert.Same(host,hostExporter.ParentProvider);
        Assert.Equal(raw,host.GetResource().Attributes.Single(pair=>pair.Key=="deployment.note").Value);
    }
    [Fact]
    public void BorrowedNonOtlpExporterReadsAResourceSweptAgainstTheRegisteredSecrets()
    {
        // A registered secret written with one JSON escape ('\/' for '/'). The raw pass matches only the secret's literal text and the
        // separator sweep reads only escaped '=' and ':', so neither changes this value: only the final emit's escaped-spelling read,
        // given the registry snapshot, replaces it.
        const string secret="MAPLE/7316", escaped=@"MAPLE\/7316", value="before "+escaped+" after";
        TraceAIAuto.RegisterSecret(secret);
        try
        {
        var probe=new AutoProcessor(new AutoConfig(Options()));
        var sanitized=probe.SanitizeResource(new Resource([new("project_version_name",value)]));
        Assert.Equal(value,sanitized.Attributes.Single(pair=>pair.Key=="project_version_name").Value);
        // The final emit without the registry snapshot (ExportResource's EmitResource call without its secrets) leaves it as it is.
        Assert.Equal(value,ExportSnapshot.EmitResource(sanitized).Attributes.Single(pair=>pair.Key=="project_version_name").Value);

        // The agent's own provider: the caller's non-OTLP exporter reads ExportResource's result, swept against the registered secret.
        var exporter=new ResourceRecordingExporter(); var options=Options(exporter); options.ProjectVersionName=value;
        using(var agent=new Agent(new AutoConfig(options)))
        {
            using(var activity=TraceAIAuto.Source.StartActivity("resource")) Assert.NotNull(activity);
            Assert.True(agent.Flush(3000));
        }
        Assert.NotEmpty(exporter.Seen);
        Assert.All(exporter.Seen,seen=> {
            var version=Assert.IsType<string>(seen["project_version_name"]);
            // Only the escaped spelling is replaced; the text around it stays (not the fail-closed whole-value placeholder).
            Assert.Equal("before <redacted> after",version);
            for(int i=0;i+4<=secret.Length;i++) Assert.DoesNotContain(secret.Substring(i,4),version,StringComparison.Ordinal);
        });
        }
        finally { InitIsolation.ResetSecrets(); }
    }
    [Fact]
    public void BorrowedNonOtlpExporterReadsAResourceSweptAgainstASecretRegisteredAfterStart()
    {
        // Registered only after the agent has started. One attribute carries it JSON-escaped ('\/' for '/'), which only the final
        // emit's escaped-spelling read replaces; the other carries it as written, which the sanitize step's raw pass replaces.
        const string secret="CEDAR/5148", escaped=@"CEDAR\/5148", name="before "+escaped+" after", id="id "+secret+" end";
        var exporter=new ResourceRecordingExporter(); var options=Options(exporter); options.ProjectVersionName=name; options.ProjectVersionId=id;
        try
        {
            int earlier;
            using(var agent=new Agent(new AutoConfig(options)))
            {
                // Control: before registration the value is not a known secret, so the exporter reads both spellings as written.
                using(var activity=TraceAIAuto.Source.StartActivity("before")) Assert.NotNull(activity);
                Assert.True(agent.Flush(3000));
                earlier=exporter.Seen.Count;
                Assert.True(earlier>0);
                Assert.All(exporter.Seen,seen=> { Assert.Equal(name,seen["project_version_name"]); Assert.Equal(id,seen["project_version_id"]); });

                TraceAIAuto.RegisterSecret(secret);
                using(var activity=TraceAIAuto.Source.StartActivity("after")) Assert.NotNull(activity);
                Assert.True(agent.Flush(3000));
            }
            var later=exporter.Seen.Skip(earlier).ToArray();
            Assert.NotEmpty(later);
            Assert.All(later,seen=> {
                // Only the escaped spelling is replaced; the text around it stays (not the fail-closed whole-value placeholder).
                Assert.Equal("before <redacted> after",seen["project_version_name"]);
                var plain=Assert.IsType<string>(seen["project_version_id"]);
                for(int i=0;i+4<=secret.Length;i++) Assert.DoesNotContain(secret.Substring(i,4),plain,StringComparison.Ordinal);
                var all=string.Join(" ",seen.Values);
                Assert.DoesNotContain(secret,all,StringComparison.Ordinal); Assert.DoesNotContain(escaped,all,StringComparison.Ordinal);
            });
        }
        finally { InitIsolation.ResetSecrets(); }
    }
    [Fact]
    public void AgentStartReadsTheSecretRegistryOnceForTheSanitizedAndTheExportResource()
    {
        // A supplied exporter adds the export resource at start; it must reuse the sanitized resource's registry read, so starting
        // with one makes no more reads on this thread than starting without one.
        static int ReadsAtStart(BaseExporter<Activity>? exporter)
        {
            int before=KnownSecrets.ExportReadsOnThisThread;
            using(new Agent(new AutoConfig(Options(exporter)))) return KnownSecrets.ExportReadsOnThisThread-before;
        }
        try
        {
            int without=ReadsAtStart(null), with=ReadsAtStart(new ResourceRecordingExporter());
            Assert.True(without>=1,"agent start without an exporter made no registry read");
            Assert.Equal(without,with);
        }
        finally { InitIsolation.ResetSecrets(); }
    }
    private static readonly string[] IdentityKeys=["service.name","service.namespace","service.version","service.instance.id",
        "project_name","project_type","project_version_name","project_version_id"];
    private static void AssertClosedResource(Dictionary<string,object> seen,params string[] raw)
    {
        Assert.NotEmpty(seen);
        Assert.All(seen,pair=> {
            Assert.Contains(pair.Key,IdentityKeys);
            if(pair.Value is string text) Assert.Equal(WirePrivacy.Redacted,text);
        });
        Assert.Equal(WirePrivacy.Redacted,seen["project_name"]);
        foreach(var key in new[] { "eval_tags","metadata","semantic_convention" }) Assert.False(seen.ContainsKey(key),key);
        var all=string.Join(" ",seen.Values);
        foreach(var value in raw) Assert.DoesNotContain(value,all,StringComparison.Ordinal);
    }
    [Fact]
    public void BorrowedNonOtlpExporterReadsTheClosedResourceWhenTheRegistryBecomesUnavailableAfterStart()
    {
        // After a first good export, the registry fails so the next export must replace the provider's resource with the
        // closed fallback (unavailable-before-start is covered by DiscoveryIsolationTests).
        const string project="PRIVATE_PROJECT_5148", version="PRIVATE_VERSION_5148";
        var exporter=new ResourceRecordingExporter(); var options=Options(exporter); options.ProjectName=project; options.ProjectVersionName=version;
        try
        {
            int earlier;
            using(var agent=new Agent(new AutoConfig(options)))
            {
                using(var activity=TraceAIAuto.Source.StartActivity("before")) Assert.NotNull(activity);
                Assert.True(agent.Flush(3000));
                earlier=exporter.Seen.Count;
                // Control: with the registry available the resource keeps its routing keys (not the closed fallback).
                Assert.True(earlier>0);
                Assert.All(exporter.Seen,seen=>Assert.Equal("fi",seen["semantic_convention"]));
                KnownSecrets.FailClosed();
                using(var activity=TraceAIAuto.Source.StartActivity("closed")) Assert.NotNull(activity);
                Assert.True(agent.Flush(3000));
            }
            var later=exporter.Seen.Skip(earlier).ToArray();
            Assert.NotEmpty(later);
            Assert.All(later,seen=>AssertClosedResource(seen,project,version));
        }
        finally { InitIsolation.ResetSecrets(); }
    }

    private sealed class CoordinatedResourceExporter(Action<Resource> onEnter,Action<Resource> onExit) : BaseExporter<Activity>
    {
        public override ExportResult Export(in Batch<Activity> batch)
        {
            onEnter(ParentProvider?.GetResource()??Resource.Empty);
            onExit(ParentProvider?.GetResource()??Resource.Empty);
            return ExportResult.Success;
        }
    }

    [Fact]
    public async Task ConcurrentBorrowedNonOtlpExportersSerializeProviderResourceWriteAndExport()
    {
        using var provider=Sdk.CreateTracerProviderBuilder().Build();
        var optionsA=Options(); optionsA.ProjectName="proj-a";
        var optionsB=Options(); optionsB.ProjectName="proj-b";
        var privacyA=new AutoProcessor(new AutoConfig(optionsA));
        var privacyB=new AutoProcessor(new AutoConfig(optionsB));
        var completion=new ExportCompletion();
        using var aEntered=new ManualResetEventSlim(false);
        using var bAttempted=new ManualResetEventSlim(false);
        int active=0, maxConcurrent=0;
        string? aResourceBefore=null, aResourceAfter=null, bResourceSeen=null;

        var innerA=new CoordinatedResourceExporter(
            res=> {
                int now=Interlocked.Increment(ref active);
                int prev;
                do { prev=maxConcurrent; } while(now>prev && Interlocked.CompareExchange(ref maxConcurrent,now,prev)!=prev);
                aResourceBefore=res.Attributes.FirstOrDefault(p=>p.Key=="project_name").Value as string;
                aEntered.Set();
                bAttempted.Wait(TimeSpan.FromSeconds(2));
                // Give exporter B a window to overwrite the shared provider resource if locking is per-exporter only.
                Thread.Sleep(150);
            },
            res=> {
                aResourceAfter=res.Attributes.FirstOrDefault(p=>p.Key=="project_name").Value as string;
                Interlocked.Decrement(ref active);
            });
        var innerB=new CoordinatedResourceExporter(
            res=> {
                int now=Interlocked.Increment(ref active);
                int prev;
                do { prev=maxConcurrent; } while(now>prev && Interlocked.CompareExchange(ref maxConcurrent,now,prev)!=prev);
                bResourceSeen=res.Attributes.FirstOrDefault(p=>p.Key=="project_name").Value as string;
            },
            _=>Interlocked.Decrement(ref active));

        var borrowedA=new BorrowedExporter(innerA,privacyA,completion,new Resource([new("project_name","proj-a")]));
        var borrowedB=new BorrowedExporter(innerB,privacyB,completion,new Resource([new("project_name","proj-b")]));
        var setProvider=RuntimeLayout.ExporterProvider??throw new MissingMemberException(nameof(BaseExporter<Activity>),nameof(BaseExporter<Activity>.ParentProvider));
        setProvider.SetValue(borrowedA,provider);
        setProvider.SetValue(borrowedB,provider);

        using var spanA=new Activity("span-a").Start();
        using var spanB=new Activity("span-b").Start();

        var taskA=Task.Run(()=> { var batch=new Batch<Activity>([spanA],1); return borrowedA.Export(in batch); });
        Assert.True(aEntered.Wait(TimeSpan.FromSeconds(5)));
        var taskB=Task.Run(()=> { bAttempted.Set(); var batch=new Batch<Activity>([spanB],1); return borrowedB.Export(in batch); });

        var results=await Task.WhenAll(taskA,taskB);
        Assert.All(results,r=>Assert.Equal(ExportResult.Success,r));
        Assert.Equal(1,maxConcurrent);
        Assert.Equal("proj-a",aResourceBefore);
        Assert.Equal("proj-a",aResourceAfter);
        Assert.Equal("proj-b",bResourceSeen);
    }
    [Theory]
    [InlineData(false)] [InlineData(true)]
    public async Task DisabledNativeIntegrationDoesNotDeduplicateEnabledWireCapture(bool deny)
    {
        var exporter=new MemoryExporter(); var options=Options(exporter);
        if(deny) options.DisabledInstrumentations=["openai"]; else options.Instrumentations=["wire"];
        using var agent=new Agent(new AutoConfig(options));
        using var host=Sdk.CreateTracerProviderBuilder().AddSource("OpenAI.WireOnly.Privacy").Build(); using var source=new ActivitySource("OpenAI.WireOnly.Privacy");
        await using var server=new MockServer("{}"u8.ToArray(),"application/json"); using var client=new HttpClient();
        using(var response=await client.PostAsync(server.Url+"v1/chat/completions",new StringContent("{\"messages\":[]}",Encoding.UTF8,"application/json"))) await response.Content.ReadAsStringAsync();
        ActivitySpanId parent;
        using(var activity=source.StartActivity("chat"))
        {
            Assert.NotNull(activity); Assert.Null(activity.GetTagItem("gen_ai.span.kind")); parent=activity.SpanId;
            using var response=await client.PostAsync(server.Url+"v1/chat/completions",new StringContent("{\"messages\":[]}",Encoding.UTF8,"application/json")); await response.Content.ReadAsStringAsync();
        }
        Assert.True(agent.Flush(1000)); Assert.Equal(2,exporter.Spans.Count); Assert.Contains(exporter.Spans,s=>s.ParentSpanId==parent);
    }
    [Theory]
    [InlineData(false,false)] [InlineData(false,true)] [InlineData(true,false)] [InlineData(true,true)]
    public void AbsentAndExplicitlyEmptyBodiesDoNotBecomeUnavailable(bool known,bool explicitEmpty)
    {
        var exporter=new MemoryExporter(); var options=Options(exporter); options.WireCapture=false;
        using var agent=new Agent(new AutoConfig(options)); using var capture=new HttpCapture(new AutoConfig(Options(exporter)));
        string url=known?Url:"https://proxy.invalid/v1/chat/completions";
        var requestData=new RequestData { Url=url,Body=explicitEmpty?[]:null };
        Assert.Null(WireCore.Build(WireCore.Match("POST",url)!,requestData,new ResponseData { Status=200 })); Assert.False(requestData.BodyUnavailable);
        using var request=new HttpRequestMessage(HttpMethod.Post,url) { Content=explicitEmpty?new ByteArrayContent([]):null };
        var id=Guid.NewGuid();
        capture.OnNext(new KeyValuePair<string,object?>("System.Net.Http.Request",new { Request=request,LoggingRequestId=id }));
        using var response=new HttpResponseMessage(System.Net.HttpStatusCode.OK) { Content=new StringContent("{}",Encoding.UTF8,"application/json") };
        capture.OnNext(new KeyValuePair<string,object?>("System.Net.Http.Response",new { Response=response,LoggingRequestId=id }));
        response.Content.CopyTo(Stream.Null,null,CancellationToken.None); Assert.True(agent.Flush(1000)); Assert.Empty(exporter.Spans);
    }
}
