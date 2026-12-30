"""What one run used, from the running totals the SDK reports.

``ResultMessage.model_usage`` covers every model call of a session: the main loop, subagents,
compaction and the side calls of Claude Code. It and ``total_cost_usd`` are running totals of
the session, so a run used what they grew by: since the previous result of the same Claude Code
process, or since the totals a resumed session started from.
``ResultMessage.usage`` covers the main loop of one turn; it is read when there is no
``model_usage``.
"""

from collections.abc import Mapping
from functools import partial
from typing import Any, Dict, Optional

from ._session_start import SessionStart

TOKENS = {
    # the name in ``usage``: the name in ``model_usage``
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_input_tokens": "cacheReadInputTokens",
    "cache_creation_input_tokens": "cacheCreationInputTokens",
}
COST = "cost_usd"


def _number(source: Any, name: str) -> Optional[Any]:
    # The SDK passes dicts; test doubles and other transports may pass objects.
    read = source.get if isinstance(source, Mapping) else partial(getattr, source)
    value = read(name, None)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def turn_usage(msg: Any) -> Optional[Dict[str, Any]]:
    """The tokens of the main loop in this turn."""
    usage = getattr(msg, "usage", None)
    if not usage:
        return None
    return {name: _number(usage, name) or 0 for name in TOKENS}


def running_totals(msg: Any) -> Dict[str, Any]:
    """The session's totals in this result: tokens over all models, and the cost."""
    totals: Dict[str, Any] = {}
    models = getattr(msg, "model_usage", None)
    if isinstance(models, Mapping):
        entries = [entry for entry in models.values() if entry]
        if entries:
            for name, field in TOKENS.items():
                totals[name] = sum(_number(entry, field) or 0 for entry in entries)
    cost = _number(msg, "total_cost_usd")
    if cost is not None:
        totals[COST] = cost
    # A result of a run that could not start holds zeros only; they are not the session's totals.
    return totals if any(totals.values()) else {}


class ConversationUsage:
    """What one conversation span used. The turns of a client can overlap, so each has its own."""

    def __init__(self, process: "RunUsage") -> None:
        self._process = process
        self.used: Dict[str, Any] = {}
        self.earlier_unknown = False
        # The model answered, and no result with the usage for it came yet.
        self.not_reported = False
        # A result came that had nothing for an answer before it.
        self.missing = False

    def answered(self, msg: Any) -> None:
        """Note an answer of the model, also one that is still being written.

        Claude Code writes the synthetic answer itself, for an API error.
        """
        event = getattr(msg, "event", None)
        if isinstance(event, Mapping):
            self.not_reported = self.not_reported or event.get("type") == "message_start"
        elif getattr(msg, "model", None) != "<synthetic>":
            self.not_reported = True

    def add(self, msg: Any) -> None:
        """Count one result."""
        self._process.add(msg, self)
        # It had nothing for an answer before it, and a later one is for later answers.
        self.missing = self.missing or self.not_reported

    def count(self, totals: Dict[str, Any], before: Optional[Dict[str, Any]]) -> None:
        """Add what the totals grew by. ``before`` is None when that is not known."""
        if before is None:
            self.earlier_unknown = True
            self.not_reported = False
            return
        for name, value in totals.items():
            new = value - before.get(name, 0)
            self.used[name] = self.used.get(name, 0) + new
            if new:
                self.not_reported = False


class RunUsage:
    """The totals of one Claude Code process. ``query()`` has one; a client keeps one for all its turns."""

    def __init__(self, options: Any = None) -> None:
        self._options = options
        self.start_process()

    def start_process(self) -> None:
        """Claude Code is about to start."""
        self._start = SessionStart(self._options, running_totals)
        self._previous: Optional[Dict[str, Any]] = None
        self._session_id: Any = None

    def start_run(self) -> ConversationUsage:
        """A new conversation span begins."""
        return ConversationUsage(self)

    def add(self, msg: Any, conversation: ConversationUsage) -> None:
        """Count one result for ``conversation``."""
        totals, turn = running_totals(msg), turn_usage(msg)
        if "input_tokens" not in totals and turn:
            conversation.count(turn, {})
        session_id = getattr(msg, "session_id", None)
        if not totals:
            # Zero without an error is a total too: ``/clear`` started another session.
            if _number(msg, "total_cost_usd") == 0 and not getattr(msg, "is_error", False):
                self._previous, self._session_id = {}, session_id
            return
        conversation.count(totals, self._before(totals, turn, session_id))
        self._previous = {**(self._previous or {}), **totals}
        self._session_id = session_id

    def _before(self, totals: Dict[str, Any], turn: Optional[Dict[str, Any]], session_id: Any) -> Optional[Dict[str, Any]]:
        """The session's totals before this result, or None when they cannot be known."""
        if self._previous is not None:
            if self._below(totals, self._previous):
                return {}  # They started again.
            # The result of ``/clear`` has the first totals of another session: zero, or in some
            # releases the total that goes on. Without it, model calls may follow either.
            other = session_id and self._session_id and session_id != self._session_id
            if self._previous and other and any((turn or {}).values()):
                return None
            return self._previous
        if not self._start.resumed:
            return {}
        if turn and turn == {name: totals.get(name) for name in TOKENS}:
            return {}  # The totals hold this turn only, so they started from zero.
        start = self._start.totals(session_id, totals)
        if start is None:
            return None
        # The turn itself is part of what is new. If it does not fit, the start is another one.
        if any(value - start.get(name, 0) < (turn or {}).get(name, 0) for name, value in totals.items()):
            return None
        return start

    @staticmethod
    def _below(totals: Dict[str, Any], known: Dict[str, Any]) -> bool:
        return any(value < known.get(name, 0) for name, value in totals.items())
