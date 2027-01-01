using System.Diagnostics;
using System.Reflection;
using System.Text.Json;
using FIInstrumentation.Export;
using FIInstrumentation.Types;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;

namespace FIInstrumentation;

/// <summary>
/// Static entry point for initializing FI tracing.
/// Combines Python register() and Java TraceAI.init().
/// </summary>
public static class TraceAI
{
    private static readonly string Version = typeof(TraceAI).Assembly
        .GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion.Split('+')[0]
        ?? typeof(TraceAI).Assembly.GetName().Version?.ToString(3)
        ?? "unknown";
    private const string InstrumentationName = "fi-instrumentation";

    private static readonly object s_lock = new();
    private static TracerProvider? s_tracerProvider;
    private static FITracer? s_tracer;
    private static ActivitySource? s_activitySource;

    /// <summary>
    /// Primary entry point. Creates a TracerProvider, configures exporters, and returns an FITracer.
    /// </summary>
    /// <remarks><c>OTEL_EXPORTER_OTLP_HEADERS</c> and <c>OTEL_EXPORTER_OTLP_TRACES_HEADERS</c> are for the application's other OpenTelemetry
    /// exporters: traceAI neither reads nor sends them.</remarks>
    /// <exception cref="FiKeyRefusedException">The keys may not go to the endpoint (see <see cref="FiKeyTransport.Decide"/>). The message names the
    /// setting to change and no value; nothing is sent and no provider is created.</exception>
    public static FITracer Register(Action<RegisterOptions>? configure = null)
    {
        lock (s_lock)
        {
            if (s_tracer != null)
                return s_tracer;

            var options = new RegisterOptions();
            configure?.Invoke(options);

            return Initialize(options);
        }
    }

    /// <summary>
    /// Initialize from environment variables only (FI_TRACES_URL or FI_BASE_URL, FI_API_KEY, etc.).
    /// </summary>
    public static FITracer RegisterFromEnvironment()
    {
        return Register(opts =>
        {
            opts.ProjectName = Settings.GetProjectName();
            opts.ProjectVersionName = Settings.GetProjectVersionName();
            opts.ApiKey = Settings.GetApiKey();
            opts.SecretKey = Settings.GetSecretKey();
        });
    }

    /// <summary>
    /// Shuts down the TracerProvider, flushing any remaining spans.
    /// </summary>
    public static void Shutdown()
    {
        lock (s_lock)
        {
            s_tracerProvider?.Dispose();
            s_activitySource?.Dispose();
            s_tracerProvider = null;
            s_activitySource = null;
            s_tracer = null;
        }
    }

    /// <summary>
    /// Returns the current FITracer if registered, or null.
    /// </summary>
    public static FITracer? GetTracer()
    {
        lock (s_lock)
        {
            return s_tracer;
        }
    }

    /// <summary>
    /// The evaluation tags as dictionaries, or null when there are none to send. Python and TypeScript refuse tags on an
    /// observe project and repeated names; here they are left out with a message, so that Register keeps working.
    /// </summary>
    private static List<Dictionary<string, object?>>? TagsToSend(RegisterOptions options)
    {
        var tags = options.EvalTags?.Where(tag => tag != null).ToList();
        if (tags is not { Count: > 0 })
            return null;
        if (options.ProjectType == ProjectType.Observe)
        {
            Console.Error.WriteLine("[traceAI] Evaluation tags are for experiment projects and are not sent for an observe project.");
            return null;
        }
        var names = new HashSet<string>();
        var result = new List<Dictionary<string, object?>>();
        foreach (var tag in tags.Select(tag => tag.ToDict()))
        {
            if (names.Add((string)tag["custom_eval_name"]!))
                result.Add(tag);
            else
                Console.Error.WriteLine($"[traceAI] More than one evaluation tag is named '{tag["custom_eval_name"]}'; only the first one is sent. Set CustomEvalName to send both.");
        }
        return result;
    }

    private static void AddJson(ResourceBuilder resourceBuilder, string key, object? value)
    {
        if (value == null)
            return;
        try
        {
            resourceBuilder.AddAttributes(new Dictionary<string, object> { [key] = JsonSerializer.Serialize(value) });
        }
        catch (Exception)
        {
            // A value the application gave must not stop Register.
            Console.Error.WriteLine($"[traceAI] {key} cannot be written as JSON and is not sent.");
        }
    }

    private static FITracer Initialize(RegisterOptions options)
    {
        var projectName = options.ProjectName ?? Settings.GetProjectName();
        var traceConfig = options.TraceConfig ?? TraceConfig.Builder().Build();

        // Build resource with project attributes
        var resourceBuilder = ResourceBuilder.CreateDefault()
            .AddService(serviceName: projectName, serviceVersion: Version)
            .AddAttributes(new Dictionary<string, object>
            {
                ["project_name"] = projectName,
                ["project_type"] = options.ProjectType.ToValue(),
            });

        if (!string.IsNullOrEmpty(options.ProjectVersionName))
            resourceBuilder.AddAttributes(new Dictionary<string, object>
            {
                ["project_version_name"] = options.ProjectVersionName!,
            });

        // JSON text, as the Python and TypeScript SDKs send them.
        AddJson(resourceBuilder, "eval_tags", TagsToSend(options));
        if (options.Metadata is { Count: > 0 } metadata)
            AddJson(resourceBuilder, "metadata", metadata);

        // Build auth headers
        var headers = BuildHeaders(options);

        // The destination of the keys is decided before anything is attached to a request: a Future AGI host is TLS only, another host may be
        // plaintext with one warning unless FI_ALLOW_INSECURE_HTTP=0 refuses it, and no redirect takes the keys to another host.
        var carriesKeys = headers.Any(h => (h.Key.Equals("X-Api-Key", StringComparison.OrdinalIgnoreCase) || h.Key.Equals("X-Secret-Key", StringComparison.OrdinalIgnoreCase)) && !string.IsNullOrEmpty(h.Value));
        var target = options.Endpoint
            ?? (options.Transport == Transport.Grpc ? Settings.FindGrpcEndpoint() : Settings.FindCollectorEndpoint());
        // Null when the variable of the address is blank, or when another host is named and its gRPC address is not: the spans
        // then go nowhere, never to a host nobody named.
        FiKeyDecision? decision;
        try
        {
            decision = target == null ? null : FiKeyTransport.Decide(options.Transport == Transport.Grpc ? target : Settings.TracesAddress(target),
                options.Transport == Transport.Grpc, carriesKeys, options.AllowInsecureHttp);
        }
        catch (FiKeyRefusedException refused) when (options.Endpoint == null)
        {
            // The address came from this variable (the default addresses are never refused), so the message says where to change it.
            var variable = options.Transport == Transport.Grpc ? "FI_GRPC_URL" : Settings.GetTracesUrl() != null ? "FI_TRACES_URL" : "FI_BASE_URL";
            throw new FiKeyRefusedException(refused.Code, variable + ": " + refused.Message);
        }
        if (decision == null) WarnNoAddress(options.Transport == Transport.Grpc);

        // Build TracerProvider
        var builder = Sdk.CreateTracerProviderBuilder()
            .SetResourceBuilder(resourceBuilder)
            .SetSampler(SamplingConfiguration.Wrap(options.Sampler ?? SamplingConfiguration.Create(
                SamplingConfiguration.ParseRate(Environment.GetEnvironmentVariable("FI_SAMPLE_RATE")))))
            .AddSource(InstrumentationName)
            .AddProcessor(new FISpanProcessor());

        // Add exporter based on transport
        var endpoint = options.Transport == Transport.Grpc
            ? decision?.Endpoint
            : target;

        if (endpoint == null || decision == null)
        {
            // No exporter: see WarnNoAddress.
        }
        else if (options.Transport == Transport.Grpc)
        {
            builder.AddOtlpExporter(exporterOptions =>
            {
                exporterOptions.Endpoint = new Uri(endpoint);
                exporterOptions.Protocol = OtlpExportProtocol.Grpc;
                if (headers.Count > 0)
                    exporterOptions.Headers = string.Join(",", headers.Select(h => $"{h.Key}={h.Value}"));
                if (options.Batch)
                {
                    exporterOptions.ExportProcessorType = ExportProcessorType.Batch;
                    exporterOptions.BatchExportProcessorOptions = new BatchExportActivityProcessorOptions
                    {
                        MaxExportBatchSize = 512,
                        ScheduledDelayMilliseconds = 5000,
                    };
                }
                else
                {
                    exporterOptions.ExportProcessorType = ExportProcessorType.Simple;
                }
                // Last, so the client carries the exporter's own timeout (a custom factory replaces the default one that sets it).
                exporterOptions.HttpClientFactory = FiKeyTransport.HttpClientFactory(decision, exporterOptions.TimeoutMilliseconds);
            });
        }
        else
        {
            // HTTP — use OTLP HTTP exporter
            builder.AddOtlpExporter(exporterOptions =>
            {
                // The target with the traces path; the decision makes the http:// address of a Future AGI host https://.
                exporterOptions.Endpoint = new Uri(decision.Endpoint);
                exporterOptions.Protocol = OtlpExportProtocol.HttpProtobuf;
                if (headers.Count > 0)
                    exporterOptions.Headers = string.Join(",", headers.Select(h => $"{h.Key}={h.Value}"));
                if (options.Batch)
                {
                    exporterOptions.ExportProcessorType = ExportProcessorType.Batch;
                    exporterOptions.BatchExportProcessorOptions = new BatchExportActivityProcessorOptions
                    {
                        MaxExportBatchSize = 512,
                        ScheduledDelayMilliseconds = 5000,
                    };
                }
                else
                {
                    exporterOptions.ExportProcessorType = ExportProcessorType.Simple;
                }
                // Last, so the client carries the exporter's own timeout (a custom factory replaces the default one that sets it).
                exporterOptions.HttpClientFactory = CollectorRedirects.HttpClientFactory(decision, exporterOptions.TimeoutMilliseconds);
            });
        }

        // Console exporter for debugging
        if (options.EnableConsoleExporter)
            builder.AddConsoleExporter();

        s_tracerProvider = builder.Build();
        s_activitySource = new ActivitySource(InstrumentationName, Version);
        s_tracer = new FITracer(s_activitySource, traceConfig);

        if (options.Verbose)
            Console.WriteLine($"[FI] Tracer registered for project '{projectName}' -> {endpoint?.Split('?')[0] ?? "no export"}");

        return s_tracer;
    }

    private static readonly HashSet<string> s_warnedAddresses = [];

    /// <summary>One line per blank variable or other host and process; that on gRPC in the words of the Python and TypeScript packages.</summary>
    private static void WarnNoAddress(bool grpc)
    {
        var blank = Settings.BlankAddress(grpc);
        var host = Settings.OtherHost() ?? "";
        if (!s_warnedAddresses.Add(blank ?? host)) return;
        try
        {
            Console.Error.WriteLine(blank != null
                ? $"[traceAI] {blank} is set but empty, so no traces are sent. Give it the address of your Future AGI server, or remove it to send to the Future AGI cloud."
                : $"[traceAI] gRPC export is off: FI_BASE_URL or FI_TRACES_URL names another host ({host}) and FI_GRPC_URL is not set. "
                + "No spans are sent over gRPC. Set FI_GRPC_URL to the gRPC address of your Future AGI server, or use HTTP export, which works without it.");
        }
        catch { }
    }

    private static Dictionary<string, string> BuildHeaders(RegisterOptions options)
    {
        var headers = new Dictionary<string, string>();

        // From RegisterOptions
        if (options.Headers != null)
        {
            foreach (var (key, value) in options.Headers)
                headers[key] = value;
        }

        // Auth headers
        var apiKey = options.ApiKey ?? Settings.GetApiKey();
        var secretKey = options.SecretKey ?? Settings.GetSecretKey();

        if (!string.IsNullOrEmpty(apiKey))
            headers["X-Api-Key"] = apiKey;
        if (!string.IsNullOrEmpty(secretKey))
            headers["X-Secret-Key"] = secretKey;

        // Project name header
        var projectName = options.ProjectName ?? Settings.GetProjectName();
        headers["fi-project-name"] = FiKeyTransport.IsPlainHeaderText(projectName) ? projectName : FiKeyTransport.EncodedHeaderText(projectName);

        return headers;
    }
}

/// <summary>
/// Configuration options for TraceAI.Register().
/// </summary>
public class RegisterOptions
{
    public string? ProjectName { get; set; }
    public ProjectType ProjectType { get; set; } = ProjectType.Experiment;
    public string? ProjectVersionName { get; set; }
    public List<EvalTag>? EvalTags { get; set; }
    public Dictionary<string, object>? Metadata { get; set; }
    public bool Batch { get; set; } = true;
    public bool SetGlobalTracerProvider { get; set; } = true;
    public Dictionary<string, string>? Headers { get; set; }
    public Transport Transport { get; set; } = Transport.Http;
    public string? Endpoint { get; set; }
    public string? ApiKey { get; set; }
    public string? SecretKey { get; set; }
    public TraceConfig? TraceConfig { get; set; }
    /// <summary>Sampler for the provider created by Register. Overrides FI_SAMPLE_RATE and
    /// OTEL_TRACES_SAMPLER. A repeated Register call leaves the existing provider unchanged.</summary>
    public Sampler? Sampler { get; set; }
    public bool Verbose { get; set; } = true;
    public bool EnableConsoleExporter { get; set; }
    /// <summary>Says that a self-hosted collector with an http:// address is intended, which leaves out the warning (FI_ALLOW_INSECURE_HTTP=1 does the same).
    /// Loopback needs no setting and a Future AGI host is always TLS.</summary>
    public bool AllowInsecureHttp { get; set; }
}
