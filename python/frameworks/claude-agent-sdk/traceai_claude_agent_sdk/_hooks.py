import os
"""Hook-based tool tracing for Claude Agent SDK.

This module provides PreToolUse and PostToolUse hooks that trace all tool
executions using OpenTelemetry spans.
"""

import json
import logging
import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from fi_instrumentation import TraceConfig
from opentelemetry import trace as trace_api
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from ._attachments import media_safe
from ._attributes import (
    ClaudeAgentAttributes,
    ClaudeAgentSpanKind,
    BUILTIN_TOOLS,
    get_tool_source,
)

logger = logging.getLogger(__name__)

_MAX_DEFERRED_ENDS = 256
#: A deferred tool span ends at most this long after its hook, even if its result never arrives.
DEFERRED_END_TIMEOUT_S = 30.0


class ToolDeferrals:
    """One client's tool spans whose end waits for their result (tool-result media capture on).

    The SDK streams a tool result AFTER the PostToolUse hook, so while that client's
    ``receive_response()`` conversation span is live, a completed tool span stays recording
    until its ToolResultBlock has been captured (its media refs are projected on it), then
    ends at the time the hook recorded. Outside a live conversation (``receive_messages()``,
    or a hook that fires before ``receive_response()`` starts) the hook ends the span as
    before. Each client has its own tables, so one conversation's end flushes only its own.

    ``ends``: tool_use_id -> (span, end_time_ns, timer handle or None), bounded and
    time-limited. ``results_seen``: results streamed while their span was still open
    (result-first), so PostToolUse ends those now. ``live``: open conversation spans.
    """

    __slots__ = ("ends", "results_seen", "live")

    def __init__(self) -> None:
        self.ends: "OrderedDict[str, Tuple[Span, int, Any]]" = OrderedDict()
        self.results_seen: "OrderedDict[str, bool]" = OrderedDict()
        self.live = 0

# Tools that launch a subagent: "Task" in older Claude Code releases, "Agent" in current ones
SUBAGENT_TOOLS = ("Task", "Agent")

#: What the core makes of a text that ends in the middle of a picture above its size limit
_WHOLE_TEXT_REMOVED = "[image-redacted]"


class ToolScope:
    """The open tool spans of one client, or of one ``query()``, and where they belong.

    The SDK calls the hooks in tasks that it starts while the client connects (for ``query()``:
    while it gives its first message). A task keeps the context variables of its start, so each
    hook finds the scope of its own conversation, also when several clients share one options
    object and therefore one set of hooks.
    """

    __slots__ = (
        "active", "subagents", "pending_launches", "agent_launches", "conversations", "parent",
        "mcp_servers", "deferrals",
    )

    def __init__(self, deferrals: Optional[ToolDeferrals] = None) -> None:
        #: Correlates PreToolUse and PostToolUse: tool_use_id -> (span, start_time, tool_name)
        self.active: Dict[str, Tuple[Span, float, str]] = {}
        #: The spans of running subagents, by the tool_use_id of their launch
        self.subagents: Dict[str, Span] = {}
        # Current SDKs attribute a subagent's tool hooks by agent_id, announced in SubagentStart
        # in launch order: launches waiting for their agent, and each agent_id's launch.
        self.pending_launches: List[Tuple[str, str]] = []
        self.agent_launches: Dict[str, str] = {}
        #: The conversation span under which each open tool started
        self.conversations: Dict[str, Optional[Span]] = {}
        #: The span of the current conversation
        self.parent: Optional[Span] = None
        #: MCP server configurations for tool attribution
        self.mcp_servers: Dict[str, Dict[str, Any]] = {}
        self.deferrals = deferrals

    @contextmanager
    def entered(self) -> Iterator[None]:
        """Tasks started in here call the hooks for this scope."""
        token = _scope.set(self)
        try:
            yield
        finally:
            try:
                _scope.reset(token)
            except ValueError:
                pass  # Closed from another context, which has its own value.

    async def next_message(self, messages: Any) -> Any:
        """The SDK's next message, or ``NO_MESSAGE`` at the end."""
        with self.entered():
            try:
                return await messages.__anext__()
            except StopAsyncIteration:
                return NO_MESSAGE

    def launch_for_agent(self, agent_id: Optional[str], agent_type: str = "") -> Optional[str]:
        """The launch a subagent belongs to: bound once, to the oldest pending launch of its type."""
        if not agent_id:
            return None
        if agent_id in self.agent_launches:
            return self.agent_launches[agent_id]
        typed = [launch for launch, kind in self.pending_launches if kind == agent_type]
        chosen = (typed or [launch for launch, _ in self.pending_launches] or [None])[0]
        if chosen is None:
            return None
        self.pending_launches[:] = [item for item in self.pending_launches if item[0] != chosen]
        self.agent_launches[agent_id] = chosen
        return chosen

    def forget_launch(self, tool_use_id: str) -> Optional[Span]:
        """The subagent of this launch has ended. Returns its span if it was still kept."""
        self.pending_launches[:] = [item for item in self.pending_launches if item[0] != tool_use_id]
        for agent_id in [a for a, launch in self.agent_launches.items() if launch == tool_use_id]:
            del self.agent_launches[agent_id]
        return self.subagents.pop(tool_use_id, None)

    def end_conversation(self, conversation: Span) -> None:
        """End the tool spans that this conversation left open. A later one keeps its own."""
        if self.parent is conversation:
            self.parent = None
        self._end_tools([
            tool_use_id for tool_use_id in (*self.active, *self.subagents)
            if self.conversations.get(tool_use_id) in (None, conversation)
        ])

    def end_all(self) -> None:
        """End every open tool span: the client has disconnected."""
        self._end_tools([*self.active, *self.subagents])

    def _end_tools(self, tool_use_ids: List[str]) -> None:
        for tool_use_id in dict.fromkeys(tool_use_ids):
            self.conversations.pop(tool_use_id, None)
            tool = self.active.pop(tool_use_id, None)
            subagent = self.forget_launch(tool_use_id)
            span, text = (
                (tool[0], "Tool span not completed (conversation ended)")
                if tool is not None
                else (subagent, "Subagent span not completed")
            )
            try:
                span.set_status(Status(StatusCode.ERROR, text))
                span.end()
                logger.debug(f"Cleaned up orphaned tool span {tool_use_id}")
            except Exception as e:
                logger.debug(f"Failed to clean up tool span {tool_use_id}: {e}")


#: What ``ToolScope.next_message`` gives when the SDK has no more messages.
NO_MESSAGE = object()

_scope: ContextVar[Optional[ToolScope]] = ContextVar("traceai_claude_agent_tool_scope", default=None)

#: For hooks that run outside a traced client or ``query()``.
_outside = ToolScope()
_active_tool_spans = _outside.active
_subagent_spans = _outside.subagents


def current_scope() -> ToolScope:
    """The scope of the client or ``query()`` for which this code runs."""
    return _scope.get() or _outside


def set_parent_span(span: Span) -> None:
    """Set the parent span for tool tracing."""
    current_scope().parent = span


def get_parent_span() -> Optional[Span]:
    """Get the current parent span."""
    return current_scope().parent


def clear_parent_span() -> None:
    """Clear the parent span."""
    current_scope().parent = None


def set_mcp_servers(servers: Dict[str, Dict[str, Any]]) -> None:
    """Set MCP server configurations for tool attribution."""
    current_scope().mcp_servers = servers or {}


def get_subagent_span(parent_tool_use_id: str) -> Optional[Span]:
    """Get the subagent span for a given Task tool_use_id."""
    return current_scope().subagents.get(parent_tool_use_id)


def create_subagent_start_hook(tracer: trace_api.Tracer) -> Callable:
    """Create a SubagentStart hook that binds a starting subagent to its launch."""

    async def subagent_start_hook(
        input_data: Dict[str, Any],
        tool_use_id: Optional[str],
        context: Any,
    ) -> Dict[str, Any]:
        try:
            current_scope().launch_for_agent(
                input_data.get("agent_id"), str(input_data.get("agent_type") or "")
            )
        except Exception as e:
            logger.warning(f"Error in SubagentStart hook: {e}")
        return {}

    return subagent_start_hook


def safe_json_serialize(obj: Any, max_length: int = 5000) -> str:
    """Safely serialize an object to JSON string.

    Args:
        obj: Object to serialize
        max_length: Maximum string length

    Returns:
        JSON string, truncated if necessary
    """
    try:
        if obj is None:
            return ""
        if isinstance(obj, str):
            result = obj
        elif isinstance(obj, (dict, list)):
            result = json.dumps(obj, default=str, ensure_ascii=False)
        else:
            result = str(obj)

        if len(result) > max_length:
            return result[: max_length - 3] + "..."
        return result
    except Exception:
        return str(obj)[:max_length]


def create_pre_tool_use_hook(tracer: trace_api.Tracer) -> Callable:
    """Create a PreToolUse hook for tracing tool execution.

    Args:
        tracer: OpenTelemetry tracer instance

    Returns:
        Async hook function compatible with Claude Agent SDK
    """

    async def pre_tool_use_hook(
        input_data: Dict[str, Any],
        tool_use_id: Optional[str],
        context: Any,
    ) -> Dict[str, Any]:
        """Trace tool execution before it starts.

        Args:
            input_data: Contains tool_name, tool_input, session_id
            tool_use_id: Unique identifier for this tool invocation
            context: Hook context

        Returns:
            Empty dict to allow execution to proceed
        """
        if not tool_use_id:
            logger.debug("PreToolUse hook called without tool_use_id, skipping")
            return {}

        tool_name = str(input_data.get("tool_name", "unknown_tool"))
        tool_input = input_data.get("tool_input", {})

        try:
            # Determine parent span
            scope = current_scope()
            parent_span = scope.parent
            parent_tool_use_id = input_data.get("parent_tool_use_id") or scope.launch_for_agent(
                input_data.get("agent_id"), str(input_data.get("agent_type") or "")
            )

            # If this tool is within a subagent, use subagent span as parent
            if parent_tool_use_id and parent_tool_use_id in scope.subagents:
                parent_span = scope.subagents[parent_tool_use_id]

            # Determine span kind based on tool type
            if tool_name in SUBAGENT_TOOLS:
                span_kind_attr = ClaudeAgentSpanKind.SUBAGENT
            else:
                span_kind_attr = ClaudeAgentSpanKind.TOOL_EXECUTION

            # Create span with parent context
            context_to_use = None
            if parent_span:
                context_to_use = trace_api.set_span_in_context(parent_span)

            span = tracer.start_span(
                name=f"tool.{tool_name}",
                kind=SpanKind.INTERNAL,
                context=context_to_use,
            )

            start_time = time.time()

            # Set span attributes
            span.set_attribute(ClaudeAgentAttributes.SPAN_KIND, span_kind_attr.value)
            span.set_attribute(
                ClaudeAgentAttributes.GEN_AI_SPAN_KIND,
                "AGENT" if span_kind_attr == ClaudeAgentSpanKind.SUBAGENT else "TOOL",
            )
            span.set_attribute(ClaudeAgentAttributes.GEN_AI_TOOL_NAME, tool_name)
            span.set_attribute(ClaudeAgentAttributes.TOOL_USE_ID, tool_use_id)
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_SOURCE,
                get_tool_source(tool_name, scope.mcp_servers),
            )

            if tool_input:
                serialized_input = safe_json_serialize(tool_input)
                span.set_attribute(ClaudeAgentAttributes.TOOL_INPUT, serialized_input)
                span.set_attribute(ClaudeAgentAttributes.INPUT_VALUE, serialized_input)

            if parent_tool_use_id:
                span.set_attribute(
                    ClaudeAgentAttributes.PARENT_TOOL_USE_ID,
                    parent_tool_use_id,
                )

            # Add tool-specific attributes
            _set_tool_specific_attributes(span, tool_name, tool_input)

            # Store span for PostToolUse correlation
            scope.active[tool_use_id] = (span, start_time, tool_name)
            scope.conversations[tool_use_id] = scope.parent

            # If this launches a subagent, also store as subagent span
            if tool_name in SUBAGENT_TOOLS:
                scope.subagents[tool_use_id] = span
                scope.pending_launches.append((tool_use_id, str(tool_input.get("subagent_type") or "")))
                # Set subagent-specific attributes
                subagent_type = tool_input.get("subagent_type", "")
                description = tool_input.get("description", "")
                prompt = tool_input.get("prompt", "")

                span.set_attribute(
                    ClaudeAgentAttributes.SUBAGENT_TYPE,
                    subagent_type,
                )
                span.set_attribute(
                    ClaudeAgentAttributes.SUBAGENT_DESCRIPTION,
                    description[:500] if description else "",
                )
                span.set_attribute(
                    ClaudeAgentAttributes.SUBAGENT_PROMPT,
                    prompt[:1000] if prompt else "",
                )

            # Add event for tool start
            span.add_event(
                "tool_start",
                {
                    ClaudeAgentAttributes.EVENT_TOOL_NAME: tool_name,
                    ClaudeAgentAttributes.EVENT_TOOL_USE_ID: tool_use_id,
                },
            )

            logger.debug(f"Started tool trace: {tool_name} (id={tool_use_id})")

        except Exception as e:
            logger.warning(f"Error in PreToolUse hook for {tool_name}: {e}")

        return {}

    return pre_tool_use_hook


def _end_deferred(entry: Tuple[Span, int, Any]) -> None:
    span, end_ns, handle = entry
    try:
        if handle is not None:
            handle.cancel()
    except Exception:
        pass
    try:
        span.end(end_time=end_ns)
    except Exception as e:
        logger.debug(f"Failed to end deferred tool span: {e}")


def _expire_deferred(deferrals: ToolDeferrals, tool_use_id: str, entry: Tuple[Span, int, Any]) -> None:
    if deferrals.ends.get(tool_use_id) is entry:
        del deferrals.ends[tool_use_id]
        _end_deferred(entry)


def _defer_tool_end(deferrals: ToolDeferrals, tool_use_id: str, span: Span, end_ns: int) -> bool:
    """Keep a completed tool span recording until its result is captured. False: end it now."""
    if deferrals.results_seen.pop(tool_use_id, None):
        return False  # Its result was already captured on the open span.
    if deferrals.live <= 0:
        return False  # No receive_response() conversation will capture its result: end now.
    try:
        import asyncio

        loop = asyncio.get_running_loop()
    except Exception:
        return False  # No asyncio loop to bound the wait (another async backend): end now.
    try:
        previous = deferrals.ends.pop(tool_use_id, None)
        if previous is not None:
            _end_deferred(previous)
        holder: List[Any] = []
        handle = loop.call_later(DEFERRED_END_TIMEOUT_S,
                                 lambda: _expire_deferred(deferrals, tool_use_id, holder[0]))
        entry = (span, end_ns, handle)
        holder.append(entry)
        deferrals.ends[tool_use_id] = entry
        while len(deferrals.ends) > _MAX_DEFERRED_ENDS:
            _, oldest = deferrals.ends.popitem(last=False)
            _end_deferred(oldest)
        return True
    except Exception:
        return False


def end_deferred_tool(scope: ToolScope, tool_use_id: Any) -> None:
    """End one of this client's deferred tool spans (its result was processed), at its hook's time."""
    deferrals = scope.deferrals
    if deferrals is None or not isinstance(tool_use_id, str):
        return
    entry = deferrals.ends.pop(tool_use_id, None)
    if entry is not None:
        _end_deferred(entry)
    elif tool_use_id in scope.active:
        deferrals.results_seen[tool_use_id] = True
        while len(deferrals.results_seen) > _MAX_DEFERRED_ENDS:
            deferrals.results_seen.popitem(last=False)


def end_deferred_tool_spans(deferrals: Optional[ToolDeferrals]) -> None:
    """End every deferred tool span of ONE client at its recorded time (its conversation ended)."""
    if deferrals is None:
        return
    deferrals.results_seen.clear()
    while deferrals.ends:
        _, entry = deferrals.ends.popitem(last=False)
        _end_deferred(entry)


def create_post_tool_use_hook(
    tracer: trace_api.Tracer,
    config: TraceConfig | None = None,
) -> Callable:
    """Create a hook for completing tool traces: PostToolUse and PostToolUseFailure.

    When the client captures tool-result media (its scope has ``deferrals``) and its
    receive_response() conversation is live, the completed span stays recording until its
    tool result is captured. It keeps the hook's end time.

    Args:
        tracer: OpenTelemetry tracer instance
        config: TraceConfig applied to a failing tool's status text, by the
            rule for its error message key. Without one, the status text is
            the tool's output.

    Returns:
        Async hook function compatible with Claude Agent SDK
    """

    async def post_tool_use_hook(
        input_data: Dict[str, Any],
        tool_use_id: Optional[str],
        context: Any,
    ) -> Dict[str, Any]:
        """Complete tool trace after execution.

        Args:
            input_data: Contains tool_name, tool_input, and tool_response or, for a tool
                that failed, error
            tool_use_id: Unique identifier for this tool invocation
            context: Hook context

        Returns:
            Empty dict
        """
        if not tool_use_id:
            logger.debug("PostToolUse hook called without tool_use_id, skipping")
            return {}

        tool_name = str(input_data.get("tool_name", "unknown_tool"))
        tool_response = input_data.get("tool_response")
        failure = input_data.get("error") if "tool_response" not in input_data else None

        try:
            # Get the span from PreToolUse
            scope = current_scope()
            scope.conversations.pop(tool_use_id, None)
            span_info = scope.active.pop(tool_use_id, None)
            if not span_info:
                logger.debug(f"No matching PreToolUse for {tool_name} (id={tool_use_id})")
                return {}

            span, start_time, _ = span_info
            end_ns = time.time_ns()
            duration_ms = (time.time() - start_time) * 1000

            # Set output and duration. Inline media bytes never go through text serialization
            # or truncation; the attachment path uploads them from the typed tool result.
            keep_inline_media = os.environ.get(
                "TRACEAI_CLAUDE_AGENT_KEEP_INLINE_TOOL_MEDIA", ""
            ).strip().lower() in ("1", "true", "yes")
            if failure is None:
                serialized_output = safe_json_serialize(
                    tool_response if keep_inline_media else media_safe(tool_response)
                )
                if (
                    keep_inline_media
                    and config is not None
                    and config.mask(ClaudeAgentAttributes.TOOL_OUTPUT, serialized_output)
                    == _WHOLE_TEXT_REMOVED
                ):
                    # Keep the text next to a picture that may not be recorded.
                    serialized_output = safe_json_serialize(media_safe(tool_response))
                span.set_attribute(
                    ClaudeAgentAttributes.TOOL_OUTPUT,
                    serialized_output,
                )
                span.set_attribute(ClaudeAgentAttributes.OUTPUT_VALUE, serialized_output)
            span.set_attribute(ClaudeAgentAttributes.TOOL_DURATION_MS, duration_ms)

            # Check for errors
            is_error = False
            error_message = None
            if failure is not None:
                # A failed tool has no output; its text goes out only as error details.
                is_error = True
                error_message = str(failure)
            elif isinstance(tool_response, dict):
                is_error = tool_response.get("is_error", False)
                if is_error:
                    error_message = tool_response.get("output", str(tool_response))

            span.set_attribute(ClaudeAgentAttributes.TOOL_IS_ERROR, is_error)

            if is_error:
                span.set_attribute(
                    ClaudeAgentAttributes.TOOL_ERROR_MESSAGE,
                    error_message[:500] if error_message else "",
                )
                status_text = error_message
                if config is not None:
                    status_text = config.mask(
                        ClaudeAgentAttributes.TOOL_ERROR_MESSAGE, error_message
                    )
                span.set_status(Status(StatusCode.ERROR, status_text))
            else:
                span.set_status(Status(StatusCode.OK))

            # Add completion event
            span.add_event(
                "tool_complete",
                {
                    ClaudeAgentAttributes.EVENT_TOOL_NAME: tool_name,
                    ClaudeAgentAttributes.EVENT_TOOL_USE_ID: tool_use_id,
                    ClaudeAgentAttributes.EVENT_DURATION_MS: duration_ms,
                    ClaudeAgentAttributes.EVENT_IS_ERROR: is_error,
                },
            )

            # End the span. With media capture on and a live conversation, the tool result
            # (streamed after this hook) is captured on the still-recording span first; it
            # ends at end_ns.
            deferrals = scope.deferrals
            if not (deferrals is not None and _defer_tool_end(deferrals, tool_use_id, span, end_ns)):
                span.end()

            # Clean up subagent span if this launched a subagent
            if tool_name in SUBAGENT_TOOLS:
                scope.forget_launch(tool_use_id)

            logger.debug(
                f"Completed tool trace: {tool_name} "
                f"(id={tool_use_id}, duration={duration_ms:.2f}ms)"
            )

        except Exception as e:
            logger.warning(f"Error in PostToolUse hook for {tool_name}: {e}")

        return {}

    return post_tool_use_hook


def _set_tool_specific_attributes(
    span: Span, tool_name: str, tool_input: Dict[str, Any]
) -> None:
    """Set tool-specific attributes based on tool type.

    Args:
        span: The span to set attributes on
        tool_name: Name of the tool
        tool_input: Tool input parameters
    """
    if tool_name == "Read":
        if "file_path" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_FILE_PATH,
                tool_input["file_path"],
            )

    elif tool_name == "Write":
        if "file_path" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_FILE_PATH,
                tool_input["file_path"],
            )

    elif tool_name == "Edit":
        if "file_path" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_FILE_PATH,
                tool_input["file_path"],
            )

    elif tool_name == "Bash":
        if "command" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_COMMAND,
                tool_input["command"][:500],
            )

    elif tool_name == "Glob":
        if "pattern" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_PATTERN,
                tool_input["pattern"],
            )

    elif tool_name == "Grep":
        if "pattern" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_PATTERN,
                tool_input["pattern"],
            )

    elif tool_name == "WebSearch":
        if "query" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_SEARCH_QUERY,
                tool_input["query"],
            )

    elif tool_name == "WebFetch":
        if "url" in tool_input:
            span.set_attribute(
                ClaudeAgentAttributes.TOOL_URL,
                tool_input["url"],
            )


def clear_active_tool_spans() -> None:
    """End all open tool spans of the current scope."""
    current_scope().end_all()
