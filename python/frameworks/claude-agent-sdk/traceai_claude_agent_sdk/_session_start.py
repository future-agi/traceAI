"""The totals a resumed session starts from, read where Claude Code reads them.

At the end of a run Claude Code adds a ``cost-state`` line with the session's running totals
to the transcript, and a run that resumes the session goes on from the last one. Releases
that write no such line count every run from zero. So the transcript has the exact start in
every process, also when another one ran the session before.
"""

import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

Totals = Dict[str, Any]
_SESSION_ID = re.compile(r"[0-9A-Za-z-]+\Z")
_MARK = b'"cost-state"'
_MAX_BYTES = 64 * 1024 * 1024


def _projects(options: Any) -> Path:
    env = getattr(options, "env", None) or {}
    config = env.get("CLAUDE_CONFIG_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
    if not config:
        config = os.path.join(env.get("HOME") or Path.home(), ".claude")
    return Path(unicodedata.normalize("NFC", str(config))) / "projects"


def _project(options: Any) -> str:
    """The folder name Claude Code gives the working directory (a long one has a hash as well)."""
    path = os.path.realpath(getattr(options, "cwd", None) or os.getcwd())
    return re.sub(r"[^a-zA-Z0-9]", "-", unicodedata.normalize("NFC", path))


def _states(data: bytes, read: Callable[[Any], Totals]) -> List[Totals]:
    states = []
    for line in data.splitlines():
        if _MARK in line:
            entry = json.loads(line)
            if entry.get("type") == "cost-state":
                states.append(read(SimpleNamespace(
                    model_usage=entry.get("modelUsage"), total_cost_usd=entry.get("totalCostUSD"))))
    return states


class SessionStart:
    """Made right before Claude Code starts, so that it can tell what was written before."""

    def __init__(self, options: Any, read: Callable[[Any], Totals]) -> None:
        extra = getattr(options, "extra_args", None)
        extra = extra if isinstance(extra, dict) else {}
        self._read = read
        self._resume = getattr(options, "resume", None) or extra.get("resume")
        self._continue = bool(getattr(options, "continue_conversation", False)) or "continue" in extra
        self._fork = bool(getattr(options, "fork_session", False)) or "fork-session" in extra
        self.resumed = bool(self._resume or self._continue)
        # The size of each transcript that can be the one to go on from; None when not known.
        self._sizes: Optional[Dict[Path, int]] = None
        if self.resumed:
            try:
                self._sizes = self._transcripts(options)
            except Exception as error:  # noqa: BLE001 - the start is unknown, the run goes on
                logger.debug("The transcripts were not read: %s", type(error).__name__)

    def _transcripts(self, options: Any) -> Optional[Dict[Path, int]]:
        if getattr(options, "session_store", None) is not None:
            return None  # Claude Code then reads a copy of the session from the store.
        projects, project = _projects(options), _project(options)
        if self._resume:
            if not _SESSION_ID.match(str(self._resume)):
                return None
            found = list(projects.glob(f"*/{self._resume}.jsonl"))
            if len(found) > 1:
                found = [path for path in found if path.parent.name == project]
            return {path: path.stat().st_size for path in found} if len(found) == 1 else None
        if self._fork or not (projects / project).is_dir():
            return None
        return {path: path.stat().st_size for path in (projects / project).glob("*.jsonl")}

    def totals(self, session_id: Any, now: Totals) -> Optional[Totals]:
        """The session's totals before the run whose first result has ``now``; None if unknown."""
        if self._sizes is None:
            return None
        try:
            if self._resume:
                (path, size), = self._sizes.items()
            else:
                path = next((p for p in self._sizes if p.stem == session_id), None)
                if path is None:
                    return {}  # There was no session to continue.
                size = self._sizes[path]
            with open(path, "rb") as transcript:
                cut = max(0, size - _MAX_BYTES)
                transcript.seek(cut)
                before = _states(transcript.read(size - cut), self._read)
                since = _states(transcript.read(), self._read)
        except Exception as error:  # noqa: BLE001 - see above
            logger.debug("The transcript was not read: %s", type(error).__name__)
            return None
        # Another run of the session ended meanwhile; which totals this one started from is open.
        if any(state != now for state in since):
            return None
        if before:
            return before[-1]
        return None if cut else {}
