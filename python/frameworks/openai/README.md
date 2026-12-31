# OpenAI OpenTelemetry Integration

## Overview
This integration provides support for using OpenTelemetry with the OpenAI framework. It enables tracing and monitoring of applications built with OpenAI.

## Installation

1. **Install traceAI OpenAI**

```bash
pip install traceAI-openai
```


### Set environment variables
Set the Future AGI keys for tracing and the OpenAI key for the Quickstart request:

```bash
export FI_API_KEY="your-future-agi-api-key"
export FI_SECRET_KEY="your-future-agi-secret-key"
export OPENAI_API_KEY="your-openai-api-key"
```

## Ollama and self-hosted OpenAI-compatible clients

Keep using this package when your application calls Ollama through the OpenAI
SDK. The official `https://ollama.com/v1` endpoint is attributed to `ollama`
automatically. A local address can host many providers, so set the provider
explicitly for each local or self-hosted client:

```python
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from openai import OpenAI
from traceai_openai import OpenAIInstrumentor, set_client_provider

trace_provider = register(project_type=ProjectType.OBSERVE, project_name="openai_app")
OpenAIInstrumentor().instrument(tracer_provider=trace_provider)

client = OpenAI(base_url="http://localhost:11434/v1", api_key="ollama")
set_client_provider(client, provider="ollama")
```

The override controls `gen_ai.provider.name` on sync and async requests,
including streams, embeddings, Responses and failures. It changes tracing
metadata only; it adds no spans and sends no provider setting to the server.
Use a lowercase provider identifier (1–64 characters, starting with a letter;
letters, digits, `.`, `_` and `-` are accepted), not a URL or secret.

Set the override before making requests. It takes precedence over host detection;
`set_client_provider(client, provider=None)` restores host detection. Other
clients are unaffected. A client returned by `copy()` or `with_options()` is a
separate instance: set its override explicitly too, especially if its endpoint
changes. Unconfigured loopback, proxy and unknown hosts retain the historical
`openai` label; the instrumentor never assumes a local server is Ollama.

For applications using the native `ollama` Python client instead, use
`traceai-ollama`. Do not install both instrumentors for the same API call.
See [Ollama's OpenAI compatibility guide](https://docs.ollama.com/api/openai-compatibility)
for supported endpoints and models.

## Quickstart

### Register Tracer Provider
Set up the trace provider to establish the observability pipeline. The trace provider:

```python
from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType

trace_provider = register(
    project_type=ProjectType.OBSERVE,
    project_name="openai_app"
)
```

### Configure OpenAI Instrumentation
Instrument the OpenAI client before making requests. Use the same entry point for synchronous and asynchronous clients.

```python
from traceai_openai import OpenAIInstrumentor

OpenAIInstrumentor().instrument(tracer_provider=trace_provider)
```

### Make a traced request
Create the client after calling `OpenAIInstrumentor().instrument(...)`.

```python
from openai import OpenAI

# OpenAI reads OPENAI_API_KEY from your environment.
with OpenAI() as client:
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": "Can you tell me a joke?"},
        ],
    )
    print((response.choices[0].message.content or "").strip())
trace_provider.force_flush()  # Flush before a short-lived script exits.
```

## Azure OpenAI

Use the same `traceAI-openai` package and `OpenAIInstrumentor` for Azure OpenAI.
Keep the tracer registration and instrumentation above, and replace the OpenAI
client and request with one of the following examples. Do not enable a second
OpenAI instrumentor for the same calls.

Set your Azure resource key and **deployment name** (not the underlying model ID).
You do not need an OpenAI API key:

```bash
export AZURE_OPENAI_API_KEY="your-azure-resource-key"
export AZURE_OPENAI_DEPLOYMENT="your-deployment-name"
```

### v1 API

For a resource that supports the [Azure OpenAI v1 API](https://learn.microsoft.com/en-us/azure/ai-foundry/openai/api-version-lifecycle),
set its complete base URL, including `/openai/v1/`:

```bash
export AZURE_OPENAI_BASE_URL="https://your-resource.openai.azure.com/openai/v1/"
```

```python
import os
from openai import OpenAI

with OpenAI(
    base_url=os.environ["AZURE_OPENAI_BASE_URL"],
    api_key=os.environ["AZURE_OPENAI_API_KEY"],
) as client:
    response = client.chat.completions.create(
        model=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        messages=[{"role": "user", "content": "Say hello in five words."}],
    )
    print(response.choices[0].message.content)
trace_provider.force_flush()
```

### Versioned Azure API

For an existing `AzureOpenAI` application, keep your resource endpoint and an
API version supported by your deployment. Public Azure resources use
`https://your-resource.openai.azure.com`; [Azure Government](https://learn.microsoft.com/en-us/azure/azure-government/compare-azure-government-global-azure)
resources use `https://your-resource.openai.azure.us`:

```bash
export AZURE_OPENAI_ENDPOINT="https://your-resource.openai.azure.us"
export AZURE_OPENAI_API_VERSION="<supported-api-version>"
```

```python
import os
from openai import AzureOpenAI

with AzureOpenAI(
    azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"],
    api_version=os.environ["AZURE_OPENAI_API_VERSION"],
    api_key=os.environ["AZURE_OPENAI_API_KEY"],
) as client:
    response = client.chat.completions.create(
        model=os.environ["AZURE_OPENAI_DEPLOYMENT"],
        messages=[{"role": "user", "content": "Say hello in five words."}],
    )
    print(response.choices[0].message.content)
trace_provider.force_flush()
```

Both clients use the existing instrumentation, including async clients and
streaming. Spans from resource hosts under `openai.azure.com` and
`openai.azure.us` are labelled `gen_ai.provider.name="azure"`; custom gateways
retain their existing provider label. If you use Microsoft Entra ID, keep the
SDK token-provider configuration for your cloud instead of the API-key setup.

For `AzureOpenAI` and `AsyncAzureOpenAI` instances, including custom gateways,
spans also record `azure.openai.deployment` (the client's `azure_deployment`,
otherwise the request's `model`), `azure.openai.api_version` (when present in the
client's default query), `server.address` (lowercase endpoint host only), and
`server.port` (when explicitly present in the endpoint URL). Unavailable values
are omitted; this metadata excludes full URLs, credentials and other query
parameters. Plain `OpenAI`/`AsyncOpenAI` clients, including the v1 example above,
keep provider attribution only. Explicit `set_client_provider(...)` overrides
still take precedence for `gen_ai.provider.name`.

Azure Government does not change the trace export destination. Configure an
approved Future AGI destination and content settings before tracing sensitive
workloads; prompts and responses are captured by default.
## Baseten

Use the same `OpenAIInstrumentor` with Baseten's OpenAI-compatible clients; no
second instrumentor is needed. After the Quickstart tracer setup, create your
client with `api_key=os.environ["BASETEN_API_KEY"]` and the appropriate base URL:

- Model APIs: `https://inference.baseten.co/v1`.
- Dedicated deployments: your deployment's OpenAI-compatible base URL, such as
  `https://model-abc123.api.baseten.co/environments/production/sync/v1`.

The hosted endpoint and dedicated `model-*.api.baseten.co` endpoints, including
regional model endpoints, are attributed to `baseten`. Unknown proxies retain
`openai` unless you set an explicit client provider override. Supported API
routes and model names depend on the deployment; use the values in
[Baseten's inference API reference](https://docs.baseten.co/reference/inference-api/overview).
The standalone Model APIs recipe in `python/examples/baseten` accepts only Model
APIs URLs; use the OpenAI client directly for a dedicated deployment. Baseten's
separate Performance Client and non-OpenAI protocols need their own tracing setup.

## MiniMax Chat Completions

MiniMax's [OpenAI-compatible API](https://platform.minimax.io/docs/api-reference/text-openai-api)
uses the same `OpenAIInstrumentor`; no second instrumentor is needed. With the
tracer provider configured above, make a text request as follows:

```python
import os

from openai import OpenAI
from traceai_openai import OpenAIInstrumentor

OpenAIInstrumentor().instrument(tracer_provider=trace_provider)

with OpenAI(
    api_key=os.environ["MINIMAX_API_KEY"],
    base_url="https://api.minimax.io/v1",
) as client:
    response = client.chat.completions.create(
        model=os.environ["MINIMAX_MODEL"],
        messages=[{"role": "user", "content": "Give me three names for a weather app."}],
    )
    print(response.choices[0].message.content)
```

Set `MINIMAX_API_KEY` to your MiniMax key and `MINIMAX_MODEL` to a model available
to your account. The international endpoint is `https://api.minimax.io/v1`;
the [mainland China endpoint](https://platform.minimax.cn/docs/api-reference/text-openai-api)
is `https://api.minimax.cn/v1`. These exact hosts, plus the legacy
`api.minimaxi.com` and `api.minimax.chat` hosts, produce
`gen_ai.provider.name=minimax`. Custom proxies retain the `openai` attribution;
a MiniMax model name alone does not identify the serving provider.

Enable only one instrumentor for a request. Combining `OpenAIInstrumentor` and
`MiniMaxInstrumentor` produces duplicate model spans. The dedicated
`traceAI-minimax` package is **not deprecated** by this setup: the shared route
requires OpenAI SDK 1.69 or later and is not yet a field-for-field replacement.
If you depend on the dedicated package's response IDs or finish reasons, keep
that integration until those fields have a migration path. The shared route
also does not yet export streamed tool arguments and can omit streamed text
when the final chunk has null usage; use non-streaming calls for these cases.

## Transcribe audio

After registering the provider and instrumenting the client, use a parsed
transcription response. The instrumentor records `gen_ai.operation.name=transcription`
and the input, output and total token counts reported by the API. Missing usage
and duration-based billing do not produce token counts; no tokens are estimated.
Uploaded audio bytes are not added to spans.

```python
from openai import OpenAI

try:
    with OpenAI() as client, open("meeting.wav", "rb") as audio:
        transcription = client.audio.transcriptions.create(
            model="gpt-4o-transcribe",
            file=audio,
            response_format="json",
        )
        print(transcription.text)
finally:
    trace_provider.force_flush()
    trace_provider.shutdown()
```

For `stream=True`, consume the returned stream in `with stream:` (or
`async with stream:` for `AsyncOpenAI`). The span finishes on exhaustion, explicit
`close()`, or context exit, including early exits and errors. The terminal
`transcript.text.done` event supplies the transcript and usage; stopping before
that event does not produce a completed transcript or estimated usage.

Request prompts and transcripts are content. Configure `TraceConfig(hide_inputs=True,
hide_outputs=True)` when calling `instrument()` to mask them while keeping token
counts. Error-detail masking additionally requires a fi-instrumentation-otel version
that supports `hide_error_details`.

## Python transport coverage

- Chat Completions and Responses HTTP calls, including their parsed SSE streams,
  use `OpenAIInstrumentor`.
- Transcription extraction supports parsed `json`, `verbose_json`, and, when
  available in the installed SDK, `diarized_json` responses, plus transcription
  SSE events. Token attributes are emitted only when the API reports token usage.
- `client.responses.connect()` uses WebSockets and is **not instrumented** by
  this package. Use `client.responses.create(..., stream=True)` for a traced
  streaming Responses request when an HTTP transport fits your application.
- The separate `traceAI-openai-realtime` integration targets `client.realtime.connect()`;
  it does not add coverage for Responses WebSockets.
- Raw `.with_streaming_response` wrappers, binary speech-download lifetimes,
  and text/SRT/VTT transcription formats are outside this audio extraction contract.
  Use the parsed JSON or SSE transcription route above for audio tracing.

### Fields sent with `extra_body`

A Responses span records only model names and settings from `extra_body`: `model`,
`temperature`, `top_p`, `max_output_tokens`, `max_tool_calls`, `parallel_tool_calls`,
`reasoning`, `service_tier`, `truncation`, `background`, `store`, `stream`, and
Perplexity's `effort`, `preset`, `models`, `max_steps` and `language_preference`.
Every other field is sent and not recorded. The spans of the other calls record only
`model` from `extra_body`.

## Cloudflare AI Gateway

Use the same `OpenAIInstrumentor` with Cloudflare's [REST API](https://developers.cloudflare.com/ai-gateway/usage/rest-api/) base URL, `https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1`. Existing `/v1/{account_id}/{gateway_id}/compat` clients on `gateway.ai.cloudflare.com` remain supported; Cloudflare recommends the REST API for new integrations.

On these endpoints, documented model prefixes identify the requested provider: `openai/`, `anthropic/`, `google/` or `google-ai-studio/`, and `xai/` or `grok/`. Workers AI's `@cf/` prefix identifies Cloudflare, not the model's author. Dynamic routes (`dynamic/{route}`), unknown prefixes and unsupported Cloudflare paths leave `gen_ai.provider.name` unset rather than guessing. `server.address` (and a non-default `server.port`) retains the Cloudflare endpoint; account IDs, gateway IDs, query strings and URL credentials are not captured as endpoint attributes.

Cloudflare's native gateway export is a separate tracing route. Enabling both produces separate application and gateway spans; this instrumentor does not deduplicate them.

## BytePlus ModelArk

Use the same `OpenAIInstrumentor` with BytePlus's OpenAI-compatible Chat API;
no separate BytePlus instrumentation package is needed. Set `ARK_API_KEY` and
`ARK_MODEL` to your ModelArk platform key and model or endpoint ID, alongside
`FI_API_KEY` and `FI_SECRET_KEY` for Future AGI.

```python
import os

from fi_instrumentation import register
from fi_instrumentation.fi_types import ProjectType
from openai import OpenAI
from traceai_openai import OpenAIInstrumentor

trace_provider = register(
    project_type=ProjectType.OBSERVE,
    project_name="byteplus-chat",
)
OpenAIInstrumentor().instrument(tracer_provider=trace_provider)

try:
    with OpenAI(
        api_key=os.environ["ARK_API_KEY"],
        base_url="https://ark.ap-southeast.bytepluses.com/api/v3",
    ) as client:
        response = client.chat.completions.create(
            model=os.environ["ARK_MODEL"],
            messages=[{"role": "user", "content": "Suggest a name for a travel app."}],
        )
        print(response.choices[0].message.content)
finally:
    trace_provider.force_flush()
    trace_provider.shutdown()
```

The [documented regional hosts](https://docs.byteplus.com/docs/ModelArk/2191806)
`ark.ap-southeast.bytepluses.com` (Johor) and `ark.eu-west.bytepluses.com`
(Dublin) are attributed to `gen_ai.provider.name=byteplus`. Use the host for
your key and endpoint's region. The `/api/v3` endpoint is ModelArk's platform
API, not the Coding Plan endpoint; the wrong endpoint can incur separate charges.

This recipe covers Python Chat Completions: synchronous and asynchronous calls,
streaming text, non-streaming tool-call outputs, and token usage when returned.
For streaming usage, pass `stream_options={"include_usage": True}` and consume
the stream. Streaming tool-call spans include tool definitions and usage, but
the shared instrumentor does not currently record their generated tool arguments.
Tool execution needs its own instrumentation. This is not instrumentation for
`arkruntime.Ark`, reasoning content, or other proprietary ModelArk APIs.

Prompts, completions, tool definitions and request parameters are captured by
default. Review [traceAI privacy settings](https://docs.futureagi.com/docs/tracing)
before sending sensitive content.

## Vercel AI Gateway

Use the same `OpenAIInstrumentor` for Chat Completions sent to Vercel AI Gateway;
no gateway-specific package or OpenAI key is needed. Set `AI_GATEWAY_API_KEY` to your Vercel
AI Gateway key and `AI_GATEWAY_MODEL` to a current
[model ID](https://vercel.com/ai-gateway/models):

```bash
export AI_GATEWAY_API_KEY="your-vercel-ai-gateway-key"
export AI_GATEWAY_MODEL="<provider>/<model>"
```

Keep the tracer registration and instrumentation from the Quickstart above,
then replace its OpenAI client and request with:

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="https://ai-gateway.vercel.sh/v1",
    api_key=os.environ["AI_GATEWAY_API_KEY"],
)
response = client.chat.completions.create(
    model=os.environ["AI_GATEWAY_MODEL"],
    messages=[{"role": "user", "content": "Say hello in five words."}],
)
print(response.choices[0].message.content)
trace_provider.force_flush()  # Flush before a short-lived script exits.
```

The documented gateway host is labelled `gen_ai.provider.name="vercel"`.
This identifies the service the client calls, **not** the upstream model provider
or a fallback provider. Unknown proxies and look-alike hosts retain their existing
provider label. Sync, async, streamed and failed calls use the same attribution.

Client spans capture prompts, responses and returned token usage. They do not
reconstruct gateway routing, retries, cost or provider attempts. Vercel's separate
[Trace Drains](https://vercel.com/docs/ai-gateway/observability-and-spend/trace-drains)
provide those gateway details but omit prompts and completions. A drain is not
configured by `OpenAIInstrumentor`; do not sum client and drain token counts for
the same request as separate model usage.

