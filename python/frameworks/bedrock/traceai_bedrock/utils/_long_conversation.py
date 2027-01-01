"""Keeps a long conversation and its answer within the number of attributes a span can hold.

A full span drops its oldest attribute for a new one (OpenTelemetry before 1.46) or refuses the new
one (from 1.46). Without a budget the history would take the place of the first messages in the one
case, and of the model, the tokens and the answer in the other.
"""

from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from opentelemetry.trace import Span

from fi_instrumentation import get_attributes_from_context
from fi_instrumentation.fi_types import MessageAttributes, SpanAttributes

_Attributes = List[Tuple[str, Any]]
_MESSAGES = f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}."
_TOOL_CALLS = f".{MessageAttributes.MESSAGE_TOOL_CALLS}."
_DEFAULT_LIMIT = 128
# Room for the answer: role, text, output value, finish reason, token counts and about five tool calls.
_ANSWER = 27
# The core package sets the span kind, and the error type of a failed call, when the span ends.
_SET_AT_THE_END = 2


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
        limit = _limit(span)
        if limit is not None:
            messages = _fitting(messages, limit - len(_present(span) | set(identity)) - _ANSWER)
    finally:
        for key, value in messages:
            span.set_attribute(key, value)
        span.set_attributes(identity)


def set_answer_attributes(span: Span, groups: Iterable[Mapping[str, Any]]) -> None:
    """Set each group, such as one tool call of the answer, whole and only while the span has room for it."""
    limit = _limit(span)
    for group in groups:
        if limit is not None and len(_present(span) | set(group)) > limit - _SET_AT_THE_END:
            return
        span.set_attributes(dict(group))


def _limit(span: Span) -> Optional[int]:
    return getattr(getattr(span, "_limits", None), "max_span_attributes", _DEFAULT_LIMIT)


def _present(span: Span) -> Set[str]:
    return set(getattr(span, "attributes", None) or ())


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
