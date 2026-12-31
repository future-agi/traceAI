"""The keys an application gives to DSPy in code, replaced in recorded error texts.

Providers and gateways repeat a refused key in their answer, and DSPy passes that text on through
every step of the program. The values stay in the memory of this process: they are never logged or
exported.
"""

import re
import traceback
from collections import OrderedDict
from collections.abc import Mapping
from threading import Lock
from typing import Any, Iterator

from traceai_dspy._privacy import _is_credential_key

# A local model server takes any value, so a key can also be a word, a URL or a file name.
# Replacing one of those would cut ordinary text.
MIN_KEY_LENGTH = 12
_ADDRESS_OR_PATH = re.compile(r"[\w.+-]+://|~?/[\w.-]+/|\.{1,2}/|[A-Za-z]:[\\/]")
# Programs that take a key per customer do not make this grow without end.
MAX_KEYS = 1000

_keys: "OrderedDict[str, None]" = OrderedDict()
_lock = Lock()


def _looks_like_a_key(value: str) -> bool:
    return (
        len(value) >= MIN_KEY_LENGTH
        and re.search(r"[A-Za-z]", value) is not None
        and re.search(r"[0-9]", value) is not None
        and re.search(r"\s", value) is None
        and _ADDRESS_OR_PATH.match(value) is None
    )


def _credentials(settings: Any, named: bool = False, depth: int = 0) -> Iterator[str]:
    """The texts under names such as ``api_key`` or ``extra_headers``."""
    if isinstance(settings, Mapping) and depth < 5:
        for name, value in settings.items():
            credential = named or (isinstance(name, str) and _is_credential_key(name))
            yield from _credentials(value, credential, depth + 1)
    elif named and isinstance(settings, str):
        # "Bearer <key>" in a header
        yield settings.strip().rpartition(" ")[2]


def remember_keys(*settings: Any) -> None:
    """Remember the keys in the settings of a client or of one call."""
    for source in settings:
        for value in _credentials(source):
            if _looks_like_a_key(value):
                with _lock:
                    _keys[value] = None
                    _keys.move_to_end(value)
                    if len(_keys) > MAX_KEYS:
                        _keys.popitem(last=False)


def replace_keys(text: str) -> str:
    """Replace every remembered key in *text*."""
    with _lock:
        found = [key for key in _keys if key in text]
    # Longest first, so a key that contains another one is replaced whole.
    for key in sorted(found, key=len, reverse=True):
        text = text.replace(key, "<API_KEY>")
    return text


def error_texts(exception: BaseException) -> "tuple[str, str] | None":
    """The message and the stack trace without the remembered keys; None when they hold none."""
    message = str(exception)
    trace = "".join(
        traceback.format_exception(type(exception), exception, exception.__traceback__)
    )
    clean = replace_keys(message), replace_keys(trace)
    return None if clean == (message, trace) else clean
