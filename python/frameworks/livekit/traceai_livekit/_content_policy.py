"""Apply the Future AGI content settings to LiveKit's own spans.

LiveKit writes spans with the plain OpenTelemetry API, so ``FITracer`` never masks
them. The exporter does it on its own copy, before the native attributes are mapped:
a value that is withheld here has no alias in ``input.value`` or ``metadata``.
"""

from typing import Any, Callable, Dict

from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.trace import Status

from ._recording_boundary import _copy_span

_PII_PREFIX = "lk.pii."


def _native(*names: str) -> frozenset:
    """Attribute names since LiveKit 1.7 (``lk.pii.``) and before it (``lk.``)."""
    return frozenset(prefix + name for name in names for prefix in (_PII_PREFIX, "lk."))


_IMAGE_CARRIERS = _native("chat_ctx") | {"gen_ai.input.messages"}
_INPUT = _native(
    "user_input", "instructions", "chat_ctx", "function_tool.arguments", "input_text",
    "user_transcript", "amd.transcript", "rpc.payload", "sip.phoneNumber",
) | {
    "gen_ai.input.messages", "gen_ai.system_instructions", "gen_ai.tool.call.arguments",
    "gen_ai.retrieval.query.text", "gen_ai.memory.query.text",
}
# A user turn's transcript is the model input and the speech-to-text output.
_OUTPUT = _native(
    "response.text", "response.function_calls", "function_tool.output", "rpc.response",
    "user_transcript", "amd.transcript",
) | {
    "gen_ai.output.messages", "gen_ai.tool.call.result", "gen_ai.retrieval.documents",
    "gen_ai.memory.records", "gen_ai.evaluation.explanation",
}
_ERRORS = _native("error", "errors")
# These name the call, not what was said.
_IDENTIFIERS = _native("room_name", "participant_identity")


class ContentPolicy:
    def __init__(self, config: TraceConfig) -> None:
        self._config = config
        self._hide_input = (
            config.hide_inputs or config.hide_input_messages or config.hide_input_text
        )
        self._hide_output = (
            config.hide_outputs or config.hide_output_messages or config.hide_output_text
        )
        self.hides_content = bool(
            self._hide_input or self._hide_output or config.hide_input_images
            or config.hide_error_details
        )

    def _withholds(self, key: str) -> bool:
        if key in _IDENTIFIERS:
            return False
        if key in _ERRORS:
            return self._config.hide_error_details
        if key in _IMAGE_CARRIERS and self._config.hide_input_images:
            return True
        if key in _INPUT or key in _OUTPUT:
            return (self._hide_input and key in _INPUT) or (self._hide_output and key in _OUTPUT)
        # LiveKit marks content it adds later the same way; its side is not known here.
        return key.startswith(_PII_PREFIX) and (self._hide_input or self._hide_output)

    def convert(
        self, attributes: Dict[str, Any], mapping: Callable[[Dict[str, Any]], Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Map the attributes that may be exported and mask the result."""
        kept = {key: value for key, value in attributes.items() if not self._withholds(key)}
        mapped = mapping(kept)
        if len(kept) != len(attributes):
            # The span kind is read from which attributes exist, not from their content.
            kind = mapping(attributes).get(SpanAttributes.GEN_AI_SPAN_KIND)
            if kind is not None:
                mapped[SpanAttributes.GEN_AI_SPAN_KIND] = kind
        return self._mask(mapped)

    def _mask(self, attributes: Dict[str, Any]) -> Dict[str, Any]:
        masked = ((key, self._config.mask(key, value)) for key, value in attributes.items())
        return {key: value for key, value in masked if value is not None}

    def _event(self, event: Event) -> Event:
        attributes = dict(event.attributes or {})
        # LiveKit before 1.7 wrote each message as an event named after its role.
        hidden = (event.name == "gen_ai.choice" and self._hide_output) or (
            event.name in ("gen_ai.system.message", "gen_ai.user.message",
                           "gen_ai.assistant.message", "gen_ai.tool.message")
            and self._hide_input
        )
        kept = {} if hidden else {k: v for k, v in attributes.items() if not self._withholds(k)}
        kept = self._mask(kept)
        return event if kept == attributes else Event(event.name, kept, timestamp=event.timestamp)

    def withhold_events_and_status(self, span: ReadableSpan) -> ReadableSpan:
        events = [self._event(event) for event in span.events]
        status = span.status
        if self._config.hide_error_details and status.description:
            status = Status(status.status_code)
        if status is span.status and events == list(span.events):
            return span
        return _copy_span(span, events=events, status=status)
