# Changelog

## [0.1.2] - 2027-01-02

### Added

- Images and files that a tool returns as inline data are uploaded when
  attachments are switched on, for example with
  `register(attachment_config=AttachmentConfig(enabled=True))`. This needs
  `fi-instrumentation-otel` 1.5.3 or later. They are off by default. At most 64
  blocks and 256 KiB for each tool result.
  `FutureAGICallback(attachments=...)` takes another attachment manager.
- The settings that hide inputs or outputs and `pii_redaction` also stop the
  upload; `hide_input_images` stops images.

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-mcp-use-v0.1.0...traceai-mcp-use-v0.1.1) (2026-11-05)


### Bug Fixes

* **mcp-use:** redact home paths in file URIs ([#600](https://github.com/future-agi/traceAI/issues/600)) ([a77a269](https://github.com/future-agi/traceAI/commit/a77a2696e68fee595c7312fe26825ee80aef0c62))
* **release-tooling:** redact custom MCP-use homes and clarify Java planning ([#569](https://github.com/future-agi/traceAI/issues/569)) ([e070e25](https://github.com/future-agi/traceAI/commit/e070e25cc934cb476c0862876a7e9d4ab5e6b5a1))

## 0.1.0

- First release. `FutureAGICallback`, a LangChain callback handler for
  `mcp_use.MCPAgent(callbacks=[...])`, records one `AGENT` span per agent
  run (`run()`, `stream()` or `stream_events()`), one `LLM` span per model
  call and one `TOOL` span per tool call. LLM and tool spans are children
  of the agent span; LangGraph nodes and middleware are not spans. A
  streamed completion is one LLM span with chunk events. Nothing is
  patched: only agents given the callback are traced.
- Spans come from `FITracer`: `TraceConfig` and `using_session`,
  `using_user`, `using_metadata` and `using_tags` apply.
- Content (prompts, messages, model output, tool arguments and results,
  error messages) follows `TraceConfig` like every traceAI instrumentor:
  recorded by default, hidden with `FI_HIDE_INPUTS` / `FI_HIDE_OUTPUTS`
  (and the message/text variants) or `config=TraceConfig(...)`. There is no
  package-specific switch. With either hide flag, error messages are
  dropped (exception type only). Under `hide_outputs`, model replies and
  tool results that `MCPAgent` memory or `external_history` sends back on a
  later turn are outputs too.
- Never recorded: stack traces (no `exception.stacktrace`; the `stack` of
  mcp-use's formatted tool error is cut from the tool message the model
  gets), absolute local paths, and this machine's user and host name.
- Secrets (values passed in `redact=`, secret-named environment variables,
  bearer tokens and key-shaped strings) are removed from everything written,
  names and ids included. Recorded text is size-capped.
- Failed tool calls are ERROR tool spans, including an MCP failure mcp-use
  returns as the tool's result (recognised by its `tool` key matching the
  tool, so a tool's own error-shaped result stays a result); a failed run
  is an ERROR agent span and the exception reaches the caller unchanged;
  cancelled runs end their spans as `cancelled`. Callback failures never
  reach the agent.
- Tested with mcp-use 1.7.1 on Python 3.11, 3.12 and 3.13.
