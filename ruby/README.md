# traceai-auto

Zero-code tracing for AI calls made from Ruby. Start your application with one
`RUBYOPT` flag and recognized AI HTTP calls (OpenAI, Anthropic, Gemini,
Bedrock, Cohere, Ollama, speech and transcription APIs, OpenAI-compatible
gateways and more) through instrumented transports become OpenTelemetry CLIENT
spans with model, messages, usage, timing and errors, exported to Future AGI or
to your own OpenTelemetry destination. Normal startup needs no application code
changes; clients loaded later need the explicit call described below.

Tracing starts only when you turn it on (the `RUBYOPT` flag or an explicit
`require`). Recognized calls through instrumented transports have their content
captured by default (the `FI_HIDE_*` settings hide it). Future AGI receives only
AI spans, masked by the shared privacy catalog; your application's own
OpenTelemetry provider and its other spans are left as they are.

- Gem name `traceai-auto`, require path `traceai/auto`, Ruby 3.2 or newer.
- No runtime gem dependencies. The agent never activates a gem version on your
  application's behalf, so it is safe to inject before Bundler.
- Status: version 0.1.0. Install it from this repository as shown below.

## Quick start

From a checkout of this repository, point Ruby at the gem's `lib` folder and
require the agent:

```sh
export FI_API_KEY=your-api-key FI_SECRET_KEY=your-secret-key
export RUBYLIB="/path/to/traceAI/ruby/lib${RUBYLIB:+:$RUBYLIB}"
export RUBYOPT="${RUBYOPT:+$RUBYOPT }-rtraceai/auto"
bundle exec ruby app.rb
```

Keep any existing `RUBYOPT` value; append to it rather than replacing it. Set
`RUBYOPT` only for the processes you want traced: exported in a shell profile or
an image, it turns the agent on in every Ruby process started there.

In a directory with a `Gemfile` (or with `BUNDLE_GEMFILE` set), `ruby app.rb`
without `bundle exec` is traced only if the script itself runs
`require 'bundler/setup'`; otherwise nothing is traced, and the agent prints one
warning at exit only when a Future AGI key pair is set (without keys it prints
nothing about Bundler). In a directory without a `Gemfile`, `ruby app.rb` works as is.

With Bundler you can also add the gem to the application's `Gemfile`. Keep the same
`RUBYLIB` and `RUBYOPT`: Ruby loads the agent before Bundler reads the `Gemfile`, and
stops with a `LoadError` when it does not find it. Use `require: false`, so that
`RUBYOPT` stays the switch:

```ruby
gem 'traceai-auto', path: '/path/to/traceAI/ruby', require: false
```

Without `require: false`, `Bundler.require` (which Rails runs at boot) loads the
agent in every process that loads the bundle, in every environment: servers,
consoles, rake tasks and test suites.

### Installed gem outside the application bundle

If `traceai-auto` is installed separately and your application's `Gemfile` does
not include it, preload the installed entrypoint by absolute path:

```sh
RUBYOPT="${RUBYOPT:+$RUBYOPT }-r/absolute/gem-home/gems/traceai-auto-0.1.0/lib/traceai/auto.rb" \
  bundle exec ruby app.rb
```

Replace the placeholder with the actual installed gem's `lib/traceai/auto.rb`
for the Ruby you run; use a path without whitespace for this `RUBYOPT` form.
Use an already resolved application bundle and configure the FI key pair or an
application OpenTelemetry destination as described here. No application source,
Gemfile or lockfile edit, and no checkout `RUBYLIB`, is needed for this launch.
The absolute require loads the installed files without making `traceai-auto` a
member of the application's bundle.

Installing the gem alone does not turn tracing on. Bare `-rtraceai/auto` depends
on load-path/gem resolution and must not be assumed to work for an installed gem
excluded by Bundler. The absolute path bypasses that lookup, not Bundler's
selection of application dependencies. Keep `bundle exec`: the agent waits for
the application's Bundler setup and never calls `Bundler.setup` on its behalf.

What happens at startup:

- In a Bundler project the agent waits for your application's own
  `require 'bundler/setup'` (or `Bundler.setup`) before it activates anything.
- When preloaded before `Bundler.require`, the agent hooks
  `Bundler::Runtime#require` and configures/discovers integrations once, only
  after that call succeeds. It does not call `Bundler.setup`, require your gems
  for you, or configure a second application OpenTelemetry provider. Repeating
  `Bundler.require` does not reconfigure the agent. This automatic start remains
  provisional: an explicit `TraceAI::Auto.init` before the first AI request can
  still apply your settings. If an SDK marked `require: false` is loaded and
  configured by your application after this boundary, the provisional local
  fallback adopts that provider before capturing the first AI request's parent,
  even after startup observation has ended. The agent does not load unselected
  SDK dependencies to make this happen.
- Without that boot boundary, the first AI request or an explicit
  `TraceAI::Auto.init` / `TraceAI::Auto.auto_instrument` starts the agent. An AI
  request is one the wire catalog recognizes. Any other outgoing request (a
  secrets fetch, a metadata service call, a webhook) starts nothing, and neither
  do the context helpers: what a helper sets is remembered and used by the first
  AI request made inside its block.
- If your application sets its own OpenTelemetry SDK tracer provider (for
  example with `OpenTelemetry::SDK.configure` in a Rails initializer), the agent
  attaches to that provider at once, so wire spans appear under your own spans
  and also reach your own exporters, and your own AI spans reach Future AGI. It
  never makes a provider of its own global. Attaching does not use up `init`:
  until the first AI request, an explicit `TraceAI::Auto.init` still applies its
  destinations and settings.
- If an AI request comes before your OpenTelemetry configuration, those first
  wire spans use a private provider, and the agent moves to your provider as
  soon as you set one.
- Without `opentelemetry-sdk` in the bundle, or in a standalone script, the agent
  uses a dependency-free pipeline with the same activation boundaries.
- Forwarding through the application's OpenTelemetry SDK is tested on `opentelemetry-sdk` 1.10 and
  later (the Gemfile lock pins 1.10.0) with the locked `opentelemetry-api` 1.8 (CI runs the lock; API 1.11 is not part of the CI run), and spans are forwarded
  from SDK 1.3 through 1.9 as well (OTLP exporter 0.31.1 and later require SDK 1.10; 0.31.0 resolves with older SDKs but reads span data fields they lack). SDK 1.10 and later report whether a span's parent is remote;
  spans from an earlier SDK are forwarded with a local parent. At startup the agent runs a one-time probe of its media bookkeeping hooks on a throwaway span of the SDK in use. When the probe cannot verify them, the spans the agent exports (AI and server spans, and every span sent to an exporter you pass to the agent) are still forwarded but keep only identity, timing and usage metadata (content, events and links are not exported) and one line says so; SDK 1.3 and 1.4 are such SDKs.
- Export to Future AGI always uses the agent's built-in exporter, which sends
  OTLP/HTTP protobuf to `${FI_BASE_URL}/tracer/v1/traces` (default base
  `https://api.futureagi.com`). It loads OpenSSL itself when your application has
  not. It connects directly, or through an HTTPS proxy when `https_proxy` or
  `HTTPS_PROXY` is set (see "Exporting behind an HTTPS proxy").
- On Ruby older than 3.2 the agent prints one warning and the application runs
  untraced. Any initialization error also leaves the application running.
- Files and environment values are read as UTF-8 whatever the process locale,
  so containers started with `LANG=C` work.

## Send spans to your own OpenTelemetry destination

FI keys are optional when the application already has an OpenTelemetry SDK
destination. The global SDK tracer provider your application sets, before or
after the agent loads, is used automatically. You can also pass one explicitly,
also after a `RUBYOPT` preload:

```ruby
require 'opentelemetry/sdk'
require 'traceai/auto/agent'
TraceAI::Auto.init(provider: my_tracer_provider)
# or exporter: my_exporter, or processor: my_span_processor
```

Call `init` before the first AI request. Until then it applies its destinations
and settings, also when the agent has already attached to your provider or
answered a `doctor` report. AI spans started before an explicit `init` are not
sent to Future AGI: the agent drops the ones it had queued rather than send them
with the settings you replaced. After the
first AI request, or after an earlier `init`, further `init` calls return the
provider in use, change nothing and print one warning.

Without FI keys no Future AGI exporter is created. To export to Future AGI as
well as to explicit destinations, pass `fi_export: true` and a complete FI key
pair. `OTEL_SDK_DISABLED=true` turns the agent off.

## In code

```ruby
require 'traceai/auto/agent'
TraceAI::Auto.init(project_name: 'checkout', sample_rate: 0.5)

TraceAI::Auto.using_session('session-42') { client.chat(...) }
TraceAI::Auto.using_user('user-7') { client.chat(...) }
TraceAI::Auto.using_metadata({'tier' => 'gold'}) { ... }
TraceAI::Auto.with_attributes({'tag.tenant' => 'acme'}) { ... }

TraceAI::Auto.register_secret(token_from_somewhere_else) # never exported
TraceAI::Auto.flush(timeout: 5)
TraceAI::Auto.shutdown(timeout: 5)
```

`init` configures once per process and returns the tracer provider; later calls
return it unchanged. `TraceAI::Auto.auto_instrument(instrumentations: ['wire', 'rack'])`
adds integrations later. Pending spans are flushed within five seconds at exit,
including an exit caused by SIGTERM or by your own SIGTERM handler calling
`exit`; the agent installs no signal handlers. SIGKILL and `exit!` cannot flush.

### Clients loaded after boot

Manual requires after `Bundler.require` completes need explicit reinstrumentation
once the client is loaded. For example:

```ruby
require 'httpx'
TraceAI::Auto.auto_instrument(instrumentations: ['httpx'])
# HTTPX.post(...) now uses the instrumented transport.
```

Use `TraceAI::Auto.auto_instrument` with no arguments to discover the default
wire and Rack integrations. It is safe to call before a client loads and again
afterwards, including twice: existing wrappers and the provider are retained.
An early call before Bundler setup or before any export destination exists does
not consume the later explicit call. Set application destinations with `init`
or the application's OpenTelemetry configuration, as above.

Call `TraceAI::Auto.init` with any custom settings (project name, hide switches,
destinations) before the first `auto_instrument` call that starts tracing. That
call finalizes the configuration: a later `init`, even before the first AI
request, keeps the existing setup and prints an "already initialized" warning.

This is not universal automatic loading. The agent does not wrap Kernel's
`require`, `require_relative`, or `load`, and does not alter `caller` or intercept
`eval`. For libraries first defined through any of those paths after boot, call
`auto_instrument` after loading; caller-relative resolution and loader aliases
remain the application's responsibility. The bounded startup discovery can
observe some early loads, but is not a guarantee for later manual requires.

## Configuration

Precedence: explicit `init` arguments, then environment variables, then the
config file (`FI_CONFIG_FILE`, default `./futureagi.toml`), then defaults.
A config file that is over 64 KiB or cannot be read is ignored as a whole, and
a line in it that is not valid UTF-8 is skipped, except a hide line, which is
cleaned of the bad bytes and still read; each of these prints one warning that names the file and what failed, never its
content, and a file that does not exist prints nothing.

| Variable | Meaning |
| --- | --- |
| `FI_API_KEY`, `FI_SECRET_KEY` | Future AGI credentials. Used only as a complete pair from one source. |
| `FI_BASE_URL` | Collector base URL. A `base_url` in the config file is used only when the key pair comes from the same file. |
| `FI_TRACES_URL` | The trace collector, when its address is not `FI_BASE_URL`, with or without the `/tracer/v1/traces` path. It is used in place of `FI_BASE_URL`; a `base_url` in code comes first. |
| `FI_ALLOW_INSECURE_HTTP` | Exactly `1` allows keys over plaintext `http://` to a non-loopback, non-Future-AGI `FI_BASE_URL`. Future AGI hosts always require `https://`. |
| `FI_PROJECT_NAME`, `FI_PROJECT_TYPE`, `FI_PROJECT_VERSION_NAME` | Project routing. The default name is `OTEL_SERVICE_NAME`, then the working directory name. |
| `FI_INSTRUMENTATIONS`, `FI_DISABLED_INSTRUMENTATIONS` | Allow or deny integrations. `wire` covers both transports; `net_http` or `httpx` alone enables the wire layer for that transport only; `rack` controls server spans. `ruby_llm` controls the RubyLLM spans. An allowlist must name every integration you want, for example `wire,rack,ruby_llm`. |
| `FI_WIRE_CAPTURE` | `false` turns off wire capture. |
| `FI_WIRE_MAX_BODY_BYTES` | Body capture limit, default 4 MiB, at most 64 MiB. |
| `FI_SAMPLE_RATE` | Parent-based ratio sampler for an agent-created provider. |
| `FI_AUTO_DEBUG` | Print a startup report. |

For an agent-created provider, `FI_SAMPLE_RATE` (or an explicit `sample_rate`
init/config-file option) wins over `OTEL_TRACES_SAMPLER` and
`OTEL_TRACES_SAMPLER_ARG`. Otherwise those standard OpenTelemetry variables
select the sampler; an absent ratio argument defaults to `1.0`, but an explicitly
empty argument is invalid. Invalid or unsupported settings fall back to
`ParentBased(TraceIdRatio(1.0))` with one warning, without interrupting the
application. The standalone, SDK-free path emits only roots and applies OTel
ratio sampling to the exported trace ID using the Ruby SDK's cutoff; explicit
rates retain their existing random sampling. An application-owned provider always
keeps its own sampler, including its parent sampled-flag decisions.

For fractional ratio sampling (`0 < r < 1`), kept spans carry the double attribute
`fi.sampling.ratio` and roots propagate `fi=r:<ratio>` in W3C tracestate (also on
SDK-free exports); non-parent-based ratio sampling sets the configured ratio on
children too, preserving other tracestate entries.
Parent-based children inherit a sampled parent's valid fractional `fi` ratio
and preserve its tracestate, including remote parents and their local descendants,
regardless of the local root rate. This includes the default sampler (when neither
`FI_SAMPLE_RATE` nor `OTEL_TRACES_SAMPLER` is set), `FI_SAMPLE_RATE=1`,
`parentbased_always_on`, `parentbased_always_off`, and `parentbased_traceidratio`
at any rate. When the parent's ratio is absent or invalid, children omit the
attribute rather than substitute the local rate.
An absent attribute means `1.0` for count/cost estimation; this metadata never
changes sampling decisions. Roots decided locally at rate one add neither the
attribute nor a new `fi` entry. Non-parent-based `always_on`/`always_off` samplers
never copy an upstream ratio; non-parent-based `traceidratio` only stamps its own
fractional rate. Only a parent with non-zero trace and span IDs counts as a
parent. For an agent-created provider, absent or invalid parents start a locally
decided root with no inherited tracestate, including other vendors' entries:
a kept fractional root writes only its own `fi`, and a full-rate root stays
empty. Valid parents' vendor entries are unchanged. Dropped or record-only spans
are never stamped (invalid inherited state is still cleared); application-owned
providers and their samplers are never wrapped or stamped.

```toml
# futureagi.toml
project_name = "checkout"
instrumentations = ["wire", "rack"]
wire_max_body_bytes = 4194304
sample_rate = 1.0
```

### Exporting behind an HTTPS proxy

Set `https_proxy` or `HTTPS_PROXY` (the lower-case name is read first) to an `http://` or
`https://` URL, for example `https://user:password@proxy.corp:3128`. Exports to an
`https://` `FI_BASE_URL` then go through the proxy with a `CONNECT` request.

- A host matched by `no_proxy` or `NO_PROXY` connects directly. Entries are read as Ruby reads
  them: `host` matches that host and its subdomains, `.domain` matches subdomains only,
  `host:port` limits the match to that port, and an IPv4 address or CIDR (`10.0.0.0/8`) matches an
  IPv4 target written as an address. `*` and `*.domain` are not special. The agent does not resolve
  a name to test it against an address entry, so a name that resolves into such an entry is still
  proxied. The names `localhost`, `127.x.x.x` and `::1` connect directly; another name that resolves
  to loopback is proxied.
- Verification is always on. The tunnelled session is checked in full against the Future AGI host,
  never against the proxy, and a certificate that is not trusted or does not match the host is
  refused before any key is written. An `https://` proxy has its own certificate and name verified
  too. `SSL_CERT_FILE` and `SSL_CERT_DIR` name extra trusted authorities.
- Plaintext is never proxied. An `http://` target, loopback included, connects directly and ignores
  `HTTP_PROXY`, so Future AGI keys never reach a proxy in the clear.
- Credentials in the proxy URL are sent to the proxy only, as `Proxy-Authorization: Basic`.
  The keys are never placed in the proxy URL or in a proxy header, and no log line shows the proxy URL.
- A proxy that refuses the tunnel, answers with a redirect, uses another scheme (for example
  `socks5://`) or has a value that cannot be read refuses the export with one warning that names a
  reason; so does a proxy that cannot be reached, closes, or answers too much or too slowly, and
  a tunnelled session that cannot be verified. The agent keeps running and the export is never
  retried directly.
- The settings are read once, when the exporter starts.

## What is captured

The agent recognizes the 25 wire formats of the shared catalog in
`spec/auto-instrumentation`: chat, Responses, completions, embeddings, rerank,
moderation, image generation, speech and transcription, across the provider
hosts and paths listed there. Unknown hosts are captured when the path and body
match a known format.

| Transport | Coverage |
| --- | --- |
| `Net::HTTP` | Buffered and streamed requests and responses, multipart uploads, gzip and deflate. Covers Faraday's default adapter, `ruby-openai`, the official `openai` and `anthropic` gems and RubyLLM (which also has its own spans, below). |
| `HTTPX` | Buffered and `:stream` responses, retries and `:follow_redirects`. |

Spans carry `gen_ai.*` request, response and usage attributes, input and output
messages, `gen_ai.response.time_to_first_chunk` and
`gen_ai.response.time_to_first_text` for streams, and `traceai.wire.*` markers
when a body was truncated, incomplete or not decodable. If a library already
records the call as an LLM, embedding, reranker or guardrail span, the wire span
is suppressed so the call is not counted twice. The agent never adds retries,
reads or network calls to your requests.

### RubyLLM

RubyLLM 2.x (`>= 2.0, < 3`; tested at 2.0.0, 2.1.1 and 2.2.3) is traced without
any application code. The agent follows the `chat.ruby_llm` and
`tool_call.ruby_llm` events that RubyLLM reports for every model request and
every tool execution, so one RubyLLM call gives:

- A `chat <model>` CLIENT span for each model request made by `Chat#ask`,
  `#complete` or `#generate`, streamed or not, with `gen_ai.operation.name`
  `chat`, `gen_ai.provider.name`, `gen_ai.request.model`,
  `gen_ai.response.model`, `gen_ai.usage.*` token counts,
  `gen_ai.response.finish_reasons`, the request parameters, and the input and
  output messages. A question that runs a tool round trip has one chat span
  before the tool call and one after it.
- An `execute_tool <name>` INTERNAL span for each tool call, with
  `gen_ai.tool.name`, `gen_ai.tool.call.id`, `gen_ai.tool.call.arguments` and
  `gen_ai.tool.call.result`. A tool that raises sets the span to ERROR with
  `error.type` and the exception reaches your code unchanged.
- No second wire span for the HTTP request inside a chat span.
- A streaming span ends once: when the stream finishes, when it fails, or when
  your block leaves early (`break`, `throw`, an exception). Leaving with
  `break` or `throw` marks the span `traceai.ruby_llm.incomplete`; an exception
  sets it to ERROR with `error.type`.

The spans nest under the span that is current when you call RubyLLM, including
across RubyLLM's concurrent tool threads (RubyLLM 2.1 and later). There is no
span of its own around `#ask`. The agent starts with the first RubyLLM call, as
it does with the first wire request.

The usual controls apply. Every `FI_HIDE_*` setting masks these spans like any
other span: prompts, replies, tool arguments (input side) and tool results
(output side). Raw input and output (`raw.input`, `raw.output` and their
children) are not recorded while any content hide setting is on. A tool's name
and call id are identity, not content, and stay visible. To turn the integration
off, name `ruby_llm` in `FI_DISABLED_INSTRUMENTATIONS`; the HTTP calls are then
reported by the wire layer alone. With an allowlist (`FI_INSTRUMENTATIONS`),
name `ruby_llm` as well. `TraceAI::Auto.report` (the doctor) lists `ruby_llm`
as `instrumented` when a supported RubyLLM is installed. RubyLLM 1.x and 3.x are
not hooked and keep their wire spans. RubyLLM's own optional OpenTelemetry
spans (`RubyLLM::OpenTelemetry.enable`) are vendor spans: they stay with your
exporters and are not sent to Future AGI.

When a span has more attributes than the SDK allows (128 by default), the agent
keeps identity, outcome, model, usage, timing and provenance attributes first,
then output, then the newest input messages, and records the number of omitted
content attributes in `traceai.capture.dropped_content_count`.

## Privacy

Future AGI receives only AI spans: the agent's own wire spans, spans that carry
`gen_ai.span.kind` or `traceai.capture.layer`, and a server span whose trace
contained one of those. Other spans on your provider (HTTP, database, queue and
custom spans, and vendor spans that set only standard GenAI attributes) stay with
your own exporters and are never sent to Future AGI.

Content capture is on by default. Before export, every string is checked
against the shared privacy catalog (`lib/traceai/auto/privacy.json`, a byte copy
of `spec/auto-instrumentation/privacy.json`, version 4):

- Credential-named keys, headers and URL query parameters are replaced with
  `<redacted>`. A name is credential-named when it holds a catalog pattern
  (`token`, `secret`, `key`, `auth`, `password`, ...) or when the whole name or
  one of its segments is a vocabulary word (`pwd`, `pass`, `passphrase`, `passwd`,
  `passcode`, `pin`), as in `db.pwd`, `user-pin` or `dbPass`. Token counts and
  timing names such as `max_tokens` or `time_to_first_token` stay visible as
  metrics.
- In every exported string, the value of a credential-named pair is replaced up
  to the true end of the value: `name=value`, `name: value`, `name%3Dvalue`,
  quoted names (`"name": value` and `"name"=value`, also quoted with `'`, `\"` or
  `&quot;`), `--name value` and `-name value` flags (also with the value at the
  start of the next line), and the user information of
  `scheme://user:password@host`. An unquoted value runs on to the next pair or the
  end of the text, so the words after it in the same sentence are replaced too; a
  quoted name's string, number, `true`, `false` or `null` value ends where it
  ends. A `<redacted>` already in a value is no exception.
- A pair name that cannot be read with certainty counts as credential-named, and
  its value is replaced: a name longer than 128 characters, a gap before the
  separator other than up to 8 spaces (a tab, other whitespace, or encoded
  whitespace such as `%20` or `\t`), a percent-encoded name that still holds an
  escape after one decode, and a name after a `?` that holds more than 8 `?`.
- In URLs, credential-named pairs are replaced in the query, after `#`, after a
  second `?` and in path segments (`/password=x/`, `/password%3Dx/`); the rest of
  the URL keeps its text.
- Object keys go through the same text rules. When two keys are the same after
  redaction, one key is kept, in the first one's place, with `<redacted>` as its
  value.
- A key path or a pair name of more than 32 components makes the whole exported
  value `<redacted>` (in a span's attributes, that attribute's value).
- Credential-shaped values are redacted wherever they appear: long provider
  keys, AWS access keys, JWTs, `Bearer` and `Basic` values and private keys.
- Credentials the process has seen (FI keys, credential-like environment values,
  credential headers and query values on outgoing `Net::HTTP` and `HTTPX`
  requests, including requests made before the first AI request, and values
  passed to `register_secret`) are removed from every exported string.
  Secrets that overlap one another are replaced whole, whatever the overlap, and
  a value too costly to match is replaced entirely. Values registered as secret after a span has ended are replaced in the copy sent to Future AGI; the application's own exporters receive spans as they were when they ended.
  A RubyLLM span that is open when a secret is learned is replaced again when it
  ends.
- Media is omitted: data URLs, base64 images and audio, and payloads next to a
  media MIME type.
- The `session.id` you set with `TraceAI::Auto.using_session` (or
  `with_attributes`) is exported as set, so Future AGI can group a session's
  traces, also when the same request sends that id to the provider in its body,
in a header such as `X-Session-Id`, in a query parameter, or after `Bearer`.
  A registered secret or credential-shaped value inside it is still redacted,
  and every other session-named field (`session_id`, session tokens, cookies) is
  replaced with `<redacted>`.

Logprob tokens in ordinary payloads are treated like any other token-named field.
Code that holds a parsed OpenAI chat response can call
`TraceAI::Auto::Privacy.scrub_provider_response(response, secrets)` instead: it
keeps ordinary logprob tokens, still checks them against known secrets and
credential shapes, and masks a choice's whole logprobs block when its message
text had to be masked.

Hide controls replace content with `__REDACTED__`. Other exporters in your
application keep their original data; only the copy exported by the agent is
changed. Each control can be set as an environment variable, as an `init` option
or as a `futureagi.toml` key. The option and the file key are the variable's
name in lower case without `FI_`:

| Variable | `init` option and `futureagi.toml` key |
| --- | --- |
| `FI_HIDE_INPUTS` | `hide_inputs` |
| `FI_HIDE_OUTPUTS` | `hide_outputs` |
| `FI_HIDE_INPUT_MESSAGES` | `hide_input_messages` |
| `FI_HIDE_OUTPUT_MESSAGES` | `hide_output_messages` |
| `FI_HIDE_INPUT_TEXT` | `hide_input_text` |
| `FI_HIDE_OUTPUT_TEXT` | `hide_output_text` |
| `FI_HIDE_INPUT_IMAGES` | `hide_input_images` |
| `FI_HIDE_EMBEDDING_VECTORS` | `hide_embedding_vectors` |
| `FI_HIDE_LLM_INVOCATION_PARAMETERS` | `hide_llm_invocation_parameters` |
| `FI_HIDE_ERROR_DETAILS` | `hide_error_details` |

```toml
# futureagi.toml
hide_inputs = true
hide_output_text = "on"
```

Write the file key exactly as in the table. A file line that uses the variable
name instead (`FI_HIDE_INPUTS = true`) is not a hide control and is ignored.

A hide control reads `true`, `1`, `yes` or `on` as hide and `false`, `0`, `no`
or `off` as show, ignoring case and surrounding spaces; a blank value counts as
not set. Any other value hides that content and prints one warning that names
the variable and the accepted values, never the value, so a mistyped control
never leaves content visible. The warning names the variable also when the
value came from the `init` option or the file key. In `futureagi.toml` a hide
value may be a boolean, a number, a string in double or single quotes (one-line
triple quotes too), a one-item array (`["off"]`; items are joined with a comma),
or a bare word (`hide_inputs = on`), and the key may be quoted. A float such as
`1.0` is not a recognised value, so it hides with the warning. A hide line whose
value cannot be read (an unterminated string, for example) is kept as written, so
it hides with that warning instead of being skipped; a hide line with bytes that
are not valid UTF-8 is read after they are replaced, and hides with the warning
when its value is no longer recognised.

With `RUBYOPT=-rtraceai/auto` the agent reads the environment and the config
file when it loads, before your code runs, and prints the warning then. An
`init` option for the same control still decides (`init(hide_inputs: false)`
shows the content), which is why the warning says the content is hidden "unless
an init option sets it".

`FI_WIRE_CAPTURE`, `FI_AUTO_DEBUG` and `OTEL_SDK_DISABLED` are not hide
controls: they are on only for `true`, in any letter case.

## Doctor and bootstrap

Run these from your application's directory, where they load your
application's bundle as your application does (prefixing `bundle exec` works
too). The executable loads the agent that ships next to it, so it needs neither
`RUBYLIB` nor a `traceai-auto` entry in your Gemfile:

```sh
ruby /path/to/traceAI/ruby/bin/traceai-auto doctor              # report plus one test export
ruby /path/to/traceAI/ruby/bin/traceai-auto doctor --no-export  # report only
ruby /path/to/traceAI/ruby/bin/traceai-auto bootstrap           # integration inventory
```

The test export sends one diagnostic span to Future AGI and reports `collector`
as `accepted` or `failed`; when it could not run, `collector_detail` says why.
The report never contains credentials. `bootstrap` only gives advice; it does not
install anything.

## Limitations

- Matching known secrets that overlap one another has a work limit per value and a larger one per span. The cost
  grows with the registered secrets (at most 1024, each read once for every value that holds a placeholder) and the
  placeholders in a span's values. A value past its limit is replaced with the placeholder. When a span reaches its
  limit, the value being matched and every later value (numbers and booleans too) and name of that span are replaced
  with the placeholder, except a base64 media string, which keeps its `<omitted: N base64 chars>` text; the later names
  share one entry that holds the last value written. The hide settings still apply by each attribute's own name, and the
  span's name, status text, resource and scope, scrubbed first, are kept. The agent's fallbacks after a
  failed snapshot each have their own limit, so the worst case for one span is five times the span's limit.
- Not covered: non-default Faraday adapters (Typhoeus, Excon, HTTP.rb), direct
  sockets, WebSockets, gRPC and custom HTTPX transport plugins.
- Apart from RubyLLM, there are no library-level instrumentors in this gem;
  calls are traced at the HTTP layer. Rack server spans need `opentelemetry-instrumentation-rack` in the
  application's bundle and your own OpenTelemetry provider; the agent installs
  it only after your application has loaded Rack and set its provider, and the
  report shows `pending` until then. Your framework's instrumentation still
  decides where the Rack middleware goes. The `traceai-roast` gem is not enabled
  automatically.
- The built-in exporter sends through an HTTPS proxy only with `CONNECT` and only for
  `https://` targets; `HTTP_PROXY` and every other plaintext path are ignored. It loads
  OpenSSL itself only when that cannot conflict with a version your application pins.
- Before the agent has started, request credentials are learned only when the
  process has a Future AGI key pair or an OpenTelemetry SDK tracer provider, and
  a proxy `CONNECT` is not observed: the proxy credentials of a connection
  opened before the first AI request are learned from later connections only.
- The agent's startup TracePoints (one on completed class and module definitions,
  and targeted ones on `Bundler.setup` and on setting the OpenTelemetry tracer
  provider) are turned off as soon as nothing is left to find, and in any case
  at the end of a startup window of 60 seconds after the agent loads. The
  window is fixed and cannot be changed in this release. It is checked when a class or module definition completes, so an idle
  process drops the hooks at its next definition. This also bounds the hooks in
  tools such as `bundle`, `gem` and `irb` when `RUBYOPT` is exported. The separate
  Bundler wrapper, if installed during startup discovery, remains available for
  its one successful boot callback; it does not keep any TracePoint enabled or
  run a polling thread. If Bundler's Runtime is first loaded after the window,
  use explicit `auto_instrument` after setup/loading instead. After the window:
  - a client library first loaded outside that Bundler boot callback needs
    `TraceAI::Auto.auto_instrument`;
  - a `Bundler.setup` that has still not run is no longer watched. Without an
    installed Bundler boot wrapper or an explicit call after setup, the process
    is not traced (one warning at exit when keys are set);
  - a tracer provider set later is used from the next AI request instead of at
    once.
- When the first AI request starts the agent inside one of its lazy wrappers
  (`Net::HTTP`, HTTPX or RubyLLM's instrumentation call), the call is passed through the method chain again from
  the top, so a wrapper that another library added above it runs twice for that
  one request. The network request is sent once.
- If your application replaces its global tracer provider a second time, the
  agent stays on the first application provider it attached to.
- Future AGI receives only AI spans, so a span it receives can name a parent
  that it never receives: for example a wire span created under an HTTP client,
  job or controller span that carries no AI marker. The span keeps its real
  trace id and parent id, so it still lines up with the full trace in your own
  backend, but the parent is missing from the trace in Future AGI.
- Brotli and zstd bodies are not decoded. AWS Bedrock binary event streams keep
  request and status attributes only.
- Privacy recognition is structural, not general PII detection. Use the hide
  controls when content must never leave the process.
- The context helpers apply to the current Fiber. Other threads and Fibers must
  propagate their own OpenTelemetry context.
- Written for CRuby 3.2 and newer. JRuby, TruffleRuby and Windows have not been
  tested.

## Development

```sh
cd ruby
bundle config set --local path .bundle/vendor
bundle install
gem install json -v 2.6.3 --no-document --install-dir "$(bundle exec ruby -e 'print Gem.dir')"
bundle exec rake test
```

Several tests start child Ruby processes with an older pinned `json` gem, which is
why `json` 2.6.3 is installed next to the bundle. The suite also runs under the
POSIX locale (`LANG=C LC_ALL=C bundle exec rake test`). The privacy and wire tests read
the shared specification in `spec/auto-instrumentation`; after the specification
changes, copy `privacy.json`, `privacy-fixtures.json` and `wire-protocols.json`
into `lib/traceai/auto` unchanged.
