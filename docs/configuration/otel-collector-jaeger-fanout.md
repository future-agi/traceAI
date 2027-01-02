# OTel Collector Fan-Out and Contact-Consistent Sampling (Next to Jaeger)

When an application already sends full tracing to Jaeger (or another OTLP backend), you can run Future AGI alongside it without storing 100% of spans twice and without adding Future AGI credentials or custom headers to every application.

This guide covers:

1. **Zero-header application integration** — applications emit standard OTLP to a local or shared OpenTelemetry Collector; the collector injects `X-Api-Key`, `X-Secret-Key`, and `X-Project-Name` via the `headers_setter` auth extension.
2. **Contact-consistent sampling (`fi.sample.bucket`)** — every trace belonging to a sampled contact/session is kept together, and the traces of an unsampled contact are dropped unless they contain an error. This holds when the session is set before the root span starts; see [When to set the session](#when-to-set-the-session).
3. **Dual-pipeline Collector fan-out** — Jaeger receives 100% of spans while Future AGI receives the sampled contacts plus all errors.

---

## 1. The `fi.sample.bucket` Contract (Cross-Language)

Every language SDK computes the exact same deterministic integer bucket in `0..9999`:

```text
payload = f"{salt}:{contact_id}" if salt else str(contact_id)
bucket  = int.from_bytes(sha256(utf8(payload))[:8], "big") % 10_000
```

| Input (`contact_id`, `salt`) | Expected `fi.sample.bucket` |
| --- | --- |
| `("contact-1", "")` | `7527` |
| `("contact-2", "")` | `2517` |
| `("contact-1", "prod")` | `6886` |
| `("session-abc-123", "")` | `9982` |

- Default contact attribute: `session.id` (overrideable via `contact_attribute` / `contactAttribute`).
- Sampling rate `r` in `[0.0, 1.0]` keeps buckets strictly below `round(r * 10_000)` (for example, `r = 0.01` keeps buckets `0..99`, i.e., `1%` of contacts; `r = 0.0001` keeps bucket `0`, i.e., `0.01%`).
- Because the hash is deterministic on `contact_id` (not `trace_id`), a contact with 20 traces has the same `fi.sample.bucket` on every trace.

### Plain OpenTelemetry SDKs (Go, Rust, etc.)

Any OpenTelemetry SDK that does not use `traceAI` directly can participate in the same collector policy by stamping `fi.sample.bucket` as an integer span attribute on span start using the SHA-256 formula above.

---

## 2. Stamping `fi.sample.bucket` in Your App

### When to Set the Session

Set the session **before the root span starts**, and keep it set until the root span ends. The bucket is computed when a span starts, so a session that is set later reaches only the spans that start after it. Setting `session.id` as an attribute on a root span that has already started is also too late for the head sampler and option A.

By default, a span without a session gets a bucket computed from its trace ID. The examples below turn this off, so that a trace is never kept or dropped by a number that has nothing to do with the contact.

| | Root span starts without a session, trace ID fallback on (the default) | Root span starts without a session, fallback off |
| --- | --- | --- |
| Head sampler (`parent_based_contact_sampler`, `parentBasedContactSampler`, Java `ContactSampling.parentBasedContactSampler`) | The trace ID decides for the whole trace. A session set later has no effect. | The whole trace is dropped, also when it contains an error. |
| Option A (collector) | The root carries the bucket of the trace ID, spans started inside the session carry the bucket of the contact. The collector keeps a trace when **any** span matches, so it also keeps some traces of unsampled contacts. | The root carries no bucket. The spans started inside the session decide for the trace. |
| Option B (in process) | Every span is decided on its own: the root can arrive without its children, or the children without the root. | The root is not sent to Future AGI. The spans started inside the session follow the contact. |

Use the parent-based form of the head sampler. In Python and Java, a `ContactSampler` that is set as the sampler directly decides every span on its own, so a trace can lose its root or its children when the session is not set before the root span starts. In TypeScript, a span without a session follows its local parent.

With the fallback off, a trace that has no session at all is kept only when it contains an error (option A), or sends only its error spans (option B). The head sampler decides before the outcome is known, so it never keeps a trace because of an error. All other traces without a session are dropped at any rate below `1.0`, also at `0.99`, and nothing reports it. Keep the fallback on if parts of your application run without a session and you want to see a share of their traces.

### Before You Run the Examples

- **Versions:** contact sampling needs `fi-instrumentation-otel` 1.5.3, `@traceai/fi-core` 1.4.3 or `traceai-java-core` 1.5.0, or a later version.
- **TypeScript packages:** `npm install @traceai/fi-core @opentelemetry/api@~1.9.0 @opentelemetry/sdk-trace-node@^2.12.1 @opentelemetry/exporter-trace-otlp-http@~0.223.2`. The programs are ES modules: save them as `.mts`, or set `"type": "module"` in `package.json`.
- **First check:** `contact-1` has bucket 7527, so at a rate of 1% its traces reach only Jaeger. To see a trace in Future AGI, use the contact `c8` (bucket 20), or set the rate to `1.0` (option A: `FI_SAMPLE_BUCKET_MAX=9999` for the collector).
- **Shutdown:** the batch processors send every few seconds. Shut the provider down when your application stops, or the last spans are lost. The Java and TypeScript programs do it in their last line; in Python the provider does it when the interpreter exits.

### Option A: Collector Tail-Sampling (Recommended for Jaeger + Future AGI)

Attach `SampleBucketSpanProcessor` to your `TracerProvider` so the spans of a session carry `fi.sample.bucket` while your application continues exporting standard OTLP to the collector. The endpoint in these examples is the OTLP/HTTP receiver of the [collector config](#3-opentelemetry-collector-fan-out-recipe) below.

**Python:**

```python
from fi_instrumentation import SampleBucketSpanProcessor, using_session
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

tracer_provider = TracerProvider()
tracer_provider.add_span_processor(SampleBucketSpanProcessor(fallback_to_trace_id=False))
tracer_provider.add_span_processor(
    BatchSpanProcessor(OTLPSpanExporter(endpoint="http://localhost:14318/v1/traces"))
)
trace.set_tracer_provider(tracer_provider)
tracer = trace.get_tracer("my-app")

with using_session("contact-1"):  # before the root span
    with tracer.start_as_current_span("handle-request"):
        with tracer.start_as_current_span("call-model"):
            pass
```

**TypeScript:**

```ts
import { context, trace } from "@opentelemetry/api";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { BatchSpanProcessor, NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { SampleBucketSpanProcessor, setSession } from "@traceai/fi-core";

const provider = new NodeTracerProvider({
  spanProcessors: [
    new SampleBucketSpanProcessor({ fallbackToTraceId: false }),
    new BatchSpanProcessor(new OTLPTraceExporter({ url: "http://localhost:14318/v1/traces" })),
  ],
});
provider.register();
const tracer = trace.getTracer("my-app");

// Set the session before the root span.
context.with(setSession(context.active(), { sessionId: "contact-1" }), () => {
  tracer.startActiveSpan("handle-request", (root) => {
    tracer.startActiveSpan("call-model", (span) => span.end());
    root.end();
  });
});

// Sends the spans that are still queued. Call it once, when your application stops.
await provider.shutdown().catch(console.error);
```

**Java:**

```java
import ai.traceai.ContextAttributes;
import ai.traceai.SampleBucketSpanProcessor;
import io.opentelemetry.api.trace.Span;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.context.Scope;
import io.opentelemetry.exporter.otlp.http.trace.OtlpHttpSpanExporter;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.export.BatchSpanProcessor;

public class CollectorSampling {
    public static void main(String[] args) throws Exception {
        SdkTracerProvider tracerProvider = SdkTracerProvider.builder()
            // contact attribute, salt, trace ID fallback, context key
            .addSpanProcessor(new SampleBucketSpanProcessor("session.id", "", false, null))
            .addSpanProcessor(BatchSpanProcessor.builder(
                OtlpHttpSpanExporter.builder().setEndpoint("http://localhost:14318/v1/traces").build()).build())
            .build();
        Tracer tracer = tracerProvider.get("my-app");

        try (AutoCloseable session = ContextAttributes.usingSession("contact-1")) { // before the root span
            Span root = tracer.spanBuilder("handle-request").startSpan();
            try (Scope scope = root.makeCurrent()) {
                tracer.spanBuilder("call-model").startSpan().end();
            } finally {
                root.end();
            }
        }
        tracerProvider.close();
    }
}
```

`ContextAttributes` belongs to the current thread. For work on other threads, set the session there too, or pass a `ContextKey<String>` as the last constructor argument and store the contact in the OpenTelemetry `Context`.

### Option B: In-Process Dual-Exporter Filtering (Single App, Two Exporters)

If a single process exports directly to both Jaeger and Future AGI through one `TracerProvider`, wrap only the Future AGI `SpanProcessor` with `ContactFilteringSpanProcessor`. Sibling exporters (such as Jaeger) still receive 100% of spans, while Future AGI receives the spans of sampled contacts plus all `ERROR` spans. An error span of an unsampled contact is sent alone, without the other spans of its trace; use option A to keep the whole trace.

These examples read `FI_API_KEY` and `FI_SECRET_KEY` from the environment.

**Python:**

```python
from fi_instrumentation import (
    BatchSpanProcessor,
    ContactFilteringSpanProcessor,
    TracerProvider,
    using_session,
)
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import BatchSpanProcessor as OTelBatchSpanProcessor

tracer_provider = TracerProvider(
    resource=Resource.create({"project_name": "my-project", "project_type": "observe"}),
    verbose=False,
)
# The first processor replaces the exporter this TracerProvider creates by default.
tracer_provider.add_span_processor(
    ContactFilteringSpanProcessor(
        delegate=BatchSpanProcessor(),  # exports to Future AGI
        rate=0.01,                      # 1% of contacts (buckets 0..99)
        keep_errors=True,               # always keep StatusCode.ERROR spans
        fallback_to_trace_id=False,     # spans without a session: errors only
        stamp_bucket=False,             # do not add the bucket to spans Jaeger receives
    )
)
tracer_provider.add_span_processor(
    OTelBatchSpanProcessor(OTLPSpanExporter(endpoint="http://localhost:4318/v1/traces"))
)
trace.set_tracer_provider(tracer_provider)
tracer = trace.get_tracer("my-app")

with using_session("contact-1"):  # before the root span
    with tracer.start_as_current_span("handle-request"):
        pass
```

> **Do not combine the filter with `register()` in Python.** The provider that `register()` returns already has an exporter to Future AGI, and a processor you add runs next to it. Every span would then be exported, whatever the filter decides.

**TypeScript:**

```ts
import { context, trace } from "@opentelemetry/api";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import {
  BatchSpanProcessor,
  ContactFilteringSpanProcessor,
  createSpanExporter,
  ProjectType,
  register,
  setSession,
} from "@traceai/fi-core";

// Pass both processors in `spanProcessors`: the default Future AGI exporter is then not created.
const provider = register({
  projectName: "my-project",
  projectType: ProjectType.OBSERVE,
  spanProcessors: [
    new ContactFilteringSpanProcessor({
      delegate: new BatchSpanProcessor(createSpanExporter()), // exports to Future AGI
      rate: 0.01,
      keepErrors: true,
      fallbackToTraceId: false,
      stampBucket: false,
    }),
    new BatchSpanProcessor(new OTLPTraceExporter({ url: "http://localhost:4318/v1/traces" })),
  ],
});
const tracer = trace.getTracer("my-app");

// Set the session before the root span.
context.with(setSession(context.active(), { sessionId: "contact-1" }), () => {
  tracer.startActiveSpan("handle-request", (root) => root.end());
});

// Sends the spans that are still queued. Call it once, when your application stops.
await provider.shutdown().catch(console.error);
```

A filter that is added later with `provider.addSpanProcessor(...)` runs next to the default exporter of `register()`, so every span would be exported.

**Java:**

```java
import ai.traceai.ContactFilteringSpanProcessor;
import ai.traceai.ContextAttributes;
import ai.traceai.privacy.KnownSecrets;
import ai.traceai.privacy.SecretReplacingSpanExporter;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.trace.Tracer;
import io.opentelemetry.exporter.otlp.http.trace.OtlpHttpSpanExporter;
import io.opentelemetry.sdk.resources.Resource;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.export.BatchSpanProcessor;

public class InProcessSampling {
    public static void main(String[] args) throws Exception {
        String baseUrl = System.getenv().getOrDefault("FI_BASE_URL", "https://api.futureagi.com");
        String apiKey = System.getenv("FI_API_KEY");
        String secretKey = System.getenv("FI_SECRET_KEY");
        // Replace both keys if they appear in span content.
        KnownSecrets.process().register(apiKey);
        KnownSecrets.process().register(secretKey);
        OtlpHttpSpanExporter futureAgi = OtlpHttpSpanExporter.builder()
            .setEndpoint(baseUrl.replaceAll("/+$", "") + "/tracer/v1/traces")
            .addHeader("X-Api-Key", apiKey)
            .addHeader("X-Secret-Key", secretKey)
            .build();
        OtlpHttpSpanExporter jaeger = OtlpHttpSpanExporter.builder()
            .setEndpoint("http://localhost:4318/v1/traces")
            .build();

        SdkTracerProvider tracerProvider = SdkTracerProvider.builder()
            .setResource(Resource.getDefault().merge(Resource.create(Attributes.of(
                AttributeKey.stringKey("project_name"), "my-project",
                AttributeKey.stringKey("project_type"), "observe"))))
            .addSpanProcessor(new ContactFilteringSpanProcessor(
                BatchSpanProcessor.builder(SecretReplacingSpanExporter.wrap(futureAgi)).build(),
                0.01,         // rate: 1% of contacts
                "session.id", // contact attribute
                "",           // salt
                true,         // keep errors
                false,        // trace ID fallback
                false,        // stamp the bucket
                null))        // context key
            .addSpanProcessor(BatchSpanProcessor.builder(jaeger).build())
            .build();
        Tracer tracer = tracerProvider.get("my-app");

        try (AutoCloseable session = ContextAttributes.usingSession("contact-1")) { // before the root span
            tracer.spanBuilder("handle-request").startSpan().end();
        }
        tracerProvider.close();
    }
}
```

---

## 3. OpenTelemetry Collector Fan-Out Recipe

See the ready-to-run config at [`collector-jaeger-fanout-contact-sampling.yaml`](collector-jaeger-fanout-contact-sampling.yaml).

Key design points:

- **No custom app headers:** `extensions.headers_setter/futureagi` attaches `X-Api-Key`, `X-Secret-Key`, and `X-Project-Name` on the outbound `otlphttp/futureagi` exporter. `fi-collector` accepts `X-Project-Name` (and `FI-Project-Name`) over both HTTP and gRPC when a resource does not set `project_name`.
- **Two independent pipelines:**
  - `traces/jaeger` forwards 100% of traces to `otlp/jaeger`.
  - `traces/futureagi` runs `tail_sampling/futureagi` (`status_code: [ERROR]` OR `numeric_attribute` `fi.sample.bucket` in `0..99`) and forwards kept traces to `otlphttp/futureagi`.
- **Shared trace IDs:** Both destinations receive the exact same OpenTelemetry `trace_id`, so any sampled trace in Future AGI links directly to the corresponding full trace in Jaeger.

### Stratified Budgets with `composite` Tail Sampling

To allocate per-slice budgets across environments or agent types while staying contact-consistent, replace the flat `policies` list with a `composite` policy that combines `and` sub-policies (`string_attribute` slice + `numeric_attribute` on `fi.sample.bucket`) alongside a dedicated `status_code: [ERROR]` policy.
