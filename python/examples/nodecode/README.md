# Nodecode (OpenAI-compatible) with traceAI

This recipe traces Chat Completions through the official `openai` Python SDK at `https://api.nodecode.ai/v1`. It uses `traceai-openai`; no Nodecode tracing package is needed.

## Install

From this directory:

```bash
pip install -r requirements.txt
```

Or install the packages directly:

```bash
pip install traceAI-openai fi-instrumentation-otel openai
```

The requirements fix `openai==3.24.0`, the tested version, and take the newest `traceAI-openai` and `fi-instrumentation-otel`. Dependency variants are listed under [Tests](#tests).

## Configure

| Variable | Purpose | Sent to |
|---|---|---|
| `FI_API_KEY` | Future AGI API key | Tracer only |
| `FI_SECRET_KEY` | Future AGI secret key | Tracer only |
| `NODECODE_API_KEY` | Nodecode API key (`sk-nc-...`); required | OpenAI client only |
| `NODECODE_MODEL` | Requested model, for example `nodecode-cyber-v1`; required unless `--model` is given | OpenAI client |
| `NODECODE_BASE_URL` | Optional override; defaults to `https://api.nodecode.ai/v1` | OpenAI client |
| `FI_BASE_URL` | Optional Future AGI collector origin | Tracer only |
| `FI_PROJECT_NAME` | Optional Observe project name; defaults to `nodecode-example` | Tracer only |

The app checks `NODECODE_API_KEY` and `NODECODE_MODEL` (unless `--model` supplies the model). Missing or empty values exit 2 before tracing. A refused `NODECODE_BASE_URL` also exits 2. The recipe does not check the Future AGI keys.

On `api.nodecode.ai`, the URL must use HTTPS and exactly `/v1` or `/v1/`. The root does not serve the Chat Completions surface. Endpoint URLs such as `/v1/chat/completions`, `/v1/responses`, `/v1/messages`, queries, and fragments are refused. Host comparisons handle case and trailing dots. Whitespace, control characters, non-ASCII or malformed IDNA hosts, and URL credentials are refused before tracing. Valid customer proxy and loopback HTTP or HTTPS URLs are accepted for testing or custom deployments. Validation returns the supplied URL unchanged. The OpenAI SDK then adds a trailing slash: the default client base URL is `https://api.nodecode.ai/v1/`, and the request goes to `https://api.nodecode.ai/v1/chat/completions`.

The hosted URL and OpenAI compatibility are documented in the [Nodecode Cyber v1 documentation](https://nodecode.ai/docs/cyber).

## Run

From this directory, replace these placeholders with your own keys:

```bash
export FI_API_KEY="placeholder-futureagi-api-key"
export FI_SECRET_KEY="placeholder-futureagi-secret-key"
export NODECODE_API_KEY="placeholder-nodecode-key"
export NODECODE_MODEL="nodecode-cyber-v1"
python src/app.py
python src/app.py --stream
```

Use `--model` to override `NODECODE_MODEL`, or `--prompt` to supply a question. Set `FI_PROJECT_NAME` to send the traces to another Observe project; unset or empty, they go to `nodecode-example`. These commands make real provider calls when configured with real keys. The tests below use placeholders and local fixtures.

## Code

This is the essential flow from `src/app.py`. Instrument before creating the client. Put `src/` on `PYTHONPATH` to import `make_client` from `app`.

```python
import os
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from traceai_openai import OpenAIInstrumentor
from app import make_client

provider = register(  # FI_PROJECT_NAME overrides, as in src/app.py
    project_name=os.environ.get("FI_PROJECT_NAME") or "nodecode-example", project_type=ProjectType.OBSERVE,
    set_global_tracer_provider=False, verbose=False,
)
OpenAIInstrumentor().instrument(tracer_provider=provider)
with make_client() as client:  # OpenAI(base_url=..., api_key=...) inside the helper
    response = client.chat.completions.create(
        model="nodecode-cyber-v1", messages=[{"role": "user", "content": "What is a coral reef?"}],
    )
provider.force_flush()
```

## What you see in Future AGI

The fixtures produce one `ChatCompletion` span with `gen_ai.span.kind=LLM` per call. With `traceai-openai`, the provider field says `openai` (`gen_ai.provider.name` is the shared instrumentor's label unless `api.nodecode.ai` is mapped separately).

For a successful non-streamed call, `gen_ai.request.model` is the model id the provider returns in its response (`nodecode-cyber-v1`). The requested model stays in the JSON attribute `gen_ai.request.parameters`. For streamed and failed calls, `traceai-openai` 0.1.10 and earlier leave `gen_ai.request.model` absent; the requested model is still in `gen_ai.request.parameters`. Hiding invocation parameters with `FI_HIDE_LLM_INVOCATION_PARAMETERS=true` removes that JSON attribute, so those versions record no model at all on streamed and failed spans. Later versions record the requested model in `gen_ai.request.model` either way; the tests accept both.

The tests pin usage attributes `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, and `gen_ai.usage.total_tokens` when the response carries `usage`. When `usage` is absent from a response, those attributes are omitted and never replaced with zero. The default stream fixture exports none of these attributes. A stream with `stream_options={"include_usage": True}` and a final empty-choices usage chunk exports all three, and the CLI guards empty-choices chunks with `if chunk.choices:`. The same instrumentor accumulates streamed output text in `output.value`. The CLI leaves `stream_options` unset by default.

The 401 and 429 fixtures raise the SDK's `AuthenticationError` and `RateLimitError`. Each exports one ERROR span with an exception event. Error tests disable SDK retries so a fixture produces one request. Gateway errors such as an invalid or missing API key (401) or rate limits (429) come from Nodecode: the SDK raises them and the span records them as ERROR. They are not Future AGI ingest failures.

## Provider specifics

Nodecode (`Foresight Labs`, based in the Netherlands) serves OpenAI-compatible Chat Completions at `https://api.nodecode.ai/v1` with `nodecode-cyber-v1` (1,048,576-token context window, 131,072 max output tokens) and lists active models at `GET https://api.nodecode.ai/v1/models` ([Nodecode Cyber v1 documentation](https://nodecode.ai/docs/cyber)). API keys use the `sk-nc-` prefix and are managed at [Nodecode API keys](https://nodecode.ai/account/keys).

Requests may pass `extra_body={"reasoning_effort": "none"}` to adjust Cyber v1 reasoning behavior per call. In the fixture test, the server receives `reasoning_effort` unchanged in the request body, while in current `traceai-openai`, `extra_body` fields are absent from `gen_ai.request.parameters` because the instrumentor reads the SDK's `json_data` before `extra_body` is merged. The requested `model` remains in parameters.

## Privacy

`FI_HIDE_INPUTS=true` (or an instrumentor `TraceConfig(hide_inputs=True)`) masks input attributes only. A prompt marker disappears from the exported attributes and events in the control test. The provider still receives the prompt. Future AGI masking is separate from the provider's own retention policy ([Nodecode Zero Data Retention](https://nodecode.ai/zero-data-retention)).

For a non-streamed Chat Completions call, `output.value` is the assistant text. Unrecognised top-level response fields are not exported: the test adds one, verifies that the SDK receives it and that the exported span omits it while keeping the assistant text. Model, usage and output-message attributes are still exported as described above. Streams export accumulated text with no raw-response fallback. Set `FI_HIDE_OUTPUTS=true` to mask output attributes; controls cover both non-streamed responses and streamed text.

## Limits / not covered

- Responses API (`/v1/responses`), Anthropic Messages API (`/v1/messages`), and image generation (`/v1/images/generations`) on `api.nodecode.ai`. This recipe covers `/v1/chat/completions` only.
- Embeddings. Nodecode does not expose an `/v1/embeddings` endpoint.
- Tool calling, vision, prompt-caching token breakdown attributes, and reasoning-token span attributes. Documentation at [Nodecode Cyber v1 documentation](https://nodecode.ai/docs/cyber) does not establish coverage by this test suite.
- Hosted model availability, pricing, billing, and costs.
- Native server-side trace export. Nodecode operates memory-only zero data retention and does not retain or export prompt/response traces; this recipe traces on the client with `traceai-openai`, so calls made without the instrumented SDK are not traced.

## Tests

Run from the repository root against repository source:

```bash
env -u PYTHONPATH PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="python/examples/nodecode/src:python:python/frameworks/openai:python/tests" \
  uv run --no-project --python 3.11 \
  --with 'openai==3.24.0' --with httpx --with 'wrapt<2' \
  --with opentelemetry-api --with opentelemetry-sdk --with opentelemetry-instrumentation \
  --with opentelemetry-exporter-otlp-proto-http --with requests --with protobuf \
  --with opentelemetry-proto --with pydantic --with jsonschema --with pytest \
  pytest python/examples/nodecode/tests -q -p no:cacheprovider --noconftest -o addopts= -rfEs
```

Against published packages:

```bash
env -u PYTHONPATH PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="python/examples/nodecode/src:python/tests" \
  uv run --no-project --python 3.11 \
  --with 'openai==3.24.0' --with httpx --with 'wrapt<2' \
  --with 'traceAI-openai>=0.1.17' --with 'fi-instrumentation-otel>=1.5.3' \
  --with opentelemetry-api --with opentelemetry-sdk --with opentelemetry-instrumentation \
  --with opentelemetry-exporter-otlp-proto-http --with requests --with protobuf \
  --with opentelemetry-proto --with pydantic --with jsonschema --with pytest \
  pytest python/examples/nodecode/tests -q -p no:cacheprovider --noconftest -o addopts= -rfEs
```

For the SDK floor, replace the `openai==3.24.0` pin with `openai==1.69.0`. For the other Python versions, change `--python`. The suite uses MockTransport at the documented host and local servers bound to `127.0.0.1`. Child processes use a socket guard that refuses external DNS and connections before they happen. A readiness sentinel and a negative control verify that the guard is installed and works.

| Python | `openai` | traceAI packages | Local check configuration |
|---|---|---|---|
| 3.10, 3.11, 3.12, 3.13 | 3.24.0 | `traceai-openai` and `fi_instrumentation` from this repository | Commands above |
| 3.11 | 1.69.0 (the `traceai-openai` floor) | from this repository | Commands above |
| 3.11 | 3.24.0 | published `traceAI-openai>=0.1.17` and `fi-instrumentation-otel>=1.5.3` from PyPI | Commands above |

## Official API references

- [Nodecode Cyber v1 documentation](https://nodecode.ai/docs/cyber)
- [Nodecode API keys](https://nodecode.ai/account/keys)
- [Nodecode models](https://nodecode.ai/docs/models)
- [Nodecode Zero Data Retention](https://nodecode.ai/zero-data-retention)
