"""The address of a tool server (MCP) as it is recorded, by the same rule as in the TypeScript packages.

User name and password, the values of the query and the parts of the path that look like a key show
``<redacted>``. The host, an ordinary path, versions, dates and UUIDs stay. Of a text that is no address,
such as one with a ``/`` in the password, everything up to the last ``@`` shows ``<redacted>``.
"""

import re
from urllib.parse import unquote

from .pii_redaction import _API_KEY_RE

_MARKER = "<redacted>"
# Scheme, host with the user part, path, query, fragment.
_ADDRESS = re.compile(r"((?:[a-z][a-z0-9+.-]*:)?[/\\]*)([^/\\?#]*)([^?#]*)(\?[^#]*)?(#.*)?", re.IGNORECASE | re.DOTALL)
_HOST = re.compile(r"(?:\[[0-9a-f:.]+\]|[^\s:<>\[\]^|%]+)(?::[0-9]{1,5})?", re.IGNORECASE)
_PART = re.compile(r"[^/\\]+")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_SEPARATORS = re.compile(r"[^A-Za-z0-9]+")
# Numbers, versions and the parts of a date with a time say nothing either way.
_NUMBER_OR_DATE = re.compile(r"v?[0-9]*|[0-9]{2,8}T[0-9]{2,6}Z?|[0-9]{2,6}Z", re.IGNORECASE)
_WORD = re.compile(r"[A-Z]?[a-z]{2,}|(?=[A-Za-z]{4})[A-Z]?[a-z]+(?:[A-Z][a-z]+)*[0-9]{0,8}")
_NO_WORD = re.compile(r"[bcdfghjklmnpqrstvwxz]{5}", re.IGNORECASE)
_ABBREVIATION = re.compile(r"[A-Z]{1,8}")


def without_credentials(address: str) -> str:
    """The address in which only what can be a credential is replaced."""
    trimmed = address.strip()
    cleaned = _clean(trimmed)
    return address if cleaned == trimmed else cleaned


def _clean(address: str) -> str:
    scheme, authority, path, query, fragment = _ADDRESS.match(address).groups(default="")
    host = authority[authority.rfind("@") + 1:]
    user = "" if host == authority else f"{_MARKER}@"
    rest = address[len(scheme):]
    if "@" in rest[len(authority):] and _HOST.fullmatch(host) is None:
        # Not an address: a password can contain any character here, so everything up to the last @ can be a part of it.
        user = f"{_MARKER}@"
        host, path, query, fragment = _ADDRESS.match("//" + rest[rest.rfind("@") + 1:]).groups(default="")[1:]
    if scheme[-2:] not in ("//", "\\\\", "/\\", "\\/"):
        host = _parts(host)
    return f"{scheme}{user}{host}{_parts(path)}{_pairs(query)}{_pairs(fragment)}"


def _parts(path: str) -> str:
    return _PART.sub(lambda part: _MARKER if _looks_like_a_key(part[0]) else part[0], path)


def _pairs(query: str) -> str:
    pairs = []
    for pair in query[1:].split("&"):
        name, equals, value = pair.partition("=")
        pairs.append(f"{_MARKER if _looks_like_a_key(name) else name}{equals}{_MARKER if value.strip('=') else ''}")
    return query[:1] + "&".join(pairs)


def _looks_like_a_key(part: str) -> bool:
    """A known shape, or 16 or more characters with a letter, a digit and 8 different ones that are no name and no UUID."""
    text = unquote(part)
    if text == _MARKER:
        return False
    if _API_KEY_RE.search(text) is not None:
        return True
    return (
        len(text) >= 16 and re.search(r"[A-Za-z]", text) is not None and re.search(r"[0-9]", text) is not None
        and len(set(text)) >= 8 and _UUID.fullmatch(text) is None and not _is_a_name(text)
    )


def _is_a_name(text: str) -> bool:
    """Words, numbers, dates and versions, such as ``my-company-mcp-server-v2``, and not a random text with separators."""
    words = other = 0
    for piece in _SEPARATORS.split(text):
        if _NUMBER_OR_DATE.fullmatch(piece):
            continue
        if _WORD.fullmatch(piece) and _NO_WORD.search(piece) is None:
            words += len(piece)
        elif _ABBREVIATION.fullmatch(piece):
            other = other or 1
        elif len(piece) >= 8:
            return False
        else:
            other += len(piece)
    return words > other or not other
