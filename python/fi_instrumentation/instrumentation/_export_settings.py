"""The hide settings for spans that a library writes with the OpenTelemetry API itself.

``FITracer`` applies ``TraceConfig`` while a span is written. AutoGen, Pydantic AI, Google ADK,
Semantic Kernel and others write their own spans to the tracer provider directly, so the exporters
apply the settings to those spans, on a copy. Other processors and exporters of the application
keep the original.

Only what a hide setting covers is changed. With no hide setting on, spans are passed on as they are.
"""

import copy
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

from opentelemetry.attributes import BoundedAttributes
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.util import BoundedList
from opentelemetry.trace import Span, Status

from fi_instrumentation.fi_types import SpanAttributes

from ._request_parameters import without_prompts
from .config import (
    REDACTED_VALUE, TraceConfig, error_details_are_hidden, given_settings, redacted_value, stricter,
)
from .logging import logger

_INPUT, _OUTPUT = 1, 2
_BOTH = _INPUT | _OUTPUT

# Names of content on spans of other libraries, with the side they belong to. A name covers its
# flattened children too: ``llm.input_messages`` also covers ``llm.input_messages.0.message.content``.
_CONTENT = {
    # OpenTelemetry's GenAI conventions, current and earlier
    "gen_ai.input.messages": _INPUT,
    "gen_ai.output.messages": _OUTPUT,
    "gen_ai.system_instructions": _INPUT,
    "gen_ai.tool.definitions": _INPUT,
    "gen_ai.tool.call.arguments": _INPUT,
    "gen_ai.tool.call.result": _OUTPUT,
    "gen_ai.tool.result": _OUTPUT,
    "gen_ai.retrieval.query": _INPUT,
    "gen_ai.retrieval.documents": _OUTPUT,
    "gen_ai.memory.query": _INPUT,
    "gen_ai.memory.records": _OUTPUT,
    "gen_ai.completion": _OUTPUT,
    "gen_ai.task.input": _INPUT,
    "gen_ai.task.output": _OUTPUT,
    # OpenInference
    "llm.input_messages": _INPUT,
    "llm.output_messages": _OUTPUT,
    "llm.prompts": _INPUT,
    "llm.choices": _OUTPUT,
    "llm.function_call": _OUTPUT,
    "llm.tools": _INPUT,
    "tool.description": _INPUT,
    "tool.parameters": _INPUT,
    "tool.arguments": _INPUT,
    "tool.result": _OUTPUT,
    "llm.invocation_parameters": _INPUT,
    "input.documents": _INPUT,
    "output.documents": _OUTPUT,
    "input.images": _INPUT,
    "output.images": _OUTPUT,
    "embedding.text": _INPUT,
    # Traceloop
    "traceloop.entity.input": _INPUT,
    "traceloop.entity.output": _OUTPUT,
    "traceloop.prompt.template_variables": _INPUT,
    "llm.request.functions": _INPUT,
    "mcp.response.value": _OUTPUT,
    "db.query.result.document": _OUTPUT,
    # Google ADK
    "gcp.vertex.agent.llm_request": _INPUT,
    "gcp.vertex.agent.llm_response": _OUTPUT,
    "gcp.vertex.agent.tool_call_args": _INPUT,
    "gcp.vertex.agent.tool_response": _OUTPUT,
    "gcp.vertex.agent.data": _INPUT,
    # The model writes the queries from the user's question, and the addresses are the results.
    "adk.experimental.grounding.web_search_queries": _BOTH,
    "adk.experimental.grounding.source_uris": _BOTH,
    # Its auto-tracing plugin records each function of a run, also those that take the whole session.
    "adk.fn.arg": _BOTH,
    "adk.fn.return": _BOTH,
    # Pydantic AI
    "pydantic_ai.all_messages": _BOTH,
    "pydantic_ai.instructions": _INPUT,
    "pydantic_ai.variable_instructions": _INPUT,
    "pydantic_ai.output.retry.cause": _BOTH,
    "pydantic_ai.tool.retry.cause": _BOTH,
    "pydantic_ai.tool.deferral.metadata": _OUTPUT,
    "pydantic_ai.decision.questions": _INPUT,
    "pydantic_ai.decision.state": _INPUT,
    "pydantic_ai.decision.answers": _OUTPUT,
    # Strands Agents
    "gen_ai.tool.json_schema": _INPUT,
    "gen_ai.decision.answers": _OUTPUT,
    # Anthropic SDK: the tool result that is sent to the model
    "anthropic.tool_result.content": _BOTH,
    # Haystack
    "haystack.pipeline.input_data": _INPUT,
    "haystack.pipeline.output_data": _OUTPUT,
    "haystack.component.input": _INPUT,
    "haystack.component.output": _OUTPUT,
    "haystack.agent.input": _INPUT,
    "haystack.agent.output": _OUTPUT,
    "haystack.agent.tools": _INPUT,
    "haystack.agent.step.llm.input": _INPUT,
    "haystack.agent.step.llm.output": _OUTPUT,
    "haystack.agent.step.tool.input": _INPUT,
    "haystack.agent.step.tool.output": _OUTPUT,
    "haystack.agent.step.tool.result": _OUTPUT,
    # Mirascope
    "mirascope.trace.arg_values": _INPUT,
    "mirascope.trace.output": _OUTPUT,
    "mirascope.response.messages": _INPUT,
    "mirascope.response.content": _OUTPUT,
    # LiveKit before 1.7; later releases put ``lk.pii.`` before every name that holds content
    "lk.user_input": _INPUT,
    "lk.instructions": _INPUT,
    "lk.chat_ctx": _INPUT,
    "lk.input_text": _INPUT,
    "lk.function_tool.arguments": _INPUT,
    "lk.function_tool.output": _OUTPUT,
    "lk.response.text": _OUTPUT,
    "lk.response.function_calls": _OUTPUT,
    "lk.user_transcript": _BOTH,
    "lk.amd.transcript": _BOTH,
    "lk.sip.phoneNumber": _INPUT,
    "lk.rpc.payload": _INPUT,
    "lk.rpc.response": _OUTPUT,
    # traceAI's voice exporters: the turns of a call, and where its recording is
    "fi.conversation.transcript": _BOTH,
    "conversation.transcript": _BOTH,
    "livekit.recording.file_locations": _BOTH,
    "livekit.recording.stream_locations": _BOTH,
    # traceAI packages write these next to the shared names. They hide them from their own
    # settings, so the names matter when the settings were given to register().
    "ag2.human_input.prompt": _BOTH,
    "ag2.human_input.response": _BOTH,
    "ag2.response.text": _OUTPUT,
    "ag2.code_execution.output": _OUTPUT,
    "ag2.chats.summaries": _OUTPUT,
    "agno.workflow.description": _INPUT,
    "autogen.agent.description": _INPUT,
    "autogen.agent.system_message": _INPUT,
    "autogen.input.last_message": _INPUT,
    "autogen.output.content": _OUTPUT,
    "autogen.message.content": _BOTH,
    "autogen.handoff.content": _BOTH,
    "autogen.task.content": _INPUT,
    "autogen.task.result": _OUTPUT,
    "autogen.task.stop_reason": _OUTPUT,
    "autogen.tool.args": _INPUT,
    "autogen.tool.description": _INPUT,
    "autogen.tool.result": _OUTPUT,
    "autogen.code.content": _BOTH,
    "autogen.code.output": _OUTPUT,
    "claude_agent.prompt": _INPUT,
    "claude_agent.system_prompt": _INPUT,
    "claude_agent.message.content": _OUTPUT,
    "claude_agent.tool.input": _INPUT,
    "claude_agent.tool.output": _OUTPUT,
    "claude_agent.tool.command": _INPUT,
    "claude_agent.tool.file_path": _INPUT,
    "claude_agent.tool.pattern": _INPUT,
    "claude_agent.tool.search_query": _INPUT,
    "claude_agent.tool.url": _INPUT,
    "claude_agent.subagent.description": _INPUT,
    "claude_agent.subagent.prompt": _INPUT,
    "cognee.search.query": _INPUT,
    "cognee.db.query": _INPUT,
    "memory.query.text": _INPUT,
    "langfuse.observation.input": _INPUT,
    "langfuse.observation.output": _OUTPUT,
    "cohere.tool_calls": _OUTPUT,
    "deepseek.reasoning_content": _OUTPUT,
    "deepseek.output_reasoning": _OUTPUT,
    "deepseek.tool_calls": _OUTPUT,
    "deepseek.tools": _INPUT,
    "elevenlabs.user": _INPUT,
    "elevenlabs.user_id": _INPUT,
    "elevenlabs.agent.text": _OUTPUT,
    "elevenlabs.reasoning": _OUTPUT,
    "elevenlabs.tool.params": _INPUT,
    "elevenlabs.tool.result": _OUTPUT,
    "elevenlabs.rag.retrieval_query": _INPUT,
    "elevenlabs.dynamic_variable": _INPUT,
    "elevenlabs.data_collection": _OUTPUT,
    "elevenlabs.analysis": _OUTPUT,
    "elevenlabs.event.data": _BOTH,
    "exa.answer": _OUTPUT,
    "haystack.component.outputs": _OUTPUT,
    "huggingface.tools": _INPUT,
    "huggingface.tool_calls": _OUTPUT,
    "huggingface.choices": _OUTPUT,
    "instructor.validation_errors": _OUTPUT,
    "langgraph.state.input": _INPUT,
    "langgraph.state.output": _OUTPUT,
    "langgraph.state.updates": _BOTH,
    "langgraph.state.before": _BOTH,
    "langgraph.state.after": _BOTH,
    "langgraph.state.diff": _BOTH,
    "langgraph.conditional.condition_value": _BOTH,
    "langgraph.conditional.reason": _BOTH,
    "langgraph.interrupt.reason": _BOTH,
    "langgraph.interrupt.state_snapshot": _BOTH,
    "langgraph.resume.input": _INPUT,
    "langgraph.human.feedback": _INPUT,
    "langgraph.human.metadata": _INPUT,
    "langgraph.supervisor.routing_reason": _OUTPUT,
    "minimax.tools": _INPUT,
    "minimax.tool_calls": _OUTPUT,
    "parallel.objective": _INPUT,
    "pydantic_ai.agent.instructions": _INPUT,
    "pydantic_ai.run.prompt": _INPUT,
    "pydantic_ai.run.result": _OUTPUT,
    "pydantic_ai.message.content": _BOTH,
    "pydantic_ai.message.tool_calls": _BOTH,
    "pydantic_ai.tool.args": _INPUT,
    "pydantic_ai.tool.description": _INPUT,
    "pydantic_ai.tool.result": _OUTPUT,
    "smolagents.task": _INPUT,
    "smolagents.additional_args": _INPUT,
    "strands.system_prompt": _INPUT,
    "strands.event.data": _BOTH,
}
_MESSAGE_LISTS = frozenset({"gen_ai.input.messages", "gen_ai.output.messages"})
# These names say what was called, not what was said.
_LIVEKIT_IDENTIFIERS = frozenset({"lk.pii.room_name", "lk.pii.participant_identity"})
# Names too general to mean content on every span: only on spans of the library that uses them so.
_CONTENT_OF_SCOPE = {
    "autogen": {"message": _BOTH},
    "pydantic-ai": {
        "events": _BOTH,
        "all_messages_events": _BOTH,
        "final_result": _OUTPUT,
        "tool_arguments": _INPUT,
        "tool_response": _OUTPUT,
        "model_request_parameters": _INPUT,
        # Its embedder, image generator and transcriber: the text, the prompt and what a person said.
        "inputs": _INPUT, "prompt": _INPUT, "transcript": _INPUT, "transcription_settings": _INPUT,
    },
    # The text of the memory events, when they are recorded as attributes of the span.
    "strands.telemetry": {"content": _BOTH},
    "logfire": {"request_data": _INPUT, "response_data": _OUTPUT},
    "openinference.instrumentation.openai_agents": {
        "input.audio.transcript": _INPUT, "input.audio.url": _INPUT,
        "output.audio.transcript": _OUTPUT, "output.audio.url": _OUTPUT,
    },
    "openinference.instrumentation.pipecat": {
        "message.content": _INPUT, "audio.transcript": _INPUT, "text": _INPUT, "text.chunk": _BOTH,
        "tools.definitions": _INPUT, "system_instruction": _INPUT,
    },
    "pipecat": {
        "input": _INPUT, "text": _INPUT, "system": _INPUT, "system_instruction": _INPUT,
        "context_system_instruction": _INPUT, "instructions": _INPUT, "prompt": _INPUT,
        "tools": _INPUT, "tools.definitions": _INPUT, "tool_call.function.arguments": _INPUT,
        "output": _OUTPUT, "text_output": _OUTPUT, "transcript": _BOTH,
    },
    "traceai_claude_agent_sdk": {"output": _BOTH},
    # These packages hide more under the text and message settings than the shared names say.
    "traceai_pydantic_ai": {"gen_ai.tool.description": _INPUT},
    "traceai_crewai": {
        "gen_ai.prompts": _INPUT, "gen_ai.request.parameters": _INPUT, "gen_ai.tool.call.arguments": _INPUT,
        "tool_call.function.arguments": _INPUT, "message.function_call_arguments_json": _INPUT,
        "gen_ai.tool.call.result": _OUTPUT,
    },
    "traceai": {
        "chunk_preview": _BOTH,
        "agent.description": _INPUT, "agent.instructions": _INPUT, "prompt.variables": _INPUT,
        "crew_inputs": _INPUT, "crew_agents": _INPUT, "crew_tasks": _INPUT,
        "formatted_description": _INPUT, "formatted_expected_output": _INPUT,
    },
}
# Pipecat writes the settings of a service with a prefix: ``settings.prompt``, ``session.instructions``.
_SERVICE_SETTING = re.compile(r"\A(?:settings|session)\.")
# Text of an error under a name of its own. It goes with the error details, as in the package.
_ERROR_TEXTS = frozenset({"pydantic_ai.retry.reason", "pydantic_ai.validation.error", "adk.fn.exc_repr"})
_LONGEST_NAME = max(map(len, _CONTENT))
# ``smolagents.managed_agents.0.description``
_MANAGED_AGENT = re.compile(
    r"smolagents\.managed_agents\.\d+\.(?:description|additional_prompting|managed_agent_prompt)\Z"
)
# Only traceAI writes a message in parts under these names, also onto spans of other libraries.
_MESSAGE_PART = re.compile(r"gen_ai\.(?:input|output)\.messages\.\d+\.message\.")
# A span with what the user said as text: its output is the user's input.
_USER_TRANSCRIPTS = {"livekit-agents": ("lk.pii.user_transcript", "lk.user_transcript"), "pipecat": ("transcript",)}
_OUTPUT_NAMES = ("output.", "gen_ai.output.messages", "llm.output_messages")
# A message as an event: what it says is in the attributes, under names that differ by library.
# An earlier answer of the model and a tool's result are input again on the next call.
_MESSAGE_EVENTS = {
    "gen_ai.system.message": _INPUT,
    "gen_ai.user.message": _INPUT,
    "gen_ai.assistant.message": _BOTH,
    "gen_ai.tool.message": _BOTH,
    "gen_ai.choice": _OUTPUT,
    "gen_ai.content.prompt": _INPUT,
    "gen_ai.content.completion": _OUTPUT,
}
# What the memory of Strands Agents is asked, given and finds. On its spans only: the names are general.
_MEMORY_EVENTS = {"memory.query": _INPUT, "memory.content": _INPUT, "memory.results": _OUTPUT}
_MESSAGE_METADATA = frozenset({
    "gen_ai.system", "gen_ai.provider.name", "gen_ai.operation.name", "event.name",
    "role", "id", "index", "finish_reason",
})
# ``gen_ai.prompt.0.content`` is a message; ``gen_ai.prompt.name`` names a stored prompt.
_NUMBERED_PROMPT = re.compile(r"gen_ai\.prompt(\.\d+(\..*)?)?\Z")
# A quote in JSON, in JSON inside a JSON text, or in the text of a Python object. The expressions
# begin with the quote itself: a search that begins with a repetition is not linear.
_Q = r"""\\*['"]"""
_IMAGE_PART = re.compile(
    r"data:image/|\b(?:image_url|input_image|image_content)\b|\bImageUrl\("
    # {"type": "image"}, {"modality": "image"} of the GenAI conventions, {"kind": "image-url"} of Pydantic AI
    rf"|['\"](?:(?:type|modality|kind){_Q}\s*:\s*{_Q}image|image{_Q}\s*:\s*\{{|image/[a-z+.-])",
    re.IGNORECASE,
)
# ``llm.input_messages.0.message.contents.1.message_content.image.image.url`` of OpenInference
_IMAGE_NAME = re.compile(r"\.image(?:_url)?(?:\.|\Z)")
_JSON_NAME = re.compile(rf"['\"]([\w.-]+){_Q}\s*:")

# Their exporters write input.value from a text or a message list, so an image in it can be seen.
_READABLE_INPUT = ("livekit-agents", "pipecat", "semantic_kernel")

# Who wrote a span. The shared names of ``TraceConfig.mask`` hold for all of them.
_FOREIGN = 0  # another library or the application: the names above hold as well
_WEAKER = 1  # traceAI, without these settings: it gets what ``FITracer`` would have written with them
_OWN = 2  # traceAI, with settings at least as strict: nothing is left to do but the shared names

# An address, because the image limit of ``mask`` changes every other value of an image attribute.
_KEPT = "https://kept"
_MAX_DECISIONS = 4096
_SETTINGS = "_fi_export_settings"
_WRITTEN_WITH_SETTINGS = "_fi_written_with_settings"
_TRACEAI_SCOPES = ("traceai", "fi_instrumentation")
# The settings that hide at least what the first one hides.
_COVERED_BY = {
    "hide_inputs": (), "hide_outputs": (), "hide_input_images": ("hide_inputs",),
    "hide_input_messages": ("hide_inputs",), "hide_output_messages": ("hide_outputs",),
    "hide_input_text": ("hide_inputs", "hide_input_messages"),
    "hide_output_text": ("hide_outputs", "hide_output_messages"),
    "hide_embedding_vectors": (), "hide_llm_invocation_parameters": (), "hide_error_details": (),
}


@lru_cache(maxsize=256)
def _names_on_scope(scope: str) -> Dict[str, int]:
    return {
        key: side for library, names in _CONTENT_OF_SCOPE.items() if scope.startswith(library)
        for key, side in names.items()
    }


def _side_on_scope(scope: str, key: str) -> int:
    """The side of a name that means content only on spans of the library that uses it so."""
    if scope.startswith("pipecat"):
        key = _SERVICE_SETTING.sub("", key)
    return _names_on_scope(scope).get(key, 0)


@lru_cache(maxsize=4096)
def _content_side(scope: str, key: str) -> int:
    """Which side ``key`` is content of on a span of ``scope``; 0 when it is not known as content."""
    side = _side_on_scope(scope, key)
    if side:
        return side
    if _NUMBERED_PROMPT.match(key):
        return _INPUT
    if key.startswith("lk.pii."):
        if key in _LIVEKIT_IDENTIFIERS:
            return 0
        return _CONTENT.get("lk." + key[len("lk.pii."):], _BOTH)
    if _MANAGED_AGENT.match(key):
        return _INPUT
    # Of a longer name only the beginning can be listed.
    name = key if len(key) <= _LONGEST_NAME else key[:_LONGEST_NAME + 1].rpartition(".")[0]
    while name:
        if name in _CONTENT:
            return _CONTENT[name]
        name = name.rpartition(".")[0]
    return 0


@lru_cache(maxsize=4096)
def _is_masked(key: str) -> bool:
    """Whether ``TraceConfig.mask`` knows ``key`` as content. Then it decides which setting hides it."""
    return TraceConfig(hide_inputs=True, hide_outputs=True).mask(key, _KEPT) != _KEPT


def _has_image(text: str) -> bool:
    """Whether an image is in ``text``. Most texts do not even have the word."""
    return "image" in text.lower() and _IMAGE_PART.search(text) is not None


def _is_user_speech(scope: str, attributes: Mapping[str, Any]) -> bool:
    """Whether a span is the speech-to-text of the user. Some exporters show its text as the output."""
    for library, names in _USER_TRANSCRIPTS.items():
        if scope.startswith(library):
            # A realtime model writes its own words under the same name, and says so.
            return attributes.get("transcript.is_input") is not False and any(name in attributes for name in names)
    return False


class ContentSettings:
    """What one ``TraceConfig`` means for spans that ``FITracer`` did not write with it."""

    def __init__(self, config: TraceConfig) -> None:
        self.config = config
        inputs = self._on("hide_inputs") or self._on("hide_input_messages") or self._on("hide_input_text")
        outputs = self._on("hide_outputs") or self._on("hide_output_messages") or self._on("hide_output_text")
        self._hidden = (_INPUT if inputs else 0) | (_OUTPUT if outputs else 0)
        self._errors = error_details_are_hidden(config)
        self._decisions: Dict[Any, Any] = {}
        self.hides = bool(
            self._hidden or self._errors or self._on("hide_input_images")
            or self._on("hide_embedding_vectors") or self._on("hide_llm_invocation_parameters")
        )

    def _on(self, name: str) -> bool:
        """Whether a setting is on. An application's own settings may have only ``mask`` and what a span asks for."""
        return bool(getattr(self.config, name, False))

    def writer(self, span: ReadableSpan) -> int:
        """Who wrote ``span``, seen from these settings."""
        written_with = getattr(span.context, _WRITTEN_WITH_SETTINGS, None)
        if written_with is None:
            scope = getattr(span.instrumentation_scope, "name", None) or ""
            return _WEAKER if scope.startswith(_TRACEAI_SCOPES) else _FOREIGN
        for name, covered_by in _COVERED_BY.items():
            if self._on(name) and not any(
                getattr(written_with, other, False) for other in (name, *covered_by)
            ):
                return _WEAKER
        return _OWN

    def attributes(self, scope: str, attributes: Mapping[str, Any], writer: int = _FOREIGN) -> Dict[str, Any]:
        """The attributes that may leave. A value that cannot be checked is left out."""
        kept = {}
        heard = writer != _OWN and self._hidden & _INPUT and _is_user_speech(scope, attributes)
        for key, value in attributes.items():
            try:
                if heard and key.startswith(_OUTPUT_NAMES):
                    shown = self._decision(scope, key.replace("output", "input", 1), writer)
                    value = value if shown == _KEPT else shown
                value = value if value is None else self._value(scope, key, value, writer)
                if key == SpanAttributes.METADATA and writer != _OWN and isinstance(value, str):
                    value = self._metadata(scope, value, writer, heard)
            except Exception as error:
                logger.debug("An attribute was left out: %s", type(error).__name__)
                continue
            if value is not None:
                kept[key] = value
        return kept

    def _metadata(self, scope: str, text: str, writer: int, heard: bool) -> str:
        """Exporters copy attributes into the metadata object; a copy goes when its attribute does."""
        try:
            metadata = json.loads(text)
        except ValueError:
            # A limit of the provider may have cut it. Then it is text, and goes with a name of content.
            names = set(_JSON_NAME.findall(text)) if text.lstrip().startswith("{") else ()
            hidden = any(
                self._decision(scope, name, writer) != _KEPT or (heard and name.startswith(_OUTPUT_NAMES))
                for name in names
            )
            return REDACTED_VALUE if hidden else text
        if not isinstance(metadata, dict):
            return text
        kept = {key: value for key, value in metadata.items()
                if self._value(scope, key, value, writer) == value
                and not (heard and key.startswith(_OUTPUT_NAMES))}
        settings = kept.get("settings")
        if isinstance(settings, dict):
            kept["settings"] = {key: value for key, value in settings.items()
                                if self._value(scope, f"settings.{key}", value, writer) == value}
        return text if kept == metadata else json.dumps(kept)

    def _value(self, scope: str, key: str, value: Any, writer: int) -> Any:
        shown = self._decision(scope, key, writer)
        if shown != _KEPT:
            return shown
        if key == SpanAttributes.GEN_AI_REQUEST_PARAMETERS and writer != _OWN and (
            self._on("hide_input_text") or self._on("hide_input_messages")
        ):
            value = without_prompts(value, REDACTED_VALUE)
        if (
            writer != _OWN and self._on("hide_input_images") and isinstance(value, str)
            and (key == "input.value" or _content_side(scope, key) & _INPUT) and _has_image(value)
        ):
            value = self.config.mask(key, value)
            return REDACTED_VALUE if _has_image(str(value)) else value
        return value

    def _listed(self, scope: str, key: str, writer: int) -> bool:
        """Whether ``key`` goes because of the names above, not because of ``TraceConfig.mask``."""
        if writer == _OWN or not _content_side(scope, key) & self._hidden:
            return False
        # mask knows the parts of a message that traceAI writes and hides the text in them only.
        # The whole list in one text cannot be divided.
        if _MESSAGE_PART.match(key):
            return False
        if writer == _FOREIGN or key in _MESSAGE_LISTS or _side_on_scope(scope, key):
            return True
        return not _is_masked(key)

    def _decision(self, scope: str, key: str, writer: int) -> Any:
        """``_KEPT``, or what takes the place of every value of ``key``: a marker or nothing."""
        known = self._decisions.get((scope, key, writer), self)
        if known is not self:
            return known
        if self._listed(scope, key, writer):
            # As FITracer does: message lists are not recorded, other values are marked as hidden.
            # The flattened parts of a list go with it.
            whole = (
                key in _CONTENT or "." not in key or key == "gen_ai.prompt" or key.startswith("lk.")
                or _side_on_scope(scope, key)
            )
            listed = key.endswith((".messages", ".transcript")) and not key.startswith("lk.")
            shown = REDACTED_VALUE if whole and not listed else None
        elif self._errors and writer != _OWN and key in _ERROR_TEXTS:
            shown = None
        elif (
            self._on("hide_input_images") and writer != _OWN
            and _content_side(scope, key) & _INPUT and _IMAGE_NAME.search(key)
        ):
            shown = None
        elif self._on("hide_embedding_vectors") and writer != _OWN and (
            key == SpanAttributes.EMBEDDING_EMBEDDINGS or (key == "embeddings" and scope.startswith("pydantic-ai"))
        ):
            shown = REDACTED_VALUE  # The provider's whole answer; the shared names cover its parts.
        elif (
            self._on("hide_outputs") and writer == _WEAKER and scope.startswith("traceai_openai")
            and (key == SpanAttributes.EMBEDDING_EMBEDDINGS or key.endswith(".embedding.vector"))
        ):
            shown = None  # As the package does with its own settings.
        elif self._on("hide_llm_invocation_parameters") and key == "llm.invocation_parameters":
            shown = None
        elif key == "input.value" and not self._hidden & _INPUT and scope.startswith(_READABLE_INPUT):
            # The image setting removes images, and this value only when it has one.
            shown = _KEPT
        else:
            # The names every traceAI span is masked by. The name alone decides if a value stays.
            # Of the request parameters the prompts go and the others stay, see _value.
            probe = "{}" if key == SpanAttributes.GEN_AI_REQUEST_PARAMETERS else _KEPT
            shown = self.config.mask(key, probe)
            shown = _KEPT if shown == probe else shown
        if len(self._decisions) >= _MAX_DECISIONS:
            self._decisions.clear()
        self._decisions[(scope, key, writer)] = shown
        return shown

    def event(self, scope: str, event: Event, writer: int = _FOREIGN) -> Event:
        attributes = event.attributes or {}
        side = _MESSAGE_EVENTS.get(event.name, 0)
        if scope.startswith("strands.telemetry"):
            side = side or _MEMORY_EVENTS.get(event.name, 0)
            # An event says whose text its ``content`` is; the rule for the attribute of a span is not for it.
            scope = ""
        if writer != _OWN and side & self._hidden:
            attributes = {k: v for k, v in attributes.items() if k in _MESSAGE_METADATA}
        return _with_attributes(event, self.attributes(scope, attributes, writer))

    def span(self, span: ReadableSpan) -> ReadableSpan:
        scope, writer = getattr(span.instrumentation_scope, "name", None) or "", self.writer(span)
        result = _with_attributes(span, self.attributes(scope, span.attributes or {}, writer))
        result._events = _like(span._events, [self.event(scope, event, writer) for event in span.events])
        result._links = _like(
            span._links,
            [_with_attributes(link, self.attributes(scope, link.attributes or {}, writer)) for link in span.links],
        )
        description = span.status.description
        if self._errors and description is not None and description not in _error_types(span):
            result._status = Status(span.status.status_code)
        return result


def _error_types(span: ReadableSpan) -> Set[str]:
    """The names of the errors on ``span``; some libraries use one as the status description."""
    names = {(span.attributes or {}).get("error.type")}
    names.update((event.attributes or {}).get("exception.type") for event in span.events)
    types = {name for name in names if isinstance(name, str)}
    return types | {name.rpartition(".")[2] for name in types}


def _like(original: Any, items: List[Any]) -> Any:
    """``items`` in the kind of list the SDK uses, with its count of dropped entries."""
    dropped = getattr(original, "dropped", 0)
    if not dropped:
        return items
    bounded = BoundedList(max(len(items), 1))
    bounded.extend(items)
    bounded.dropped = dropped
    return bounded


def _with_attributes(source: Any, attributes: Dict[str, Any]) -> Any:
    """A shallow copy of a span, an event or a link with other attributes."""
    result = copy.copy(source)
    dropped = getattr(source._attributes, "dropped", 0)
    result._attributes = attributes
    if dropped:
        result._attributes = BoundedAttributes(attributes=attributes, immutable=False)
        result._attributes.dropped = dropped
    return result


@dataclass(frozen=True)
class _Bound:
    settings: ContentSettings
    # Given to register() in code: it holds for every span of the provider.
    for_all: bool


def bind_settings(resource: Any, config: TraceConfig, given: bool) -> None:
    """Remember the settings of the provider that ``resource`` belongs to.

    Integrations exchange or wrap the provider's exporter, but every span of the provider keeps
    this resource, so any Future AGI exporter finds the settings from the span.
    """
    if isinstance(config, TraceConfig) or callable(getattr(config, "mask", None)):
        setattr(resource, _SETTINGS, _Bound(ContentSettings(config), given))


def _carry(name: str, source: Any, target: Any) -> None:
    value = getattr(source, name, None)
    # The SDK has one empty resource for everybody.
    shared = target is None or target is Resource.get_empty()
    if value is not None and not shared and getattr(target, name, None) is not value:
        object.__setattr__(target, name, value)


def carry_settings(source: ReadableSpan, copied: ReadableSpan) -> None:
    """Keep what this module notes on a span for a copy with another resource or context."""
    _carry(_SETTINGS, source.resource, copied.resource)
    _carry(_WRITTEN_WITH_SETTINGS, source.context, copied.context)


def carry_bound_settings(source: Any, target: Any) -> None:
    """Keep the settings of a provider when another resource takes the place of its own."""
    _carry(_SETTINGS, source, target)


def written_with_settings(span: Span, config: TraceConfig) -> None:
    """Note that ``FITracer`` applied ``config`` to ``span``.

    The note is on the span's context, the one object that a finished span shares with it.
    """
    try:
        if span.is_recording():
            object.__setattr__(span.get_span_context(), _WRITTEN_WITH_SETTINGS, config)
    except Exception as error:
        logger.debug("A span could not be marked: %s", type(error).__name__)


def _without_content(span: ReadableSpan) -> ReadableSpan:
    result = copy.copy(span)
    result._attributes, result._events, result._links = {}, [], []
    result._status = Status(span.status.status_code)
    return result


def _replaces_more(config: Any, span: ReadableSpan) -> bool:
    """Whether ``config``, given to ``register()``, replaces values that traceAI wrote on ``span`` with weaker settings.

    That is personal data, keys and images over the limit. Values on spans of other libraries stay.
    """
    written_with = getattr(span.context, _WRITTEN_WITH_SETTINGS, None)
    if written_with is None and not (getattr(span.instrumentation_scope, "name", None) or "").startswith(_TRACEAI_SCOPES):
        return False
    if getattr(config, "pii_redaction", False) and not getattr(written_with, "pii_redaction", False):
        return True
    # On by default, so they count only when the code named them.
    named = given_settings(config)
    if "secret_redaction" in named and config.secret_redaction and not getattr(written_with, "secret_redaction", False):
        return True
    limit = getattr(written_with, "base64_image_max_length", None)
    return "base64_image_max_length" in named and (limit is None or config.base64_image_max_length < limit)


def _with_replaced_values(span: ReadableSpan, config: Any) -> ReadableSpan:
    def masked(attributes: Any) -> Dict[str, Any]:
        values = ((key, config.mask(key, value)) for key, value in (attributes or {}).items())
        return {key: value for key, value in values if value is not None}

    result = _with_attributes(span, masked(span.attributes))
    result._events = _like(span._events, [_with_attributes(event, masked(event.attributes)) for event in span.events])
    result._links = _like(span._links, [_with_attributes(link, masked(link.attributes)) for link in span.links])
    if span.status.description is not None:
        result._status = Status(span.status.status_code, redacted_value(config, span.status.description))
    return result


def apply_settings(spans: Iterable[ReadableSpan]) -> Sequence[ReadableSpan]:
    """The spans as they may leave through a Future AGI exporter."""
    result, changed = [], False
    environment: Optional[_Bound] = None
    for span in spans:
        bound = getattr(getattr(span, "resource", None), _SETTINGS, None)
        if not isinstance(bound, _Bound):
            # A provider that register() did not make: the settings of the environment.
            if environment is None:
                environment = _Bound(ContentSettings(TraceConfig()), False)
            bound = environment
        if bound.settings.hides and (
            bound.for_all or getattr(span.context, _WRITTEN_WITH_SETTINGS, None) is None
        ):
            changed = True
            try:
                span = bound.settings.span(span)
            except Exception as error:
                logger.debug("A span was sent without its content: %s", type(error).__name__)
                span = _without_content(span)
        if bound.for_all and _replaces_more(bound.settings.config, span):
            changed = True
            try:
                span = _with_replaced_values(span, bound.settings.config)
            except Exception as error:
                logger.debug("A span was sent without its content: %s", type(error).__name__)
                span = _without_content(span)
        result.append(span)
    return result if changed or not isinstance(spans, (list, tuple)) else spans


def is_covered(name: str, config: Any) -> bool:
    """Whether ``config`` hides what the setting ``name`` hides."""
    return any(getattr(config, setting, False) for setting in (name, *_COVERED_BY.get(name, ())))


def settings_of(provider: Any) -> Any:
    """The settings that code gave to ``register()`` for ``provider``, or None."""
    bound = getattr(getattr(provider, "resource", None), _SETTINGS, None)
    return bound.settings.config if isinstance(bound, _Bound) and bound.for_all else None


def lacks(settings: Any, wanted: Any) -> bool:
    """Whether ``wanted`` hides something that ``settings`` (None: those of the environment) lets through."""
    settings = TraceConfig() if settings is None else settings
    try:
        return stricter(settings, wanted) is not settings
    except Exception:  # settings of an application's own class can fail in their own way
        return True
