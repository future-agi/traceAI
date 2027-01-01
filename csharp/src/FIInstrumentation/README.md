# traceAI for .NET

`fi-instrumentation-otel` provides OpenTelemetry tracing for .NET AI applications.
Create typed LLM, agent, tool, and retrieval spans, propagate trace context, and
export telemetry to Future AGI over OTLP.

[Documentation](https://docs.futureagi.com/docs/tracing) · [Source](https://github.com/future-agi/traceAI/tree/dev/csharp/src/FIInstrumentation) · [Issues](https://github.com/future-agi/traceAI/issues)

## Install

This package targets .NET 10.

```sh
dotnet add package fi-instrumentation-otel
```

Set `FI_API_KEY`, `FI_SECRET_KEY`, and `FI_PROJECT_NAME` in your environment before
starting the application. Keep credentials outside source control.

Spans go to `https://api.futureagi.com`, or to the address in `FI_BASE_URL`. When the
trace collector has a different address, as on self-hosted Docker installs, set
`FI_TRACES_URL`, with or without the path: it is used in place of `FI_BASE_URL`. A
`/tracer/v1/traces` or `/v1/traces` at the end is replaced by `/tracer/v1/traces`; a path in
front of it and a query stay. An `Endpoint` set in code comes first. Write the address with `http://` or
`https://`; `Register` stops with an error that names the variable when it cannot be read.

When `FI_BASE_URL` is set but empty, no traces are sent, one line on the error output says so, and your
application runs on. The same holds for an empty `FI_GRPC_URL` with `Transport.Grpc`. Remove the variable
to send to the Future AGI cloud. An empty `FI_TRACES_URL` counts as not set.

A redirect of the collector with HTTP 307 or 308 is followed on the same host, on any port, but never
from `https://` to `http://`. Any other redirect is not followed, so your keys never go to another
host; one line on the error output says why. Set the final address then.

`OTEL_EXPORTER_OTLP_HEADERS` and `OTEL_EXPORTER_OTLP_TRACES_HEADERS` are for your other
OpenTelemetry exporters: traceAI neither reads nor sends them.

With `Transport.Grpc`, spans go to the address in `FI_GRPC_URL`. Set it whenever
`FI_BASE_URL` or `FI_TRACES_URL` names another host than the default one: without it no
spans are sent over gRPC, and one warning says so. HTTP, the default transport, needs no
`FI_GRPC_URL`.

## Quick start

```csharp
using FIInstrumentation;
using FIInstrumentation.Types;

var tracer = TraceAI.Register(options => options.ProjectType = ProjectType.Observe);
try
{
    tracer.Trace("example", FISpanKind.Chain, span =>
    {
        // Put your application work here.
    });
}
finally
{
    TraceAI.Shutdown();
}
```

`ProjectType.Observe` sends the traces to an Observe project with your project name.
Without it, `Register` and `RegisterFromEnvironment` use `ProjectType.Experiment`.

This creates a manual span, not an LLM request. Provider SDKs and their credentials
remain the application's responsibility. Use `TraceAI.Register` to configure
tracing in code, and `TraceConfig` to control sensitive attribute capture.
`TraceAI.Shutdown()` flushes pending telemetry when the application exits. A tracer that is
used after it runs your work without a span and writes one warning on the error output.

`TraceAI.Register(options => options.Sampler = new OpenTelemetry.Trace.AlwaysOffSampler())`
selects a custom OpenTelemetry sampler for the provider that registration creates.
Without this option, `FI_SAMPLE_RATE` selects parent-based ratio sampling (clamped
to 0–1) and wins over `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG`. Otherwise,
the six standard OTel sampler names are supported; unset or invalid configuration
uses `ParentBased(TraceIdRatio(1.0))`, with one warning for invalid configuration.
Repeated registration keeps the existing provider and sampler. Dropped spans do
not interrupt the application's traced operations.

On traceAI-created providers, sampled spans whose keep probability is known carry
`fi.sampling.ratio`, a double strictly between 0 and 1; absent means 1.0 for estimated
counts and costs (custom samplers, full-rate roots, and dropped/record-only spans
are not stamped). Ratio decisions propagate `fi=r:<ratio>` in W3C `tracestate`,
preserving other entries; parent-based children of sampled local or remote parents
inherit only a valid upstream `fi` ratio, regardless of the local root rate (including
0 or 1). This includes the default and `parentbased_always_on`/`parentbased_always_off`.
Non-parent-based samplers never copy upstream ratios; fractional `traceidratio`
decisions stamp their own rate. A register sampler option is recognized only when
produced by traceAI's own sampling factory, and
application-owned providers remain untouched.

## Tool spans

`span.SetTool(name, description, parameters, toolCallId: callId)` or `span.SetToolCallId(callId)` records the model's tool call id as `gen_ai.tool.call.id`, which ties the tool span to the tool call that requested it.

## Hide sensitive content

Configure masking before registering your tracer:

```csharp
var config = TraceConfig.Builder()
    .HideInputs()
    .HideOutputs()
    .Build();

var tracer = TraceAI.Register(options =>
{
    options.ProjectType = ProjectType.Observe;
    options.TraceConfig = config;
});
```

These flags also default from `FI_HIDE_INPUTS` and `FI_HIDE_OUTPUTS`. Hidden values
are replaced with `__REDACTED__` before object serialization. Masking applies to
`FISpan` convenience methods, every `SetAttribute` overload, and context attributes
applied by the tracer. Input hiding covers semantic input content such as tool
arguments, system instructions, retrieval queries and prompt-template variables;
output hiding covers tool results and retrieved documents. Flattened descendants
of these fields are covered too. Model names, token counts, tool IDs and
prompt-template names remain available. Content fields that can contain either
direction, such as audio transcripts and aggregate tool calls, are hidden when
either direction is private.

Use `FI_HIDE_INPUT_MESSAGES` or `FI_HIDE_OUTPUT_MESSAGES` to hide message attributes
and their flattened descendants. `FI_HIDE_INPUT_TEXT` and `FI_HIDE_OUTPUT_TEXT`
hide message text; `FI_HIDE_INPUT_IMAGES` hides input images and screenshots.
When a message or content block is stored as one JSON value, text or image hiding
redacts that whole value, including its metadata. For flattened attributes, these
narrower flags preserve sibling metadata and other content types.
`FI_HIDE_EMBEDDING_VECTORS` hides embedding vectors, including indexed values.

Error messages and stack traces can contain the same sensitive content. By
default, enabling any of these input/output hiding flags, except
`FI_HIDE_INPUT_IMAGES` and `FI_HIDE_EMBEDDING_VECTORS`, also omits error details:
status descriptions, `error.message`, `exception.message`, and
`exception.stacktrace`. Error status and exception types remain available.
Set `FI_HIDE_ERROR_DETAILS=true` or call `.HideErrorDetails()` to hide error details
without hiding inputs or outputs. An explicit `false` keeps error details even
when content hiding is enabled; use that override only if those details are safe
to export. Builder methods override their environment defaults.

`FISpan.SetError` writes `<redacted>` in place of a credential in these error details:
words with the form of a key (model provider, payment, code host, chat and cloud keys,
JSON web tokens, private keys, `Bearer` values), and the values of the usual provider
key variables, such as `OPENAI_API_KEY`, `AZURE_OPENAI_API_KEY` or `COHERE_API_KEY`,
whatever their form. The variables are read once and never logged. A value counts as a
key when it has at least 16 characters, 8 different ones, a letter and a digit, and is
not a URL, a file path or text with spaces; it is replaced where no letter or digit
touches it, so placeholders such as `your-api-key-here` and longer words stay as they
are. The exception your application receives is unchanged.

These controls apply to the `FISpan` API and context attributes added by `FITracer`.
Writing directly to its underlying
`Activity`, or using another instrumentation library, bypasses this masking.

## Suppress tracing for sensitive work

Wrap work that must not create FI spans in `SuppressTracing`. Your operations still
run and return results or throw their original exceptions. Newly created FI spans
do not capture or serialize values.

```csharp
using FIInstrumentation.Context;

using (new SuppressTracing())
{
    tracer.Chain("private-operation", span =>
    {
        // Put sensitive application work here.
    });
}
```

Suppression flows across `await` and into child tasks. Nested scopes keep the outer
scope suppressed until it ends. It also uses OpenTelemetry's native suppression
scope, and FI spans respect an existing `SuppressInstrumentationScope`.

This prevents **new** spans; it does not erase existing spans or stop you from
adding data to an already active span. Other telemetry libraries must honor
OpenTelemetry suppression to be covered. A suppressed `FISpan.Activity` is an
unstarted placeholder: do not call `Start()` on it or use it as a parent.

## License

Apache-2.0. The package icon is the Future AGI GitHub organization's logo.
