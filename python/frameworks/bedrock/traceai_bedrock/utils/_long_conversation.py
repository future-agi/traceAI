"""Keeps the request of a long conversation within the number of attributes a span can hold.

A full span drops its oldest attribute for a new one (OpenTelemetry before 1.46) or refuses the new
one (from 1.46). Without a budget the history would take the place of the first messages in the one
case, and of the model, the tokens and the answer in the other.
"""

from typing import Any, Dict, List, Mapping, Tuple

from opentelemetry.trace import Span

from fi_instrumentation import get_attributes_from_context
from fi_instrumentation.fi_types import MessageAttributes, SpanAttributes

_Attributes = List[Tuple[str, Any]]
_MESSAGES = f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}."
_TOOL_CALLS = f".{MessageAttributes.MESSAGE_TOOL_CALLS}."
_DEFAULT_LIMIT = 128
# Room for the answer: role, text, output value, finish reason, five token counts and five tool calls.
_ANSWER = 24


def set_request_attributes(span: Span, messages: _Attributes, request: Mapping[str, Any]) -> None:
    """Set the attributes of the input *messages* and those that identify the *request*.

    What does not fit is left out in this order: the tool calls of the history, then whole messages,
    the oldest first. The first two messages and the last one stay.
    """
    identity = {key: value for key, value in request.items() if value not in (None, "")}
    identity.update(get_attributes_from_context())
    # Before the messages for a span that refuses new attributes, after them for one that drops the oldest.
    span.set_attributes(identity)
    try:
        limit = getattr(getattr(span, "_limits", None), "max_span_attributes", _DEFAULT_LIMIT)
        used = len(set(getattr(span, "attributes", None) or ()) | set(identity))
        if limit is not None:
            messages = _fitting(messages, limit - used - _ANSWER)
    finally:
        for key, value in messages:
            span.set_attribute(key, value)
        span.set_attributes(identity)


def _fitting(messages: _Attributes, room: int) -> _Attributes:
    excess = len(messages) - room
    if excess <= 0:
        return messages
    by_index: Dict[int, _Attributes] = {}
    for key, value in messages:
        by_index.setdefault(int(key[len(_MESSAGES):].split(".", 1)[0]), []).append((key, value))
    order = sorted(by_index)
    history = order[:-1]
    for index in history:
        if excess <= 0:
            break
        kept = [item for item in by_index[index] if _TOOL_CALLS not in item[0]]
        excess -= len(by_index[index]) - len(kept)
        by_index[index] = kept
    for index in history[2:]:
        if excess <= 0:
            break
        excess -= len(by_index.pop(index))
    return [item for index in order for item in by_index.get(index, ())]
