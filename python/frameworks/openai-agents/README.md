# OpenAI Agents tracing

Trace OpenAI Agents SDK workflows, model calls, tools and handoffs in Future AGI using the SDK's official tracing processor interface.

## Install

Use Python 3.10–3.13 and OpenAI Agents SDK 0.2.6 or later.

```bash
pip install traceAI-openai-agents
```

Set `FI_API_KEY`, `FI_SECRET_KEY` and your own `OPENAI_API_KEY` in your application's environment.

## Trace an agent

```python
from agents import Agent, RunConfig, Runner
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from traceai_openai_agents import OpenAIAgentsInstrumentor

provider = register(
    project_type=ProjectType.OBSERVE,
    project_name="openai_agents_app",
)
OpenAIAgentsInstrumentor().instrument(tracer_provider=provider)

agent = Agent(name="Assistant", instructions="You are a helpful assistant.")
try:
    result = Runner.run_sync(
        agent,
        "Write a haiku about recursion in programming.",
        run_config=RunConfig(
            group_id="recursion-session",
            trace_metadata={"feature": "haiku"},
            trace_include_sensitive_data=False,
        ),
    )
    print(result.final_output)
finally:
    provider.force_flush()
```

Open **openai_agents_app** in Future AGI to inspect the workflow and its child spans.

## Export destinations and lifecycle

`exclusive_processor=True` is the default. Instrumentation replaces **all existing SDK trace processors**, including the default OpenAI tracing exporter. Set `exclusive_processor=False` to preserve them; those processors continue sending data to their configured destinations. This changes tracing destinations, not model API calls.

Configure instrumentation once before running agents. Do not also instrument the underlying OpenAI client for these calls: the Agents processor already records model spans, and a second instrumentor can produce duplicates. The SDK does not provide a public per-processor removal API; `uninstrument()` stops new spans but does not restore processors that were replaced.

Call `provider.force_flush()` after a short script or before terminating your application. Processor `force_flush()` and `shutdown()` also flush the supplied provider. They do not shut it down, because other integrations may share it. Call `provider.shutdown()` only when your application owns that provider and all producers have stopped. Direct users of `FiTracingProcessor(tracer)` can pass `tracer_provider=provider` to enable lifecycle forwarding.

## Captured fields and privacy

- Trace `group_id` becomes `session.id`; trace and supported span metadata are stored as JSON `metadata`.
- Workflow and enclosing spans retain the first available model input and the last completed model output, for both Responses and Chat Completions paths, including streaming.
- Model spans retain token usage (`gen_ai.usage.*`), including explicit zeros. That usage is recorded once, on the model request span. SDK task and turn spans, when the installed SDK supplies them, carry their final usage as `openai.agents.usage.*` with `fi.usage.contribution=none`, so summing `gen_ai.usage.*` across a trace does not count tokens twice.
- Guardrails expose their final `guardrail.triggered` outcome; handoffs retain source and destination agents.
- Audio spans include available text, model settings and format/timing fields. Binary or base64 audio is not exported.

The example disables sensitive model/tool payload capture in the SDK. To include input/output content, use `RunConfig(trace_include_sensitive_data=True)` only with data approved for tracing. SDK privacy settings do not scrub custom metadata, names or every error detail.

For exporter-side input/output masking, pass a `TraceConfig` when instrumenting:

```python
from fi_instrumentation import TraceConfig

OpenAIAgentsInstrumentor().instrument(
    tracer_provider=provider,
    config=TraceConfig(hide_inputs=True, hide_outputs=True),
)
```

Use this in place of the first instrumentation call. Keep secrets out of span names and custom metadata. See the [OpenAI tracing documentation](https://openai.github.io/openai-agents-python/tracing/) for SDK-level controls.

## Tool media and computer-use screenshots (attachments)

Pass the shared manager: `OpenAIAgentsInstrumentor().instrument(tracer_provider=..., attachments=manager)`
(`traceai.init` passes it for you). On the tool's function span, before
`output.value` is written:

- the computer tool's screenshot (`computer_screenshot`), which the SDK records
  on the `computer` function span from openai-agents 0.10.0;
- `ToolOutputImage` / `{"type": "image", "image_url": "data:..."}` and
  `ToolOutputFileContent` with `file_data` (openai-agents 0.4.0+; MCP image
  results become these from 0.8.0), as `tool_result`.

Admitted values become `fi-attachment:<occurrence_id>` in `output.value`.
Nothing is recorded or uploaded when `RunConfig.trace_include_sensitive_data`
is off. Model-call input media is left to the OpenAI instrumentor's own span:
with both enabled, a screenshot is uploaded once as the tool output and once
as the next model input.

Attachments are off unless the provider's attachment manager is enabled
(`fi_instrumentation.register(..., attachment_config=AttachmentConfig(enabled=True))`
or `traceai.init(attachment_config=...)`). Tool media is tool output and
potential model input, so every input and output hide flag
(`hide_inputs`, `hide_outputs` and their message/text variants),
`hide_input_images` for images, and `pii_redaction` deny the upload; they
cannot be relaxed by the server or the core. Uploads follow the
`trace_config=` of the call that gets `attachment_config=`, and the
`FI_HIDE_*` and `FI_PII_REDACTION` variables: give `register()` the same
`trace_config` that you give `init()`. Only typed inline bytes are
read, and only after the manager admitted them; URLs, file IDs, resource URIs
and local paths are never fetched or opened. Call the manager's `flush()`
before a short process exits. Upload completion means "transferred for
validation"; playback needs an authorized occurrence through the media
gateway.
