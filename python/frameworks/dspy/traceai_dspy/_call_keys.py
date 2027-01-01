"""The keys an application gives to DSPy in code, replaced in recorded error texts.

Providers and gateways repeat a refused key in their answer, and DSPy passes that text on through
every step of the program. The values stay in the memory of this process: they are never logged or
exported.
"""

import os
import re
import traceback
from collections import OrderedDict
from collections.abc import Mapping
from threading import Lock
from typing import Any, Iterator
from urllib.parse import quote

from fi_instrumentation import TraceConfig

from traceai_dspy._privacy import _is_credential_key

# A local model server takes any value, so a key can also be a word, a URL or a file name.
# Replacing one of those would cut ordinary text.
MIN_KEY_LENGTH = 12
_ADDRESS_OR_PATH = re.compile(r"[\w.+-]+://|~?/[\w.-]+/|\.{1,2}/|[A-Za-z]:[\\/]")
# Headers also hold model names, versions and dates: only these names and forms are a credential.
_CREDENTIAL_HEADER = (
    "key", "keys", "token", "tokens", "secret", "auth", "authorization",
    "password", "passwd", "credential", "cookie", "jwt", "assertion",
)
_CREDENTIAL_SCHEME = re.compile(r"\s*(?:bearer|basic|token|apikey|api-key)\s", re.IGNORECASE)
# Programs that take a key per customer do not make this grow without end.
MAX_KEYS = 1000
_MAX_MESSAGES = 16

# Each key with its form in a URL
_keys: "OrderedDict[str, str]" = OrderedDict()
_lock = Lock()


def _new_lock() -> None:
    global _lock
    _lock = Lock()


# Another thread of the parent process can hold the lock at the moment of the fork.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_new_lock)


def _looks_like_a_key(value: str) -> bool:
    return (
        len(value) >= MIN_KEY_LENGTH
        and re.search(r"[A-Za-z]", value) is not None
        and re.search(r"[0-9]", value) is not None
        and re.search(r"\s", value) is None
        and _ADDRESS_OR_PATH.match(value) is None
    )


def _text(value: Any) -> Any:
    return value.decode("latin-1") if isinstance(value, bytes) else value


def _credentials(settings: Any, group: bool = False, depth: int = 0) -> Iterator[str]:
    """The texts under names such as ``api_key``, also in a *group* such as ``extra_headers``."""
    if depth >= 5:
        return
    if isinstance(settings, Mapping):
        pairs = list(settings.items())
    elif group and isinstance(settings, (list, tuple)):  # headers as a list of pairs
        pairs = [pair for pair in settings if isinstance(pair, (list, tuple)) and len(pair) == 2]
    else:
        return
    for name, value in pairs:
        name, value = _text(name), _text(value)
        credential = isinstance(name, str) and _is_credential_key(name)
        if not isinstance(value, str):
            yield from _credentials(value, group or credential, depth + 1)
        elif (
            credential
            or (group and isinstance(name, str) and name.lower().endswith(_CREDENTIAL_HEADER))
            or (group and _CREDENTIAL_SCHEME.match(value))
        ):
            # "Bearer <key>" in a header
            yield value.strip().rpartition(" ")[2]


def remember_keys(*settings: Any) -> None:
    """Remember the keys in the settings of a client or of one call."""
    try:
        found = {
            # "replace": a value from an environment variable can hold bytes that are no text.
            value: quote(value, safe="", errors="replace")
            for source in settings
            for value in _credentials(source)
            if _looks_like_a_key(value)
        }
    except Exception:  # e.g. settings that another thread changes: the call goes on
        return
    for value, in_url in found.items():
        with _lock:
            _keys[value] = in_url
            _keys.move_to_end(value)
            if len(_keys) > MAX_KEYS:
                _keys.popitem(last=False)


def replace_keys(text: str) -> str:
    """Replace every remembered key in *text*."""
    with _lock:
        found = {form for pair in _keys.items() for form in pair if form in text}
    # Longest first, so a key that contains another one is replaced whole.
    for form in sorted(found, key=len, reverse=True):
        text = text.replace(form, "<API_KEY>")
    return text


def _messages(exception: BaseException) -> Iterator[str]:
    """The messages in the stack trace of *exception*: its own, of its causes and its members."""
    seen = set()
    pending = [exception]
    while pending and len(seen) < _MAX_MESSAGES:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        try:
            yield str(current)
        except Exception:
            pass
        members = getattr(current, "exceptions", None)  # of an ExceptionGroup
        for linked in (
            current.__cause__,
            current.__context__,
            *(members if isinstance(members, (list, tuple)) else ()),
        ):
            if isinstance(linked, BaseException):
                pending.append(linked)


def error_texts(exception: BaseException, config: TraceConfig) -> "tuple[str, str] | None":
    """The message and the stack trace without the remembered keys; None when they hold none."""
    message = str(exception)
    trace = "".join(
        traceback.format_exception(type(exception), exception, exception.__traceback__)
    )
    if replace_keys(message) == message and replace_keys(trace) == trace:
        return None
    # This stack trace is written in place of the one of FITracer. A message that is a JSON
    # document is masked as one, which cannot be done once it stands inside the trace.
    for text in _messages(exception):
        masked = config.mask("exception.message", text)
        if text and isinstance(masked, str) and masked != text:
            trace = trace.replace(text, masked)
    return replace_keys(message), replace_keys(trace)
