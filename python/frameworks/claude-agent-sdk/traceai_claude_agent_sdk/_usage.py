"""What one run used, from the running totals the SDK reports.

``ResultMessage.model_usage`` covers every model call of a session: the main loop, subagents,
compaction and the side calls of Claude Code. It and ``total_cost_usd`` are running totals of
the session, so a run used what they grew by since the session's last known totals.
``ResultMessage.usage`` covers the main loop of one turn; it is read when there is no
``model_usage``. The TypeScript package counts the same way.
"""

from collections import OrderedDict
from collections.abc import Mapping
from functools import partial
from threading import Lock
from typing import Any, Dict, Optional

TOKENS = {
    # the name in ``usage``: the name in ``model_usage``
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_input_tokens": "cacheReadInputTokens",
    "cache_creation_input_tokens": "cacheCreationInputTokens",
}
COST = "cost_usd"
_MAX_SESSIONS = 1000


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


class SessionTotals:
    """The last totals seen for each session in this process, for the next run of the session."""

    def __init__(self, capacity: int = _MAX_SESSIONS) -> None:
        self._capacity = capacity
        self._lock = Lock()
        self._sessions: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        # Seen in this process: the installed release counts every resumed session from zero.
        self.resumed_from_zero = False

    def get(self, session_id: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            totals = self._sessions.get(session_id)
            if totals is None:
                return None
            self._sessions.move_to_end(session_id)
            return totals.copy()

    def update(self, session_id: str, totals: Dict[str, Any]) -> None:
        with self._lock:
            self._sessions[session_id] = {**self._sessions.get(session_id, {}), **totals}
            self._sessions.move_to_end(session_id)
            while len(self._sessions) > self._capacity:
                self._sessions.popitem(last=False)


SESSIONS = SessionTotals()


class RunUsage:
    """Counts what a run used. ``query()`` has one; a client keeps one for all its turns."""

    def __init__(self, options: Any = None) -> None:
        self._resume = getattr(options, "resume", None)
        self._continue = bool(getattr(options, "continue_conversation", False))
        self._fork = bool(getattr(options, "fork_session", False))
        # A session resumed at an earlier message does not continue from its last totals.
        self._rewound = bool(getattr(options, "resume_session_at", None))
        self._previous: Optional[Dict[str, Any]] = None
        self.start_run()

    def start_run(self) -> None:
        """A new conversation span begins."""
        self.used: Dict[str, Any] = {}
        self.earlier_unknown = False

    def add(self, msg: Any) -> None:
        """Count one result."""
        totals, turn = running_totals(msg), turn_usage(msg)
        if "input_tokens" not in totals and turn:
            self._count(turn, {})
        if not totals:
            return
        session_id = getattr(msg, "session_id", None)
        before = self._before(totals, turn, session_id)
        if before is None:
            self.earlier_unknown = True
        else:
            self._count(totals, before)
        self._previous = {**(self._previous or {}), **totals}
        if isinstance(session_id, str) and session_id:
            SESSIONS.update(session_id, totals)

    def _count(self, totals: Dict[str, Any], before: Dict[str, Any]) -> None:
        for name, value in totals.items():
            self.used[name] = self.used.get(name, 0) + value - before.get(name, 0)

    def _before(self, totals: Dict[str, Any], turn: Optional[Dict[str, Any]], session_id: Any) -> Optional[Dict[str, Any]]:
        """The session's totals before this result, or None when they cannot be known."""
        resumed = self._previous is None and bool(self._resume or self._continue)
        saved = SESSIONS.get(self._resume or session_id) if resumed else None
        tokens = {name: totals[name] for name in TOKENS if name in totals}
        if tokens and tokens == turn:
            # The totals hold this turn only: a new session, or a release that counts a resumed
            # session from zero.
            if saved and saved.get("input_tokens"):
                SESSIONS.resumed_from_zero = True
            return {}
        known = self._previous
        if known is not None:
            # A total that went down started again from zero, as after ``/clear``.
            return {} if self._below(totals, known) else known
        if not resumed or SESSIONS.resumed_from_zero:
            return {}
        if self._rewound or (self._continue and self._fork and not self._resume):
            return None
        known = saved
        if known is None or not set(totals) <= set(known):
            return None
        grown = {name: totals[name] - known[name] for name in totals}
        if any(value < (turn or {}).get(name, 0) for name, value in grown.items()):
            return None
        return known

    @staticmethod
    def _below(totals: Dict[str, Any], known: Dict[str, Any]) -> bool:
        return any(value < known.get(name, 0) for name, value in totals.items())
