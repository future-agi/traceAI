"""Span content written through ClaudeAgentInstrumentor, checked against TraceConfig."""

import ast
import asyncio
import json
import logging
import os
import sys
import types
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
import wrapt
from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_claude_agent_sdk import (
    ClaudeAgentAttributes as Attrs,
)
from traceai_claude_agent_sdk import (
    ClaudeAgentInstrumentor,
    _hooks,
    instrument_claude_agent_sdk,
)
from traceai_claude_agent_sdk._hooks import (
    clear_active_tool_spans,
    clear_parent_span,
    set_mcp_servers,
)
from traceai_claude_agent_sdk._subagent_tracker import SubagentTracker

KEEP, MARKER, DROPPED = "kept", "marker", "dropped"
_NO_CONFIG = object()
_ERROR_TYPE = "error.type"
_CONVERSATION = "claude_agent.conversation"
_TURN = "claude_agent.assistant_turn"

_PROMPT = "S-IN-PROMPT summarise the repository"
_SYSTEM_PROMPT = "S-IN-SYSTEM-PROMPT be brief"
_TURN_TEXT = "S-OUT-TURN reading files"
_MIXED = "S-MIX-OUTPUT"
_STREAM_SENTINEL = "S-ERR-STREAM"


def _traceback(message):
    return f"Traceback (most recent call last):\n  File \"tool.py\", line 3, in run\nKeyError: '{message}'"


# (tool_use_id, tool name, tool input, tool response); a None response means no PostToolUse.
_TOOLS = (
    ("tu-bash", "Bash", {"command": "S-IN-COMMAND"}, {"stdout": "S-OUT-BASH"}),
    ("tu-read", "Read", {"file_path": "S-IN-FILE-PATH"}, {"content": "S-OUT-READ"}),
    ("tu-grep", "Grep", {"pattern": "S-IN-PATTERN"}, {"matches": "S-OUT-GREP"}),
    ("tu-fetch", "WebFetch", {"url": "https://example.com/S-IN-URL"}, {"body": "S-OUT-FETCH"}),
    ("tu-search", "WebSearch", {"query": "S-IN-SEARCH-QUERY"}, {"results": "S-OUT-SEARCH"}),
    (
        "tu-task",
        "Task",
        {"subagent_type": "reader", "description": "S-IN-SUBAGENT-DESCRIPTION", "prompt": "S-IN-SUBAGENT-PROMPT"},
        {"result": "S-OUT-SUBAGENT"},
    ),
    (
        "tu-fail-line",
        "Bash",
        {"command": "S-IN-FAILING-COMMAND"},
        {"is_error": True, "output": "S-OUT-FAIL-LINE failed\n" + _traceback("missing")},
    ),
    (
        "tu-fail-traceback",
        "Bash",
        {"command": "S-IN-TRACEBACK-COMMAND"},
        {"is_error": True, "output": _traceback("S-OUT-TRACEBACK")},
    ),
)
_FAILING = ("tu-fail-line", "tu-fail-traceback")
_RESPONSES = {use_id: response for use_id, _, _, response in _TOOLS}
_ARGUMENT_KEYS = {
    "Bash": (("command", Attrs.TOOL_COMMAND),),
    "Read": (("file_path", Attrs.TOOL_FILE_PATH),),
    "Grep": (("pattern", Attrs.TOOL_PATTERN),),
    "WebFetch": (("url", Attrs.TOOL_URL),),
    "WebSearch": (("query", Attrs.TOOL_SEARCH_QUERY),),
    "Task": (("description", Attrs.SUBAGENT_DESCRIPTION), ("prompt", Attrs.SUBAGENT_PROMPT)),
}
_RUN_SPANS = Counter({
    _CONVERSATION: 1, _TURN: 1, "tool.Bash": 3, "tool.Read": 1, "tool.Grep": 1,
    "tool.WebFetch": 1, "tool.WebSearch": 1, "tool.Task": 1,
})
_STREAM_SPANS = Counter({_CONVERSATION: 1, _TURN: 1})

# Each sentinel and the content classes whose keys carry it.
_SENTINELS = {
    **dict.fromkeys(
        (
            "S-IN-PROMPT", "S-IN-SYSTEM-PROMPT", "S-IN-COMMAND", "S-IN-FILE-PATH", "S-IN-PATTERN",
            "S-IN-URL", "S-IN-SEARCH-QUERY", "S-IN-SUBAGENT-DESCRIPTION", "S-IN-SUBAGENT-PROMPT",
            "S-IN-FAILING-COMMAND", "S-IN-TRACEBACK-COMMAND",
        ),
        ("input",),
    ),
    **dict.fromkeys(
        ("S-OUT-TURN", "S-OUT-BASH", "S-OUT-READ", "S-OUT-GREP", "S-OUT-FETCH", "S-OUT-SEARCH", "S-OUT-SUBAGENT"),
        ("output",),
    ),
    _MIXED: ("mixed",),
    "S-OUT-FAIL-LINE": ("output", "error"),
    "S-OUT-TRACEBACK": ("output", "error"),
}

# Every ClaudeAgentAttributes string, by what its value holds. Compared as strings.
_CLASSES = {
    "input": frozenset({
        "claude_agent.prompt", "claude_agent.system_prompt", "claude_agent.tool.input",
        "claude_agent.tool.file_path", "claude_agent.tool.command", "claude_agent.tool.pattern",
        "claude_agent.tool.url", "claude_agent.tool.search_query", "claude_agent.subagent.description",
        "claude_agent.subagent.prompt", "input.value",
    }),
    "output": frozenset({"claude_agent.message.content", "claude_agent.tool.output", "output.value"}),
    "mixed": frozenset({"output"}),
    "output_and_error": frozenset({"claude_agent.tool.error_message"}),
    "error": frozenset({"claude_agent.error.message"}),
    "not_content": frozenset({
        "claude_agent.span_kind", "claude_agent.name", "claude_agent.session_id", "claude_agent.model",
        "claude_agent.permission_mode", "claude_agent.allowed_tools", "claude_agent.num_turns",
        "claude_agent.is_resumed", "claude_agent.resume_session_id",
        "claude_agent.tool.name", "claude_agent.tool.use_id", "claude_agent.tool.is_error",
        "claude_agent.tool.duration_ms", "claude_agent.tool.source", "claude_agent.tool.exit_code",
        "claude_agent.tool.matches_count",
        "claude_agent.subagent.name", "claude_agent.subagent.type", "claude_agent.subagent.tools",
        "claude_agent.parent_tool_use_id",
        "claude_agent.subagent.aggregated_input_tokens", "claude_agent.subagent.aggregated_output_tokens",
        "claude_agent.subagent.aggregated_cost_usd",
        "claude_agent.message.type", "claude_agent.message.role", "claude_agent.message.has_tool_use",
        "claude_agent.message.tool_use_count",
        "claude_agent.mcp.server_name", "claude_agent.mcp.server_command", "claude_agent.mcp.server_args",
        "claude_agent.mcp.tool_count", "claude_agent.mcp.tool_name", "claude_agent.mcp.servers",
        "claude_agent.mcp.server_count", "claude_agent.mcp.discovered_tools",
        "claude_agent.session.id", "claude_agent.session.is_new", "claude_agent.session.is_resumed",
        "claude_agent.session.previous_id", "claude_agent.session.fork_from",
        "claude_agent.session.previous_trace_id", "claude_agent.session.previous_span_id",
        "claude_agent.session.fork_source_trace_id", "claude_agent.session.fork_source_span_id",
        "claude_agent.session.total_queries", "claude_agent.session.total_input_tokens",
        "claude_agent.session.total_output_tokens", "claude_agent.session.total_cost_usd",
        "claude_agent.session.total_turns",
        "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.total_tokens",
        "gen_ai.usage.cache_read_tokens", "gen_ai.usage.cache_creation_tokens",
        "claude_agent.cost.total_usd", "claude_agent.cost.input_usd", "claude_agent.cost.output_usd",
        "gen_ai.cost.total", "claude_agent.usage.baseline_unknown", "claude_agent.usage.unknown",
        "claude_agent.duration_ms", "claude_agent.duration_api_ms", "claude_agent.time_to_first_token_ms",
        "claude_agent.error.type", "claude_agent.is_error",
        "claude_agent.hook.type", "claude_agent.hook.matcher", "claude_agent.hook.blocked",
        "claude_agent.hook.modified",
        "tool_name", "tool_use_id", "duration_ms", "is_error",
        "gen_ai.span.kind", "gen_ai.request.model",
    }),
}
_CLASSIFIED = frozenset().union(*_CLASSES.values())

# (file, key) pairs that are not span keys: hook registry keys, the instrument() kwargs,
# plain dicts the package returns or serializes as a value, and (as <expression>) stores
# into the package's own lookup tables of spans, launches, sessions and servers.
_NON_SPAN_KEYS = frozenset({
    ("_hooks.py", "<agent_id>"),
    ("_hooks.py", "<tool_use_id>"),
    ("_hooks.py", "<:>"),
    ("_mcp_tracker.py", "<name>"),
    ("_mcp_tracker.py", "<tool_name>"),
    ("_session_tracker.py", "<session_id>"),
    ("_session_tracker.py", "<new_session_id>"),
    ("_subagent_tracker.py", "<tool_use_id>"),
    ("_client_wrapper.py", "PreToolUse"),
    ("_client_wrapper.py", "PostToolUse"),
    ("_client_wrapper.py", "role"),
    ("_client_wrapper.py", "content"),
    ("_usage.py", "input_tokens"),
    ("_usage.py", "output_tokens"),
    ("_usage.py", "cache_read_input_tokens"),
    ("_usage.py", "cache_creation_input_tokens"),
    ("_usage.py", "<name>"),
    ("_usage.py", "<COST>"),
    ("_usage.py", "<session_id>"),
    ("_usage.py", "<**>"),
    ("_instrumentor.py", "tracer_provider"),
    ("_mcp_tracker.py", "server"),
    ("_mcp_tracker.py", "tool"),
    ("_mcp_tracker.py", "name"),
    ("_mcp_tracker.py", "command"),
    ("_mcp_tracker.py", "tool_count"),
    ("_mcp_tracker.py", "tools"),
    ("_mcp_tracker.py", "total_calls"),
    ("_mcp_tracker.py", "total_duration_ms"),
    ("_subagent_tracker.py", "input_tokens"),
    ("_subagent_tracker.py", "output_tokens"),
    ("_subagent_tracker.py", "total_cost_usd"),
    ("_subagent_tracker.py", "tool_calls"),
    ("_subagent_tracker.py", "turns"),
    ("_subagent_tracker.py", "child_subagents"),
    ("_attachments.py", "<key>"),
    ("_attachments.py", "content_types"),
    ("_attachments.py", "operations"),
    ("_attachments.py", "schema_version"),
    ("_attachments.py", "sources"),
    ("_attachments.py", "unsupported"),
    ("_instrumentor.py", "attachment_capture"),
    ("_instrumentor.py", "attachments"),
    ("_instrumentor.py", "trace_config"),
})
_PACKAGE = Path(__file__).resolve().parents[1] / "traceai_claude_agent_sdk"


class _Fields:
    def __init__(self, **fields):
        self.__dict__.update(fields)


# receive_response and the content helpers dispatch on these class names.
class SystemMessage(_Fields):
    pass


class AssistantMessage(_Fields):
    pass


class UserMessage(_Fields):
    pass


class ResultMessage(_Fields):
    pass


class TextBlock(_Fields):
    pass


class ToolUseBlock(_Fields):
    pass


class ToolResultBlock(_Fields):
    pass


class HookMatcher:
    def __init__(self, matcher=None, hooks=None):
        self.matcher = matcher
        self.hooks = hooks or []


class _StandInClient:
    """Plays one scripted conversation and calls the hooks its options carry, as the SDK does."""

    def __init__(self, options=None):
        self.options = options
        self.tools = _TOOLS
        self.stream_error = None

    async def query(self, prompt, session_id="default"):
        self.prompt = prompt

    async def receive_response(self):
        yield SystemMessage(subtype="init", session_id="session-a")
        yield AssistantMessage(
            content=[TextBlock(text=_TURN_TEXT), ToolUseBlock(id="tu-bash", name="Bash", input={})],
            model="claude-test",
        )
        if self.stream_error is not None:
            raise self.stream_error
        for use_id, name, tool_input, response in self.tools:
            await self._run_hooks("PreToolUse", {"tool_name": name, "tool_input": tool_input}, use_id)
            if response is not None:
                await self._run_hooks(
                    "PostToolUse",
                    {"tool_name": name, "tool_input": tool_input, "tool_response": response},
                    use_id,
                )
        yield UserMessage(content=[ToolResultBlock(tool_use_id="tu-bash", content=_MIXED)])
        yield ResultMessage(
            usage={
                "input_tokens": 12, "output_tokens": 7,
                "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
            },
            total_cost_usd=0.01,
            duration_ms=40,
            duration_api_ms=30,
            session_id="session-a",
            num_turns=1,
            is_error=False,
        )

    async def _run_hooks(self, event, input_data, tool_use_id):
        for matcher in self.options.hooks.get(event, []):
            for hook in matcher.hooks:
                await hook(input_data, tool_use_id, None)


def _new_exporter():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter, provider


def _reset_hook_state():
    clear_active_tool_spans()
    clear_parent_span()
    set_mcp_servers({})


@pytest.fixture
def clean_env(monkeypatch):
    # TraceConfig reads every field it is not given from the environment.
    for name in list(os.environ):
        if name.startswith("FI_"):
            monkeypatch.delenv(name)


@pytest.fixture
def harness(clean_env, monkeypatch):
    sdk = types.ModuleType("claude_agent_sdk")
    sdk.ClaudeSDKClient = _StandInClient
    sdk.HookMatcher = HookMatcher
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", sdk)
    ClaudeAgentInstrumentor._instance = None
    _reset_hook_state()
    exporter, provider = _new_exporter()
    yield SimpleNamespace(sdk=sdk, exporter=exporter, provider=provider, monkeypatch=monkeypatch)
    # Not ClaudeAgentInstrumentor(): its __init__ forgets the class to restore.
    if ClaudeAgentInstrumentor._instance is not None:
        ClaudeAgentInstrumentor._instance.uninstrument()
    ClaudeAgentInstrumentor._instance = None
    _reset_hook_state()


def _instrument(harness, config=_NO_CONFIG, via_helper=False):
    kwargs = {} if config is _NO_CONFIG else {"config": config}
    if via_helper:
        # The claude-agent-sdk distribution is not installed where these run.
        harness.monkeypatch.setattr(ClaudeAgentInstrumentor, "instrumentation_dependencies", lambda self: [])
        instrument_claude_agent_sdk(tracer_provider=harness.provider, **kwargs)
    else:
        ClaudeAgentInstrumentor().instrument(tracer_provider=harness.provider, skip_dep_check=True, **kwargs)


def _converse(harness, prompt=_PROMPT, tools=_TOOLS, stream_error=None):
    harness.exporter.clear()
    options = SimpleNamespace(
        hooks=None,
        mcp_servers=None,
        model="claude-test",
        permission_mode="default",
        allowed_tools=["Bash", "Read"],
        system_prompt=_SYSTEM_PROMPT,
        resume="session-0",
    )
    client = harness.sdk.ClaudeSDKClient(options=options)
    client.tools = tools
    client.stream_error = stream_error

    async def converse():
        await client.query(prompt=prompt)
        async for _ in client.receive_response():
            pass

    asyncio.run(converse())
    return harness.exporter.get_finished_spans()


def _converse_until_error(harness):
    error = ValueError(f"boom {_STREAM_SENTINEL}")
    with pytest.raises(ValueError):
        _converse(harness, stream_error=error)
    return harness.exporter.get_finished_spans(), error


def _by_place(spans):
    return {(span.attributes or {}).get(Attrs.TOOL_USE_ID) or span.name: span for span in spans}


def _dump(spans):
    return json.dumps(
        [
            [
                span.name,
                dict(span.attributes or {}),
                [[event.name, dict(event.attributes or {})] for event in span.events],
                span.status.description,
            ]
            for span in spans
        ],
        default=str,
        ensure_ascii=False,
    )


def _content(prompt=_PROMPT, tools=_TOOLS):
    """(place, key, class, value) for every content write in one scripted conversation."""
    last_message = {"role": "user", "content": f"[Tool Result: {_MIXED}...]"}
    rows = [
        (_CONVERSATION, Attrs.AGENT_PROMPT, "input", prompt),
        (_CONVERSATION, Attrs.AGENT_SYSTEM_PROMPT, "input", _SYSTEM_PROMPT),
        (_CONVERSATION, "output", "mixed", json.dumps(last_message, ensure_ascii=False)),
        (_TURN, Attrs.MESSAGE_CONTENT, "output", f"{_TURN_TEXT} [Tool: Bash]"),
    ]
    for use_id, name, tool_input, response in tools:
        rows.append((use_id, Attrs.TOOL_INPUT, "input", json.dumps(tool_input, ensure_ascii=False)))
        for field, key in _ARGUMENT_KEYS[name]:
            rows.append((use_id, key, "input", tool_input[field]))
        rows.append((use_id, Attrs.TOOL_OUTPUT, "output", json.dumps(response, ensure_ascii=False)))
        if response.get("is_error"):
            rows.append((use_id, Attrs.TOOL_ERROR_MESSAGE, "error", response["output"][:500]))
    return rows


def _expect(inputs=KEEP, outputs=KEEP, mixed=KEEP, error=KEEP):
    return {"input": inputs, "output": outputs, "mixed": mixed, "error": error}


def _check_content(spans, expect, rows=None):
    assert Counter(span.name for span in spans) == _RUN_SPANS
    places = _by_place(spans)
    for place, key, cls, value in rows or _content():
        attributes = places[place].attributes
        if expect[cls] == KEEP:
            assert attributes.get(key) == value, (place, key)
        elif expect[cls] == MARKER:
            assert attributes.get(key) == REDACTED_VALUE, (place, key)
        else:
            assert key not in attributes, (place, key)
    dump = _dump(spans)
    for sentinel, classes in _SENTINELS.items():
        if all(expect[cls] != KEEP for cls in classes):
            assert sentinel not in dump, sentinel
    if expect["error"] == DROPPED:
        for use_id in _FAILING:
            assert places[use_id].status.description is None, use_id


def _constant_strings():
    return {value for name, value in vars(Attrs).items() if name.isupper() and isinstance(value, str)}


def _plain_exception_attributes(error):
    exporter, provider = _new_exporter()
    span = provider.get_tracer("plain").start_span("plain")
    span.record_exception(error)
    span.end()
    return exporter.get_finished_spans()[0].events[0].attributes


_INPUTS_MARKED = _expect(inputs=MARKER, mixed=MARKER, error=DROPPED)
_OUTPUTS_MARKED = _expect(outputs=MARKER, mixed=MARKER, error=DROPPED)


@pytest.mark.parametrize(
    "config_fields, env, via_helper, expect",
    [
        pytest.param(None, {}, False, _expect(), id="none"),
        pytest.param({"hide_inputs": True}, {}, False, _INPUTS_MARKED, id="hide_inputs"),
        pytest.param({"hide_outputs": True}, {}, False, _OUTPUTS_MARKED, id="hide_outputs"),
        pytest.param({"hide_input_messages": True}, {}, False, _INPUTS_MARKED, id="hide_input_messages"),
        pytest.param({"hide_input_text": True}, {}, False, _INPUTS_MARKED, id="hide_input_text"),
        pytest.param({"hide_output_messages": True}, {}, False, _OUTPUTS_MARKED, id="hide_output_messages"),
        pytest.param({"hide_output_text": True}, {}, False, _OUTPUTS_MARKED, id="hide_output_text"),
        pytest.param({"hide_error_details": True}, {}, False, _expect(error=DROPPED), id="hide_error_details"),
        pytest.param(
            {"hide_outputs": True, "hide_error_details": False},
            {},
            False,
            _expect(outputs=MARKER, mixed=MARKER, error=MARKER),
            id="hide_outputs-hide_error_details_false",
        ),
        pytest.param(
            {"hide_inputs": True, "hide_outputs": True},
            {},
            False,
            _expect(inputs=MARKER, outputs=MARKER, mixed=MARKER, error=DROPPED),
            id="hide_inputs-hide_outputs",
        ),
        pytest.param(None, {"FI_HIDE_INPUTS": "true"}, False, _INPUTS_MARKED, id="hide_inputs-from-env"),
        pytest.param(
            {"hide_outputs": True}, {}, True, _OUTPUTS_MARKED, id="instrument_claude_agent_sdk-hide_outputs"
        ),
        pytest.param(
            {"hide_input_images": True}, {}, False, _expect(inputs=MARKER, mixed=MARKER), id="hide_input_images"
        ),
        pytest.param({"hide_embedding_vectors": True}, {}, False, _expect(), id="hide_embedding_vectors"),
        pytest.param(
            {"hide_llm_invocation_parameters": True}, {}, False, _expect(), id="hide_llm_invocation_parameters"
        ),
        pytest.param({"base64_image_max_length": 100}, {}, False, _expect(), id="base64_image_max_length"),
    ],
)
def test_a_content_key_follows_the_config(harness, config_fields, env, via_helper, expect):
    for name, value in env.items():
        harness.monkeypatch.setenv(name, value)
    config = _NO_CONFIG if config_fields is None else TraceConfig(**config_fields)
    _instrument(harness, config, via_helper)
    _check_content(_converse(harness), expect)


def test_pii_redaction_replaces_an_email_in_content(harness):
    email = "pat@example.com"

    def with_email(text):
        use_id, name, _, response = _TOOLS[0]
        return ((use_id, name, {"command": f"S-IN-COMMAND notify {text}"}, response),) + _TOOLS[1:]

    _instrument(harness, TraceConfig(pii_redaction=True))
    spans = _converse(harness, prompt=f"{_PROMPT} for {email}", tools=with_email(email))
    _check_content(spans, _expect(), _content(f"{_PROMPT} for <EMAIL_ADDRESS>", with_email("<EMAIL_ADDRESS>")))
    assert email not in _dump(spans)


def test_a_config_of_another_type_raises_type_error(harness):
    with pytest.raises(TypeError):
        _instrument(harness, "not a config")


def test_a_stream_error_message_follows_the_error_details_setting(harness):
    _instrument(harness, TraceConfig(hide_error_details=True))
    spans, _ = _converse_until_error(harness)
    assert Counter(span.name for span in spans) == _STREAM_SPANS
    conversation = _by_place(spans)[_CONVERSATION]
    assert conversation.status.status_code is StatusCode.ERROR
    assert conversation.status.description is None
    assert _STREAM_SENTINEL not in _dump(spans)


def test_a_failing_tool_status_is_the_first_line_of_its_output(harness):
    _instrument(harness)
    spans = _converse(harness)
    assert Counter(span.name for span in spans) == _RUN_SPANS
    tool = _by_place(spans)["tu-fail-line"]
    assert tool.status.status_code is StatusCode.ERROR
    assert tool.status.description == "S-OUT-FAIL-LINE failed"
    assert json.loads(tool.attributes[Attrs.TOOL_OUTPUT]) == _RESPONSES["tu-fail-line"]
    assert tool.attributes.get(_ERROR_TYPE) == "_OTHER"


def test_a_failing_tool_whose_output_is_a_traceback_has_no_status_text(harness):
    _instrument(harness)
    spans = _converse(harness)
    assert Counter(span.name for span in spans) == _RUN_SPANS
    tool = _by_place(spans)["tu-fail-traceback"]
    assert tool.status.status_code is StatusCode.ERROR
    assert tool.status.description is None
    assert json.loads(tool.attributes[Attrs.TOOL_OUTPUT]) == _RESPONSES["tu-fail-traceback"]
    assert tool.attributes.get(_ERROR_TYPE) == "_OTHER"


def test_a_stream_error_status_has_class_and_message_and_its_event_is_recorded(harness):
    _instrument(harness)
    spans, error = _converse_until_error(harness)
    assert Counter(span.name for span in spans) == _STREAM_SPANS
    conversation = _by_place(spans)[_CONVERSATION]
    assert conversation.status.status_code is StatusCode.ERROR
    assert conversation.status.description == f"ValueError: {error}"
    # A builtin exception's error.type is its bare class name.
    assert conversation.attributes.get(_ERROR_TYPE) == "ValueError"
    plain = _plain_exception_attributes(error)
    events = [event for event in conversation.events if event.name == "exception"]
    # One from the wrapper, one from start_as_current_span on the way out.
    assert len(events) == 2
    for event in events:
        assert set(event.attributes) == set(plain)
        assert event.attributes["exception.type"] == plain["exception.type"]
        assert event.attributes["exception.message"] == plain["exception.message"] == str(error)


def test_fixed_status_texts_keep_their_words(harness):
    _instrument(harness)
    open_read = ("tu-open", "Read", {"file_path": "S-IN-OPEN-FILE"}, None)
    spans = _converse(harness, tools=_TOOLS[:1] + (open_read,))
    assert Counter(span.name for span in spans) == Counter({_CONVERSATION: 1, _TURN: 1, "tool.Bash": 1, "tool.Read": 1})
    places = _by_place(spans)
    assert places["tu-open"].status.status_code is StatusCode.ERROR
    assert places["tu-open"].status.description == "Tool span not completed (conversation ended)"
    for place in (_CONVERSATION, _TURN, "tu-bash"):
        assert places[place].status.status_code is StatusCode.OK, place
        assert places[place].status.description is None, place

    # A launch span left only in the subagent map: the post hook stopped after taking the tool entry.
    _hooks._subagent_spans["tu-agent"] = ClaudeAgentInstrumentor._instance._tracer.start_span("tool.Agent")
    clear_active_tool_spans()
    (agent,) = [span for span in harness.exporter.get_finished_spans() if span.name == "tool.Agent"]
    assert agent.status.status_code is StatusCode.ERROR
    assert agent.status.description == "Subagent span not completed"


def test_every_attribute_constant_is_classified(clean_env):
    from traceai_claude_agent_sdk import _privacy

    assert sum(len(keys) for keys in _CLASSES.values()) == len(_CLASSIFIED)
    assert _constant_strings() == _CLASSIFIED

    # Each class has its own outcome under these three settings, so a key in the wrong set shows.
    configs = (
        TraceConfig(hide_inputs=True, hide_error_details=False),
        TraceConfig(hide_outputs=True, hide_error_details=False),
        TraceConfig(hide_error_details=True),
    )
    signatures = {
        "input": (MARKER, KEEP, KEEP),
        "output": (KEEP, MARKER, KEEP),
        "mixed": (MARKER, MARKER, KEEP),
        "output_and_error": (KEEP, MARKER, DROPPED),
        "error": (KEEP, KEEP, DROPPED),
        "not_content": (KEEP, KEEP, KEEP),
    }
    written = []
    for config in configs:
        exporter, provider = _new_exporter()
        span = _privacy.shared_tracer(provider.get_tracer("test"), config).start_span("classified")
        for key in _CLASSIFIED:
            span.set_attribute(key, "value")
        span.end()
        written.append(exporter.get_finished_spans()[0].attributes)
    outcome = {"value": KEEP, REDACTED_VALUE: MARKER, None: DROPPED}
    for cls, keys in _CLASSES.items():
        for key in sorted(keys):
            got = tuple(outcome.get(attributes.get(key), attributes.get(key)) for attributes in written)
            assert got == signatures[cls], (cls, key)


def _literal_keys(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "set_attribute":
            yield node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "key"), None)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
            yield from node.args
            for keyword in node.keywords:
                yield ast.Constant(keyword.arg) if keyword.arg else None
        elif isinstance(node, ast.Dict):
            # Covers set_attributes, add_event and record_exception dicts and attributes= dicts.
            yield from node.keys
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            yield node.slice


def _is_named_constant(key):
    return (
        isinstance(key, ast.Attribute)
        and isinstance(key.value, ast.Name)
        and key.value.id == "ClaudeAgentAttributes"
    )


def _unnamed_keys(source, filename):
    # A string literal is reported as its value; any other expression as <its source>,
    # and a ** unpacking (a key of None) as <**>.
    found = set()
    for key in _literal_keys(ast.parse(source)):
        if _is_named_constant(key):
            continue
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            found.add((filename, key.value))
        else:
            found.add((filename, "<**>" if key is None else f"<{ast.unparse(key)}>"))
    return found


def test_span_keys_are_named_constants():
    found = set()
    scanned = set()
    for path in sorted(_PACKAGE.glob("*.py")):
        if path.name == "_attributes.py":
            continue
        scanned.add(path.name)
        found |= _unnamed_keys(path.read_text(), path.name)
    assert {"_client_wrapper.py", "_hooks.py", "_instrumentor.py"} <= scanned
    assert sorted(found - _NON_SPAN_KEYS) == []


def test_the_key_scan_flags_every_key_that_is_not_a_named_constant():
    source = (
        "KEY = 'prompt'\n"
        "span.set_attribute(KEY, v)\n"
        "span.set_attribute(f'claude_agent.{name}', v)\n"
        "span.set_attribute('claude_agent.' + 'x', v)\n"
        "span.set_attributes(dict(prompt=v))\n"
        "span.set_attributes({**extra})\n"
        "span.set_attribute('literal', v)\n"
        "span.set_attribute(ClaudeAgentAttributes.AGENT_PROMPT, v)\n"
    )
    assert _unnamed_keys(source, "example.py") == {
        ("example.py", "<KEY>"),
        ("example.py", "<f'claude_agent.{name}'>"),
        ("example.py", "<'claude_agent.' + 'x'>"),
        ("example.py", "prompt"),
        ("example.py", "<**>"),
        ("example.py", "literal"),
    }


def test_every_exported_key_is_a_classified_constant(harness):
    _instrument(harness)
    spans = list(_converse(harness))
    spans += _converse_until_error(harness)[0]
    assert Counter(span.name for span in spans) == _RUN_SPANS + _STREAM_SPANS
    # The tracer's own keys: error.type and the exception event's attributes.
    tracer_keys = {_ERROR_TYPE, *_plain_exception_attributes(ValueError("x"))}
    keys = {key for span in spans for key in span.attributes}
    keys |= {key for span in spans for event in span.events for key in event.attributes}
    assert sorted(keys - (_constant_strings() & _CLASSIFIED) - tracer_keys) == []


# SubagentTracker, handed a tracer directly.
_SUB_ID = "tu-sub"
_SUB_SPAN = "claude_agent.subagent.Explore"
_SUB_DESCRIPTION = "S-IN-SUB-DESCRIPTION search the code"
_SUB_PROMPT = "S-IN-SUB-PROMPT find every caller"
_SUB_RESULT = "S-OUT-SUB-RESULT three callers"
_SUB_ERROR = "S-ERR-SUB lookup failed"
# What each checked field is written under, and its value as given.
_SUB_FIELDS = {
    "description": (Attrs.SUBAGENT_DESCRIPTION, _SUB_DESCRIPTION),
    "prompt": (Attrs.SUBAGENT_PROMPT, _SUB_PROMPT),
    "result": (Attrs.TOOL_OUTPUT, _SUB_RESULT),
}
_PACKAGE_LOGGER = "traceai_claude_agent_sdk"


def _subagent_tracer(provider, config_fields=None):
    """The provider's own tracer, or a FITracer over it with these TraceConfig fields."""
    plain = provider.get_tracer("test")
    return plain if config_fields is None else FITracer(plain, config=TraceConfig(**config_fields))


def _run_subagent(exporter, provider, tracer, **end):
    """Start one sub-agent under a parent span, end it with ``end``; return its span and all spans."""
    parent = provider.get_tracer("parent").start_span("parent")
    tracker = SubagentTracker(tracer)
    tracker.start_subagent(
        _SUB_ID,
        {"subagent_type": "Explore", "description": _SUB_DESCRIPTION, "prompt": _SUB_PROMPT},
        parent_span=parent,
    )
    tracker.end_subagent(_SUB_ID, **end)
    parent.end()
    spans = exporter.get_finished_spans()
    assert Counter(span.name for span in spans) == Counter({_SUB_SPAN: 1, "parent": 1})
    (subagent,) = [span for span in spans if span.name == _SUB_SPAN]
    assert subagent.parent is not None
    assert subagent.parent.span_id == parent.get_span_context().span_id
    assert subagent.context.trace_id == parent.get_span_context().trace_id
    return subagent, spans


def _check_subagent_fields(subagent, spans, expect):
    dump = _dump(spans)
    for field, outcome in expect.items():
        key, value = _SUB_FIELDS[field]
        if outcome == KEEP:
            assert subagent.attributes.get(key) == value, field
        else:
            assert subagent.attributes.get(key) == REDACTED_VALUE, field
            assert value not in dump, field


def _exception_events(span):
    return [event for event in span.events if event.name == "exception"]


@pytest.mark.parametrize(
    "config_fields, env, result, expect",
    [
        pytest.param(
            None, {"FI_HIDE_INPUTS": "true"}, None, {"description": MARKER, "prompt": MARKER},
            id="plain-FI_HIDE_INPUTS",
        ),
        pytest.param(
            {"hide_inputs": True}, {}, None, {"description": MARKER, "prompt": MARKER},
            id="FITracer-hide_inputs",
        ),
        pytest.param(
            None, {"FI_HIDE_OUTPUTS": "true"}, _SUB_RESULT, {"result": MARKER},
            id="plain-FI_HIDE_OUTPUTS-result",
        ),
        pytest.param(
            None, {}, _SUB_RESULT, {"description": KEEP, "prompt": KEEP, "result": KEEP},
            id="plain-none",
        ),
        pytest.param(
            {"hide_inputs": True}, {}, _SUB_RESULT, {"result": KEEP},
            id="FITracer-hide_inputs-result",
        ),
    ],
)
def test_subagent_tracker_follows_the_config_of_its_tracer(clean_env, monkeypatch, config_fields, env, result, expect):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    exporter, provider = _new_exporter()
    tracer = _subagent_tracer(provider, config_fields)
    subagent, spans = _run_subagent(exporter, provider, tracer, result=result)
    _check_subagent_fields(subagent, spans, expect)


def test_subagent_tracker_marks_all_content_when_a_fitracer_config_cannot_be_read(clean_env, caplog):
    caplog.set_level(logging.DEBUG, logger=_PACKAGE_LOGGER)
    exporter, provider = _new_exporter()
    tracer = _subagent_tracer(provider, {})
    del tracer._self_config
    subagent, spans = _run_subagent(exporter, provider, tracer, result=_SUB_RESULT)
    _check_subagent_fields(subagent, spans, dict.fromkeys(_SUB_FIELDS, MARKER))
    records = [
        record
        for record in caplog.records
        if record.name.startswith(_PACKAGE_LOGGER) and record.levelno >= logging.WARNING
    ]
    assert len(records) == 1
    message = records[0].getMessage()
    assert type(tracer).__name__ in message
    assert "0x" not in message
    for _, value in _SUB_FIELDS.values():
        assert value not in message


class _OtherProxy(wrapt.ObjectProxy):
    """A tracer proxy from outside traceAI."""


class _PassesReadsOn:
    """Not a proxy: its own span methods, every other read passed on to the tracer it holds."""

    def __init__(self, tracer):
        self._held = tracer

    def start_span(self, *args, **kwargs):
        return self._held.start_span(*args, **kwargs)

    def start_as_current_span(self, *args, **kwargs):
        return self._held.start_as_current_span(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._held, name)


class _PassesNothingOn:
    """Not a proxy: its own span methods and nothing else."""

    def __init__(self, tracer):
        self._held = tracer

    def start_span(self, *args, **kwargs):
        return self._held.start_span(*args, **kwargs)

    def start_as_current_span(self, *args, **kwargs):
        return self._held.start_as_current_span(*args, **kwargs)


def _proxies(tracer, count):
    for _ in range(count):
        tracer = _OtherProxy(tracer)
    return tracer


def _package_warnings(caplog):
    return [
        record
        for record in caplog.records
        if record.name.startswith(_PACKAGE_LOGGER) and record.levelno >= logging.WARNING
    ]


def _one_warning_naming(caplog, tracer):
    records = _package_warnings(caplog)
    assert len(records) == 1
    message = records[0].getMessage()
    assert type(tracer).__name__ in message
    assert "0x" not in message
    for _, value in _SUB_FIELDS.values():
        assert value not in message


@pytest.mark.parametrize(
    "proxies, result, expect",
    [
        pytest.param(1, None, {"description": MARKER, "prompt": MARKER}, id="one-proxy"),
        pytest.param(2, None, {"description": MARKER, "prompt": MARKER}, id="two-proxies"),
        pytest.param(
            1, _SUB_RESULT, {"description": MARKER, "prompt": MARKER, "result": KEEP},
            id="one-proxy-output-kept",
        ),
    ],
)
def test_subagent_tracker_follows_a_fitracer_inside_wrapt_proxies(clean_env, caplog, proxies, result, expect):
    caplog.set_level(logging.DEBUG, logger=_PACKAGE_LOGGER)
    exporter, provider = _new_exporter()
    tracer = _proxies(_subagent_tracer(provider, {"hide_inputs": True}), proxies)
    subagent, spans = _run_subagent(exporter, provider, tracer, result=result)
    _check_subagent_fields(subagent, spans, expect)
    assert not _package_warnings(caplog)


def _unreadable_fitracer_in_a_proxy(provider):
    inner = _subagent_tracer(provider, {})
    del inner._self_config
    return _OtherProxy(inner)


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(_unreadable_fitracer_in_a_proxy, id="proxy-around-unreadable-FITracer"),
        pytest.param(lambda provider: _proxies(_subagent_tracer(provider, {}), 64), id="chain-past-the-bound"),
        pytest.param(lambda provider: _PassesReadsOn(_subagent_tracer(provider, {})), id="wrapper-passing-reads-on"),
    ],
)
def test_subagent_tracker_marks_all_content_for_a_tracer_it_cannot_see_into(clean_env, caplog, make):
    caplog.set_level(logging.DEBUG, logger=_PACKAGE_LOGGER)
    exporter, provider = _new_exporter()
    tracer = make(provider)
    subagent, spans = _run_subagent(exporter, provider, tracer, result=_SUB_RESULT)
    _check_subagent_fields(subagent, spans, dict.fromkeys(_SUB_FIELDS, MARKER))
    _one_warning_naming(caplog, tracer)


@pytest.mark.parametrize("hidden", [True, False], ids=["FI_HIDE_INPUTS", "no-setting"])
@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda provider: _OtherProxy(provider.get_tracer("test")), id="proxy-around-plain"),
        pytest.param(lambda provider: _PassesReadsOn(provider.get_tracer("test")), id="wrapper-passing-reads-on-around-plain"),
        # No read tells this wrapper from a plain tracer, so the wrapped FITracer's own settings
        # (inputs hidden) are not used: the environment's are.
        pytest.param(
            lambda provider: _PassesNothingOn(_subagent_tracer(provider, {"hide_inputs": True})),
            id="wrapper-passing-nothing-on-around-FITracer",
        ),
    ],
)
def test_subagent_tracker_gives_other_wrappers_the_environment_settings(clean_env, monkeypatch, caplog, make, hidden):
    caplog.set_level(logging.DEBUG, logger=_PACKAGE_LOGGER)
    if hidden:
        monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    exporter, provider = _new_exporter()
    subagent, spans = _run_subagent(exporter, provider, make(provider), result=_SUB_RESULT)
    inputs = MARKER if hidden else KEEP
    _check_subagent_fields(subagent, spans, {"description": inputs, "prompt": inputs, "result": KEEP})
    assert not _package_warnings(caplog)


def test_a_subagent_error_follows_the_error_details_setting(clean_env, monkeypatch):
    monkeypatch.setenv("FI_HIDE_ERROR_DETAILS", "true")
    exporter, provider = _new_exporter()
    subagent, spans = _run_subagent(exporter, provider, _subagent_tracer(provider), error=ValueError(_SUB_ERROR))
    assert subagent.status.status_code is StatusCode.ERROR
    assert _SUB_ERROR not in (subagent.status.description or "")
    events = _exception_events(subagent)
    assert len(events) == 1
    assert _SUB_ERROR not in json.dumps(dict(events[0].attributes))
    assert _SUB_ERROR not in str(subagent.attributes.get(Attrs.TOOL_ERROR_MESSAGE, ""))
    assert _SUB_ERROR not in _dump(spans)


def test_a_subagent_error_message_key_follows_the_output_setting(clean_env, monkeypatch):
    monkeypatch.setenv("FI_HIDE_OUTPUTS", "true")
    monkeypatch.setenv("FI_HIDE_ERROR_DETAILS", "false")
    exporter, provider = _new_exporter()
    error = ValueError(_SUB_ERROR)
    subagent, _ = _run_subagent(exporter, provider, _subagent_tracer(provider), error=error)
    assert subagent.attributes.get(Attrs.TOOL_ERROR_MESSAGE) == REDACTED_VALUE
    # The error details setting governs the exception itself.
    assert subagent.status.status_code is StatusCode.ERROR
    assert subagent.status.description == str(error)
    events = _exception_events(subagent)
    assert len(events) == 1
    assert events[0].attributes["exception.message"] == str(error)


def test_a_subagent_error_status_is_its_message_and_its_event_is_recorded(clean_env):
    exporter, provider = _new_exporter()
    error = ValueError(_SUB_ERROR)
    subagent, _ = _run_subagent(exporter, provider, _subagent_tracer(provider), error=error)
    assert subagent.status.status_code is StatusCode.ERROR
    assert subagent.status.description == str(error)
    events = _exception_events(subagent)
    assert len(events) == 1
    # Type, message, stack trace and escaped flag, as a plain span records them.
    assert dict(events[0].attributes) == dict(_plain_exception_attributes(error))
    # A builtin exception's error.type is its bare class name.
    assert subagent.attributes.get(_ERROR_TYPE) == "ValueError"


def test_every_key_the_subagent_tracker_exports_is_a_classified_constant(clean_env):
    keys = set()
    for end in ({"result": _SUB_RESULT}, {"error": ValueError(_SUB_ERROR)}):
        exporter, provider = _new_exporter()
        subagent, _ = _run_subagent(exporter, provider, _subagent_tracer(provider), **end)
        keys |= set(subagent.attributes)
        keys |= {key for event in subagent.events for key in event.attributes}
    # The tracer's own keys: error.type and the exception event's attributes.
    tracer_keys = {_ERROR_TYPE, *_plain_exception_attributes(ValueError("x"))}
    assert sorted(keys - (_constant_strings() & _CLASSIFIED) - tracer_keys) == []
