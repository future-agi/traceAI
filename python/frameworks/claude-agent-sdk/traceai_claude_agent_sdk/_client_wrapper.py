"""Client wrapper for Claude Agent SDK instrumentation.

This module provides the patching mechanism for ClaudeSDKClient to
automatically trace all conversations, turns, and tool executions.
"""

import json
import logging
import time
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fi_instrumentation import TraceConfig
from opentelemetry import trace as trace_api
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from ._attachments import capture_tool_results, tool_result_ids
from ._attributes import ClaudeAgentAttributes, ClaudeAgentSpanKind
from ._hooks import (
    ToolDeferrals,
    _active_tool_spans,
    create_pre_tool_use_hook,
    create_subagent_start_hook,
    create_post_tool_use_hook,
    set_parent_span,
    clear_parent_span,
    set_mcp_servers,
    clear_active_tool_spans,
    end_deferred_tool,
    end_deferred_tool_spans,
    safe_json_serialize,
)
from ._usage import COST, ConversationUsage, RunUsage, turn_usage

logger = logging.getLogger(__name__)

# Span names
CONVERSATION_SPAN_NAME = "claude_agent.conversation"
ASSISTANT_TURN_SPAN_NAME = "claude_agent.assistant_turn"


class TurnTracker:
    """Track assistant turns within a conversation."""

    def __init__(
        self,
        tracer: trace_api.Tracer,
        parent_span: Span,
        query_start_time: Optional[float] = None,
    ):
        self.tracer = tracer
        self.parent_span = parent_span
        self.current_turn_span: Optional[Span] = None
        self.turn_count = 0
        self.next_start_time: Optional[float] = query_start_time

    def start_turn(self, message: Any) -> Optional[Span]:
        """Start a new assistant turn span.

        Args:
            message: AssistantMessage from the SDK

        Returns:
            The created span or None
        """
        # End previous turn if exists
        self.end_current_turn()

        self.turn_count += 1
        start_time = self.next_start_time or time.time()

        # Create turn span as child of conversation
        context = trace_api.set_span_in_context(self.parent_span)
        span = self.tracer.start_span(
            name=ASSISTANT_TURN_SPAN_NAME,
            kind=SpanKind.INTERNAL,
            context=context,
        )

        # Set attributes
        span.set_attribute(
            ClaudeAgentAttributes.SPAN_KIND,
            ClaudeAgentSpanKind.ASSISTANT_TURN.value,
        )
        span.set_attribute(
            ClaudeAgentAttributes.GEN_AI_SPAN_KIND,
            "LLM",
        )
        span.set_attribute(ClaudeAgentAttributes.AGENT_NUM_TURNS, self.turn_count)

        # Extract model from message
        model = getattr(message, "model", None)
        if model:
            span.set_attribute(ClaudeAgentAttributes.AGENT_MODEL, model)
            span.set_attribute(ClaudeAgentAttributes.GEN_AI_REQUEST_MODEL, model)

        # Extract content
        content = getattr(message, "content", None)
        if content:
            content_str = self._flatten_content(content)
            span.set_attribute(
                ClaudeAgentAttributes.MESSAGE_CONTENT,
                content_str[:2000] if content_str else "",
            )
            if content_str:
                span.set_attribute(ClaudeAgentAttributes.OUTPUT_VALUE, content_str)

            # Check for tool uses
            tool_use_count = sum(
                1 for block in content if type(block).__name__ == "ToolUseBlock"
            )
            span.set_attribute(
                ClaudeAgentAttributes.MESSAGE_HAS_TOOL_USE,
                tool_use_count > 0,
            )
            span.set_attribute(
                ClaudeAgentAttributes.MESSAGE_TOOL_USE_COUNT,
                tool_use_count,
            )

        self.current_turn_span = span
        self.next_start_time = None

        return span

    def end_current_turn(self) -> None:
        """End the current turn span.

        A turn carries no token counts: the SDK reports them for the whole run, and
        they are recorded once, on the conversation span.
        """
        if not self.current_turn_span:
            return

        self.current_turn_span.set_status(Status(StatusCode.OK))
        self.current_turn_span.end()
        self.current_turn_span = None

    def mark_next_start(self) -> None:
        """Mark the start time for the next turn."""
        self.next_start_time = time.time()

    def _flatten_content(self, content: Any) -> str:
        """Flatten content blocks to string."""
        if isinstance(content, str):
            return content

        if isinstance(content, list):
            parts = []
            for block in content:
                if hasattr(block, "text"):
                    parts.append(block.text)
                elif type(block).__name__ == "ToolUseBlock":
                    parts.append(f"[Tool: {getattr(block, 'name', 'unknown')}]")
            return " ".join(parts)

        return str(content)


_TRACEAI_HOOK_MARKER = "_traceai_tracing_hook"


def _has_tracing_hook(matchers: list[Any]) -> bool:
    """Return True if any HookMatcher in *matchers* already holds a TraceAI hook."""
    for matcher in matchers:
        hooks = getattr(matcher, "hooks", None)
        if not hooks:
            continue
        for hook in hooks:
            if getattr(hook, _TRACEAI_HOOK_MARKER, False):
                return True
    return False


def inject_tracing_hooks(
    options: Any,
    tracer: trace_api.Tracer,
    config: TraceConfig | None = None,
    deferrals: Optional[ToolDeferrals] = None,
) -> None:
    """Inject OpenTelemetry tracing hooks into ClaudeAgentOptions.

    Args:
        options: ClaudeAgentOptions instance
        tracer: OpenTelemetry tracer
        config: TraceConfig passed on to the PostToolUse hook
        deferrals: the client's deferral tables when tool-result media capture is on: while
            its receive_response() conversation is live, a completed tool span stays
            recording until its result is captured (it keeps the hook's end time)
    """
    if not hasattr(options, "hooks"):
        return

    # Initialize hooks dict if needed
    if options.hooks is None:
        options.hooks = {}

    # Add PreToolUse hook
    if "PreToolUse" not in options.hooks:
        options.hooks["PreToolUse"] = []

    # Add PostToolUse hook
    if "PostToolUse" not in options.hooks:
        options.hooks["PostToolUse"] = []

    try:
        from claude_agent_sdk import HookMatcher

        pre_list = options.hooks["PreToolUse"]
        post_list = options.hooks["PostToolUse"]
        # A tool that raises is reported here; PostToolUse does not run for it.
        failure_list = options.hooks.setdefault("PostToolUseFailure", [])
        subagent_list = options.hooks.setdefault("SubagentStart", [])

        if not _has_tracing_hook(pre_list):
            pre_hook = create_pre_tool_use_hook(tracer)
            setattr(pre_hook, _TRACEAI_HOOK_MARKER, True)
            pre_list.insert(0, HookMatcher(matcher=None, hooks=[pre_hook]))

        for completed_list in (post_list, failure_list):
            if _has_tracing_hook(completed_list):
                continue
            post_hook = (
                create_post_tool_use_hook(tracer, config=config, deferrals=deferrals)
                if deferrals is not None
                else create_post_tool_use_hook(tracer, config=config)
            )
            setattr(post_hook, _TRACEAI_HOOK_MARKER, True)
            completed_list.insert(0, HookMatcher(matcher=None, hooks=[post_hook]))

        if not _has_tracing_hook(subagent_list):
            start_hook = create_subagent_start_hook(tracer)
            setattr(start_hook, _TRACEAI_HOOK_MARKER, True)
            subagent_list.insert(0, HookMatcher(matcher=None, hooks=[start_hook]))

        logger.debug("Injected OpenTelemetry tracing hooks")
    except ImportError:
        logger.warning("Failed to import HookMatcher from claude_agent_sdk")
    except Exception as e:
        logger.warning(f"Failed to inject tracing hooks: {e}")


def wrap_claude_sdk_client(
    original_class: Any,
    tracer: trace_api.Tracer,
    attachments: Any = None,
    trace_config: Any = None,
    attachment_capture: Any = None,
    config: TraceConfig | None = None,
) -> Any:
    """Wrap ClaudeSDKClient with tracing.

    Args:
        original_class: The original ClaudeSDKClient class
        tracer: OpenTelemetry tracer
        attachments: the shared attachment manager for tool-result media (None: off)
        trace_config: TraceConfig whose hide flags and PII redaction deny media capture
        attachment_capture: CapturePolicy that can only add restrictions
        config: TraceConfig passed on to the tool hooks

    Returns:
        Wrapped class with tracing
    """

    class TracedClaudeSDKClient(original_class):
        """ClaudeSDKClient with OpenTelemetry tracing."""

        def __init__(self, *args: Any, **kwargs: Any):
            # Extract options for hook injection
            options = kwargs.get("options") or (args[0] if args else None)
            # This client's deferred tool ends (tool-result media capture only).
            deferrals = ToolDeferrals() if attachments is not None else None
            if options:
                if deferrals is not None:
                    inject_tracing_hooks(options, tracer, config=config, deferrals=deferrals)
                else:
                    inject_tracing_hooks(options, tracer, config=config)

                # Store MCP server configs for tool attribution
                mcp_servers = getattr(options, "mcp_servers", None)
                if mcp_servers:
                    set_mcp_servers(mcp_servers)

            super().__init__(*args, **kwargs)

            # Store for tracing
            self._tracer = tracer
            self._prompt: Optional[str] = None
            self._prompt_is_text = True
            self._start_time: Optional[float] = None
            self._options = options
            self._tool_deferrals = deferrals
            self._run_usage = RunUsage(options)

        async def connect(self, *args: Any, **kwargs: Any) -> Any:
            """Note where a resumed session starts from, right before Claude Code reads it."""
            _record(self._run_usage.start_process)
            return await super().connect(*args, **kwargs)

        async def query(self, *args: Any, **kwargs: Any) -> Any:
            """Capture prompt and timestamp when query starts."""
            self._start_time = time.time()
            prompt = kwargs.get("prompt") or (args[0] if args else "")
            self._prompt = str(prompt)
            self._prompt_is_text = isinstance(prompt, str)
            return await super().query(*args, **kwargs)

        async def receive_response(self) -> AsyncGenerator[Any, None]:
            """Intercept message stream and trace conversation."""
            messages = super().receive_response()

            # Build span attributes from options
            span_attributes = self._build_span_attributes()
            usage = self._run_usage.start_run()

            # Create conversation span
            with self._tracer.start_as_current_span(
                CONVERSATION_SPAN_NAME,
                kind=SpanKind.CLIENT,
                attributes=span_attributes,
            ) as conversation_span:
                set_parent_span(conversation_span)
                deferrals = getattr(self, "_tool_deferrals", None)
                if deferrals is not None:
                    deferrals.live += 1

                # Initialize turn tracker
                turn_tracker = TurnTracker(
                    self._tracer,
                    conversation_span,
                    self._start_time,
                )

                collected_messages: List[Dict[str, Any]] = []
                message_index = 0

                def observe(msg: Any) -> None:
                    msg_type = type(msg).__name__

                    if msg_type in ("AssistantMessage", "StreamEvent"):
                        usage.answered(msg)

                    if msg_type == "AssistantMessage":
                        # Start new turn
                        turn_tracker.start_turn(msg)

                        # Collect for output
                        content = self._extract_content(msg)
                        if content:
                            collected_messages.append({
                                "role": "assistant",
                                "content": content,
                            })

                    elif msg_type == "UserMessage":
                        # Tool-result media first, from the original typed blocks,
                        # before any text flattening or truncation.
                        # A tool span the PostToolUse hook completed is still recording
                        # (deferred end), so the media refs are projected on it.
                        if attachments is not None:
                            try:
                                capture_tool_results(
                                    attachments,
                                    msg,
                                    conversation_span,
                                    _active_tool_spans,
                                    deferrals.ends if deferrals is not None else {},
                                    message_index=message_index,
                                    trace_config=trace_config,
                                    capture=attachment_capture,
                                )
                            finally:
                                for tool_use_id in tool_result_ids(msg):
                                    end_deferred_tool(deferrals, tool_use_id)
                        # End current turn, mark next start
                        turn_tracker.end_current_turn()
                        turn_tracker.mark_next_start()

                        # Collect for output
                        content = self._extract_content(msg)
                        if content:
                            collected_messages.append({
                                "role": "user",
                                "content": content,
                            })

                    elif msg_type == "ResultMessage":
                        # Set conversation-level attributes
                        _set_conversation_result_attributes(conversation_span, msg, usage)

                    elif msg_type == "SystemMessage":
                        # Capture session initialization
                        subtype = getattr(msg, "subtype", None)
                        if subtype == "init":
                            session_id = getattr(msg, "session_id", None)
                            if session_id:
                                conversation_span.set_attribute(
                                    ClaudeAgentAttributes.AGENT_SESSION_ID,
                                    session_id,
                                )

                try:
                    async for msg in messages:
                        message_index += 1
                        _record(observe, msg)
                        yield msg

                    # End final turn
                    turn_tracker.end_current_turn()

                    # Set final output
                    if collected_messages:
                        _record(_set_conversation_output, conversation_span, collected_messages[-1])

                    conversation_span.set_status(Status(StatusCode.OK))

                except Exception as e:
                    conversation_span.set_status(
                        Status(StatusCode.ERROR, str(e))
                    )
                    conversation_span.record_exception(e)
                    raise

                finally:
                    turn_tracker.end_current_turn()
                    _record(_mark_usage_not_reported, conversation_span, usage)
                    clear_parent_span()
                    if deferrals is not None:
                        # Only this conversation's deferred tool spans end here, at their hook's time.
                        deferrals.live -= 1
                        end_deferred_tool_spans(deferrals)
                    clear_active_tool_spans()

        def _build_span_attributes(self) -> Dict[str, Any]:
            """Build span attributes from options and prompt."""
            return _build_conversation_span_attributes(
                self._prompt, self._options, prompt_is_text=self._prompt_is_text
            )

        def _extract_content(self, msg: Any) -> Optional[str]:
            """Extract content from a message."""
            return _extract_message_content(msg)

        def _extract_usage(self, msg: Any) -> Optional[Dict[str, Any]]:
            """Extract usage metrics from ResultMessage."""
            return turn_usage(msg)

        async def __aenter__(self) -> "TracedClaudeSDKClient":
            await super().__aenter__()
            return self

        async def __aexit__(self, *args: Any) -> None:
            await super().__aexit__(*args)

    if attachments is not None and hasattr(original_class, "disconnect"):

        async def disconnect(self: Any, *args: Any, **kwargs: Any) -> Any:
            """Disconnect; this client's tool spans still waiting for their result end now."""
            try:
                return await super(TracedClaudeSDKClient, self).disconnect(*args, **kwargs)
            finally:
                end_deferred_tool_spans(getattr(self, "_tool_deferrals", None))

        TracedClaudeSDKClient.disconnect = disconnect

    return TracedClaudeSDKClient


def _record(step: Any, *args: Any) -> None:
    """Run one recording step. The caller's message stream goes on when it fails."""
    try:
        step(*args)
    except Exception as e:
        logger.debug(f"A message was not fully recorded: {type(e).__name__}")


def _build_conversation_span_attributes(
    prompt: Optional[str],
    options: Any,
    prompt_is_text: bool = True,
) -> Dict[str, Any]:
    """Build conversation span attributes from options and prompt.

    ``prompt_is_text`` is False for a streamed prompt, whose text is not known here.
    """
    attrs: Dict[str, Any] = {
        ClaudeAgentAttributes.SPAN_KIND: ClaudeAgentSpanKind.CONVERSATION.value,
        ClaudeAgentAttributes.GEN_AI_SPAN_KIND: "AGENT",
    }

    if prompt:
        attrs[ClaudeAgentAttributes.AGENT_PROMPT] = prompt[:2000]
        if prompt_is_text:
            attrs[ClaudeAgentAttributes.INPUT_VALUE] = prompt

    if options:
        model = getattr(options, "model", None)
        if model:
            attrs[ClaudeAgentAttributes.AGENT_MODEL] = model

        perm_mode = getattr(options, "permission_mode", None)
        if perm_mode:
            attrs[ClaudeAgentAttributes.AGENT_PERMISSION_MODE] = perm_mode

        allowed_tools = getattr(options, "allowed_tools", None)
        if allowed_tools:
            attrs[ClaudeAgentAttributes.AGENT_ALLOWED_TOOLS] = json.dumps(
                allowed_tools
            )

        system_prompt = getattr(options, "system_prompt", None)
        if system_prompt:
            if isinstance(system_prompt, str):
                attrs[ClaudeAgentAttributes.AGENT_SYSTEM_PROMPT] = (
                    system_prompt[:1000]
                )
            elif isinstance(system_prompt, dict):
                attrs[ClaudeAgentAttributes.AGENT_SYSTEM_PROMPT] = json.dumps(
                    system_prompt
                )[:1000]

        resume = getattr(options, "resume", None)
        if resume:
            attrs[ClaudeAgentAttributes.AGENT_IS_RESUMED] = True
            attrs[ClaudeAgentAttributes.AGENT_RESUME_SESSION_ID] = resume

    return attrs


def _extract_message_content(msg: Any) -> Optional[str]:
    """Extract content from a message."""
    content = getattr(msg, "content", None)
    if not content:
        return None

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts = []
        for block in content:
            if hasattr(block, "text"):
                parts.append(block.text)
            elif type(block).__name__ == "ToolResultBlock":
                result = getattr(block, "content", "")
                if isinstance(result, list):
                    # Only text blocks: media bytes never become span text.
                    result = " ".join(
                        item.get("text", "")
                        for item in result
                        if isinstance(item, dict) and isinstance(item.get("text"), str)
                    )
                elif not isinstance(result, str):
                    result = ""
                parts.append(f"[Tool Result: {result[:100]}...]")
        return " ".join(parts) if parts else None

    return str(content)


def _set_conversation_output(span: Span, message: Dict[str, Any]) -> None:
    span.set_attribute(ClaudeAgentAttributes.OUTPUT, safe_json_serialize(message))
    # A run that stops after a tool result has no answer to show as its output.
    if message["role"] == "assistant":
        span.set_attribute(ClaudeAgentAttributes.OUTPUT_VALUE, message["content"])


def _mark_usage_not_reported(span: Span, run: ConversationUsage) -> None:
    """Say that counts are missing when the conversation ends without the result that has them."""
    if run.not_reported or run.missing:
        span.set_attribute(ClaudeAgentAttributes.USAGE_UNKNOWN, True)


def _set_conversation_result_attributes(span: Span, msg: Any, run: ConversationUsage) -> None:
    """Set conversation result attributes. ``run`` counts what this conversation used."""
    run.add(msg)
    used = run.used
    if "input_tokens" in used:
        input_tokens, output_tokens = used["input_tokens"], used["output_tokens"]
        span.set_attribute(ClaudeAgentAttributes.USAGE_INPUT_TOKENS, input_tokens)
        span.set_attribute(ClaudeAgentAttributes.USAGE_OUTPUT_TOKENS, output_tokens)
        span.set_attribute(ClaudeAgentAttributes.USAGE_TOTAL_TOKENS, input_tokens + output_tokens)
        span.set_attribute(
            ClaudeAgentAttributes.USAGE_CACHE_READ_TOKENS, used["cache_read_input_tokens"]
        )
        span.set_attribute(
            ClaudeAgentAttributes.USAGE_CACHE_CREATION_TOKENS, used["cache_creation_input_tokens"]
        )
    if COST in used:
        span.set_attribute(ClaudeAgentAttributes.GEN_AI_COST_TOTAL, used[COST])
    if run.earlier_unknown:
        span.set_attribute(ClaudeAgentAttributes.USAGE_BASELINE_UNKNOWN, True)

    total_cost = getattr(msg, "total_cost_usd", None)
    if total_cost is not None:
        span.set_attribute(ClaudeAgentAttributes.COST_TOTAL_USD, total_cost)

    duration_ms = getattr(msg, "duration_ms", None)
    if duration_ms is not None:
        span.set_attribute(ClaudeAgentAttributes.DURATION_MS, duration_ms)

    duration_api_ms = getattr(msg, "duration_api_ms", None)
    if duration_api_ms is not None:
        span.set_attribute(ClaudeAgentAttributes.DURATION_API_MS, duration_api_ms)

    session_id = getattr(msg, "session_id", None)
    if session_id:
        span.set_attribute(ClaudeAgentAttributes.AGENT_SESSION_ID, session_id)

    num_turns = getattr(msg, "num_turns", None)
    if num_turns is not None:
        span.set_attribute(ClaudeAgentAttributes.AGENT_NUM_TURNS, num_turns)

    is_error = getattr(msg, "is_error", False)
    span.set_attribute(ClaudeAgentAttributes.IS_ERROR, is_error)


def wrap_claude_query(
    original_query: Any, tracer: trace_api.Tracer, config: TraceConfig | None = None
) -> Any:
    """Wrap top-level ``claude_agent_sdk.query()`` with conversation and turn tracing.

    ``config`` is passed on to the tool hooks, as for ClaudeSDKClient.
    """

    async def traced_query(source: List[Any], *args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
        start_time = time.time()
        raw_prompt = kwargs.get("prompt") if "prompt" in kwargs else (args[0] if args else "")
        prompt_str = str(raw_prompt) if raw_prompt is not None else ""
        options = kwargs.get("options") if "options" in kwargs else (args[1] if len(args) > 1 else None)

        if options is not None:
            inject_tracing_hooks(options, tracer, config=config)
            mcp_servers = getattr(options, "mcp_servers", None)
            if mcp_servers:
                set_mcp_servers(mcp_servers)

        span_attributes = _build_conversation_span_attributes(
            prompt_str, options, prompt_is_text=isinstance(raw_prompt, str)
        )

        with tracer.start_as_current_span(
            CONVERSATION_SPAN_NAME,
            kind=SpanKind.CLIENT,
            attributes=span_attributes,
        ) as conversation_span:
            set_parent_span(conversation_span)
            turn_tracker = TurnTracker(tracer, conversation_span, start_time)
            collected_messages: List[Dict[str, Any]] = []
            run_usage = RunUsage(options).start_run()

            def observe(msg: Any) -> None:
                msg_type = type(msg).__name__

                if msg_type in ("AssistantMessage", "StreamEvent"):
                    run_usage.answered(msg)

                if msg_type == "AssistantMessage":
                    turn_tracker.start_turn(msg)
                    content = _extract_message_content(msg)
                    if content:
                        collected_messages.append({
                            "role": "assistant",
                            "content": content,
                        })

                elif msg_type == "UserMessage":
                    turn_tracker.end_current_turn()
                    turn_tracker.mark_next_start()
                    content = _extract_message_content(msg)
                    if content:
                        collected_messages.append({
                            "role": "user",
                            "content": content,
                        })

                elif msg_type == "ResultMessage":
                    _set_conversation_result_attributes(conversation_span, msg, run_usage)

                elif msg_type == "SystemMessage":
                    subtype = getattr(msg, "subtype", None)
                    if subtype == "init":
                        session_id = getattr(msg, "session_id", None)
                        if session_id:
                            conversation_span.set_attribute(
                                ClaudeAgentAttributes.AGENT_SESSION_ID,
                                session_id,
                            )

            try:
                messages = original_query(*args, **kwargs)
                source.append(messages)
                async for msg in messages:
                    _record(observe, msg)
                    yield msg

                turn_tracker.end_current_turn()

                if collected_messages:
                    _record(_set_conversation_output, conversation_span, collected_messages[-1])

                conversation_span.set_status(Status(StatusCode.OK))

            except Exception as e:
                conversation_span.set_status(Status(StatusCode.ERROR, str(e)))
                conversation_span.record_exception(e)
                raise

            finally:
                turn_tracker.end_current_turn()
                _record(_mark_usage_not_reported, conversation_span, run_usage)
                clear_parent_span()
                clear_active_tool_spans()

    async def query(*args: Any, **kwargs: Any) -> AsyncGenerator[Any, None]:
        """The traced query. When it is left early, the task that closes it closes the SDK's generator
        too, after the span has ended. So the end of the program stops both, as without tracing.
        """
        source: List[Any] = []
        messages = traced_query(source, *args, **kwargs)
        try:
            async for msg in messages:
                yield msg
        finally:
            await messages.aclose()
            for generator in source:
                if hasattr(generator, "aclose"):
                    await generator.aclose()

    query.__name__ = getattr(original_query, "__name__", "query")
    query.__doc__ = getattr(original_query, "__doc__", None)
    query.__wrapped__ = original_query
    return query
