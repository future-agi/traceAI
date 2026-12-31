# TraceConfig - Privacy & Data Redaction

TraceConfig controls what data is captured in traces. Use it to protect sensitive information and comply with privacy requirements.

## Overview

By default, traceAI captures all data including prompts, completions, and model parameters. TraceConfig lets you selectively hide this data.

## Configuration Options

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `hide_inputs` | bool | `false` | Hide all input values and messages |
| `hide_outputs` | bool | `false` | Hide all output values and messages |
| `hide_input_messages` | bool | `false` | Hide input message content only |
| `hide_output_messages` | bool | `false` | Hide output message content only |
| `hide_input_images` | bool | `false` | Hide images in inputs, embedded (base64) and by URL |
| `hide_input_text` | bool | `false` | Hide text content in inputs |
| `hide_output_text` | bool | `false` | Hide text content in outputs |
| `hide_embedding_vectors` | bool | `false` | Hide embedding vector values |
| `hide_llm_invocation_parameters` | bool | `false` | Hide model parameters (temperature, etc.) |
| `base64_image_max_length` | int | `32000` | Truncate large base64 images |
| `hide_error_details` | bool | derived | Hide error messages and stacktraces (Python). Unset: on when any of `hide_inputs`, `hide_outputs`, `hide_input_messages`, `hide_output_messages`, `hide_input_text`, `hide_output_text` is on |

## Python Usage

### Via Environment Variables

```bash
export FI_HIDE_INPUTS=true
export FI_HIDE_OUTPUTS=true
export FI_HIDE_INPUT_MESSAGES=true
export FI_HIDE_OUTPUT_MESSAGES=true
export FI_HIDE_INPUT_IMAGES=true
export FI_HIDE_INPUT_TEXT=true
export FI_HIDE_OUTPUT_TEXT=true
export FI_HIDE_EMBEDDING_VECTORS=true
export FI_HIDE_LLM_INVOCATION_PARAMETERS=true
export FI_BASE64_IMAGE_MAX_LENGTH=16000
export FI_HIDE_ERROR_DETAILS=true
```

### Via Code

```python
from fi_instrumentation.instrumentation.config import TraceConfig

config = TraceConfig(
    hide_inputs=True,
    hide_outputs=True,
    hide_input_messages=True,
    hide_output_messages=True,
    hide_input_images=True,
    hide_input_text=True,
    hide_output_text=True,
    hide_embedding_vectors=True,
    hide_llm_invocation_parameters=True,
    base64_image_max_length=16000,
    hide_error_details=True,
)
```

## TypeScript Usage

```typescript
import { OpenAIInstrumentation } from "@traceai/openai";

const instrumentation = new OpenAIInstrumentation({
    traceConfig: {
        hideInputs: true,
        hideOutputs: true,
        hideInputMessages: true,
        hideOutputMessages: true,
        hideInputImages: true,
        hideInputText: true,
        hideOutputText: true,
        hideEmbeddingVectors: true,
        base64ImageMaxLength: 16000,
        // Optional: defaults to on whenever any of the content-hiding flags above is on
        hideErrorDetails: true,
    }
});
```

In TypeScript (`@traceai/fi-core` 1.1.0+), the masking also covers the attributes an instrumentation passes when it creates a span (most instrumentations put the prompt there). Earlier versions exported those unmasked. Besides `input.value` / `output.value` and the input / output messages, `hideInputs` redacts `raw.input` (the raw request body) and `llm.prompt_template.variables`, and `hideOutputs` redacts `raw.output`.

### Error details (TypeScript)

Error text can quote hidden content: provider error bodies echo prompts, and stack traces carry local file paths. `@traceai/fi-core` 1.1.0+ handles errors like this:

- Always: the span keeps status `ERROR` and gets `error.type` (the provider error code such as `model_not_found` when there is one, otherwise the error class name). The status description is the error message only, never a stack trace. The stack trace stays in `exception.stacktrace` on the exception event.
- With `hideErrorDetails` on, the `ERROR` status has no description, and these keys are dropped from span attributes, exception events and other events:
  - `exception.message`
  - `exception.stacktrace`
  - `error.message`
  - instrumentor-specific keys ending in `.exception.message`, `.exception.stacktrace`, `.error.message` or `.error_message` (for example `autogen.error.message`, `autogen.tool.error_message`)

  Every other attribute is kept, including `exception.type`, `exception.escaped` and `error.type`. This is the same key list as Python.

`hideErrorDetails` (env `FI_HIDE_ERROR_DETAILS`) is tri-state. When you don't set it, it is on if any of `hideInputs`, `hideOutputs`, `hideInputMessages`, `hideOutputMessages`, `hideInputText` or `hideOutputText` is on. Set it to `false` explicitly to keep error details while hiding content.

### Provider keys in recorded text

Python replaces API keys and tokens in span text with `<API_KEY>` when it recognises their format. `register()` also reads the usual key variables, such as `OPENAI_API_KEY`, `AZURE_OPENAI_API_KEY`, `MISTRAL_API_KEY` or `HF_TOKEN`, and replaces their exact values in span text, whatever their format. Set the variables before you call `register()`. Only a value that looks like a key is replaced: at least 16 characters with letters and digits, and no URL, file path or placeholder such as `your-api-key-here`. `TraceConfig(secret_redaction=False)` or `FI_SECRET_REDACTION=false` turns both off, unless PII redaction is on. This covers the spans of the traceAI packages and of `FITracer`. Spans that your program makes with a tracer of OpenTelemetry itself, and the spans that Semantic Kernel writes with `sensitive=True`, keep their text.

## Configuration Precedence

Configuration is applied in this order (later overrides earlier):

1. Default values
2. Environment variables
3. Programmatic configuration

## Ids that hold a key (Python)

A session, user or conversation id (`session.id`, `user.id`, `gen_ai.conversation.id`, `conversation.id`) that holds a key becomes a marker of its own, such as `<API_KEY:3f2a9c1be07d>`: the key is hidden, and two sessions stay two sessions. The digits depend on your Future AGI secret key, so the markers change when you change that key; without a key they change with every start of the program. Services that send with different keys give one id different markers, so a session that runs through both is shown as two. A program that calls `register()` twice with different keys uses the last key for the markers of both.

In a hand-written setup this holds for spans that are written through a traceAI tracer: `FITracer` and the traceAI integrations. The LiveKit integration sends the spans of the library's own tracer, so an id on them is sent as you set it.

## Common Use Cases

### Production Privacy

Hide all user content but keep model parameters:

```python
config = TraceConfig(
    hide_inputs=True,
    hide_outputs=True,
    hide_llm_invocation_parameters=False,  # Keep for debugging
)
```

### PII Protection

Hide text content but keep message structure:

```python
config = TraceConfig(
    hide_input_text=True,
    hide_output_text=True,
    # Messages will show roles but "__REDACTED__" for content
)
```

### Large Image Handling

Truncate large images to reduce trace size:

```python
config = TraceConfig(
    base64_image_max_length=10000,  # Truncate images > 10KB
    hide_input_images=False,        # Keep small images
)
```

### Embedding Privacy

Hide vector values for embedding operations:

```python
config = TraceConfig(
    hide_embedding_vectors=True,  # Vectors shown as "__REDACTED__"
)
```

### Complete Redaction

Hide everything for maximum privacy:

```python
config = TraceConfig(
    hide_inputs=True,
    hide_outputs=True,
    hide_llm_invocation_parameters=True,
    hide_embedding_vectors=True,
)
```

## Redacted Values

When data is hidden, it's replaced with `"__REDACTED__"`:

```json
{
    "llm.input_messages": [
        {
            "role": "user",
            "content": "__REDACTED__"
        }
    ],
    "llm.output_messages": [
        {
            "role": "assistant",
            "content": "__REDACTED__"
        }
    ]
}
```

## Error Details

Error text is content too: provider error bodies can quote the prompt back and carry
request or session ids, and Python tracebacks carry local file paths.

With `hide_error_details` on (Python), a failed span keeps:
- status `ERROR`, with no description
- `error.type`: the provider error code (for example `model_not_found`) or the fully
  qualified exception class
- exception events with `exception.type` (and `exception.escaped`) only

and drops `exception.message`, `exception.stacktrace`, `error.message` and
instrumentor keys ending in `.error.message` / `.error_message`. A failed LangChain run
also records no outputs: LangChain fills them with the provider's error response
(error body, response headers, request ids).

If you don't set `hide_error_details` (or `FI_HIDE_ERROR_DETAILS`), it is on whenever
any of `hide_inputs`, `hide_outputs`, `hide_input_messages`, `hide_output_messages`,
`hide_input_text` or `hide_output_text` is on. Set it to `false` explicitly to keep
error messages while hiding inputs and outputs:

```python
config = TraceConfig(
    hide_inputs=True,
    hide_outputs=True,
    hide_error_details=False,  # keep error messages for debugging
)
```

With it off, the status description is the exception message only, never a traceback;
the stacktrace is recorded on the exception event.

`error.type` is set only on spans that end with status `ERROR` (an exception recorded on
a span that still succeeds, such as a retried timeout, does not set it). It is the
provider error code for exceptions from openai, anthropic, groq, litellm,
botocore/boto3, google-genai, google-api-core and mistralai (for example
`model_not_found`, `not_found_error`, `ValidationException`, `NOT_FOUND`), the HTTP
status for httpx `HTTPStatusError` (`"404"`), and the fully qualified exception class
for everything else (for example `sqlalchemy.exc.OperationalError`).

## Spans of Other Libraries

Some libraries write their own OpenTelemetry spans, for example AutoGen, Pydantic AI, Google ADK, Semantic Kernel, Microsoft Agent Framework and the Anthropic SDK. When the provider from `register()` is the global one, these spans are sent to Future AGI too.

In Python, with `fi-instrumentation-otel` newer than 1.5.2, the hide settings are applied to these spans as well: message lists, system instructions, tool arguments and results, message events and error text. This happens on the copy sent to Future AGI; other exporters of your application receive the span as the library wrote it.

### Which spans are covered

The settings know content by the name of its attribute. The names come from the packages in this table, and each was run in the versions shown. With `hide_inputs` and `hide_outputs` on, no text of the user, the model or a tool left the program in these runs, apart from what "What stays" lists. The runs were agent and model calls with tools, streams, images and refused requests, where the package has them. They also used the embedder, image generator, transcriber and decision models of Pydantic AI, the memory and decision models of Strands Agents, and the search grounding and auto-tracing plugin of Google ADK. Google ADK 2.17.1 writes messages and the arguments and results of tools only when you turn that on; it was run with its earlier and its current names. Sessions with a realtime voice model were not run.

| Spans written by | Tested versions |
|------------------|-----------------|
| The library itself | AG2 1.4.5, AgentScope 2.0.13, Anthropic SDK 2.25.0, AutoGen 0.7.5, Cognee 1.6.21, Google ADK 2.17.1, Haystack 2.31.1, LiveKit Agents 1.9.7, Microsoft Agent Framework 1.29.0, Mirascope 2.8.4, Pipecat 1.19.0, Pydantic AI 0.2.20 and 2.85.0, Semantic Kernel 1.48.0, Strands Agents 1.71.0 |
| OpenInference instrumentations | Agno 1.2.9, Anthropic 3.4.3, AutoGen AgentChat 0.1.36, Google ADK 1.1.13, LangChain 0.1.94, LiteLLM 0.1.65, OpenAI 0.1.81, OpenAI Agents 2.9.4, Pipecat 2.0.20 |
| Traceloop instrumentations, 0.64.2 | Anthropic, Chroma, LangChain, LlamaIndex, MCP, OpenAI, OpenAI Agents |
| traceAI packages, with settings given to `register()` | traceai-ag2 0.1.0, traceai-agent-framework 0.1.0, traceai-agno 0.2.3, traceai-anthropic 0.1.14, traceai-autogen 0.2.2, traceai-claude-agent-sdk 0.1.2, traceai-crewai 0.1.11, traceai-langchain 0.1.12 and 0.2.4, traceai-litellm 0.1.12, traceai-livekit 0.2.1, traceai-openai 0.1.16, traceai-openai-agents 0.1.8, traceai-pipecat 0.1.3, traceai-promptflow 0.1.0, traceai-pydantic-ai 0.2.0, traceai-semantic-kernel 0.1.2, traceai-smolagents 0.1.8, traceai-strands 0.1.2 |

Your own spans are covered for `input.value`, `output.value` and the names of OpenTelemetry's GenAI conventions.

### Other libraries and other names

An attribute whose name is not known stays on the span as the library wrote it. This is so for libraries that are not in the table, for later versions that write new names, for parts of a library that were not run, and for names of your own. To keep such an attribute out of your traces, turn off the recording of content in the library, or leave the attribute out in an exporter of your own:

```python
from fi_instrumentation import register
from fi_instrumentation.otel import HTTPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan

PRIVATE = {"my_library.question", "my_library.reply"}


class WithoutPrivate(HTTPSpanExporter):
    def export(self, spans, *args, **kwargs):
        return super().export([
            ReadableSpan(
                name=span.name, context=span.context, parent=span.parent, resource=span.resource,
                attributes={k: v for k, v in (span.attributes or {}).items() if k not in PRIVATE},
                events=span.events, links=span.links, kind=span.kind, status=span.status,
                start_time=span.start_time, end_time=span.end_time,
                instrumentation_scope=span.instrumentation_scope,
            )
            for span in spans
        ], *args, **kwargs)


register(project_name="my-project", span_exporter=WithoutPrivate())
```

Run your application once with the settings on and look at a trace before you rely on them for a library that is not in the table.

### Which settings apply

- `register(trace_config=...)`: holds for the spans of the provider that `register()` returns. In a program started with `fi-instrument` or `FI_AUTO_INSTRUMENT` it holds for the automatic instrumentation too.
- Without it, the `FI_HIDE_*` variables. A `TraceConfig` you pass to an instrumentor in code still decides about the spans of that instrumentor.
- `init(config=...)`: the settings of the automatic instrumentation, whoever made the tracer provider. They replace the privacy settings of `futureagi.toml`.
- `init(trace_config=...)`: hides what it names in addition to `config`, the variables and `futureagi.toml`. With several of them, everything that one of them hides is hidden. One exception: on the spans of the integrations, a `False` given in `config` wins over the variable, for example `config=TraceConfig(hide_inputs=False)` next to `FI_HIDE_INPUTS=true`.
- A later `init()` or `auto_instrument()` adds the settings it is given and never turns one off. Where settings that you give cannot hold, one warning in the log says so, for example for `instrument(config=...)` of an integration that the automatic instrumentation has already turned on.
- `traceai-cognee` and `traceai-agentscope` send through an exporter of their own. The variables hold there. The settings of `register()` hold with the versions after traceai-cognee 0.1.2 and traceai-agentscope 0.1.0.
- `traceai-temporal`, `traceai-grafi`, `traceai-hermes-agent`, `traceai-harbor` and `traceai-openwebui` start a tracer provider of their own, so the settings of `register()` do not reach them. Their README files say how they treat content.

### What each setting takes

What each setting takes when it is the only one that is on (Python). "Absent" means the attribute is not on the span; everything else that is listed becomes `__REDACTED__`. What the table does not name stays, in particular names, times, the error status and type, model names, finish reasons and token counts.

| Setting | On spans traceAI writes | On spans of other libraries and of your own code |
|---------|-------------------------|--------------------------------------------------|
| `hide_inputs` | `input.value`, `gen_ai.system_instructions`, tool definitions, `gen_ai.tool.call.arguments`, request parameters, agent and tool descriptions, embedded text. Absent: the input messages with their roles, tool calls and images | `input.value`, system instructions, tool definitions and descriptions, tool arguments, agent descriptions, invocation parameters, embedded text. Absent: the input messages and the content of message events |
| `hide_input_messages` | `input.value`, embedded text. Absent: the input messages | as with `hide_inputs`, but agent descriptions and `gen_ai.tool.description` stay |
| `hide_input_text` | `input.value`, the text in the input messages, embedded text. Roles, tool calls, images and tool definitions stay | as with `hide_input_messages`: a message list in one attribute cannot be divided |
| `hide_input_images` | `input.value`. Absent: the images in the input messages; their text stays | `input.value`, and a message attribute that has an image. Attributes with text only stay. On LiveKit, Pipecat and Semantic Kernel spans `input.value` stays too when it has no image |
| `hide_outputs` | `output.value`, the tool result. Absent: the output messages with their roles and tool calls | `output.value`, tool results. Absent: the output messages and the content of message events |
| `hide_output_messages` | `output.value`. Absent: the output messages | as with `hide_outputs` |
| `hide_output_text` | `output.value`, the text in the output messages. The role and the tool call with its name and arguments stay | as with `hide_outputs` |
| `hide_error_details` | Absent: the status description, `exception.message`, `exception.stacktrace` | the same |
| `hide_llm_invocation_parameters` | Absent: `gen_ai.request.parameters` | Absent: `llm.invocation_parameters` |
| `hide_embedding_vectors` | Absent: the vectors | Absent: the vectors. All vectors in one attribute, such as `embeddings` of Pydantic AI, become `__REDACTED__`. Vectors in `output.value` stay (OpenInference OpenAI writes the whole answer there); add `hide_outputs` |

Some names go with these settings on both kinds of spans:

- `input.mime_type` is absent with `hide_inputs`, and `output.mime_type` with `hide_outputs`.
- `llm.prompt_template.variables` and `gen_ai.prompt.template.variables` become `__REDACTED__` with each setting for the input and with `hide_input_images`, stop sequences with `hide_inputs`, and retrieved documents with `hide_outputs`.
- What the user said is input, also where the speech-to-text span of LiveKit or Pipecat shows it as its output, and in the `transcript` of Pydantic AI.

Agent Framework and Semantic Kernel write their spans themselves, and the traceAI packages add to them. The second column holds for these spans: with a text or message setting `input.value` or `output.value`, `gen_ai.system_instructions`, the definitions, arguments and results of tools become `__REDACTED__`, and a list of messages in one attribute is absent.

More about the settings:

- `hide_error_details` is on by itself with every setting for inputs or outputs except `hide_input_images`, unless you set it to `false`.
- An attribute that holds both sides, such as a whole conversation, goes with a setting of either side. This is so for `fi.conversation.transcript`, `pydantic_ai.all_messages`, the state of a LangGraph node before and after its run, AutoGen's `message`, and the search queries and traced functions of Google ADK (`adk.experimental.grounding.web_search_queries`, `adk.fn.arg.*`, `adk.fn.return`).
- With one side hidden, a text can still be on the other side. An earlier answer is part of the input of the next model call and of speech synthesis, a graph or a chain can return the messages it was given, and a tool can return what a person typed. Hide both sides to keep a text out of your traces.
- A copy of a hidden attribute in the JSON of `metadata` is removed from it.
- `register(trace_config=...)` with an instrumentor that has weaker settings gives the spans of the first column, and hides the names that only that package writes, for example `pydantic_ai.run.prompt`, `autogen.task.result` or `claude_agent.tool.input`. A list of messages in one attribute is then absent with the text settings. A message in parts (`gen_ai.input.messages.0.message.role`) follows the first column on every span. On spans of traceai-crewai and traceai-pydantic-ai the text and message settings hide a little more, as in these packages: tool descriptions of Pydantic AI, and prompts, request parameters, tool arguments and results of CrewAI.

### What stays

- Attributes under other names, see "Other libraries and other names".
- The prompt template in your code: `llm.prompt_template.template` of OpenInference and `gen_ai.prompt.template.name` of traceai-langchain.
- The filter of a vector search and the metadata of the documents it finds, for example `db.chroma.query.where` and `db.query.result.metadata` of Traceloop's Chroma instrumentation.
- Error text that a library puts into its output or message (LangChain, AutoGen, Claude Agent SDK) when only `hide_error_details` is on.
- With the `FI_HIDE_*` variables alone, each traceAI package decides about the names that only it writes. Then `smolagents.additional_args` stays with traceai-smolagents 0.1.8, and `tool.description` and `agno.workflow.description` with traceai-agno 0.2.3. The settings of `register()` hide all three. traceai-claude-agent-sdk 0.1.2, traceai-langchain 0.1.12 and traceai-ag2 0.1.0 write some of these names without a check of their own; there the variables hide them too, for example `claude_agent.prompt`, `langgraph.state.input` and `ag2.response.text`.

`pii_redaction` and `secret_redaction` do not cover spans of other libraries sent through `register()`, nor spans that your own code makes with plain OpenTelemetry. On the spans that traceAI writes, `register(trace_config=...)` applies them as well.

## What's Always Captured

Even with maximum redaction, these are always captured:
- Span names and types
- Timestamps and duration
- Model names
- Token counts
- Error status and `error.type` (error messages are hidden with `hide_error_details`)

## What's Never Captured from a Request (Python)

Request fields that can hold credentials keep their name and show `<redacted>`, whatever the settings are. This applies to `input.value`, `raw.input`, `gen_ai.request.parameters`, `llm.invocation_parameters`, the tool definitions (`gen_ai.tool.definitions`, `huggingface.tools`) and, when it holds a prepared request, `output.value`:
- Connection options, each header or query value on its own: `extra_headers`, `extra_query`, `default_headers`, `default_query`, `http_headers`, `additional_headers`, `additional_query_parameters`, `auth_config`, `api_auth` and `domain_secrets`
- `headers`, `cookies` and `env` as arguments of a provider call, of a tool server (MCP), or in `extra_body`, `http_options`, `request_options` and `client_args`, and the `env` of a hosted environment (`type: openai_hosted`)
- A credential that the provider stores, also in the state of an application: a dictionary under the name `auth` whose `type` is `static_bearer`, `mcp_oauth` or `environment_variable`, as a whole
- A key, token, secret or password by the end of its field name, such as `api_key`, `access_token`, `db_password` or `authorization`, also inside `extra_body` and in the settings of a tool that the provider runs, such as `exa_ai_search`, `parallel_ai_search`, `wolfram_settings`, `data_sources` and a connector, and in the language model (`lm`) of a step
- In the address of a tool server: the user part, the values of the query, and parts of the path that look like a key

A value under another name, such as `team_code`, is recorded, and so are counts and settings such as `max_tokens`. Of names that end in `token`, these count: access, ad, api, app, auth, authorization, bearer, bot, client, github, gitlab, hf, id, oauth, refresh, service, session, slack and user.

The model, messages, prompts, settings, tool names and schemas stay. What the model reads is not changed by these rules, apart from an object that is recorded as text (see below): the fields `messages`, `contents`, `content`, `prompt`, `system`, `instructions`, `input`, `inputs`, `text`, `texts`, `documents`, `examples` and `arguments`. So does the data of an application that is not a provider call, such as the `headers` of a mail in the state of a graph; there only the connection options above, tool servers, and keys, tokens and passwords by a name such as `api_key`, `access_token` or `db_password` next to the messages or in `headers` show `<redacted>`.

- The state of an application, or the arguments of a function, with a field `model` next to `messages`, `contents`, `prompt`, `input`, `inputs` or `texts` is read as a provider call: there the values of `headers`, `cookies` and `env` and fields such as `token`, `secret`, `password`, `credentials`, `auth` or `cookie` show `<redacted>` too.
- An object with `headers` next to `timeout` or `base_url` that is recorded as text is read as the options of an HTTP client: its header values and the values in the query of its `url` show `<redacted>`.
- An input that is not read as a provider call and has no `messages`, `contents`, `prompt` or positional arguments (`args`), such as the input of a Replicate model or the arguments of a function: at its top level, a text under `api_key`, `access_token`, `auth_token`, `client_secret`, a longer name that ends in `_` and one of them (`openai_api_key`, `huggingface_access_token`, also written `openaiApiKey` or `openai-api-key`), or `hf_token` shows `<redacted>`. A number, a boolean, a list, an object and an empty text under these names stay. So does everything under other names, such as `token`, `auth`, `secret`, `password`, `key`, `credentials` or `account_key`, except for what the list above and the next points name.
- A prompt or message that is itself a JSON object and is recorded as `input.value` is read like such an input too; in `gen_ai.input.messages` it stays as it is.
- Directly next to `messages`, `contents` or `prompt`, more names count, such as `account_key`, `private_key` or `db_password`, also for ordinary data: a customer number under `account_key` shows `<redacted>`.
- The settings of a language model under the name `lm`, a connector (`type: connector` with a `connector_id`) and a tool server (`type: mcp` or `mcp_server`, a `server_url`, or `type: stdio` with a `command`) are read wherever they are, also in the state of an application.
- The output of a step that returns the state of an application is recorded as it is, also where the input shows `<redacted>`, unless the state has `model`, `tools` or `tool_choice` next to `messages`: then the rules for an input apply to it too.
- DSPy: with `traceAI-DSPy` 0.1.11, a key that is given for one single call, such as in `config` or `lm_kwargs`, can stay readable; with DSPy 3.5 also `extra_body` and the cloud credentials of the language model. The `api_key` of `dspy.LM(...)` shows `<redacted>`, so give the key there.

## Best Practices

1. **Start permissive in development** - Capture everything for debugging
2. **Restrict in production** - Hide PII and sensitive content
3. **Keep model parameters** - Useful for performance analysis
4. **Always capture token counts** - Essential for cost tracking
5. **Review compliance requirements** - GDPR, HIPAA, etc. may have specific rules

## Related

- [Environment Variables](environment-variables.md) - All configuration options
- [Context Managers](../python/context-managers.md) - Adding metadata
