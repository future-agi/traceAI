"""The hide settings for spans that a library writes with the OpenTelemetry API itself.

``FITracer`` applies ``TraceConfig`` while a span is written. AutoGen, Pydantic AI, Google ADK,
Semantic Kernel and others write their own spans to the tracer provider directly, so the exporters
apply the settings to those spans, on a copy. Other processors and exporters of the application
keep the original.

Only what a hide setting covers is changed. With no hide setting on, spans are passed on as they are.
"""

import copy
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

from opentelemetry.attributes import BoundedAttributes
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.util import BoundedList
from opentelemetry.trace import Span, Status

from .config import REDACTED_VALUE, TraceConfig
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
    "llm.invocation_parameters": _INPUT,
    "input.documents": _INPUT,
    "output.documents": _OUTPUT,
    "output.images": _OUTPUT,
    "embedding.text": _INPUT,
    # Traceloop
    "traceloop.entity.input": _INPUT,
    "traceloop.entity.output": _OUTPUT,
    "traceloop.prompt.template_variables": _INPUT,
    "llm.request.functions": _INPUT,
    # Google ADK
    "gcp.vertex.agent.llm_request": _INPUT,
    "gcp.vertex.agent.llm_response": _OUTPUT,
    "gcp.vertex.agent.tool_call_args": _INPUT,
    "gcp.vertex.agent.tool_response": _OUTPUT,
    "gcp.vertex.agent.data": _INPUT,
    # Pydantic AI
    "pydantic_ai.all_messages": _BOTH,
    "pydantic_ai.instructions": _INPUT,
    "pydantic_ai.variable_instructions": _INPUT,
    "pydantic_ai.output.retry.cause": _BOTH,
    "pydantic_ai.tool.retry.cause": _BOTH,
    # Anthropic SDK: the tool result that is sent to the model
    "anthropic.tool_result.content": _BOTH,
    # Haystack
    "haystack.pipeline.input_data": _INPUT,
    "haystack.pipeline.output_data": _OUTPUT,
    "haystack.component.input": _INPUT,
    "haystack.component.output": _OUTPUT,
    "haystack.agent.input": _INPUT,
    "haystack.agent.output": _OUTPUT,
    "haystack.agent.step.llm.input": _INPUT,
    "haystack.agent.step.llm.output": _OUTPUT,
    "haystack.agent.step.tool.input": _INPUT,
    "haystack.agent.step.tool.output": _OUTPUT,
    "haystack.agent.step.tool.result": _OUTPUT,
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
}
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
    },
    "logfire": {"request_data": _INPUT, "response_data": _OUTPUT},
    "pipecat": {
        "input": _INPUT, "text": _INPUT, "system": _INPUT, "system_instruction": _INPUT,
        "instructions": _INPUT, "tool.arguments": _INPUT, "output": _OUTPUT,
        "text_output": _OUTPUT, "tool.result": _OUTPUT, "transcript": _BOTH,
    },
}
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
_MESSAGE_METADATA = frozenset({
    "gen_ai.system", "gen_ai.provider.name", "gen_ai.operation.name", "event.name",
    "role", "id", "index", "finish_reason",
})
# ``gen_ai.prompt.0.content`` is a message; ``gen_ai.prompt.name`` names a stored prompt.
_NUMBERED_PROMPT = re.compile(r"gen_ai\.prompt(\.\d+(\..*)?)?\Z")
_IMAGE_PART = re.compile(
    r"data:image/|\b(?:image_url|input_image|image_content)\b"
    r"""|['"\\]type\\?['"]\s*:\s*\\?['"]image|['"\\]image/[a-z+.-]+""",
    re.IGNORECASE,
)

# Their exporters write input.value from a text or a message list, so an image in it can be seen.
_READABLE_INPUT = ("livekit-agents", "pipecat")

_KEPT = "kept"
_MAX_DECISIONS = 4096
_SETTINGS = "_fi_export_settings"
_WRITTEN_WITH_SETTINGS = "_fi_written_with_settings"


@lru_cache(maxsize=4096)
def _content_side(scope: str, key: str) -> int:
    """Which side ``key`` is content of on a span of ``scope``; 0 when it is not known as content."""
    for library, names in _CONTENT_OF_SCOPE.items():
        if key in names and scope.startswith(library):
            return names[key]
    if _NUMBERED_PROMPT.match(key):
        return _INPUT
    if key.startswith("lk.pii."):
        if key in _LIVEKIT_IDENTIFIERS:
            return 0
        return _CONTENT.get("lk." + key[len("lk.pii."):], _BOTH)
    name = key
    while name:
        if name in _CONTENT:
            return _CONTENT[name]
        name = name.rpartition(".")[0]
    return 0


class ContentSettings:
    """What one ``TraceConfig`` means for spans that were not written through ``FITracer``."""

    def __init__(self, config: TraceConfig) -> None:
        self.config = config
        inputs = config.hide_inputs or config.hide_input_messages or config.hide_input_text
        outputs = config.hide_outputs or config.hide_output_messages or config.hide_output_text
        self._hidden = (_INPUT if inputs else 0) | (_OUTPUT if outputs else 0)
        self._errors = bool(config.hide_error_details)
        self._decisions: Dict[Any, Any] = {}
        self.hides = bool(
            self._hidden or self._errors or config.hide_input_images
            or config.hide_embedding_vectors or config.hide_llm_invocation_parameters
        )

    def attributes(self, scope: str, attributes: Mapping[str, Any]) -> Dict[str, Any]:
        """The attributes that may leave. A value that cannot be checked is left out."""
        kept = {}
        for key, value in attributes.items():
            try:
                value = self._value(scope, key, value)
            except Exception as error:
                logger.debug("An attribute was left out: %s", type(error).__name__)
                continue
            if value is not None:
                kept[key] = value
        return kept

    def _value(self, scope: str, key: str, value: Any) -> Any:
        shown = self._decision(scope, key)
        if shown != _KEPT:
            return shown
        if (
            self.config.hide_input_images and isinstance(value, str)
            and (key == "input.value" or _content_side(scope, key) & _INPUT) and _IMAGE_PART.search(value)
        ):
            value = self.config.mask(key, value)
            return REDACTED_VALUE if _IMAGE_PART.search(str(value)) else value
        return value

    def _decision(self, scope: str, key: str) -> Any:
        """``_KEPT``, or what takes the place of every value of ``key``: a marker or nothing."""
        known = self._decisions.get((scope, key), self)
        if known is not self:
            return known
        if _content_side(scope, key) & self._hidden:
            # As FITracer does: message lists are not recorded, other values are marked as hidden.
            # The flattened parts of a list go with it.
            whole = key in _CONTENT or "." not in key or key == "gen_ai.prompt" or key.startswith("lk.")
            shown = REDACTED_VALUE if whole and not key.endswith(".messages") else None
        elif self.config.hide_llm_invocation_parameters and key == "llm.invocation_parameters":
            shown = None
        elif key == "input.value" and not self._hidden & _INPUT and scope.startswith(_READABLE_INPUT):
            # The image setting removes images, and this value only when it has one.
            shown = _KEPT
        else:
            # The names every traceAI span is masked by. The name alone decides if a value stays.
            shown = self.config.mask(key, _KEPT)
        if len(self._decisions) >= _MAX_DECISIONS:
            self._decisions.clear()
        self._decisions[(scope, key)] = shown
        return shown

    def event(self, scope: str, event: Event) -> Event:
        attributes = event.attributes or {}
        if _MESSAGE_EVENTS.get(event.name, 0) & self._hidden:
            attributes = {k: v for k, v in attributes.items() if k in _MESSAGE_METADATA}
        return _with_attributes(event, self.attributes(scope, attributes))

    def span(self, span: ReadableSpan) -> ReadableSpan:
        scope = getattr(span.instrumentation_scope, "name", None) or ""
        result = _with_attributes(span, self.attributes(scope, span.attributes or {}))
        result._events = _like(span._events, [self.event(scope, event) for event in span.events])
        result._links = _like(
            span._links,
            [_with_attributes(link, self.attributes(scope, link.attributes or {})) for link in span.links],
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
    if isinstance(config, TraceConfig):
        setattr(resource, _SETTINGS, _Bound(ContentSettings(config), given))


def written_with_settings(span: Span) -> None:
    """Note that ``FITracer`` applied its own ``TraceConfig`` to ``span``.

    The note is on the span's context, the one object that a finished span shares with it.
    """
    try:
        if span.is_recording():
            object.__setattr__(span.get_span_context(), _WRITTEN_WITH_SETTINGS, True)
    except Exception as error:
        logger.debug("A span could not be marked: %s", type(error).__name__)


def _without_content(span: ReadableSpan) -> ReadableSpan:
    result = copy.copy(span)
    result._attributes, result._events, result._links = {}, [], []
    result._status = Status(span.status.status_code)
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
            bound.for_all or not getattr(span.context, _WRITTEN_WITH_SETTINGS, False)
        ):
            changed = True
            try:
                span = bound.settings.span(span)
            except Exception as error:
                logger.debug("A span was sent without its content: %s", type(error).__name__)
                span = _without_content(span)
        result.append(span)
    return result if changed or not isinstance(spans, (list, tuple)) else spans
