# Configuration reference

[Back to quick start](../README.md) · [Framework recipes](FRAMEWORKS.md) · [Capture and privacy internals](ARCHITECTURE.md)

Configure the agent before its first preload or `init()` call. The first configuration is process-wide and terminal, including after failed initialization or shutdown. Restart to change it. `init()` returns the selected tracer provider, or `undefined` if disabled/failed; it does not return a report.

## Environment and init options

Unless noted, precedence is **code option → environment → `futureagi.toml` → default**. Code options go directly into `init(options)`; privacy options go under `traceConfig`. Lists in environment variables are comma-separated, case-insensitive names from the [coverage table](../README.md#library-coverage), plus `wire` and `http`. The denylist wins.

| Environment | `init()` option | Default and behavior |
| --- | --- | --- |
| `TRACEAI_DESTINATION` / `FI_DESTINATION` | `destination` | `futureagi`; set to `omega` for the opt-in Omega OTLP/HTTP JSON trace preset (no FI credentials required; FI keys are never sent to Omega). Another value in a variable or the file gives one warning and is ignored, so traces go to Future AGI. Together with an Omega endpoint, or passed to `init()`, it disables initialization instead. File key: `destination` |
| `OMEGA_OTLP_ENDPOINT` / `OMEGA_OTLP_TRACES_ENDPOINT` | `omegaEndpoint` | Unset; required when `destination` is `omega`. Accepts `https://` or literal loopback `http://` (`localhost`, `127.0.0.1`, `[::1]`) without embedded credentials, queries or fragments; defaults an empty or `/` path to `/v1/traces`. An implicit `futureagi.toml` cannot redirect a token supplied from code or environment. File key: `omega_endpoint` |
| `OMEGA_OTLP_TOKEN` / `OMEGA_TRACE_TOKEN` | `omegaToken` | Unset; required non-empty single-line auth token when `destination` is `omega` (masked in reports and registered for secret redaction). File key: `omega_token` |
| `OMEGA_OTLP_TOKEN_HEADER` | `omegaTokenHeader` | `authorization` (sent as `Bearer <token>`); optional single-token header name (for example `x-bridge-trace-token`) when `destination` is `omega`. Forbidden headers such as `x-api-key` and `x-secret-key` are rejected. File key: `omega_token_header` |
| `FI_API_KEY` | `apiKey` | Unset; resolved as a pair with the secret key |
| `FI_SECRET_KEY` | `secretKey` | Unset; required with API key only for the default FI route |
| `FI_BASE_URL` | `baseUrl` | `https://api.futureagi.com`; base or full collector endpoint. Falls back to the selected project/user profile's `base_url` before the default |
| `FI_TRACES_URL` | `baseUrl` | Unset; the trace collector when it is separate from the platform API. Wins over `FI_BASE_URL`, the config file and profiles; `baseUrl` in code wins over it. A base URL, or the full address of the collector ending in `/v1/traces` or `/tracer/v1/traces`; traces go to `/tracer/v1/traces` in each case |
| `FI_PROJECT_NAME` | `projectName` | After code/env/file: `OTEL_SERVICE_NAME` → profile `project` → working-directory basename → `DEFAULT_PROJECT_NAME` |
| `FI_PROJECT_TYPE` | `projectType` | `observe`; `experiment` is opt-in |
| `FI_INSTRUMENTATIONS` | `instrumentations` | Empty list means all eligible integrations except `http`, which is on only when this list names it; e.g. `openai,wire` |
| `FI_DISABLED_INSTRUMENTATIONS` | `disabledInstrumentations` | Empty list; disable named integrations even if allowlisted |
| `FI_WIRE_CAPTURE` | `wireCapture` | `true`; enables global-fetch capture and transport credential observation when `wire` is also enabled |
| `TRACEAI_PROPAGATE_OUTGOING_ADAPTERS` | `propagateOutgoingAdapters` | `false`; strict opt-in to native HTTP/HTTPS propagation only, independent of wire capture and instrumentation lists |
| `TRACEAI_PROPAGATE_OUTGOING` | `propagateOutgoing` | `default`; destination policy (`default`, `all`, `none`), never adapter activation |
| `TRACEAI_PROPAGATE_HOSTS` | `propagateHosts` | No explicit rules; host rules as environment CSV or a string array in code/file |
| `FI_WIRE_MAX_BODY_BYTES` | `wireMaxBodyBytes` | `4194304` bytes; nonnegative finite values are rounded down, invalid values use the default. A capture cap, not an application payload-size limit |
| `FI_SAMPLE_RATE` | `sampleRate` | Unset; otherwise finite values are clamped to `[0,1]`, invalid values use `1`. An explicit code/env/file rate takes precedence over OTel sampler settings on agent-owned providers and retains trace-id sampling for each AI span. An admitted span under an unsampled parent is recorded/exported with the sampled flag off, preserving the application's decision for its descendants. See the [limits](../README.md#limits-to-plan-for) |
| `FI_FORWARD_APP_SPANS` | `forwardApplicationSpans` | `false`; `true` also sends the application's own spans to Future AGI. See [forwarding application spans](#forwarding-application-spans). File key: `forward_app_spans` |
| `FI_ALLOW_INSECURE_HTTP` | `allowInsecureHttp` | Unset: a plaintext channel (`http://`, or gRPC without TLS) carries FI keys to literal loopback (`localhost`, `127.0.0.1`, `::1`) and to a private host, judged on the host as written with no DNS lookup: a literal IP in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` or `fc00::/7`, a single-label name (not a numeric spelling such as `2130706433` or `0x7f000001`), a name ending in `.svc.cluster.local`, `.internal` or `.home.arpa`, or exactly `<service>.<namespace>.svc`. Other hosts are refused: `.local`, `169.254.0.0/16`, `fe80::/10`, `100.64.0.0/10`, `0.0.0.0`, `::`, other addresses, IPv4-mapped IPv6, a trailing dot, a two-label `name.svc`, other names, and spellings such as `127.1`, `10.1`, `0x7f.0.0.1` and `localhost.`. Exactly `1` (or `allowInsecureHttp: true` in code) allows any of those hosts; exactly `0` is strict mode, loopback only, unless `allowInsecureHttp: true` is passed (the option outranks the variable); any other value is the default. None of this applies to a Future AGI (`futureagi.com`) host, which always needs TLS, or when the request would go through a proxy. One warning per process names the origin and why it was allowed (a private host by default, or the setting). An exporter's plaintext request goes direct: no proxy environment variable (`HTTP_PROXY`, `ALL_PROXY`, `grpc_proxy`, ...) routes it, and a plaintext request that carries keys is refused with `FI_PLAINTEXT_PROXIED` when Node's environment-proxy switch (`NODE_USE_ENV_PROXY=1` or `--use-env-proxy`) was on at process start or an https proxy is configured |
| `FI_HTTPS_PROXY` | `httpsProxy` | Unset; an `http://` or `https://` proxy URL for key-carrying sends to https destinations (CONNECT only, TLS verified to the destination and, for an `https://` proxy, to the proxy). The option wins over the variable, and both apply whatever `NO_PROXY` says. Any other scheme is refused with `FI_PROXY_UNSUPPORTED`; a plaintext destination is refused with `FI_PLAINTEXT_PROXIED` while it is set. The URL and its credentials are not logged. gRPC does not use it |
| `FI_AUTO_DEBUG` | `debug` | `false`; masked startup JSON report |
| `FI_CONFIG_FILE` | `configFile` | `futureagi.toml`, resolved relative to the working directory |
| `FI_PROFILE` | `profile` | `default`; selects a named profile from the FI project/user files |
| `FI_MASTRA_SPAN_PRODUCER` | `mastraSpanProducer` | `exporter`; parser accepts `exporter` or `bridge`, otherwise warns and uses `exporter`. Does **not** enable Mastra zero-code support in this release |
| `OTEL_SDK_DISABLED` | — | `false`; `true` disables initialization, including when an exporter/provider is supplied |
| — | `exporter` | Unset; standard OTel `SpanExporter`, batched by the agent. No FI credentials required; takes precedence over the default FI exporter |
| — | `spanProcessor` | Unset; explicit OTel `SpanProcessor`. Takes precedence over `exporter` and the default FI route; keeps its selected processor policy, not automatically batched |
| — | `provider` | Unset. Without an FI route (no complete pair, `exporter` or `spanProcessor`), AI spans are created on this provider. With an FI route it is used only with `forwardApplicationSpans`. A provider registered on the OpenTelemetry API is never picked up on its own |
| — | `traceConfig` | Privacy object described below |

Except for `hideErrorDetails` and the strict outgoing-adapter opt-in below, environment booleans are true only when their case-insensitive string value is `true`; `1` is not true. Prefer the literal `true` / `false` forms.

**Transport and proxy.** Key-carrying sends use `@traceai/fi-core`'s own pinned transport (`undici` 6.29.1): an application's global dispatcher (including one a library such as `@openai/agents` installs), `globalThis.fetch` wrappers, APM instrumentation, mocks and polyfills are not used for them and do not see them, and `@traceai/auto` may load before or after any of them. The application's own requests are unaffected. TLS verification is always on. A `dispatcher` option on a key-carrying send is refused with `FI_DISPATCHER_UNKNOWN`. Code that runs before the agent loads can still tamper with modules; that is out of scope. Subscribers to undici `diagnostics_channel` events see the request headers of these sends, the keys included. Exporting behind an https proxy: set `FI_HTTPS_PROXY` (or `httpsProxy` in `init`, which wins over it) to an `http://` or `https://` proxy URL, or start Node with `NODE_USE_ENV_PROXY=1` and set `HTTPS_PROXY` (`https_proxy`, as Node reads it) and `NO_PROXY`, which are read once when the package loads. The SDK opens its own CONNECT tunnel, for https destinations only; the destination's certificate is always verified, and so is the proxy's own for an `https://` proxy. `FI_HTTPS_PROXY` and `httpsProxy` apply whatever `NO_PROXY` says. A proxy URL with any other scheme is refused with `FI_PROXY_UNSUPPORTED`. Credentials in the proxy URL go to the proxy as `Proxy-Authorization` and travel unencrypted to an `http://` proxy. The proxy URL and its credentials are not logged, reported or exported. A send that carries no key goes direct and is not subject to the proxy rules. A plaintext destination is refused with `FI_PLAINTEXT_PROXIED` while a proxy is configured, loopback included. gRPC does not use `FI_HTTPS_PROXY` or `httpsProxy`. A lone `x-api-key` or `x-secret-key` header or gRPC metadata entry makes a send key-carrying and is judged like a complete pair.

### Inherited SDK settings

These are read by fi-core or the underlying OpenTelemetry SDK, not from `futureagi.toml`. The limits and batching defaults below follow the OTel 2.x SDK used by the agent; an application-owned provider/processor may configure its own values.

| Environment | Default | Scope |
| --- | --- | --- |
| `FI_PROJECT_VERSION_NAME` | `DEFAULT` | fi-core resource version name when the agent constructs a provider; not a project-version option on `init()` |
| `OTEL_SERVICE_NAME` | SDK service default | Application `service.name`; also a fallback for FI project naming |
| `OTEL_RESOURCE_ATTRIBUTES` | Unset | Comma-separated OTel resource attributes; preserved independently of FI project routing |
| `OTEL_BSP_MAX_QUEUE_SIZE` | `2048` spans | Queue bound for the agent's batch processor |
| `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` | `512` spans | Export batch size, no larger than the queue bound |
| `OTEL_BSP_SCHEDULE_DELAY` | `5000` ms | Scheduled batch-export interval |
| `OTEL_BSP_EXPORT_TIMEOUT` | `30000` ms | SDK batch-export timeout; auto flush/shutdown still have their shorter five-second deadline |
| `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` / `OTEL_ATTRIBUTE_COUNT_LIMIT` | `128` | Native attribute admission; span-specific configuration takes precedence |
| `OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT` / `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT` | Unlimited | Native string-value limit; observed loss can withhold FI content |
| `OTEL_SPAN_EVENT_COUNT_LIMIT` / `OTEL_SPAN_LINK_COUNT_LIMIT` | `128` each | Native span event/link limits |
| `OTEL_SPAN_ATTRIBUTE_PER_EVENT_COUNT_LIMIT` / `OTEL_SPAN_ATTRIBUTE_PER_LINK_COUNT_LIMIT` | `128` each | Native event/link attribute limits |

An explicit `sampleRate`, `FI_SAMPLE_RATE` or file `sample_rate` wins; otherwise an agent-created provider honors `OTEL_TRACES_SAMPLER` and `OTEL_TRACES_SAMPLER_ARG` using the OTel SDK's `always_on`, `always_off`, `traceidratio`, `parentbased_always_on`, `parentbased_always_off` and `parentbased_traceidratio` samplers. Ratio arguments default to `1` when unset/blank. With no sampler set, the default is `ParentBased(TraceIdRatio(1))`; invalid names or invalid/out-of-range ratio arguments use that same fallback with one agent warning. Parent-based samplers preserve local/remote parent decisions; dropped spans are not exported or marked sampled. An application-owned provider always keeps its own sampler.

Use `FI_BASE_URL`, or `FI_TRACES_URL` for a separate trace collector, for the default HTTP export route; gRPC transport, generic OTel exporter selection and exporter headers are not `init()` options. To choose those, supply an exporter or processor configured for your destination. The auto agent explicitly disables fi-core verbose provider/exporter logs; use `FI_AUTO_DEBUG` for its report.

### Credentials and profiles

Credentials are resolved **atomically**: both halves must come from the same source. The first complete pair wins:

1. Explicit `apiKey` + `secretKey` options.
2. `FI_API_KEY` + `FI_SECRET_KEY` environment variables.
3. `api_key` + `secret_key` in the configured `futureagi.toml`.
4. Selected profile in the nearest `.fi/config.toml`, searching upward from the working directory.
5. Selected profile in `$XDG_CONFIG_HOME/fi/config.toml`, or `$HOME/.config/fi/config.toml` (OS home directory if `HOME` is unset).

An incomplete source is ignored with a value-free warning; its half is never combined with a lower-precedence half. Only credentials, `base_url` and `project` fall back to the profile files. Keep credentials in your environment or secret manager, not a committed config file.

### Config file

A credential-free `futureagi.toml` can hold ordinary app settings:

```toml
project_name = "my-ai-app"
project_type = "observe"
instrumentations = ["openai", "wire"]
wire_capture = true
wire_max_body_bytes = 4194304
sample_rate = 1
debug = false
hide_inputs = true
hide_outputs = true
hide_error_details = true
```

Keys use snake_case: `destination`, `omega_endpoint`, `omega_token`, `omega_token_header`, `base_url`, `project_name`, `project_type`, `instrumentations`, `disabled_instrumentations`, `wire_capture`, `wire_max_body_bytes`, `sample_rate`, `debug`, `mastra_span_producer`, `propagate_outgoing_adapters`, `propagate_outgoing`, `propagate_hosts`, and the privacy keys below. File `debug` maps to `FI_AUTO_DEBUG`. `configFile` and `profile` are selected by code/environment, not by this file.

This parser supports flat strings (single- or double-quoted), booleans, numbers and single-line string arrays, not full TOML. Comments outside quoted strings are supported. Unknown/unsupported values are ignored, except malformed outgoing propagation keys fail closed rather than silently dropping a deny or enabling an adapter. A section header ends flat configuration; only `[profiles.name]` sections in the FI profile files are selected by profile name. Do not put app settings under arbitrary TOML tables.

## Outgoing HTTP/HTTPS propagation

The experimental adapter supports only `node:http` and `node:https`; **outbound
propagation for fetch/Undici is not supported yet**. Global `fetch`, `undici.fetch`
and `undici.request` have no F4 propagation adapter. This does not disable existing
AI global-fetch wire capture or transport credential observation.

Code options override environment, then the flat config file, then defaults. The
adapter flag accepts only boolean `true` or the exact lowercase string `true`.
Absent, false or malformed flags leave it off. A destination policy, including
`all`, does not activate it. `OTEL_SDK_DISABLED`, missing destinations, failed
initialization and shutdown still prevent propagation.

- `default`: allow eligible HTTP(S) destinations subject to **unconditional**
  shared-catalog vendor-host exclusions (including Azure/Vertex suffixes and
  Bedrock's joint prefix/suffix match) and provider-port exclusions such as Ollama's
  `11434`, independent of request path/method. Modes and matching positive rules
  cannot override them. Unrecognized private proxies are not inferred to be vendors.
- `all`: retained for configuration compatibility; has the same mandatory vendor,
  port, privacy and redirect exclusions as `default`. It is not a bypass. Positive
  allowlists and denies still restrict destinations in either mode.
- `none`: no agent additions, even with positive rules. Application headers remain
  application-owned in every mode.

Host rules are CSV in `TRACEAI_PROPAGATE_HOSTS`, and string arrays in code/file.
A bare hostname or `+hostname` allows it; `-hostname` denies it. One leading `*.`
matches subdomains, not the apex. Denies always win; any positive rule makes other
hosts ineligible. A positive match cannot override any catalog or provider-port
exclusion. Every compared/excluded hostname uses lowercase/WHATWG IDNA normalization
before exactly one terminal DNS dot is removed, including Unicode full-stop mapping.
A second terminal dot is invalid. Case/dot/IDNA variants cannot evade denies, catalog
hosts or effective-port exclusions. IPv6 literals require brackets. No schemes, paths, ports, credentials, CIDR, regex
or bare `*`. Invalid input, more than 256 rules, or over 16 KiB of rule text disables
additions with at most one constant warning. Rules stay private: reports expose
only mode, validity and allow/deny counts, not topology or header values.

The adapter uses the Context at native header serialization, including the Context
retained for early raw/Expect headers, and checks the effective stock-agent authority
before adding fields. Unproven/custom routes, ambiguous Host overrides, CONNECT,
Unix sockets and unknown/frozen/accessor-backed carriers skip. Raw/Expect headers
serialized before connection authority is known wait for proof. A queued Expect
header is changed only if still pristine, unsent and without a body/socket, updating
both copies and the byte count without replaying callbacks or serialization.

Local W3C serializers prepare fields on scratch carriers without invoking or
replacing a custom global propagator. Every addition passes FI metadata credential
discovery and privacy filtering. A changed traceparent vetoes the batch; unsafe
tracestate or baggage is omitted, not sent as a redaction placeholder. Existing
Context baggage is bounded to 64 entries / 4096 serialized bytes; no IDs or baggage
are synthesized from environment, FI attributes or user/session data. Baggage keys
and values are UTF-8 percent-encoded into ASCII, then checked against W3C token and
baggage-octet grammar. Metadata is checked as ASCII W3C properties, not blindly
serialized or automatically escaped. Literal non-ASCII, control characters,
malformed percent encodings, encoded controls and invalid property delimiters omit
the member while leaving safe siblings/traceparent eligible. Safe percent-encoded
Unicode is supported. Final traceparent/tracestate/baggage fields are validated
before either Node's normal serializer or the direct early-header append path.

Any existing traceparent, including empty/invalid/mixed-case fields, OTel suppression
or an observed active CLIENT span vetoes additions. Existing tracestate/baggage is
not merged or overwritten. Opaque/unobserved local contexts, including some
unsampled and custom-provider contexts, skip; explicit valid remote contexts retain
their sampled/unsampled flags. No HTTP CLIENT spans are created by propagation.

### Native redirect boundary

Native HTTP/HTTPS and F4 do not follow redirects or create follow-up requests. F4
observes `ClientRequest` response emission **before** application listeners. It
resolves Location using WHATWG URL relative to the request URL proven at native
serialization (also for early raw/Expect headers), retaining its path and query.
Same-origin requires normalized authority agreement **and** strict WHATWG origin
identity: scheme, platform-normalized hostname and effective port. The captured
hostname retains its terminal DNS dot. `orders.internal` and `orders.internal.`
are different HTTP origins, despite sharing the dot-stripped destination-policy
key; redirects in either direction close the chain. Case and IDNA-equivalent
spellings remain equivalent when their strict origins agree.

Scheme-prefixed references must have an unambiguous HTTP(S) `://` authority.
`http:host/path` and `http:/host/path` (and HTTPS equivalents) fail closed because
base-relative resolution and native `request(string)` disagree. Extra authority
slashes, backslashes, unsafe octets, duplicate/malformed Location, URL parse
failures and unproven request targets also close the chain. Statuses
301/302/303/307/308 without a Location close it; a 304 without Location does not.
Valid relative path/query, network-path and absolute same-origin references stay
eligible under all other safety gates. The proven URL is held only by weak request
identity, never emitted in diagnostics, reports or telemetry.

On closure, no fresh agent propagation fields are added to attributable follow-ups,
including returns to the original origin. Attribution uses the Context identities
captured at request construction/serialization, their span and baggage object
identities, and observed descendant spans (including children created before the
response). Response listeners run in a derived closed Context inherited by their
async work. The identity fence also covers `await` continuations which resume in
the original Context rather than the response listener's Context. Both the captured
initiating and current serialization Context are checked; raw/Expect paths obey the
same fence. There is no URL or trace-ID registry, global propagator replacement,
response-body interception or mutation of application Context/header objects.

This is deliberately conservative: other requests reusing a closed Context, span,
baggage object or observed span lineage are also ineligible. Fresh unrelated contexts
are not globally disabled. Application-owned propagation headers remain untouched;
F4 never copies agent fields into reusable caller options. Closure applies before
new header commits, not retroactively to already-sent or concurrently committed
requests. Attribution is lost if an application explicitly detaches/reconstructs
all these identities from a fresh root, transfers work to another process/worker,
or bypasses the native response hook. Such work is not claimed as a correlated
redirect chain; custom routes already fail native authority admission. Disable
outgoing propagation for applications requiring a stronger boundary across those
detachments. HTTP/2, gRPC, WebSocket, edge/browser and arbitrary proxy/agent coverage
are not supported. Each Node worker/process must opt in separately.

`report()` has only an `outgoing-http` propagation row: disabled by default or a
closed policy; pending after opt-in until the first successful header commit;
instrumented after that commit. There is no `outgoing-undici` row. Unknown carriers
skip without claiming success. Shutdown restores only still-owned hooks and makes
retained wrappers inert. Agent-only fields need not appear in `request.getHeader()`.
Validate guarded native runtime shapes using real receipt/TLS/body/error/lifecycle
tests on the deployed Node version; enabling the flag alone is not qualification.

## Privacy options

All code options below are nested under `traceConfig`; file keys are snake_case. Hide controls apply to traceAI-authored values and the agent-owned export view, not an unrelated exporter's native spans.

| Environment | `traceConfig` option | Default | Effect |
| --- | --- | --- | --- |
| `FI_HIDE_INPUTS` | `hideInputs` | `false` | Hide input values and input-message families |
| `FI_HIDE_OUTPUTS` | `hideOutputs` | `false` | Hide output values and output-message families |
| `FI_HIDE_INPUT_MESSAGES` | `hideInputMessages` | `false` | Hide input message attributes |
| `FI_HIDE_OUTPUT_MESSAGES` | `hideOutputMessages` | `false` | Hide output message attributes |
| `FI_HIDE_INPUT_TEXT` | `hideInputText` | `false` | Hide input text content |
| `FI_HIDE_OUTPUT_TEXT` | `hideOutputText` | `false` | Hide output text content |
| `FI_HIDE_INPUT_IMAGES` | `hideInputImages` | `false` | Hide image input; export masking conservatively hides raw input/message aliases too |
| `FI_HIDE_EMBEDDING_VECTORS` | `hideEmbeddingVectors` | `false` | Hide vectors on library/forwarded/generic-JSON routes; catalog wire embeddings already omit vectors |
| `FI_HIDE_LLM_INVOCATION_PARAMETERS` | `hideLLMInvocationParameters` | `false` | Hide invocation parameters, `gen_ai.request.parameters` and tool schemas in the export view |
| `FI_HIDE_ERROR_DETAILS` | `hideErrorDetails` | Derived | Hide error descriptions, exception messages/stacks and related content; keep error status/type |
| `FI_PII_REDACTION` | `piiRedaction` | `false` | Apply supported PII patterns; not a guarantee of complete PII removal |
| `FI_BASE64_IMAGE_MAX_LENGTH` | `base64ImageMaxLength` | `0` | Value-level image cap. Invalid/negative/fractional values fall back to `0`; positive values do not restore base64 image export |

When error hiding is unset, any input/output value, message or text hide flag enables it. Invocation-parameter hiding additionally implies error hiding at the export boundary. Image/vector hiding and PII do not imply it. A set value overrides the derived error setting. Each privacy switch accepts `true`, `1`, `yes` and `on` to turn it on and `false`, `0`, `no` and `off` to turn it off, in any case and with surrounding spaces ignored; any other value turns it on, with one warning that never repeats the value. An empty or blank value counts as unset in code, in the environment and in the config file, so the next source applies; with none set, error hiding is derived. So an empty `FI_HIDE_ERROR_DETAILS` with `hide_error_details = false` in the config file keeps error details, even with a content switch on; earlier, the empty variable left error hiding derived, which hid them. Secret and media scrubbing still run with explicit `false`.

Known-secret redaction is always active on traceAI-owned exports. The registry is bounded to 1024 values of at least eight characters. `registerSecret(value)` adds an exact string without coercing objects. Unknown free-text credentials, transformed secrets and credentials hidden in unparsed bodies may remain unknown; hide sensitive content instead of relying on inference.

## Bring your own OpenTelemetry destination

With no complete FI key pair, `init({ exporter })`, `init({ spanProcessor })` or `init({ provider })` activates instrumentation **without creating an FI export route**. If none of these is given and no complete pair exists, nothing is installed (no provider, hooks or OpenTelemetry globals) and one warning is printed; a half pair is named in that same warning. A provider your application registered on the OpenTelemetry API is not a destination by itself.

The agent never registers a global tracer provider, context manager or propagator, and never adds a processor to your provider. It keeps its own provider, whose only processor is the FI route (the default FI exporter, or your `exporter` or `spanProcessor`), and binds every integration and the wire layer to it. Your SDK, started before or after the preload, registers normally; its sampler, context manager, propagator and exporters keep working, and its exporters receive only your spans. AI spans parent under your active span through your context manager. With no context manager, the agent keeps parent links between its own spans privately, without registering one. `init()` returns the agent's provider.

For an app without an existing SDK, install the exporter you want to use:

```sh
npm install @opentelemetry/exporter-trace-otlp-http@0.202.0
```

Save as `instrument.mjs`. Set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to your collector's **full traces endpoint** and configure that exporter's authentication separately:

```js
import { init } from "@traceai/auto";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";

init({
  projectName: "my-ai-app",
  exporter: new OTLPTraceExporter({
    url: process.env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT,
  }),
});
```

Start with your preload instead of the default one:

```sh
node --import ./instrument.mjs app.mjs
```

The agent batches and sanitizes its supplied `exporter` route. A supplied `spanProcessor` is application-owned policy: configure that processor's privacy/export behavior yourself. Agent shutdown invokes the processor/exporter it attaches, but never shuts down an application-owned provider; do not hand it a processor whose lifecycle must remain independent.

### Forwarding application spans

By default Future AGI receives only AI spans: wire spans and spans from traceAI integrations. To also send your application's own spans, as earlier releases did, set `FI_FORWARD_APP_SPANS=true` (or `forwardApplicationSpans: true` in `init()`, or `forward_app_spans = true` in `futureagi.toml`). If your provider is registered when the agent starts (or you pass it to `init()`), the agent adds its FI route to it and creates AI spans on it, so your exporters also receive them. If your SDK starts after the preload, the FI route joins your provider on the next tick or when the next AI span starts, and your spans that end from then on are forwarded; AI spans stay on the agent's own provider, so your exporters do not receive them. Forwarded spans pass the same privacy boundary, and `FI_HIDE_*` also hides the prompt and response keys that other AI tracers write: `ai.prompt*`, `ai.response.*` (except ids, model, finish reason and timing), `ai.toolCall.args`/`result`, `gen_ai.prompt.*`, `gen_ai.completion.*`, `llm.prompts`, `traceloop.entity.input`/`output`, the flattened `llm.input_messages.*`/`llm.output_messages.*`, and the Vercel AI SDK content keys that `@traceai/vercel` hides (such as `ai.value`, `ai.values`, `ai.documents`, `ai.request.text`, `ai.schema`, `ai.decision.*`, `ai.ranking` and `ai.response.providerMetadata`). Session and user ids on forwarded spans keep the credential name rule.

### Incoming HTTP spans

Incoming HTTP `SERVER` spans are off by default. Add `http` to `FI_INSTRUMENTATIONS` (for example `wire,http`) to turn them on; `@opentelemetry/instrumentation-http` must be installed. Even then, a request's `SERVER` span is sent only when an AI span was seen in the same trace, so routes without AI calls, such as health checks, are never sent. A remote parent from an incoming `traceparent` header is read through your application's propagator; without one, the agent reads the W3C `traceparent` with its own propagator, which it never registers. When your application already has a tracer provider at startup and spans go to a Future AGI route without `FI_FORWARD_APP_SPANS`, the agent does not install its HTTP instrumentation beside yours: it prints one warning and `report()` shows `http` as disabled. A second HTTP instrumentation would replace yours or nest its spans under ones your backend never receives.

### Vector database integrations

When the agent enables `@traceai/pgvector`, `@traceai/redis` or `@traceai/mongodb`, they trace only vector operations: pgvector queries that use vector operators or casts, Redis `FT.SEARCH`/`FT.AGGREGATE` with `KNN` and `FT.CREATE` with a `VECTOR` field, and MongoDB `aggregate` with a vector search stage. Other database calls create no span. An installed release without this option is reported as `manual` and not enabled.

Standard `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` preserve application identity; FI project routing does not replace `service.name`. The default FI exporter uses `FI_TRACES_URL` or `FI_BASE_URL`, not `OTEL_EXPORTER_OTLP_ENDPOINT`. Standard OTel attribute-count/value limits still apply (`OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` / `OTEL_ATTRIBUTE_COUNT_LIMIT`, `OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT` / `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT`). Native host loss can withhold the FI content view rather than retain a partial value.

## Lifecycle API

| Export | Contract |
| --- | --- |
| `init(options?)` | Initialize once; return the same provider on later calls, or `undefined` when disabled/failed. The provider is never registered globally |
| `report()` | Masked configuration, `active`, integration statuses and collector state; does not probe the collector |
| `forceFlush()` | Flush completed spans with a five-second deadline; does not consume unread responses |
| `shutdown()` | Idempotent hook removal and bounded drain/shutdown; no supported reinitialization afterwards |
| `registerSecret(value)` | Register an exact sensitive string of at least eight characters; ignore other values |

## CLI

The package installs the `traceai-auto` binary. With a local npm installation, invoke it using `npx --no-install traceai-auto` so diagnostics use the package already in your app.

| Command suffix | Behavior |
| --- | --- |
| `doctor` | Initialize, send one sampled test span, flush, print report and shut down |
| `doctor --no-check` | Initialize and print report, without the test export |
| `bootstrap` | Print detected integrations and suggested `npm install` commands; no installation |
| `bootstrap --install` | Explicitly install missing instrumentors for detected targets, using npm |
| `bootstrap --install --package-manager=pnpm` | Same installation with pnpm; `yarn` is also supported |

Bootstrap never installs target application libraries. Restart after installing instrumentors. Doctor's exit status can still be zero when the collector fails or the agent is disabled: inspect `active` and `collector` in JSON. Zero sampling or an application-owned destination can legitimately leave the collector `not_tested`.

| Integration status | Meaning |
| --- | --- |
| `instrumented` | Wire/server hook enabled, a library patch callback ran, or outgoing HTTP headers were committed |
| `pending` | Hook registered, compatible target import not observed yet; for outgoing HTTP, no successful header commit yet |
| `not_installed` | Target library cannot be resolved from this app |
| `missing_instrumentor` | Target found, dedicated integration absent |
| `disabled` | Disabled by config, credentials/destination, or SDK switch |
| `manual` | Explicit wrapper/processor API required |
| `failed` | Load, registration, patch or known version incompatibility; inspect the reason |

Sources: [`config.ts`](../src/config.ts), [`index.ts`](../src/index.ts), [`cli.ts`](../src/cli.ts), and [fi-core privacy defaults](../../fi-core/src/trace/trace-config/constants.ts).
