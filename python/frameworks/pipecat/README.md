# Pipecat OpenTelemetry integration

Send Pipecat's native conversation, turn and service spans to Future AGI. Pipecat creates the spans; this package maps their input/output, tool, token and conversation attributes for **Observe** without adding a second span producer.

## Install

Use an existing Pipecat bot with its services and transport configured. Keep the extras your bot needs in addition to `tracing`.

```bash
pip install --upgrade traceAI-pipecat "fi-instrumentation-otel>=1.2.2" "pipecat-ai[tracing]"
```

## Configure authentication

```bash
export FI_API_KEY="your-futureagi-api-key"
export FI_SECRET_KEY="your-futureagi-secret-key"
```

For self-hosted Future AGI, also set `FI_BASE_URL` to your collector origin.

**Content privacy:** Native Pipecat spans can contain transcripts, prompts, model output, synthesized text, tool arguments/results and error details. They are exported unless a setting hides them. To remove all of this content, also from the native attributes, set **both** `FI_HIDE_INPUTS` and `FI_HIDE_OUTPUTS` to `true` before you create the exporter, and use `fi-instrumentation-otel` 1.2.2 or newer. With 1.1.0, system instructions and the arguments and results of tools are still exported.

- One of the two settings is not enough. What the caller said is the *output* of the speech-to-text span, so `FI_HIDE_INPUTS` alone still exports it. Synthesized text is the *input* of the text-to-speech span.
- `FI_HIDE_INPUT_TEXT`, `FI_HIDE_INPUT_MESSAGES`, `FI_HIDE_OUTPUT_TEXT` and `FI_HIDE_OUTPUT_MESSAGES` cover the text of messages, transcripts and synthesized speech only. System instructions and the arguments and results of tools can still be exported.
- Each of these settings also hides error details. `FI_HIDE_ERROR_DETAILS` hides error details only.
- With all of these settings on, the names and definitions of tools, the settings and parameters of services, and identifiers are still exported.

The settings apply to `MappedSpanExporter` and to the exporters and helpers below. Any other exporter on the same provider receives the original spans.

## Configure one exporter

Run this once at startup, before constructing your pipeline. Pass the mapped exporter directly to `register()` instead of inspecting or replacing a running provider's processors.

```python
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from fi_instrumentation.otel import HTTPSpanExporter
from traceai_pipecat import MappedSpanExporter

exporter = HTTPSpanExporter(timeout=10.0)
trace_provider = register(
    project_type=ProjectType.OBSERVE,
    project_name="Pipecat Voice App",
    span_exporter=MappedSpanExporter(exporter),
    set_global_tracer_provider=True,
    verbose=False,
)
```

`MappedSpanExporter` retains the configured exporter itself, including explicit headers, timeout, compression, TLS settings and custom session. It forwards export results, flushes and shutdown. Attach only the wrapper, not both exporters. When using the provider above, do not separately call Pipecat's `setup_tracing()` or install another exporter for the same destination.

With `fi-instrumentation-otel` newer than 1.5.2, the Future AGI exporter applies the hide settings as well, also those given to `register(trace_config=...)`, and hides more than the list under "Content privacy" says. `FI_HIDE_INPUTS`, `FI_HIDE_INPUT_TEXT` and `FI_HIDE_INPUT_MESSAGES` each hide what the caller said on every span, system instructions, the arguments and definitions of tools, and the `prompt` and `instructions` in the settings of a service. `FI_HIDE_OUTPUTS`, `FI_HIDE_OUTPUT_TEXT` and `FI_HIDE_OUTPUT_MESSAGES` each hide tool results too.

Enable Pipecat's native tracing and turn tracking in your existing pipeline worker, then run your bot normally. See the [Pipecat tracing guide](https://docs.pipecat.ai/server/utilities/opentelemetry) for the API matching your Pipecat version.

After the runner stops and its conversation spans end, flush and shut down once:

```python
trace_provider.force_flush()
trace_provider.shutdown()
```

Open **Observe** and select **Pipecat Voice App**. Available service, model and usage fields depend on what your bot emits.

### gRPC

Install `fi-instrumentation-otel[grpc]>=1.2.2`. Use `MappedSpanExporter(GRPCSpanExporter(...))` with the same setup, importing `GRPCSpanExporter` from `fi_instrumentation.otel`. Set `FI_GRPC_URL` for a self-hosted gRPC collector, or pass an explicit endpoint and TLS configuration to the exporter.

### Existing applications

The `enable_http_attribute_mapping()`, `enable_grpc_attribute_mapping()` and `enable_fi_attribute_mapping(Transport.HTTP)` helpers remain supported. Call the appropriate helper after registering your global provider and **before** producing spans. They wrap existing FI exporters without reconstructing their options. Repeated calls do not stack wrappers; `True` also means a matching exporter was already mapped. `False` means no matching exporter could be mapped.

These compatibility helpers inspect OpenTelemetry processor internals. Prefer explicit `MappedSpanExporter` composition for new applications.

## API reference

- `MappedSpanExporter(exporter)`: wrap any configured OpenTelemetry `SpanExporter`; the wrapper owns its lifecycle through the processor. Do not shut down the delegate separately.
- `create_mapped_http_exporter(endpoint=None, headers=None, **kwargs)`: create a mapped FI HTTP exporter; forward HTTP options such as `timeout`, `compression`, `session` and TLS settings unchanged.
- `create_mapped_grpc_exporter(endpoint=None, headers=None, **kwargs)`: create a mapped FI gRPC exporter; forward options such as `timeout`, `insecure`, `credentials` and `compression` unchanged.
- `MappedHTTPSpanExporter`, `MappedGRPCSpanExporter` and `BaseMappedSpanExporter`: existing exporter classes remain available.

## Troubleshooting

- **No spans:** enable native tracing in your pipeline and use one global provider. Mapping does not create spans itself.
- **No matching exporter:** for compatibility helpers, call `register()` first with `set_global_tracer_provider=True` and choose the matching HTTP or gRPC helper.
- **Last spans are missing:** let the runner finish, then flush and shut down the provider. Do not shut it down after each conversation in a shared process.
- **Sensitive content appears:** set both `FI_HIDE_INPUTS` and `FI_HIDE_OUTPUTS` to `true` before you create the exporter, with `fi-instrumentation-otel` 1.2.2 or newer. See content privacy above for what each setting covers and what stays. If no such data may leave your application in any form, leave native tracing off.
