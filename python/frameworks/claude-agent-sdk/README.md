# TraceAI Claude Agent SDK Instrumentation

OpenTelemetry instrumentation for the Claude Agent SDK (formerly Claude Code SDK).

## Installation

```bash
pip install traceai-claude-agent-sdk
```

## Quick Start

```python
from traceai_claude_agent_sdk import ClaudeAgentInstrumentor

# Initialize instrumentation
ClaudeAgentInstrumentor().instrument()

# Use Claude Agent SDK as normal - tracing is automatic
import asyncio
from claude_agent_sdk import query, ClaudeAgentOptions

async def main():
    async for message in query(
        prompt="What files are in this directory?",
        options=ClaudeAgentOptions(allowed_tools=["Glob", "Read"])
    ):
        print(message)

asyncio.run(main())
```

## Features

### Comprehensive Tracing

- **Conversation Spans**: Root spans for each query/conversation
- **Assistant Turn Spans**: Individual assistant response turns
- **Tool Execution Spans**: Every tool call (built-in, MCP, custom)
- **Subagent Spans**: Task tool and subagent coordination
- **Conversations at Once**: Each client and each `query()` keeps its own tool spans, with `asyncio.gather`, trio or threads, also when they share one `ClaudeAgentOptions`
- **Session Tracking**: Resume and fork operations

### Span Kinds

| Kind | Description |
|------|-------------|
| `conversation` | Root span for a query/conversation |
| `assistant_turn` | Individual assistant response turn |
| `tool_execution` | Tool invocation |
| `subagent` | Subagent (Task tool) execution |
| `mcp_tool` | MCP server tool call |

### Semantic Attributes

The instrumentation captures comprehensive attributes:

**Conversation Level:**
- `claude_agent.prompt` - User prompt
- `claude_agent.model` - Model used (claude-3-opus, etc.)
- `claude_agent.session_id` - Session identifier
- `claude_agent.permission_mode` - Permission mode setting

**Tool Level:**
- `claude_agent.tool.name` - Tool name
- `claude_agent.tool.use_id` - Unique tool use ID
- `claude_agent.tool.input` - Tool input parameters
- `claude_agent.tool.output` - Tool result
- `claude_agent.tool.source` - "builtin", "mcp", or "custom". Tools of a server that `mcp_servers` gives as the path of a file or as JSON text are "custom"

**Input, output and model:**
- `input.value` - User prompt on the conversation (not for a streamed prompt), tool input on a tool
- `output.value` - Final answer on the conversation, message text on a turn, tool result on a tool
- `gen_ai.request.model` - Model of a turn

**Usage/Cost** (what this conversation used, on the conversation span only, so that a trace counts it once):
- `gen_ai.usage.input_tokens` - Input token count
- `gen_ai.usage.output_tokens` - Output token count
- `gen_ai.usage.cache_read_tokens`, `gen_ai.usage.cache_creation_tokens` - Prompt cache token counts
- `gen_ai.cost.total` - Cost in USD of this conversation
- `claude_agent.cost.total_usd` - Cost in USD as the SDK reports it: a running total of the session
- `claude_agent.usage.baseline_unknown` - `true` when a resumed session's earlier use is not known
- `claude_agent.usage.unknown` - `true` when the model began to answer and the SDK gave no result with the usage for it: the program left the loop, the run was cancelled, or Claude Code stopped. Counts and cost are missing, or hold only the turns before that. A run that ends before the first answer has no counts and no mark. Two cases have the counts of the earlier model calls only and no mark: a turn that is interrupted after a counted call, with Claude Agent SDK releases up to about 0.2.170, and an answer that breaks off for good after a counted call, with every release

The token counts cover every model call of the conversation: the main loop, subagents, compaction and the side calls of Claude Code. They come from the SDK's `model_usage`, a running total of the session, and are what it grew by in this conversation. For a resumed session the earlier total is read from its transcript (in `CLAUDE_CONFIG_DIR`, by default `~/.claude`), so it does not matter which process ran the session before. When the transcript cannot be read or does not fit the result, when the session comes from a `session_store`, or when two runs of a session overlap, the earlier total is not known: the first result has no counts and `claude_agent.usage.baseline_unknown` is `true`. Two runs also overlap when a program leaves the loop at the result and sends the next message in the same moment, because Claude Code is then still writing the total. Calls that Claude Code finishes after the result of a turn are counted in the next turn; after the last turn they are not counted. Older SDK releases without `model_usage` report the main loop only.

## Configuration

### With Custom Tracer Provider

```python
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, BatchSpanProcessor

# Set up custom provider
provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
trace.set_tracer_provider(provider)

# Instrument with custom provider
from traceai_claude_agent_sdk import ClaudeAgentInstrumentor
ClaudeAgentInstrumentor().instrument(tracer_provider=provider)
```

### Using Convenience Function

```python
from traceai_claude_agent_sdk import instrument_claude_agent_sdk

instrumentor = instrument_claude_agent_sdk()
```

### With a TraceConfig

Pass a `TraceConfig`, or a dict of its settings such as `{"hide_inputs": True}`, to choose what content the spans record. A setting that does not exist, or a value of the wrong type, raises a `TypeError`. Without a config, settings are read from the `FI_*` environment variables when instrumentation starts.

```python
from fi_instrumentation import TraceConfig
from traceai_claude_agent_sdk import ClaudeAgentInstrumentor

ClaudeAgentInstrumentor().instrument(
    tracer_provider=provider,
    config=TraceConfig(hide_inputs=True, hide_outputs=True),
)
```

## Subagent Tracing

The instrumentation automatically tracks subagent (Task tool) executions with proper parent-child span relationships:

```python
# Subagents are traced automatically when using Task tool
# Span hierarchy:
#   claude_agent.conversation (root)
#     └── claude_agent.assistant_turn
#           └── claude_agent.tool (Task)
#                 └── claude_agent.subagent.Explore
#                       └── claude_agent.tool (Read)
```

Features:
- **Nested subagent tracking** - Full hierarchy preserved
- **Cost aggregation** - Costs roll up through the hierarchy
- **Parent-child linking** - `parent_tool_use_id` for correlation

## Session Tracking

Session continuity is tracked across queries with resume and fork support:

```python
# Session tracking happens automatically
# Attributes captured:
# - claude_agent.session.id
# - claude_agent.session.is_new
# - claude_agent.session.is_resumed
# - claude_agent.session.previous_id (for resumed sessions)
# - claude_agent.session.fork_from (for forked sessions)
```

Features:
- **Resume linking** - Trace links between resumed sessions
- **Fork tracking** - Branches tracked with source reference
- **Metrics carryover** - Aggregated metrics across session chain

## MCP Server Support

MCP (Model Context Protocol) server tools are automatically traced:

```python
from claude_agent_sdk import ClaudeSDKClient, ClaudeAgentOptions

options = ClaudeAgentOptions(
    mcp_servers={
        "playwright": {"command": "npx", "args": ["-y", "@anthropic/mcp-playwright"]},
    }
)

# MCP tools will have span kind "mcp_tool" and include server attribution
# Attributes:
# - claude_agent.mcp.server_name
# - claude_agent.mcp.server_command
# - claude_agent.mcp.tool_name (parsed from mcp__server__tool format)
```

## Development

### Running Tests

```bash
cd python/frameworks/claude-agent-sdk
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest tests/ -v
```

### Test Coverage

- 141 unit tests covering:
  - Semantic attributes and span kinds (21 tests)
  - Hook injection and tool tracing (17 tests)
  - Client wrapper functionality (32 tests)
  - Instrumentor lifecycle (16 tests)
  - Subagent tracking (20 tests)
  - Session tracking (17 tests)
  - MCP server tracking (18 tests)

## License

MIT

## Tool-result media (attachments)

Pass the shared manager: `ClaudeAgentInstrumentor().instrument(tracer_provider=..., attachments=manager)`.
The base64 `image` and PDF `document` blocks of a `ToolResultBlock` are
uploaded from the original SDK message, before any text flattening or
truncation, as `tool_result` occurrences with the `tool_use_id`. They belong
to the tool's span and are projected on it (`fi.attachment.refs`). The CLI
usually runs the PostToolUse hook before it streams the tool result, so with
attachments on, while that client's `receive_response()` conversation is
running, the tool span stays recording until its result has been captured (at
most 30 seconds, until that conversation ends, or until `disconnect()`) and
then ends at the time the hook recorded; its duration is unchanged. Each
client keeps its own waiting spans, so one conversation ending never ends
another client's. Tool media is captured from `receive_response()` only:
with `receive_messages()`, or for a hook that fires before
`receive_response()` starts, the hook ends the span immediately, as it
always does with attachments off.
Media bytes never reach `tool.output` or the conversation output text. The
SDK drops top-level user image blocks while parsing, so prompt images are not
captured. URL and file sources are never read.

Attachments are off unless the provider's attachment manager is enabled
(`fi_instrumentation.register(..., attachment_config=AttachmentConfig(enabled=True))`
or `traceai.init(attachment_config=...)`). Tool media is tool output and
potential model input, so every input and output hide flag
(`hide_inputs`, `hide_outputs` and their message/text variants),
`hide_input_images` for images, and `pii_redaction` deny the upload; they
cannot be relaxed by the server or the core. Uploads follow the
`trace_config=` of the call that gets `attachment_config=`, and the
`FI_HIDE_*` and `FI_PII_REDACTION` variables: give `register()` the same
`trace_config` that you give `init()`. Only typed inline bytes are
read, and only after the manager admitted them; URLs, file IDs, resource URIs
and local paths are never fetched or opened. Call the manager's `flush()`
before a short process exits. Upload completion means "transferred for
validation"; playback needs an authorized occurrence through the media
gateway.

## Upgrade Notes

- **Tool-output inline media:** Starting with this release, base64 inline media fields inside `tool.output` are replaced with `"[omitted]"` by default so raw binary blobs are not truncated into span text attributes (use `attachment_config=AttachmentConfig(enabled=True)` to upload typed media attachments). To preserve the previous inline-media serialization in `tool.output` when upgrading without attachment capture, set two variables: `TRACEAI_CLAUDE_AGENT_KEEP_INLINE_TOOL_MEDIA=true`, and `FI_BASE64_IMAGE_MAX_LENGTH` to the longest base64 picture to record, for example `1000000`. Without the second one, which is `0` by default and applies to the pictures on all spans, `tool.output` keeps the text of the tool and leaves out the pictures. `tool.output` holds at most 5,000 characters.
