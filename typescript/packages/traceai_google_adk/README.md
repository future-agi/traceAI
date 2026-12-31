# @traceai/fi-instrumentation-google-adk

Send Google ADK's native agent, model and tool spans to Future AGI without wrapping agent methods.

## Install

Use Node.js 22 or later and ADK 2.4.0 for the native tracing route below.

```sh
npm install @traceai/fi-instrumentation-google-adk @google/adk@2.4.0
```

Set `FI_API_KEY` and `FI_SECRET_KEY` in your environment. Keep your Google model credentials in environment variables as well.

## Configure tracing

Initialize tracing before running your agent. Use this setup once in a standalone Node process, instead of `register()` or ADK's telemetry-provider setup.

```javascript
const { configure } = require("@traceai/fi-instrumentation-google-adk");

const tracing = configure({ projectName: "google-adk-app" });

// Run your existing ADK application here.
// After its final run, flush pending spans:
// await tracing.shutdown();
```

This installs one OpenTelemetry tracer provider and an async context manager. It sends **traces only** to `https://api.futureagi.com/tracer/v1/traces`, with Future AGI authentication and project resource attributes. For another region or a self-hosted deployment, set `FI_BASE_URL` to its base URL, or `FI_TRACES_URL` when the collector has its own address. `FI_COLLECTOR_ENDPOINT`, a full traces URL, is used when neither is set. Use HTTPS. Plain HTTP works for localhost and private hosts, such as a Docker service name or a `10.x` address, and for other hosts with `FI_ALLOW_INSECURE_HTTP=1`. When the address cannot be used, `configure()` prints a warning and exports nothing.

You can also pass `endpoint` as the full traces URL; it wins over the environment, needs HTTPS except on localhost, and `configure()` throws when it is not valid.

Do not also enable ADK's automatic OTLP exporters or install the legacy `GoogleADKInstrumentation` hooks. Two export paths can send duplicate spans or bypass this adapter's privacy settings. The adapter uses ADK's native spans; no OpenTelemetry module loader is needed for ESM applications.

Open **Observe** in Future AGI and select `google-adk-app`. A normal model-and-tool run contains the invocation, agent, model calls and tool calls in one trace.

### Provider error telemetry

ADK 2.4.0 converts provider exceptions into error events without marking its native model span as failed. Exporter configuration alone cannot recover those errors. Register the supported error callback on your runner to mark the **existing** model span as `ERROR`, with model, error type and HTTP status when available:

```javascript
const { BasePlugin, InMemoryRunner } = require("@google/adk");
const { recordGoogleADKModelError } = require("@traceai/fi-instrumentation-google-adk");

class ModelErrorTelemetry extends BasePlugin {
  constructor() { super("traceai_model_errors"); }
  onModelErrorCallback = recordGoogleADKModelError;
}

// Use your existing agent and register telemetry before any recovery plugins.
const runner = new InMemoryRunner({
  agent,
  plugins: [new ModelErrorTelemetry()],
});
```

The same plugin works with `Runner` or an ADK `App`'s plugin list. It neither creates spans nor changes ADK's error events or recovery behavior. Only the failed model span is marked; invocation and agent status remain as ADK reports them. It never records exception messages or stack traces, including in-process. Register it first: a recovery plugin that returns a response stops later callbacks. This callback requires ADK 2.4.0 and an active OpenTelemetry context (installed by `configure()` or your existing provider).

## Content and session privacy

By default, the adapter exports span names, operation/model/tool metadata, timing, status and token counts. It removes native request/response payloads, session identifiers, descriptions, arbitrary events, error messages and stack traces from ADK spans. Agent/tool names and workflow paths remain visible; do not put sensitive data in them. Other instrumentation scopes are not redacted by this adapter.

Opt in separately to content and session correlation:

```javascript
const tracing = configure({
  projectName: "google-adk-app",
  captureContent: true,
  captureSessionId: true,
});
```

`captureContent` maps native model/tool request and response JSON to the input/output fields. `captureSessionId` maps native conversation identifiers to `session.id`. Error messages and stack traces remain excluded. Set privacy environment variables **before** calling `configure()` or constructing `GoogleADKSpanExporter`. Content opt-in does not override these controls:

- `FI_HIDE_INPUTS` / `FI_HIDE_OUTPUTS`: redact the corresponding model and tool payloads.
- `FI_HIDE_INPUT_MESSAGES` / `FI_HIDE_OUTPUT_MESSAGES`: also redact the full corresponding native payload, since it can contain message history outside its main message field.
- `FI_HIDE_INPUT_TEXT` / `FI_HIDE_OUTPUT_TEXT`: redact all string values in the corresponding payload, including nested messages, system instructions and tool arguments/results.
- `FI_HIDE_ERROR_DETAILS`: recognized native error envelopes are always redacted, including tool failures copied into later model history. Content opt-in or setting this flag to `false` cannot relax this native-route default. Machine-readable error type/code/status can remain; arbitrary error details do not.
- `FI_HIDE_INPUT_IMAGES`: redact native inline/file data in inputs.
- `FI_PII_REDACTION`: apply the shared PII scanner to captured JSON. With older `@traceai/fi-core` versions that do not expose the scanner, the adapter hides the full payload instead.

Set a flag to `true` to enable it. Credential-bearing fields (including nested API keys, authorization headers, passwords and access tokens) and Bearer/Basic authorization values are redacted even when no hide flag is set. This is not a guarantee that arbitrary secrets embedded in prose will be recognized; keep content capture disabled when payloads must remain private. Token counts remain available when ADK reports them. The legacy instrumentor's `traceConfig` object does not configure the native route.

ADK 2.5 and later write no message content to their spans by default. To use `captureContent` with these versions, also set ADK's own switch before running your agent:

```sh
export OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=SPAN_ONLY
```

Model input is then recorded as `messages`, `system_instructions` and `tool_definitions`, and model output as a list of messages. These versions report no overall token total and no audio or image token breakdown.

ADK 2.4 captures message content in its in-process spans by default. This adapter removes it before sending those spans through its exporter. Set `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false` before running ADK if content must not enter in-process spans at all. In that mode, content opt-in cannot recover payloads; ADK's native counters omit provider-side tool-use prompts from input and thinking tokens from output.

When native response usage metadata is available, `gen_ai.usage.input_tokens` includes `promptTokenCount` plus any reported `toolUsePromptTokenCount`. For example, 100 prompt tokens and 300 provider-side tool-use prompt tokens produce 400 input tokens. Cached input (`gen_ai.usage.cache_read_tokens`) and modality breakdowns are subsets, not extra tokens to add or subtract. Repeated streaming usage summaries are not accumulated. Output includes thinking tokens, and the reported overall total is preserved. Zero counts remain zero; invalid, incomplete or overflowing reported input components do not produce a complete input count. The adapter does not invent missing usage or prices, including tool-use and cached counts when native content capture is disabled.

## Existing OpenTelemetry applications

Keep your existing provider and wrap its trace exporter with `GoogleADKSpanExporter` before constructing your span processor:

```javascript
const { GoogleADKSpanExporter } = require("@traceai/fi-instrumentation-google-adk");

const adkExporter = new GoogleADKSpanExporter(yourTraceExporter, {
  captureContent: false,
  captureSessionId: false,
});
// Use adkExporter, rather than yourTraceExporter, in your existing span processor.
```

Your existing exporter remains responsible for its endpoint and authentication; the provider remains responsible for `project_name` and `project_type: "observe"` resource attributes. Wrap every export path that must apply this privacy policy. The wrapper neither creates spans nor changes trace/parent identifiers.

## Migrate from legacy hooks

`GoogleADKInstrumentation`, `manuallyInstrument()`, `enable()` and `disable()` remain available for existing applications, with a deprecation warning. Their old module filters are unchanged; they are not ADK 2.x support. Replace the legacy setup with `configure()` for ADK 2.4.0, or wrap your existing exporter. Native setup refuses already-patched processes; restart after removing the old setup. Legacy hooks enabled after `configure()` do not patch the module.

ADK 0.1.0 emits only basic invocation/agent spans and does not preserve their parent relationship. Upgrade ADK for model/tool coverage and correlated traces. This adapter does not manufacture spans missing from the framework.

## License

Apache-2.0.
