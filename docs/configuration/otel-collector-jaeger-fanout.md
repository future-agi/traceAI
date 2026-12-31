# OTel Collector Fan-Out and Contact-Consistent Sampling (Next to Jaeger)

When an application already sends full tracing to Jaeger (or another OTLP backend), you can run Future AGI alongside it without storing 100% of spans twice and without adding Future AGI credentials or custom headers to every application.

This guide covers:

1. **Zero-header application integration** — applications emit standard OTLP to a local or shared OpenTelemetry Collector; the collector injects `X-Api-Key`, `X-Secret-Key`, and `X-Project-Name` via the `headers_setter` auth extension.
2. **Contact-consistent sampling (`fi.sample.bucket`)** — every trace belonging to a sampled contact/session is kept together, and every trace of an unsampled contact is dropped (except error traces, which are always kept).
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

### Option A: Collector Tail-Sampling (Recommended for Jaeger + Future AGI)

Attach `SampleBucketSpanProcessor` to your `TracerProvider` so every span carries `fi.sample.bucket` while your application continues exporting standard OTLP to the collector:

**Python:**

```python
from fi_instrumentation.sampling import SampleBucketSpanProcessor

tracer_provider.add_span_processor(SampleBucketSpanProcessor())
```

**TypeScript:**

```ts
import { SampleBucketSpanProcessor } from "@traceai/fi-core";

// Include alongside your OTLP SpanProcessor in BasicTracerProvider / NodeTracerProvider
new SampleBucketSpanProcessor();
```

### Option B: In-Process Dual-Exporter Filtering (Single App, Two Exporters)

If a single process exports directly to both Jaeger and Future AGI through one `TracerProvider`, wrap only the Future AGI `SpanProcessor` with `ContactFilteringSpanProcessor`. Sibling exporters (such as Jaeger) still receive 100% of spans, while Future AGI receives sampled contacts plus all `ERROR` spans:

**Python:**

```python
from fi_instrumentation.sampling import ContactFilteringSpanProcessor

filtered_fi = ContactFilteringSpanProcessor(
    delegate=fi_span_processor,
    rate=0.01,          # 1% of contacts (buckets 0..99)
    keep_errors=True,   # always keep StatusCode.ERROR spans
    stamp_bucket=False, # optional: avoid mutating attributes seen by sibling exporters
)
```

**TypeScript:**

```ts
import { ContactFilteringSpanProcessor } from "@traceai/fi-core";

const filteredFi = new ContactFilteringSpanProcessor({
  delegate: fiSpanProcessor,
  rate: 0.01,
  keepErrors: true,
  stampBucket: false,
});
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
