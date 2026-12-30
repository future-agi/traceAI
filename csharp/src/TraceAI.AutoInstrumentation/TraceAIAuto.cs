using System.Collections.Concurrent;
using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.Json;
using FIInstrumentation;
using FIInstrumentation.Context;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;
using TraceAI.AutoInstrumentation.Wire;

namespace TraceAI.AutoInstrumentation;

public sealed record IntegrationStatus(string Name, string Status, string Reason);

/// <summary>Zero-code agent entry point. Does not call TraceAI.Register or replace application providers.</summary>
public static class TraceAIAuto
{
    private const string InitStateKey="TraceAI.AutoInstrumentation.InitState";
    private const string InitGateKey="TraceAI.AutoInstrumentation.InitGate";
    // AppDomain data contains BCL objects only, shared across the isolated hook and
    // an accidental in-process/manual entry point. Do not create two providers.
    private static readonly object Gate = ProcessGate();
    private static object ProcessGate()
    {
        lock(AppDomain.CurrentDomain)
        {
            if(AppDomain.CurrentDomain.GetData(InitGateKey) is {} gate) return gate;
            var created=new object(); AppDomain.CurrentDomain.SetData(InitGateKey,created); return created;
        }
    }
    private static readonly ConcurrentDictionary<string, byte> Warnings = new();
    private static Agent? s_agent;
    private static AutoConfig? s_config;
    private static bool s_initialized;
    private static bool s_exitRegistered;
    private static PosixSignalRegistration? s_termination;
    private static bool s_failed;
    internal static readonly ActivitySource Source = new("TraceAI.AutoInstrumentation", "0.1.0");

    public static void Init(Action<AutoOptions>? configure = null)
    {
        lock (Gate)
        {
            if(s_initialized || AppDomain.CurrentDomain.GetData(InitStateKey) is true)
            {
                if(AppDomain.CurrentDomain.GetData(InitStateKey+".RepeatLogged") is not true)
                {
                    AppDomain.CurrentDomain.SetData(InitStateKey+".RepeatLogged",true);
                    Warn("init-once","Agent already initialized; configuration changes require a new process.");
                }
                return;
            }
            s_initialized=true; AppDomain.CurrentDomain.SetData(InitStateKey,true);
            try
            {
                var options = new AutoOptions(); configure?.Invoke(options);
                var config = s_config = new AutoConfig(options.Copy());
                if(!config.Disabled && (config.HasCredentials || config.Options.Exporter!=null || config.Options.Provider!=null))
                {
                    s_agent = new Agent(config); s_failed=false;
                    if(!s_exitRegistered)
                    {
                        AppDomain.CurrentDomain.ProcessExit += (_, _) => Shutdown(); s_exitRegistered=true;
                        if(!OperatingSystem.IsWindows()) try
                        {
                            // .NET 10 need not raise ProcessExit for default SIGTERM.
                            // Join the runtime's signal dispatcher, never cancel/re-raise
                            // or replace application handlers. Flush, not Shutdown: an
                            // application handler may cancel SIGTERM and keep running.
                            s_termination=PosixSignalRegistration.Create(PosixSignal.SIGTERM,static _=>Flush(3000));
                        }
                        catch { Warn("sigterm","SIGTERM flush registration unavailable; normal-exit flushing remains enabled."); }
                    }
                    if(config.Bool("AUTO_DEBUG")) Console.Error.WriteLine(Doctor());
                }
                else if(!config.Disabled) Warn("credentials", "FI_API_KEY and FI_SECRET_KEY are required for the default collector; no exporter or provider was supplied, so auto-instrumentation is disabled.");
            }
            catch(BlankBaseUrlException) { s_failed=true; Warn("base-url-blank","FI_BASE_URL is set but empty; the agent did not start and no traces are sent. Unset it or give it a URL."); }
            catch (Exception error)
            {
                s_failed=true;
                // A refused destination names the setting to change and no value.
                if(error is FiKeyRefusedException refused) Warn("route-"+refused.Code,refused.Message);
                Warn("init", "Agent initialization failed; application continues without tracing.");
            }
        }
    }
    /// <summary>Registers an additional credential for process-wide export redaction.
    /// Values shorter than eight characters are ignored. Never logs credential values.</summary>
    public static void RegisterSecret(string? value) => KnownSecrets.RegisterExplicit(value);

    /// <summary>No network unless testExport is explicitly true. Secrets are never printed.</summary>
    public static string Doctor(bool testExport = false)
    {
        try
        {
            if(testExport && s_agent != null)
            {
                using (var span=Source.StartActivity("traceai.doctor",ActivityKind.Internal)) span?.SetTag("traceai.doctor",true);
                Flush();
            }
            var report=JsonSerializer.Serialize(new {
                enabled=s_agent!=null,
                configuration=s_config?.Masked(),
                integrations=GetStatus(),
                collector=s_agent?.CollectorStatus??"not_tested",
                provider=s_config?.Options.Provider!=null?"supplied host provider reused; source subscriptions and lifetime remain application-owned":"independent additive .NET provider; existing providers remain installed"
            }, new JsonSerializerOptions { WriteIndented=true });
            return WirePrivacy.ScrubString(report,KnownSecrets.Snapshot());
        }
        catch { return "{\"enabled\":false,\"error\":\"diagnostics unavailable\"}"; }
    }
    /// <summary>The settings the ASP.NET Core hosting startup needs, or null when it must stay off: the agent
    /// is not running, or neither the extensions_ai nor the agents integration is enabled.</summary>
    public static string? HostingStartupPlan()
    {
        try { var config=s_config; return s_agent==null || config==null ? null : HostingStartupPlanFor(config); }
        catch { return null; }
    }
    /// <summary>The libraries' sensitive-content switch is on unless FI_AUTO_CAPTURE_CONTENT is set false (false, 0, no or off),
    /// so prompts and responses are recorded as in every other traceAI language. Any traceAI hide setting keeps it off.
    /// The libraries' switch puts content on their spans for every listener the application has, not only this agent; the hosting
    /// startup prints one value-free line when it actually turns the switch on. Content still reaches Future AGI only through the agent's own
    /// processor, which applies the hide mask and scrubs known secrets.</summary>
    internal static string? HostingStartupPlanFor(AutoConfig config)
    {
        bool chat=config.Enabled("extensions_ai"),agents=config.Enabled("agents");
        if(!chat && !agents) return null;
        var mask=config.Options.TraceConfig??AutoProcessor.FromHideSwitches(config);
        bool hidden=mask.HideInputs||mask.HideOutputs||mask.HideInputMessages||mask.HideOutputMessages||mask.HideInputText||mask.HideOutputText||mask.HideInputImages;
        bool sensitive=config.CaptureContent && !hidden;
        return $"chat={(chat?1:0)};agent={(agents?1:0)};sensitive={(sensitive?1:0)}";
    }
    public static IReadOnlyList<IntegrationStatus> GetStatus()
    {
        try { return Agent.Integrations.Select(i=>s_agent?.Status(i)??new IntegrationStatus(i.Name,s_failed?"failed":"disabled",s_failed?"agent initialization failed":s_config?.Disabled==true?"OTEL_SDK_DISABLED":"agent inactive")).ToArray(); }
        catch { return []; }
    }
    /// <summary>Reports installed libraries and their built-in ActivitySource coverage. Does not modify the app.</summary>
    public static string Bootstrap() => string.Join(Environment.NewLine,GetStatus().Select(s=>$"{s.Name}: {s.Status} — {s.Reason}"));
    public static bool Flush(int timeoutMilliseconds = 3000)
    { try { return s_agent?.Flush(timeoutMilliseconds)??true; } catch { Warn("export","Collector unavailable; tracing data may be dropped."); return false; } }
    /// <summary>Returns a context for explicitly propagating the owned agent's sampling
    /// decision. Inject it with a W3C trace-context propagator on an agent-owned handoff.
    /// Does not change Activity.Current, the Activity, or application header injection.
    /// Supplied providers and activities not recorded by this agent are unchanged.</summary>
    public static ActivityContext GetPropagationContext(Activity? activity = null)
    {
        activity??=Activity.Current;
        return activity==null?default:Volatile.Read(ref s_agent)?.PropagationContext(activity)??activity.Context;
    }
    public static void Shutdown(int timeoutMilliseconds = 3000)
    {
        Agent? agent;
        lock(Gate) { agent=s_agent; s_agent=null; }
        try { agent?.Shutdown(timeoutMilliseconds); } catch { }
    }
    internal static void Warn(string key,string message)
    { try { if(Warnings.TryAdd(key,0)) Console.Error.WriteLine("[traceAI auto] "+message); } catch { } }
}

internal sealed record Integration(string Name,string[] Sources,string[] Assemblies,bool Manual=false,bool Exact=false);
internal sealed class Agent : IDisposable
{
    /// <summary>Incoming web request spans; sent only for traces with a captured AI span.</summary>
    internal const string WebRequestSource="Microsoft.AspNetCore";
    // AI source patterns are intentionally prefixes, not hard package references; late assembly
    // loads are covered. Web requests use the exact source, not other framework sources under it.
    internal static readonly Integration[] Integrations = [
        new("openai",["OpenAI."],["OpenAI"]),
        new("extensions_ai",["Experimental.Microsoft.Extensions.AI","Microsoft.Extensions.AI"],["Microsoft.Extensions.AI"],true),
        new("semantic_kernel",["Microsoft.SemanticKernel"],["Microsoft.SemanticKernel"]),
        new("azure_inference",["Azure.AI.Inference"],["Azure.AI.Inference"]),
        new("azure_openai",["Azure.AI.OpenAI"],["Azure.AI.OpenAI"]),
        new("agents",["Experimental.Microsoft.Agents.AI","Microsoft.Agents.AI"],["Microsoft.Agents.AI"],true),
        new("aspnetcore",[WebRequestSource],["Microsoft.AspNetCore"],Exact:true),
        new("wire",[],[])
    ];
    private readonly AutoConfig _config;
    private readonly TracerProvider _provider;
    private readonly HttpCapture? _wire;
    private readonly ActivityListener _discovery;
    private readonly ModelCoverage _coverage=new();
    private readonly ConcurrentDictionary<string,byte> _seen = new();
    private readonly HashSet<string> _installed;
    private readonly TrackingOtlpExporter? _otlp;
    private readonly ExportCompletion _completion=new();
    private readonly PrivacyBatchProcessor? _batch;
    private readonly bool _ownsProvider;
    private readonly ExportSampler? _sampler;
    private int _disposed;
    private readonly object _lifecycle=new();
    private Task<bool>? _flush;
    private Task? _shutdown;
    internal string CollectorStatus => _otlp?.LastResult ?? (_config.Options.Exporter!=null?"custom_exporter":!_ownsProvider?"host_provider":"not_tested");
    internal Agent(AutoConfig config)
    {
        _config=config; _installed=InstalledAssemblies();
        RuntimeLayout.Check();
        _ownsProvider=config.Options.Provider==null;
        // A supplied provider owns sampling completely, including any FI destination
        // attached to it. Only resolve FI/OTel configuration for our own provider.
        var sampler=_sampler=_ownsProvider?new ExportSampler(SamplingConfiguration.Wrap(SamplingConfiguration.Create(
            config.HasSampleRate?config.SampleRate:null,message=>TraceAIAuto.Warn("sampler",message)))):null;
        var privacy=new AutoProcessor(config,()=>Volatile.Read(ref _disposed)==0,sampler);
        TracerProviderBuilder? builder=null;
        Resource? exportBase=null;
        if(_ownsProvider)
        {
            // Normal OTel detection preserves arbitrary application resource identity;
            // FI project routing is separate, never an AddService override.
            var resource=privacy.WithRouting(ResourceBuilder.CreateDefault().Build());
            // One registry read serves the sanitized resource and, with a supplied exporter, its export resource: both
            // fall back closed together, or neither does.
            string[]? secrets;
            try { secrets=KnownSecrets.ForExport(config); } catch { secrets=null; }
            var clean=privacy.SanitizeResource(resource,secrets);
            if(config.Options.Exporter!=null)
            {
                // A caller's non-OTLP exporter reads its resource from this, the agent's own provider, not from the export
                // snapshot. The export snapshot reads exportBase (the sanitized, unswept resource) and sweeps it once per export.
                // Until the first export the provider holds ExportResource(exportBase); BorrowedExporter then replaces it with
                // each export's swept resource before the exporter runs.
                exportBase=ResourceBuilder.CreateEmpty().AddAttributes(clean.Attributes).Build();
                clean=privacy.ExportResource(exportBase,secrets);
            }
            builder=Sdk.CreateTracerProviderBuilder()
                .SetResourceBuilder(ResourceBuilder.CreateEmpty().AddAttributes(clean.Attributes))
                .SetSampler(sampler!).AddSource(TraceAIAuto.Source.Name).AddProcessor(privacy);
            foreach(var integration in Integrations.Where(i=>config.Enabled(i.Name))) foreach(var prefix in integration.Sources) builder.AddSource(integration.Exact?prefix:prefix+"*");
        }
        BaseExporter<Activity>? exporter=null;
        if(config.Options.Exporter!=null)
        {
            // A collector of the caller's own: the OTLP exporter it may be built on merges OTEL_EXPORTER_OTLP_(TRACES_)HEADERS, so those must carry no
            // Future AGI key header and no known secret.
            // "Known" here is a Future AGI key value (environment, options, config file) and a secret registered through RegisterSecret: another
            // vendor's credential in the environment, or a value the wire layer observed, must not disable the agent for that vendor's collector.
            FiKeyTransport.AssertNoFiKeysInAmbientHeaders(config.CredentialValues.Concat(KnownSecrets.Registered()));
            exporter=new BorrowedExporter(config.Options.Exporter,privacy,_completion,exportBase);
        }
        else if(_ownsProvider) exporter=_otlp=new TrackingOtlpExporter(FiRouteOptions(config),privacy,_completion);
        if(exporter!=null)
        {
            _batch=new PrivacyBatchProcessor(exporter,sampler,requireRecorded:!_ownsProvider,()=>Volatile.Read(ref _disposed)==0);
            builder?.AddProcessor(_batch);
        }
        _provider=builder?.Build()??config.Options.Provider!;
        // Existing host destinations and sampler remain untouched. Supplying only
        // a provider never constructs an FI destination, even if FI keys exist.
        if(!_ownsProvider && _batch!=null) _provider.AddProcessor(_batch);
        _discovery=new ActivityListener {
            ShouldListenTo=source=> {
                var i=IntegrationForSource(source.Name); if(i!=null) _seen.TryAdd(i.Name,0);
                // Observe activities another listener already requested, including
                // native intermediate sources; never request recording or export them.
                return true;
            },
            Sample=(ref ActivityCreationOptions<ActivityContext> _)=>ActivitySamplingResult.None,
            SampleUsingParentId=(ref ActivityCreationOptions<string> _)=>ActivitySamplingResult.None,
            ActivityStarted=activity=> {
                try
                {
                    if(InstrumentationSuppression.Active) activity.SetCustomProperty("traceai.suppressed",true);
                    _coverage.Start(activity);
                }
                catch { }
            },
            ActivityStopped=activity=> { try { _coverage.End(activity); } catch { } }
        };
        try
        {
            ActivitySource.AddActivityListener(_discovery);
            // Credential echo privacy also protects library spans when wire body
            // capture is disabled; HttpCapture checks the wire flag before capture.
            _wire=new HttpCapture(config,_coverage,privacy);
        }
        catch { _discovery.Dispose(); if(_ownsProvider) _provider.Dispose(); else _batch?.Dispose(); throw; }
        // Process-wide library switches, set only once the agent is fully constructed, so a
        // failed start changes nothing. The Azure switch affects every Azure SDK client.
        if(config.Enabled("openai")) AppContext.SetSwitch("OpenAI.Experimental.EnableOpenTelemetry",true);
        if(config.Enabled("semantic_kernel")) AppContext.SetSwitch("Microsoft.SemanticKernel.Experimental.GenAI.EnableOTelDiagnostics",true);
        if(config.Enabled("azure_inference")||config.Enabled("azure_openai")) AppContext.SetSwitch("Azure.Experimental.EnableActivitySource",true);
    }
    /// <summary>
    /// The options of the Future AGI route: the one decision (FiKeyTransport.Decide) is taken on the base URL before the keys are put in the headers, and the
    /// route's HTTP client follows no redirect and, for a plaintext send under FI_ALLOW_INSECURE_HTTP, uses no proxy.
    /// </summary>
    internal static OtlpExporterOptions FiRouteOptions(AutoConfig config)
    {
        // The Future AGI exporter is built on the OTLP exporter, which merges OTEL_EXPORTER_OTLP_(TRACES_)HEADERS: those carry no key header and no known secret.
        FiKeyTransport.AssertNoFiKeysInAmbientHeaders(config.CredentialValues.Concat(KnownSecrets.Registered()));
        var decision=FiKeyTransport.Decide(config.Get("BASE_URL").TrimEnd('/')+"/tracer/v1/traces",grpc:false,keys:true,allowInsecureHttp:config.Options.AllowInsecureHttp==true);
        return new OtlpExporterOptions {
            Endpoint=new Uri(decision.Endpoint), Protocol=OtlpExportProtocol.HttpProtobuf,
            Headers="X-Api-Key="+Uri.EscapeDataString(config.Get("API_KEY"))+",X-Secret-Key="+Uri.EscapeDataString(config.Get("SECRET_KEY"))+",fi-project-name="+Uri.EscapeDataString(config.Get("PROJECT_NAME")),
            TimeoutMilliseconds=2000, HttpClientFactory=FiKeyTransport.HttpClientFactory(decision,2000)
        };
    }
    internal static Integration? IntegrationForSource(string source) => Integrations.FirstOrDefault(i=>i.Sources.Any(p=>i.Exact?source==p:source.StartsWith(p,StringComparison.Ordinal)));
    /// <summary>The agent's own wire source and every AI integration source.</summary>
    internal static bool AiSource(string source) => source==TraceAIAuto.Source.Name || IntegrationForSource(source) is { Name:not "aspnetcore" };
    internal IntegrationStatus Status(Integration i)
    {
        if(!_config.Enabled(i.Name)) return new(i.Name,"disabled","configuration");
        if(i.Name=="wire") return new(i.Name,"instrumented","HttpClient DiagnosticListener with bounded response tee");
        bool loaded=AppDomain.CurrentDomain.GetAssemblies().Any(a=>i.Assemblies.Any(p=>a.GetName().Name?.StartsWith(p,StringComparison.Ordinal)==true));
        bool installed=loaded||_installed.Any(a=>i.Assemblies.Any(p=>a.StartsWith(p,StringComparison.Ordinal)));
        if(i.Manual)
        {
            // The hosting startup records what it wrapped; a web host with a registered client or agent is traced automatically.
            var wrapped=(AppContext.GetData("TraceAI.AutoInstrumentation.HostingStartup.Decorated") as string)?.Split(',')??[];
            bool auto=i.Name=="extensions_ai"?wrapped.Contains("chat")||wrapped.Contains("embedding"):wrapped.Contains("agent");
            if(auto) return new(i.Name,"instrumented","auto (web host): registered services are wrapped with the library's OpenTelemetry wrapper; other apps call UseOpenTelemetry()");
            return new(i.Name,installed?"manual":"not_installed", "manual: web hosts are traced automatically for registered services; other apps call UseOpenTelemetry()/OpenTelemetryChatClient; custom source names are not detected");
        }
        if(_seen.ContainsKey(i.Name)) return new(i.Name,"instrumented","built-in ActivitySource listener attached");
        if(loaded) return new(i.Name,"pending","assembly loaded; waiting for a supported ActivitySource");
        return new(i.Name,installed?"pending":"not_installed",installed?"built-in listener ready for late load":"library absent from loaded assemblies and app dependency manifest");
    }
    private static HashSet<string> InstalledAssemblies()
    {
        var result=new HashSet<string>();
        try
        {
            foreach(var path in ((string?)AppContext.GetData("APP_CONTEXT_DEPS_FILES")??"").Split(Path.PathSeparator,StringSplitOptions.RemoveEmptyEntries))
            {
                using var doc=JsonDocument.Parse(File.ReadAllText(path));
                if(doc.RootElement.TryGetProperty("libraries",out var libs)) foreach(var lib in libs.EnumerateObject()) result.Add(lib.Name.Split('/')[0]);
            }
        } catch { }
        return result;
    }
    // Only the sampler belonging to this owned provider can resolve its private
    // decision property. Do not re-sample arbitrary application activities here.
    internal ActivityContext PropagationContext(Activity activity) => Volatile.Read(ref _disposed)==0 &&
        activity.GetCustomProperty("traceai.suppressed") is not true && !InstrumentationSuppression.Active?
        _sampler?.Context(activity)??activity.Context:activity.Context;
    internal bool Flush(int timeout)
    {
        timeout=Math.Max(0,timeout);
        var clock=Stopwatch.StartNew();
        if(ExportCallback.Active || Volatile.Read(ref _disposed)!=0) return false;
        long target=_batch?.Submitted??0;
        Task<bool> task;
        lock(_lifecycle)
        {
            if(_flush==null || _flush.IsCompleted) _flush=Task.Run(()=> { try { return _provider.ForceFlush(timeout); } catch { return false; } });
            task=_flush;
        }
        try
        {
            // OTel's flush may acknowledge a dequeued batch at the timeout boundary,
            // before Export returns. Only our completion watermark establishes that.
            return task.Wait(Math.Max(0,timeout-(int)clock.ElapsedMilliseconds)) && task.Result &&
                _completion.Wait(target,Math.Max(0,timeout-(int)clock.ElapsedMilliseconds));
        }
        catch { return false; }
    }
    internal void Disable()
    {
        if(Interlocked.Exchange(ref _disposed,1)!=0) return;
        _wire?.Dispose(); _discovery.Dispose(); _coverage.Clear();
    }
    internal void Shutdown(int timeout)
    {
        Disable(); timeout=Math.Max(0,timeout);
        Task task;
        lock(_lifecycle)
        {
            _shutdown??=Task.Run(()=> {
                try
                {
                    if(_ownsProvider) { _provider.Shutdown(timeout); _provider.Dispose(); }
                    else
                    {
                        // A supplied provider outlives the agent. Drain without
                        // shutting down its existing destinations or resources.
                        _provider.ForceFlush(timeout);
                        _batch?.Shutdown(timeout); _batch?.Dispose();
                    }
                }
                catch { }
            });
            task=_shutdown;
        }
        // Exporters may call back into shutdown. Never wait on the thread which is exporting.
        if(!ExportCallback.Active) try { task.Wait(timeout); } catch { }
    }
    public void Dispose() => Shutdown(3000);
}

internal static class ExportCallback
{
    [ThreadStatic] internal static bool Active;
}

internal static class InstrumentationSuppression
{
    // Runs on every activity start and outgoing request: resolve the SDK's non-public getter once.
    private static readonly Func<bool>? Legacy=ResolveLegacy();
    private static Func<bool>? ResolveLegacy()
    {
        try { return typeof(SuppressTracing).GetProperty("IsSuppressed",BindingFlags.Static|BindingFlags.NonPublic)?.GetGetMethod(true)?.CreateDelegate<Func<bool>>(); }
        catch { return null; }
    }
    internal static bool LegacyResolved=>Legacy!=null;
    internal static bool Active
    {
        get { try { return Sdk.SuppressInstrumentation || Legacy?.Invoke()==true || HostContext.Suppressed; } catch { return Sdk.SuppressInstrumentation; } }
    }
}

/// <summary>Explicit exporters remain owned by the caller. exportBase is the sanitized, unswept resource on the agent's own provider
/// (null on a supplied provider): the export snapshot reads it and sweeps it once per export.
/// An OTLP exporter gets the snapshot's resource on a detached shell. Any other exporter gets the swept spans and reads its
/// resource from its ParentProvider: on the agent's own provider that resource is replaced, before each export, by that export's
/// swept resource (ExportResource(exportBase) against the same registry read as the batch's spans), so a secret registered after
/// agent start is replaced there from the next export on; before the first export it is the one swept at agent start. A read
/// from the provider outside Export sees the most recent export's resource; a copy the exporter keeps is the resource as it was
/// when the exporter copied it and is not swept again. If the registry is unavailable the
/// replacement is the closed fallback (identity keys only, closed values). Limit: a provider the
/// agent does not own (a supplied Provider, or one the caller already attached the exporter to) is never changed and an
/// exporter of unknown type is never copied (its instance state, locks and finalizer stay the caller's), so there such an
/// exporter reads that provider's resource as the caller set it, as it does for any resource it reads from elsewhere.</summary>
internal sealed class BorrowedExporter(BaseExporter<Activity> inner,AutoProcessor privacy,ExportCompletion completion,Resource? exportBase=null) : BaseExporter<Activity>
{
    private sealed class Association { internal BaseProvider? Provider; }
    private static readonly System.Runtime.CompilerServices.ConditionalWeakTable<BaseExporter<Activity>,Association> Associations=new();
    private static readonly System.Runtime.CompilerServices.ConditionalWeakTable<BaseProvider,object> ProviderLocks=new();
    public override ExportResult Export(in Batch<Activity> batch)
    {
        bool previous=ExportCallback.Active; ExportCallback.Active=true;
        try
        {
            using var suppress=SuppressInstrumentationScope.Begin();
            var association=Associations.GetOrCreateValue(inner);
            var resource=inner is OtlpTraceExporter && inner.ParentProvider is {} owner && !ReferenceEquals(owner,association.Provider)?
                owner.GetResource():exportBase??ParentProvider?.GetResource()??Resource.Empty;
            var snapshot=privacy.PrepareExport(in batch,resource,AttributeProjection.Limit(inner));
            if(snapshot.Spans.Length==0) return ExportResult.Success;
            var safe=new Batch<Activity>(snapshot.Spans,snapshot.Spans.Length);
            lock(association)
            {
                // BaseExporter has no public provider-association API. Forward its SDK association
                // without taking ownership, and never replace a caller's existing provider.
                if(ParentProvider!=null && (inner.ParentProvider==null || ReferenceEquals(inner.ParentProvider,association.Provider)))
                {
                    (RuntimeLayout.ExporterProvider??throw new MissingMemberException(nameof(BaseExporter<Activity>),nameof(ParentProvider))).SetValue(inner,ParentProvider);
                    association.Provider=ParentProvider;
                }
                if(inner is OtlpTraceExporter)
                {
                    // The caller may share this exporter with another provider. Change only
                    // a detached exporter shell, never its cached resource or association.
                    var shell=(BaseExporter<Activity>)ExportSnapshot.Clone(inner);
                    (RuntimeLayout.OtlpResource??throw new MissingMemberException(nameof(OtlpTraceExporter),"Resource")).SetValue(shell,snapshot.Resource);
                    return shell.Export(in safe);
                }
                // The exporter reads the agent's own provider resource: replace it with this export's swept resource first. The
                // provider is the agent's, so no caller's resource changes. A layout without the member omits this export.
                if(exportBase!=null && ParentProvider is {} own && ReferenceEquals(inner.ParentProvider,own))
                {
                    if(RuntimeLayout.ProviderResource is not { DeclaringType: {} sdk } field || !sdk.IsInstanceOfType(own))
                        throw new MissingMemberException("TracerProviderSdk","Resource");
                    lock(ProviderLocks.GetOrCreateValue(own))
                    {
                        field.SetValue(own,snapshot.Resource);
                        return inner.Export(in safe);
                    }
                }
                return inner.Export(in safe);
            }
        }
        catch { return ExportResult.Failure; }
        finally { completion.Complete(batch.Count); ExportCallback.Active=previous; }
    }
}

internal sealed class TrackingOtlpExporter(OtlpExporterOptions options,AutoProcessor privacy,ExportCompletion completion,bool forceCompatibility=false) : OtlpTraceExporter(options)
{
    private readonly CompatibilityOtlpTransport? _compatibility=forceCompatibility || typeof(Activity).Assembly.GetName().Version!.Major<10?new(options):null;
    internal string LastResult = "not_tested";
    public override ExportResult Export(in Batch<Activity> batch)
    {
        try
        {
            using var suppress=SuppressInstrumentationScope.Begin();
            var snapshot=privacy.PrepareExport(in batch,ParentProvider?.GetResource()??Resource.Empty,AttributeProjection.Limit(this));
            if(snapshot.Spans.Length==0) return ExportResult.Success;
            var safe=new Batch<Activity>(snapshot.Spans,snapshot.Spans.Length);
            ExportResult result;
            if(_compatibility!=null) result=_compatibility.Export(snapshot.Resource,snapshot.Spans)?ExportResult.Success:ExportResult.Failure;
            else
            {
                (RuntimeLayout.OtlpResource??throw new MissingMemberException(nameof(OtlpTraceExporter),"Resource")).SetValue(this,snapshot.Resource);
                result=base.Export(in safe);
            }
            LastResult=result==ExportResult.Success?"accepted":"failed";
            if(result!=ExportResult.Success) TraceAIAuto.Warn("export","Collector unavailable; tracing data may be dropped.");
            return result;
        }
        catch { LastResult="failed"; TraceAIAuto.Warn("export","Collector unavailable; tracing data may be dropped."); return ExportResult.Failure; }
        finally { completion.Complete(batch.Count); }
    }
    protected override void Dispose(bool disposing)
    {
        if(disposing) _compatibility?.Dispose();
        base.Dispose(disposing);
    }
}

/// <summary>Counts batches only after the actual exporter has returned, not when dequeued.</summary>
internal sealed class ExportCompletion
{
    private readonly object _gate=new();
    private long _completed;
    internal void Complete(long count) { lock(_gate) { _completed+=count; Monitor.PulseAll(_gate); } }
    internal bool Wait(long target,int timeout)
    {
        var clock=Stopwatch.StartNew();
        lock(_gate)
        {
            while(_completed<target)
            {
                int remaining=Math.Max(0,timeout-(int)clock.ElapsedMilliseconds);
                if(remaining==0) return false;
                Monitor.Wait(_gate,remaining);
            }
            return true;
        }
    }
}

/// <summary>Apply the selected OTel sampler without setting the shared application's
/// sampled flag. Accepted spans request recording only; only their detached export copies
/// are marked sampled. Private per-Activity decisions preserve parent-based sampling for
/// our own record-only local parents and cannot leak as span attributes.</summary>
internal sealed class ExportSampler(Sampler inner) : Sampler
{
    private readonly string _decisionKey="traceai.sampling."+Guid.NewGuid().ToString("N");
    private ActivityContext Parent(ActivityContext context,Activity? activity)
    {
        // Vendor tracestate can change after OnStart. Restore only our cached ratio,
        // never the decision's stale snapshot of the complete parent tracestate.
        if(!context.IsRemote && activity!=null && activity.TraceId==context.TraceId && activity.SpanId==context.SpanId &&
            activity.GetCustomProperty(_decisionKey) is SamplingResult { Decision: SamplingDecision.RecordAndSample } decision)
            return new ActivityContext(context.TraceId,context.SpanId,context.TraceFlags|ActivityTraceFlags.Recorded,
                Ratio(decision) is {} ratio?RatioSampler.WriteRatio(context.TraceState,ratio):context.TraceState);
        return context;
    }
    internal ActivityContext Context(Activity activity) => Parent(activity.Context,activity);
    public override SamplingResult ShouldSample(in SamplingParameters parameters)
    {
        var parent=Parent(parameters.ParentContext,Activity.Current);
        var decision=inner.ShouldSample(new SamplingParameters(parent,parameters.TraceId,parameters.Name,parameters.Kind,parameters.Tags,parameters.Links));
        return new(decision.Decision==SamplingDecision.RecordAndSample?SamplingDecision.RecordOnly:SamplingDecision.Drop);
    }
    internal void Record(Activity activity) => activity.SetCustomProperty(_decisionKey,Decide(activity));
    private SamplingResult Decision(Activity activity) => activity.GetCustomProperty(_decisionKey) is SamplingResult result?result:Decide(activity);
    internal bool Export(Activity activity) => Decision(activity).Decision==SamplingDecision.RecordAndSample;
    private static double? Ratio(SamplingResult result)
    {
        if(result.Decision==SamplingDecision.RecordAndSample)
            foreach(var pair in result.Attributes??[])
                if(pair.Key==RatioSampler.Attribute && pair.Value is double ratio && RatioSampler.Valid(ratio)) return ratio;
        return null;
    }
    // Return whether a trusted ratio was written so the projection can reserve its slot.
    internal bool ApplyMetadata(Activity original,Activity copy)
    {
        if(!copy.Recorded || Ratio(Decision(original)) is not {} ratio) return false;
        // Only trusted sampler metadata bypasses privacy sanitization. In particular,
        // never restore arbitrary parent tracestate after the privacy fallback cleared it.
        copy.SetTag(RatioSampler.Attribute,ratio);
        copy.TraceStateString=RatioSampler.WriteRatio(copy.TraceStateString,ratio);
        return true;
    }
    private SamplingResult Decide(Activity activity)
    {
        ActivityContext.TryParse(activity.ParentId,activity.TraceStateString,activity.HasRemoteParent,out var context);
        var parent=Parent(context,activity.Parent);
        // These six standard head samplers depend only on the trace id and parent.
        // Re-evaluate at start to retain our decision even when another listener records
        // a span we dropped. No sampling state is kept in a bounded trace-id cache.
        return inner.ShouldSample(new SamplingParameters(parent,activity.TraceId,activity.DisplayName,activity.Kind,activity.TagObjects,activity.Links));
    }
}

/// <summary>Recent trace ids with a value, bounded; the oldest trace is forgotten first.
/// Lookups take no lock.</summary>
internal sealed class TraceMemory(int capacity=4096)
{
    private readonly ConcurrentDictionary<ActivityTraceId,bool> _values=new();
    private readonly Queue<ActivityTraceId> _order=new();
    internal void Set(ActivityTraceId trace,bool value)
    {
        lock(_order)
        {
            if(!_values.ContainsKey(trace))
            {
                _order.Enqueue(trace);
                if(_order.Count>capacity) _values.TryRemove(_order.Dequeue(),out _);
            }
            _values[trace]=value;
        }
    }
    internal bool TryGet(ActivityTraceId trace,out bool value)=>_values.TryGetValue(trace,out value);
}

internal sealed class PrivacyBatchProcessor(BaseExporter<Activity> exporter,ExportSampler? sampler,bool requireRecorded,Func<bool> enabled)
    : BatchExportProcessor<Activity>(exporter,2048,1000,2500,512)
{
    private long _submitted;
    private readonly TraceMemory _aiTraces=new();
    internal long Submitted => Interlocked.Read(ref _submitted);
    public override void OnEnd(Activity data)
    {
        try
        {
            if(!enabled() || data.GetCustomProperty("traceai.suppressed") is true) return;
            // On a supplied provider the application's sampler owns every span. On the
            // agent's own provider the Recorded flag is the application's, never ours.
            if(requireRecorded && !data.Recorded) return;
            if(sampler!=null && !sampler.Export(data)) return;
            // A web request span is sent only when an AI span of the same trace was captured.
            // The AI spans a request causes end before the request does.
            if(data.Source.Name==Agent.WebRequestSource) { if(!_aiTraces.TryGet(data.TraceId,out _)) return; }
            else if(Agent.AiSource(data.Source.Name)) _aiTraces.Set(data.TraceId,true);
            // Include dropped queue entries: telemetry lost to overload must not
            // turn a later Flush into a false claim that all submissions completed.
            Interlocked.Increment(ref _submitted);
            OnExport(data);
        }
        catch { }
    }
}

internal sealed class AutoProcessor : BaseProcessor<Activity>
{
    private readonly AutoConfig _config;
    private readonly TraceConfig _mask;
    private readonly Func<bool> _enabled;
    private readonly ExportSampler? _sampler;
    internal AutoProcessor(AutoConfig config,Func<bool>? enabled=null,ExportSampler? sampler=null)
    {
        _config=config; _enabled=enabled??(()=>true); _sampler=sampler; KnownSecrets.Seed(config);
        // A TraceConfig supplied in code is used as given; the hide switches are read, and an
        // unrecognised value reported, only when they decide what is hidden.
        _mask=config.Options.TraceConfig??FromHideSwitches(config);
    }
    internal static TraceConfig FromHideSwitches(AutoConfig config)
    {
        bool Hidden(string key)=>config.Hide(key)==true;
        bool inputs=Hidden("HIDE_INPUTS"),outputs=Hidden("HIDE_OUTPUTS"),
            inputMessages=Hidden("HIDE_INPUT_MESSAGES"),outputMessages=Hidden("HIDE_OUTPUT_MESSAGES"),
            inputText=Hidden("HIDE_INPUT_TEXT"),outputText=Hidden("HIDE_OUTPUT_TEXT");
        return new TraceConfig {
            HideInputs=inputs, HideOutputs=outputs,
            HideInputMessages=inputMessages, HideOutputMessages=outputMessages,
            HideInputText=inputText, HideOutputText=outputText,
            HideInputImages=Hidden("HIDE_INPUT_IMAGES"), HideEmbeddingVectors=Hidden("HIDE_EMBEDDING_VECTORS"),
            HideLlmInvocationParameters=Hidden("HIDE_LLM_INVOCATION_PARAMETERS"),
            // As in TraceConfig: a recognised FI_HIDE_ERROR_DETAILS value wins, and an unrecognised
            // one hides. When it is not set, any content hide switch also hides error text,
            // because provider errors can echo the prompt.
            HideErrorDetails=config.Hide("HIDE_ERROR_DETAILS")??(inputs||outputs||inputMessages||outputMessages||inputText||outputText),
            Base64ImageMaxLength=int.TryParse(config.Get("BASE64_IMAGE_MAX_LENGTH"),out var max)?Math.Max(0,max):32000
        };
    }
    /// <summary>Error messages, stack traces and status descriptions are omitted; error types stay.</summary>
    internal bool HideErrorDetails=>_mask.HideErrorDetails;
    // Deferred wire spans keep our local parent decision without changing application
    // trace propagation or retaining the Activity until a response body is consumed.
    internal ActivityContext SamplingContext(Activity? parent) => parent==null?default:_sampler?.Context(parent)??parent.Context;
    /// <summary>Custom property holding the FI context captured when an activity started.</summary>
    internal const string ContextProperty="traceai.context";
    public override void OnStart(Activity activity)
    {
        try
        {
            if(!_enabled()) return;
            _sampler?.Record(activity);
            if(InstrumentationSuppression.Active) { activity.SetCustomProperty("traceai.suppressed",true); return; }
            // Never write tags here: application providers can export this same Activity.
            // Only custom properties, which exporters do not read, are set. Mapping and the
            // FI context are applied to the detached export copy (ExportSnapshot).
            bool model=Kind(activity) is "LLM" or "EMBEDDING" or "RERANKER";
            for(var ancestor=activity;!model&&ancestor!=null;ancestor=ancestor.Parent)
                model=ancestor.GetCustomProperty("traceai.model.covered") is true || ancestor.GetTagItem("gen_ai.span.kind") is "LLM" or "EMBEDDING" or "RERANKER" or "GUARDRAIL";
            if(model) activity.SetCustomProperty("traceai.model.covered",true);
            // Wire spans carry the request's context from their own creation.
            if(activity.GetTagItem("traceai.capture.layer") is not "wire" && HostContext.Attributes() is { Length:>0 } context)
                activity.SetCustomProperty(ContextProperty,context);
        }
        catch { }
    }
    internal static string? Kind(Activity a)
    {
        var operation=a.GetTagItem("gen_ai.operation.name") as string??a.OperationName.Split(' ')[0];
        string? kind=operation.ToLowerInvariant() switch {
            "chat" or "generate_content" or "text_completion" or "completion" or "responses" or "transcription" or "text_to_speech" => "LLM",
            "embeddings" or "embedding" or "embed" => "EMBEDDING", "rerank" => "RERANKER",
            "invoke_agent" or "create_agent" => "AGENT", "execute_tool" or "invoke_tool" => "TOOL", _=>null };
        if(kind==null&&a.Source.Name.StartsWith("Microsoft.SemanticKernel")) kind="CHAIN";
        return kind;
    }
    /// <summary>Maps an export copy, never an application Activity.</summary>
    internal static void Map(Activity a)
    {
        if(Kind(a) is {} kind&&a.GetTagItem("gen_ai.span.kind")==null) a.SetTag("gen_ai.span.kind",kind);
        foreach(var (legacy,current) in new[] { ("gen_ai.system","gen_ai.provider.name"),("gen_ai.usage.prompt_tokens","gen_ai.usage.input_tokens"),("gen_ai.usage.completion_tokens","gen_ai.usage.output_tokens") })
            if(a.GetTagItem(current)==null&&a.GetTagItem(legacy) is {} value) a.SetTag(current,value);
        if(a.GetTagItem("gen_ai.usage.total_tokens")==null &&
            a.GetTagItem("gen_ai.usage.input_tokens") is {} input && input is int or long &&
            a.GetTagItem("gen_ai.usage.output_tokens") is {} output && output is int or long)
            a.SetTag("gen_ai.usage.total_tokens",checked(Convert.ToInt64(input)+Convert.ToInt64(output)));
        if(a.Source.Name!=TraceAIAuto.Source.Name) a.SetTag("traceai.capture.layer","library");
    }
    // No mutation on OnEnd either: other providers own the same Activity.
    internal ExportSnapshot PrepareExport(in Batch<Activity> batch,Resource resource,int? attributeLimit=null)
    {
        // A queue-backed OTel Batch is single-pass (enumeration dequeues it).
        var activities=new List<Activity>();
        foreach(var activity in batch) activities.Add(activity);
        string[]? secrets;
        try { secrets=KnownSecrets.ForExport(_config); } catch { secrets=null; }
        // The snapshot hands each cleaned string value to Redact again; such a string is not read a second time.
        var cleaned=new HashSet<object>(ReferenceEqualityComparer.Instance);
        object? Safe(string key,object value,string? operation)
        {
            if(secrets==null) throw new InvalidDataException("Credential privacy unavailable");
            var safe=Mask(key,WirePrivacy.Scrub(value,secrets,path:ScrubPath(key)),false,operation);
            if(safe is string text) cleaned.Add(text);
            return safe;
        }
        string Redact(string text) => secrets==null?throw new InvalidDataException("Credential privacy unavailable"):cleaned.Contains(text)?text:WirePrivacy.ScrubString(text,secrets);
        // The final emit reads escaped spellings against this same snapshot: one registry read per batch.
        return ExportSnapshot.Create(activities,WithRouting(resource),Safe,Redact,EventKey,attributeLimit,HideErrorDetails,
            sampled:_sampler==null?null:_sampler.Export,samplingMetadata:_sampler==null?null:_sampler.ApplyMetadata,secrets:secrets);
    }
    internal Resource WithRouting(Resource resource)=>ResourceBuilder.CreateEmpty()
        .AddAttributes(new Dictionary<string,object> {
            ["eval_tags"]=_config.Get("EVAL_TAGS"),["metadata"]=_config.Get("METADATA"),["semantic_convention"]="fi"
        })
        // Defaults must not erase even unfamiliar application attributes.
        .AddAttributes(resource.Attributes)
        .AddAttributes(new Dictionary<string,object> {
            ["project_name"]=_config.Get("PROJECT_NAME"),["project_type"]=_config.Get("PROJECT_TYPE"),
            ["project_version_name"]=_config.Get("PROJECT_VERSION_NAME"),["project_version_id"]=_config.Get("PROJECT_VERSION_ID")
        }).Build();
    internal Resource SanitizeResource(Resource resource)
    {
        string[]? secrets;
        try { secrets=KnownSecrets.ForExport(_config); } catch { secrets=null; }
        return SanitizeResource(resource,secrets);
    }
    /// <summary>SanitizeResource against a registry snapshot the caller already read. A null snapshot (the registry read failed) makes
    /// every redaction throw, so ExportSnapshot.SanitizeResource falls back closed.</summary>
    internal Resource SanitizeResource(Resource resource,string[]? secrets)
    {
        return ExportSnapshot.SanitizeResource(resource,
            (key,value)=>secrets==null?throw new InvalidDataException("Credential privacy unavailable"):Mask(key,WirePrivacy.Scrub(value,secrets,path:ScrubPath(key)),false),
            text=>secrets==null?throw new InvalidDataException("Credential privacy unavailable"):WirePrivacy.ScrubString(text,secrets));
    }
    /// <summary>The resource exactly as PrepareExport emits it for this provider resource: routed, sanitized, then swept, both steps
    /// against the registry snapshot the caller already read. A null snapshot (the registry read failed) gives the closed fallback:
    /// identity keys only, with closed values.</summary>
    internal Resource ExportResource(Resource resource,string[]? secrets)
    {
        return ExportSnapshot.EmitResource(SanitizeResource(WithRouting(resource),secrets),secrets);
    }
    private static string EventKey(string name,string key) => name switch {
        "gen_ai.user.message" or "gen_ai.system.message" or "gen_ai.tool.message" => "gen_ai.input.messages.0.message.content."+key,
        "gen_ai.assistant.message" or "gen_ai.choice" => "gen_ai.output.messages.0.message.content."+key,
        _=>key
    };
    /// <summary>The FI context session id groups traces. As in the other SDKs, this exact key
    /// is exempt from the credential name rule; registered secrets and credential-shaped
    /// values are still removed from its value.</summary>
    internal const string SessionKey="session.id";
    internal static string ScrubPath(string key)=>key==SessionKey?"":key;
    /// <summary>Applies the hide policy to a value. With <paramref name="replaceSecrets"/> every known secret is replaced and then
    /// the value shapes run, in that order and in one call. Without it neither runs: the caller (the export snapshot, the resource, a
    /// wire span's raw values) replaces them itself, once, from one registry snapshot, and a shape run first could cut a known
    /// secret in two. There is deliberately no default.</summary>
    internal object? Mask(string key,object value,bool replaceSecrets,string? operation=null)
    {
        if(key!=SessionKey && (WirePrivacy.CredentialKey(key)||IsSensitiveKey(key))) return TraceConfig.RedactedValue;
        bool tool=key.StartsWith("gen_ai.tool.",StringComparison.Ordinal);
        bool nativeOutput=key.StartsWith("gen_ai.tool.call.result",StringComparison.Ordinal)||key.StartsWith("gen_ai.tool.output",StringComparison.Ordinal);
        bool toolInput=key.StartsWith("gen_ai.tool.call.arguments",StringComparison.Ordinal)||key.StartsWith("gen_ai.tool.parameters",StringComparison.Ordinal)||
            key.StartsWith("gen_ai.tool.definitions",StringComparison.Ordinal)||key.StartsWith("gen_ai.tool.input",StringComparison.Ordinal)||
            key is "gen_ai.tool.name" or "gen_ai.tool.description" or "gen_ai.tool.type" or "gen_ai.tool.call.id";
        bool nativeInput=key.StartsWith("gen_ai.system_instructions",StringComparison.Ordinal)||toolInput;
        bool input=key.StartsWith("gen_ai.input.",StringComparison.Ordinal)||key.StartsWith("input.",StringComparison.Ordinal)||nativeInput||key.StartsWith("gen_ai.tool.definitions",StringComparison.Ordinal);
        bool output=key.StartsWith("gen_ai.output.",StringComparison.Ordinal)||key.StartsWith("output.",StringComparison.Ordinal)||nativeOutput;
        bool transcript=key=="gen_ai.audio.transcript";
        bool inputText=_mask.HideInputs||_mask.HideInputText;
        bool outputText=_mask.HideOutputs||_mask.HideOutputText;
        // A whole native tool-call envelope can contain both arguments and results.
        // Unclassified tool payloads fail conservatively when either side is hidden.
        if(tool&&!toolInput&&!nativeOutput&&(inputText||outputText||_mask.HideInputMessages||_mask.HideOutputMessages)) return TraceConfig.RedactedValue;
        if(key.StartsWith("gen_ai.request.parameters",StringComparison.Ordinal)&&_mask.HideLlmInvocationParameters) return TraceConfig.RedactedValue;
        bool textField=nativeInput||nativeOutput||key.Contains(".message.content.",StringComparison.Ordinal)||key is "gen_ai.input.messages" or "gen_ai.output.messages" || key.EndsWith(".text",StringComparison.Ordinal)||key.EndsWith(".content",StringComparison.Ordinal)||key.EndsWith(".function.arguments",StringComparison.Ordinal);
        bool transcriptHidden=operation=="text_to_speech"?inputText:operation is "transcription" or "translation"?outputText:inputText||outputText;
        if((input&&(_mask.HideInputs||_mask.HideInputMessages))||(output&&(_mask.HideOutputs||_mask.HideOutputMessages))||
            (input&&_mask.HideInputText&&textField)||(output&&_mask.HideOutputText&&textField)||
            (transcript&&transcriptHidden)||(key=="input.value"&&(inputText||_mask.HideInputMessages||_mask.HideLlmInvocationParameters))||(key=="output.value"&&(outputText||_mask.HideOutputMessages))||
            ((key=="gen_ai.request.parameters"||key.StartsWith("gen_ai.tool.definitions",StringComparison.Ordinal))&&(inputText||_mask.HideInputMessages))) return TraceConfig.RedactedValue;
        // TraceConfig's decision depends only on the key. Never serialize a value
        // just to make that decision (NaN, cycles and custom serializers are valid inputs).
        // Null means omit: error messages and stack traces under HideErrorDetails.
        var decision=_mask.Mask(key,"");
        if(decision==null) return null;
        if(decision==TraceConfig.RedactedValue) return TraceConfig.RedactedValue;
        if(_mask.HideErrorDetails && key=="otel.status_description") return null;
        if(_mask.HideInputImages && (key.Contains("image",StringComparison.OrdinalIgnoreCase)||key.Contains("file_uri",StringComparison.OrdinalIgnoreCase)||key.Contains("fileUri",StringComparison.Ordinal)||key.Contains("file_url",StringComparison.OrdinalIgnoreCase)||key.Contains("file.uri",StringComparison.OrdinalIgnoreCase)||key.Contains("file.url",StringComparison.OrdinalIgnoreCase))) return TraceConfig.RedactedValue;
        string[]? known=null;
        if(replaceSecrets) { try { known=_config.KnownValues(); } catch { return WirePrivacy.Redacted; } }
        value=WirePrivacy.Scrub(value,known,path:ScrubPath(key),shapes:replaceSecrets);
        if(value is string str)
        {
            if(_mask.HideInputImages && WireCore.Parse(System.Text.Encoding.UTF8.GetBytes(str)) is System.Text.Json.Nodes.JsonNode node && node is System.Text.Json.Nodes.JsonObject or System.Text.Json.Nodes.JsonArray)
            { HideImages(node); str=WireCore.J(node); }
            return str;
        }
        if(value is string[] strings) return strings.Select(item=>item==null?null:(string?)Mask(key,item,replaceSecrets,operation)).ToArray();
        if(value is object[] objects) return objects.Select(item=>item==null?null:Mask(key,item,replaceSecrets,operation)).ToArray();
        return value;
    }
    private static bool IsSensitiveKey(string key)
    {
        // Embedding suppression is a separate telemetry policy, not credential or
        // media recognition. S6 names and media are handled only by PrivacyCatalog.
        var normalized=PrivacyCatalog.Normalize(key);
        return normalized is "embedding" or "embeddings" ||
            normalized.Contains("embedding",StringComparison.Ordinal)&&normalized.Contains("vector",StringComparison.Ordinal);
    }
    private static void HideImages(System.Text.Json.Nodes.JsonNode node)
    {
        int remaining=PrivacyCatalog.MaxNodes;
        HideImages(node,0,ref remaining);
    }
    private static void HideImages(System.Text.Json.Nodes.JsonNode node,int depth,ref int remaining)
    {
        if(depth>PrivacyCatalog.MaxDepth || --remaining<0) throw new InvalidDataException("Image privacy budget");
        if(node is System.Text.Json.Nodes.JsonObject obj)
        {
            // Anthropic identifies image blocks by their type, not by the source
            // property's name. Hide the whole payload, including source.url.
            bool imageBlock=WireCore.S(obj["type"]) is "image" or "input_image" or "image_url" ||
                (WireCore.S(obj["mimeType"]??obj["mime_type"])?.StartsWith("image/",StringComparison.OrdinalIgnoreCase)==true);
            foreach(var pair in obj.ToArray())
                if(imageBlock && pair.Key!="type" || pair.Key is "image" or "images" or "image_url" or "input_image" or "inlineData" or "inline_data" or "fileUri" or "file_uri" or "file_url" or "fileData" or "file_data") obj[pair.Key]=TraceConfig.RedactedValue;
                else if(pair.Value!=null)
                {
                    if(WireCore.S(pair.Value) is string text && WireCore.Parse(System.Text.Encoding.UTF8.GetBytes(text)) is System.Text.Json.Nodes.JsonNode nested && nested is System.Text.Json.Nodes.JsonObject or System.Text.Json.Nodes.JsonArray)
                    { HideImages(nested,depth+1,ref remaining); obj[pair.Key]=WireCore.J(nested); }
                    else HideImages(pair.Value,depth+1,ref remaining);
                }
        }
        if(node is System.Text.Json.Nodes.JsonArray arr)
            for(int i=0;i<arr.Count;i++) if(arr[i] is {} item)
            {
                if(WireCore.S(item) is string text && WireCore.Parse(System.Text.Encoding.UTF8.GetBytes(text)) is System.Text.Json.Nodes.JsonNode nested && nested is System.Text.Json.Nodes.JsonObject or System.Text.Json.Nodes.JsonArray)
                { HideImages(nested,depth+1,ref remaining); arr[i]=WireCore.J(nested); }
                else HideImages(item,depth+1,ref remaining);
            }
    }
}
