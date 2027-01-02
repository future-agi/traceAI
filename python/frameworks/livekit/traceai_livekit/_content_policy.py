"""Apply the Future AGI content settings to LiveKit's own spans.

LiveKit writes spans with the plain OpenTelemetry API, so ``FITracer`` never masks
them. The exporter does it on its own copy, before the native attributes are mapped:
a value that is withheld here has no alias in ``input.value`` or ``metadata``.
"""

import json
import re
from dataclasses import replace
from typing import Any, Callable, Dict, Iterable, Tuple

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
_IMAGE_TYPES = {"image", "image_content", "image_url", "input_image"}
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
_JSON_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')


def _is_image(part: Any) -> bool:
    if not isinstance(part, dict):
        return False
    mime = part.get("mime_type")
    return (
        part.get("modality") == "image"
        or part.get("type") in _IMAGE_TYPES
        or (isinstance(mime, str) and mime.startswith("image/"))
    )


def _drop_images(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _drop_images(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_drop_images(item) for item in node if not _is_image(item)]
    return node


def _without_images(value: Any) -> Any:
    """The message list without its image parts, or None when it cannot be read."""
    try:
        messages = json.loads(value)
        kept = _drop_images(messages)
        return value if kept == messages else json.dumps(kept, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        return None


def _keeping_text(config: TraceConfig) -> TraceConfig:
    """``config`` for attributes whose image parts are already gone.

    The shared image setting also drops the whole ``input.value``, because an opaque
    value could hold an image. Here it was built from text only.
    """
    try:
        return replace(config, hide_input_images=False) if config.hide_input_images else config
    except Exception:  # noqa: BLE001 - a config that cannot be copied applies as it is
        return config


def _is_measurement(key: Any) -> bool:
    """Whether LiveKit writes ``key`` itself, with measurements and identifiers as its value."""
    return (
        isinstance(key, str) and key.startswith("lk.") and not key.startswith(_PII_PREFIX)
        and key not in _INPUT and key not in _OUTPUT and key not in _ERRORS and key not in _IDENTIFIERS
    )


def _redact_strings(text: str, redact: Callable[[str], str]) -> str:
    """Redact ``text``; when it is JSON, only the strings in it.

    A time in seconds has the digits of a phone number or a card. Everything that is not
    a string stays as LiveKit wrote it, so the value can still be read.
    """
    if not text.lstrip().startswith(("{", "[")):
        return redact(text)
    try:
        json.loads(text)
    except ValueError:
        return redact(text)

    def string(match: "re.Match[str]") -> str:
        value = json.loads(match.group())
        redacted = _redact_strings(value, redact)
        return match.group() if redacted == value else json.dumps(redacted)

    return _JSON_STRING.sub(string, text)


def _redact_metadata(text: str, redact: Callable[[str], str]) -> str:
    """Redact the metadata object. The values that LiveKit measured keep their numbers."""
    try:
        metadata = json.loads(text)
    except ValueError:
        return redact(text)
    if not isinstance(metadata, dict) or not any(map(_is_measurement, metadata)):
        return redact(text)
    result = {}
    for key, value in metadata.items():
        if _is_measurement(key):
            if isinstance(value, str):
                value = _redact_strings(value, redact)
            elif isinstance(value, (dict, list)):
                value = json.loads(_redact_strings(json.dumps(value), redact))
        elif isinstance(value, str):
            value = redact(value)
        else:
            encoded = json.dumps(value)
            redacted = redact(encoded)
            if redacted != encoded:
                try:
                    value = json.loads(redacted)
                except ValueError:
                    value = redacted
        result[key if _is_measurement(key) else redact(key)] = value
    return text if result == metadata else json.dumps(result)


class LiveKitSettings:
    """``config`` as it applies to a span that LiveKit wrote and the exporter has mapped.

    The image setting keeps text, because the image parts are gone by then. The PII setting
    redacts text and leaves LiveKit's own measurements readable. Everything else is ``config``.
    """

    def __init__(self, config: TraceConfig) -> None:
        self._config = _keeping_text(config)
        self._without_pii = None
        if getattr(config, "pii_redaction", False):
            try:
                self._without_pii = replace(self._config, pii_redaction=False)
            except Exception:  # noqa: BLE001 - a config that cannot be copied applies as it is
                pass

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name == "_config":
            raise AttributeError(name)
        return getattr(self._config, name)

    def mask(self, key: str, value: Any) -> Any:
        metadata = key == SpanAttributes.METADATA
        if self._without_pii is not None and isinstance(value, str) and (metadata or _is_measurement(key)):
            try:
                shown = self._without_pii.mask(key, value)
                if not isinstance(shown, str):
                    return shown
                return (_redact_metadata if metadata else _redact_strings)(shown, self._config.redact_value)
            except RecursionError:
                pass
        return self._config.mask(key, value)


def settings_by_span(config: TraceConfig) -> Callable[[ReadableSpan], Any]:
    """The settings automatic instrumentation applies to a span after the exporter mapped it."""
    livekit = LiveKitSettings(config)

    def settings(span: ReadableSpan) -> Any:
        scope = getattr(span.instrumentation_scope, "name", None)
        return livekit if scope == "livekit-agents" else config

    return settings


class ContentPolicy:
    """One or more configurations; each of them applies, so the strictest one wins."""

    def __init__(self, *configs: TraceConfig) -> None:
        self.configs: Tuple[TraceConfig, ...] = configs
        self._text_configs = tuple(LiveKitSettings(config) for config in configs)
        self._hide_input = self._any("hide_inputs", "hide_input_messages", "hide_input_text")
        self._hide_output = self._any("hide_outputs", "hide_output_messages", "hide_output_text")
        self._hide_images = self._any("hide_input_images")
        self._hide_errors = self._any("hide_error_details")
        self.hides_content = (
            self._hide_input or self._hide_output or self._hide_images or self._hide_errors
            or self._any("pii_redaction")
        )

    def _any(self, *settings: str) -> bool:
        return any(getattr(config, name, False) for config in self.configs for name in settings)

    @property
    def allows_transcript(self) -> bool:
        return not (self._hide_input or self._hide_output)

    def _withholds(self, key: str) -> bool:
        if key in _IDENTIFIERS:
            return False
        if key in _ERRORS:
            return self._hide_errors
        if key in _INPUT or key in _OUTPUT:
            return (self._hide_input and key in _INPUT) or (self._hide_output and key in _OUTPUT)
        # LiveKit marks content it adds later the same way; its side is not known here.
        return key.startswith(_PII_PREFIX) and (self._hide_input or self._hide_output)

    def convert(
        self, attributes: Dict[str, Any], mapping: Callable[[Dict[str, Any]], Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Map the attributes that may be exported and mask the result."""
        kept = {}
        for key, value in attributes.items():
            if self._withholds(key):
                continue
            if self._hide_images and key in _IMAGE_CARRIERS:
                value = _without_images(value)
                if value is None:
                    continue
            kept[key] = value
        mapped = mapping(kept)
        if len(kept) != len(attributes):
            # The span kind is read from which attributes exist, not from their content.
            kind = mapping(attributes).get(SpanAttributes.GEN_AI_SPAN_KIND)
            if kind is not None:
                mapped[SpanAttributes.GEN_AI_SPAN_KIND] = kind
        return self._mask(mapped, self._text_configs)

    @staticmethod
    def _mask(attributes: Dict[str, Any], configs: Iterable[TraceConfig]) -> Dict[str, Any]:
        for config in configs:
            masked = ((key, config.mask(key, value)) for key, value in attributes.items())
            attributes = {key: value for key, value in masked if value is not None}
        return attributes

    def _event(self, event: Event) -> Event:
        attributes = dict(event.attributes or {})
        # LiveKit before 1.7 wrote each message as an event named after its role.
        hidden = (event.name == "gen_ai.choice" and self._hide_output) or (
            event.name in ("gen_ai.system.message", "gen_ai.user.message",
                           "gen_ai.assistant.message", "gen_ai.tool.message")
            and self._hide_input
        )
        kept = {} if hidden else {k: v for k, v in attributes.items() if not self._withholds(k)}
        kept = self._mask(kept, self.configs)
        return event if kept == attributes else Event(event.name, kept, timestamp=event.timestamp)

    def withhold_events_and_status(self, span: ReadableSpan) -> ReadableSpan:
        events = [self._event(event) for event in span.events]
        status = span.status
        if self._hide_errors and status.description:
            status = Status(status.status_code)
        if status is span.status and events == list(span.events):
            return span
        return _copy_span(span, events=events, status=status)
