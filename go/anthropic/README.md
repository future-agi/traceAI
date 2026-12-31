# traceAI for anthropic-sdk-go

Traces the Messages API calls of the official Anthropic Go SDK,
[`github.com/anthropics/anthropic-sdk-go`](https://github.com/anthropics/anthropic-sdk-go),
for [Future AGI](https://futureagi.com). It is a client middleware: install it
once with `option.WithMiddleware` and every `Messages.New` and
`Messages.NewStreaming` call of that client becomes one LLM span with the
request, the response, the model, the token counts and the finish reason.

```go
client := anthropic.NewClient(option.WithMiddleware(traceaianthropic.Middleware()))
```

| | |
| --- | --- |
| Module | `github.com/future-agi/traceAI/go/anthropic`, package `traceaianthropic` |
| SDK | `github.com/anthropics/anthropic-sdk-go` v1.82.0 (the `go.mod` minimum) |
| Go | 1.26.0 or later, the common minimum across traceAI Go modules |
| Requires | anthropic-sdk-go v1.82.0 or later and Go 1.26.0 or later. `go get` raises an older SDK to v1.82.0 |
| Depends on | anthropic-sdk-go and the OpenTelemetry API. The example also uses the OpenTelemetry SDK and the OTLP/HTTP exporter |
| Status | Alpha, pre-1.0 |

## Install

**Release availability:** the command below is for tagged releases. Until the first
`go/anthropic/v0.1.0` tag exists, use `@dev` instead of `@latest`. See the
[Go SDK index](../README.md) for all modules and the release scheme.

```bash
go get github.com/future-agi/traceAI/go/anthropic@latest
```

## Set up

The package uses the OpenTelemetry API only. Your program sets up the tracer
provider and its exporter. To send spans to Future AGI, use the stock OTLP/HTTP
exporter with both Future AGI keys as headers and `project_name` as a resource
attribute, register the provider, and shut it down before the process exits:

```go
exporter, err := otlptracehttp.New(ctx,
	otlptracehttp.WithEndpointURL("https://api.futureagi.com/tracer/v1/traces"),
	otlptracehttp.WithHeaders(map[string]string{
		"X-Api-Key":    os.Getenv("FI_API_KEY"),
		"X-Secret-Key": os.Getenv("FI_SECRET_KEY"),
	}),
	otlptracehttp.WithCompression(otlptracehttp.NoCompression),
)
if err != nil {
	log.Fatal(err)
}
tp := sdktrace.NewTracerProvider(
	sdktrace.WithBatcher(exporter),
	sdktrace.WithResource(resource.NewSchemaless(
		attribute.String("project_name", "my-go-service"),
		attribute.String("project_type", "observe"),
		attribute.String("service.name", "my-go-service"),
	)),
)
defer tp.Shutdown(context.Background()) // flushes the last batch
otel.SetTracerProvider(tp)

client := anthropic.NewClient(option.WithMiddleware(traceaianthropic.Middleware()))
ctx = traceaianthropic.ContextWithSessionID(ctx, "session-123") // optional
msg, err := client.Messages.New(ctx, params)
```

[`example/main.go`](example/main.go) is a complete program: a weather agent
with one tool, an agent span and a tool span of its own, an optional streamed
answer and an optional failing call. Run it with:

```bash
export ANTHROPIC_API_KEY=... FI_API_KEY=... FI_SECRET_KEY=... FI_PROJECT_NAME=anthropic-go
go run ./example -stream -fail -session demo-1
```

## The span

anthropic-sdk-go v1.81.0 and later open a span for each API call themselves,
`anthropic.messages.create`, through the registered tracer provider. When that
span is recording, the middleware adds the Future AGI attributes to it, so one
call is still one span. When the SDK's spans are off (`option.WithoutOpenTelemetry()`
or `ANTHROPIC_OPEN_TELEMETRY=false`), the middleware opens a CLIENT span of its
own with the same name and the same `gen_ai.*` keys, one per HTTP attempt.

| Attribute | Value |
| --- | --- |
| `gen_ai.span.kind` | `LLM` |
| `gen_ai.operation.name`, `gen_ai.provider.name` | `chat`, `anthropic` |
| `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.id` | from the request and the response |
| `gen_ai.usage.input_tokens` | every input token: the API's `input_tokens` plus its cache read and cache creation tokens, as the [GenAI conventions for Anthropic](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/anthropic.md) require and as the SDK's own span does |
| `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_write.input_tokens` | the two cache counts, also on their own keys. Uncached input is `input_tokens` minus both |
| `gen_ai.usage.output_tokens`, `gen_ai.response.finish_reasons` | from the response, or the stream's final `message_delta` |
| `input.value`, `output.value` | the request body and the response message (for a stream, the message the events assemble), JSON |
| `gen_ai.input.messages`, `gen_ai.system_instructions`, `gen_ai.output.messages` | the messages in the GenAI JSON shape, including `tool_call` and `tool_call_response` parts |
| `gen_ai.tool.definitions`, `gen_ai.request.parameters` | the request's tools, and its settings (`max_tokens`, `temperature`, `top_p`, `top_k`, `stream`, `tool_choice`, `thinking`, `service_tier`) |
| `session.id`, `user.id` | only from `ContextWithSessionID` and `ContextWithUserID`. A bare context gets neither |
| `error.type`, span status `ERROR` | on an API error (the API's error type, such as `rate_limit_error`), a stream `error` event, a stream that ends early, or a canceled context. Never the error message. With content on, `output.value` holds the API's error body; `FI_HIDE_OUTPUTS` hides it |

A stream is one span. It ends when the stream ends, fails, is closed or its
context is canceled; no span is opened per event. Tool calls the model asks for
are recorded on the LLM span; the middleware does not span your tool code (the
example shows how to add a TOOL span yourself). An application-level retry is a
second call and a second span.

Other endpoints (`count_tokens`, batches, files, models) are not given LLM
attributes. Amazon Bedrock and Google Vertex clients use the same middleware
but are not tested.

## Content

Content is captured by default, as in every traceAI instrumentor. The same
variables as traceAI's Python `TraceConfig` turn it off:

| Variable | Effect |
| --- | --- |
| `FI_HIDE_INPUTS` | `input.value` becomes `__REDACTED__`; no input messages, system instructions, tool definitions or stop sequences |
| `FI_HIDE_OUTPUTS` | `output.value` becomes `__REDACTED__`; no output messages |
| `FI_HIDE_INPUT_MESSAGES`, `FI_HIDE_OUTPUT_MESSAGES` | no `gen_ai.input.messages` and `gen_ai.system_instructions`, or no `gen_ai.output.messages` |
| `FI_HIDE_INPUT_TEXT`, `FI_HIDE_OUTPUT_TEXT` | the text of every message part becomes `__REDACTED__` |
| `FI_HIDE_INPUT_IMAGES` | image data and image parts are left out |
| `FI_BASE64_IMAGE_MAX_LENGTH` | longest base64 image kept (default 32000) |
| `FI_HIDE_LLM_INVOCATION_PARAMETERS` | no `gen_ai.request.parameters` |

Values are `true` or `false`, read once when `Middleware` is called; pass
`WithTraceConfig(TraceConfig{...})` to set them in code. The model, token
counts, finish reason and error type stay in every mode.

These settings cover what this package adds. anthropic-sdk-go's own span carries
no content unless you set `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=content`
(or `option.WithOpenTelemetryTracesContentMode`); leave that unset, or the SDK
exports content that `FI_HIDE_*` does not remove. The middleware logs a warning
when the variable is set together with a hide setting.

Never exported, in any mode: the Anthropic API key and other request headers,
the Future AGI keys, the values of request fields that can hold credentials,
error message text in the span status or `error.type`, and stack traces. These
request fields keep their name and show `__REDACTED__`: `authorization_token`,
extra body fields such as `api_key`, each value in `extra_headers`, and in the
URL of an MCP server the user info, the query values and a part of the path that
looks like a key. Messages, tool schemas, tool examples and output schemas are
recorded as they are.

## Live verification (2026-10-19, real Claude via an Anthropic-compatible proxy)

These calls went through a local Anthropic-compatible proxy (CLIProxy), not directly to `api.anthropic.com`. The proxy serves the Anthropic Messages API backed by real Claude models, so the model answers are real, but the endpoint is the proxy's, and it has not been run against `api.anthropic.com` with an Anthropic API key. The SDK was pointed at the proxy exactly as in step 2: `ANTHROPIC_BASE_URL` set to the proxy and `ANTHROPIC_API_KEY` set to the proxy's key. The middleware does not read either.

- Setup: anthropic-sdk-go v1.82.0, Go 1.24.3, OpenTelemetry Go v1.33.0, model `claude-haiku-5-5`, local Future AGI collector, `go run ./example -stream -fail`.
- Tool use: a trace is the agent span, an LLM span that asks for `get_weather`, the TOOL span and an LLM span with the answer. The streamed answer is one span with its token counts (483 input, 26 output).
- Failure: a call with a model id that does not exist is an LLM span with status ERROR and no content beyond the request.
- Stored spans: type `llm`, `provider` anthropic, the model, input and output tokens (403/50 for the tool-asking call), and Input and Output filled. `fi_verify` passed.
- Privacy: with `FI_HIDE_INPUTS=true` and `FI_HIDE_OUTPUTS=true`, a unique marker (also sent as an email address and a file path) was absent from every stored column of the project, including resource attributes and span events. With the defaults, the marker was present in the Input and Output columns. The Future AGI keys, the proxy key, host name, user name and home directory were never stored. The SDK's own span still stored the proxy's address (`server.address`, `url.full`), as described under Privacy.

## Tests

```bash
go mod tidy -diff
go vet ./...
go test -race ./...
go build -o /tmp/traceai-anthropic-example ./example
```

The tests run the real SDK against `httptest` servers with recorded Messages
JSON and server-sent-event bodies (`testdata/`), in both modes (the SDK's span
enriched, and the middleware's own span), and cover streaming, tool use, API
errors, stream errors, cancellation, retries, the `FI_HIDE_*` settings and
image limits.
