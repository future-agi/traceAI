# Changelog

## [Unreleased]

### Changed
- traceai-claude-agent-sdk now requires fi-instrumentation-otel 1.3.0 or later. Action: Upgrade fi-instrumentation-otel if your environment pins an earlier version.
- `ClaudeAgentInstrumentor().instrument()` and `instrument_claude_agent_sdk()` accept `config`, a `TraceConfig`, like the other traceAI framework packages. With no `config`, settings are read from the environment when instrumentation starts. A `config` of another type now raises `TypeError`.
- Spans go through traceAI's shared tracer, like the other framework packages. Its defaults apply: an inline base64 image in an attribute value is replaced, session, user and metadata values set with traceAI's context helpers are attached, `FI_PII_REDACTION` is honoured, and traceAI's suppress-tracing switch is honoured. An error status keeps the error message without a traceback or type prefix, and a status that was only a traceback has no message. A failing tool's full response is on `claude_agent.tool.output`, cut at 5,000 characters as before. Spans that end in error carry `error.type`.
- `SubagentTracker` applies the same `TraceConfig` handling to the tracer it is given. A `FITracer`, or a `wrapt` proxy around one, keeps its own `TraceConfig`. A `FITracer` whose settings cannot be read, or a wrapper it cannot look through, hides all content and error details and logs a warning. Any other tracer gets settings read from the environment.

## [0.1.2] - 2026-11-12

### Changed
- traceai-claude-agent-sdk now requires fi-instrumentation-otel 0.1.11 or later. Action: Upgrade fi-instrumentation-otel if your environment pins an earlier version.

### Fixed
- Subagent tool calls nest under the call that launched them again on current Claude Agent SDK releases: the launch tool `Agent` is recognised alongside `Task`, and tool calls are attributed by `agent_id` through the `SubagentStart` hook, with `parent_tool_use_id` still honoured for older releases.

