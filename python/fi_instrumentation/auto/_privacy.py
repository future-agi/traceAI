"""The shared privacy catalog, applied to the copy of a span the zero-code agent sends to Future AGI.

``wire/privacy.json`` is a byte-identical copy of the privacy catalog that every traceAI zero-code
agent ships (``spec/auto-instrumentation/privacy.json`` in the repository). It is loaded once, on
first use. One credential-name predicate and one media predicate come from it, and the copy for
Future AGI goes through them everywhere it carries content: attribute keys and values (also the
values inside JSON text in an attribute), span and event names, the status description, event and
link attributes, resource and instrumentation scope attributes, and tracestate entries.

- A value whose name is credential-like (``api_key``, ``authorization``, ``password``, ``secret``,
  ``token``, ``cookie``, ``session``, ...) becomes ``<redacted>``. Token counts, limits and
  timings keep their values.
- In URLs, in any text, credential and signed-URL query values and ``user:password@`` become
  ``<redacted>``, and so do credential-named pairs after ``#``, after a second ``?`` and in path
  segments.
- In any text, the value of every credential-named pair (``name=value``, ``name: value``, a quoted
  name, ``--name value``) becomes ``<redacted>`` to the true end of the value, after known secrets
  and credential shapes (the shared spec's pair rule; a name that cannot be read within its bounds
  counts as a credential name). Object and attribute keys go through the text rules too.
- Data URIs, base64 media recognized by its first bytes, and media or audio payloads become
  ``<omitted: ...>`` markers.
- Credential-shaped values and known secrets (the Future AGI keys and the values of
  credential-named environment variables, registered when the agent starts) become ``<redacted>``
  wherever they appear. A bracketed redaction marker (``[REDACTED]``, ``Bearer [REDACTED]``, ...) is
  never a known secret. Exact secrets, URL userinfo and sensitive query values also match through
  one layer of JSON string escapes. The final export replaces their source spans without rewriting
  the spelling of surrounding text. Each run of overlapping known-secret occurrences (raw, or an
  escaped spelling that a raw one overlaps) becomes one ``<redacted>``.

The application's own processors and exporters never see this copy. Work is bounded by the
catalog's depth, node and text limits, and by a limit on the path of a value (its attribute key and
the member names above it): the name checks at each value read its whole path, so a path longer
than PATH_LIMIT characters or with more than PATH_PARTS components is not checked, and its
attribute is left out. A name of more than the catalog's max_depth components (a path, a key, a hint
name or a pair name in text) makes the whole value ``<redacted>``. The checks of a URL query value read the parameter's name as its path, so a
query name past the same limits is not checked either, and its value becomes ``<redacted>``.
A text scan reads each run of characters a bounded number of times: the catalog's JWT shape would
make Python's backtracking engine walk a long run back from every start in it, so it is scanned
by segments in one pass over each run, whatever the length of the token. Content that cannot be checked within
those limits, or whose type is not plain data, is dropped without being turned into text; a span
that cannot be checked at all keeps only its identity and timing.
"""

import base64
import binascii
import bisect
import functools
import heapq
import json
import logging
import os
import re
import threading
import unicodedata
from array import array
from collections import OrderedDict
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, NamedTuple, Optional, Tuple
from urllib.parse import unquote, unquote_plus

from opentelemetry import trace as trace_api
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import Link, Status

from fi_instrumentation.instrumentation._id_marker import id_marker_digits, remember_send_keys

logger = logging.getLogger("fi_instrumentation.auto")

#: The catalog the predicates come from, shipped next to this module (not an importable package).
CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wire", "privacy.json")
#: What the TraceConfig hide settings write (``REDACTED_VALUE``). It is a stronger policy's result
#: and is never treated as media, although its spelling decodes like the start of an audio frame.
HIDDEN = "__REDACTED__"
#: The key traceAI's context helpers and integrations record a session id under.
SESSION_ID = "session.id"
# The other ids that Future AGI groups spans by.
_IDENTIFIERS = frozenset(("user.id", "gen_ai.conversation.id", "conversation.id"))
# An id that held a credential: written here, or by TraceConfig before the export.
_IDENTIFIER_MARKER = re.compile("<(?:redacted|API_KEY):[0-9a-f]{12}>")
#: The process-wide known secrets: at most this many values (least recently registered go first),
#: each at least this long.
SECRET_LIMIT = 1024
SECRET_MIN_LENGTH = 8
# How _occurring reads a text: pieces of _PIECE characters, one every _PIECE_STEP. The two together are at most
# SECRET_MIN_LENGTH + 1, so every known secret in the text holds one of the pieces whole. Up to _FEW_SECRETS are searched for one
# by one.
_PIECE = 6
_PIECE_STEP = 3
_FEW_SECRETS = 128
#: The longest path, in characters and in components, whose names are checked. The checks at each
#: value read its whole path, so without this limit a long member name above many values would be
#: read once per value. A value past it fails its attribute: the attribute is left out. A URL
#: query parameter's name is the path of its value: past the limit, that value becomes <redacted>.
PATH_LIMIT = 1024
PATH_PARTS = 64

_REDACTED = "<redacted>"
# The name of a span whose content could not be checked.
_UNCHECKED = "traceai span"

# The lexical rules of the catalog's reference recognizer (generate_privacy_fixtures.py in the spec).
_BASE64 = re.compile(r"[A-Za-z0-9+/=_\-\r\n]+\Z")
# Consumes the whole token even without a comma, so a failed data: prefix is never rescanned.
_DATA = re.compile(r'''(?<![A-Za-z0-9+.\-_:])data:[^\s"'<>\\]*(?:[\r\n]+[A-Za-z0-9+/_=\-]+)*''', re.I)
_OMISSION = re.compile(r"<omitted: (?:[0-9]+ base64 chars|media|data URI)>")
_STABLE_MARKER = re.compile(rf"<redacted>|{_OMISSION.pattern}")
# One URI token, including stable replacement markers, also those that TraceConfig writes for keys and personal data.
# A relative reference starts at a text boundary; apostrophes are legal URI characters.
_URL = re.compile(
    r'''(?:https?://|(?<!\S)[/?])(?:<redacted>|<(?:API_KEY|EMAIL_ADDRESS|SSN|CREDIT_CARD|IP_ADDRESS|PHONE_NUMBER)>|<omitted: (?:[0-9]+ base64 chars|media|data URI)>|[^\s"<>\\])+''',
    re.I)
_PERSONAL_MARKER = re.compile("<(?:EMAIL_ADDRESS|SSN|CREDIT_CARD|IP_ADDRESS|PHONE_NUMBER)>")
# URL framing goes first, so a literal data URI in a query cannot swallow later parameters.
_TEXT = re.compile(rf"(?P<url>{_URL.pattern})|(?P<data>{_DATA.pattern})", re.I)
_URL_START = re.compile(r"(?:https?://|[/?])", re.I)
_URL_REST = re.compile(r"""[^\s"<>\\]*""")
_SCHEME = re.compile(r"https?://", re.I)
_AUTHORITY_END = re.compile(r"[/?#]")
_PARTS = re.compile(r"[.\[\]]+")
_URL_SAFE = str.maketrans("-_", "+/")
# Environment variables that hold no secret although their name has a credential word.
_PATH_START = re.compile(r"[\\/~.]|[A-Za-z]:[\\/]")
# A setting, whatever its name: a switch, the kind of environment, this machine, or a web address without user, path and query.
_PLAIN_VALUE = re.compile(
    r"production|development|disabled|required|optional|undefined|(?:localhost|127\.0\.0\.1)(?::[0-9]+)?"
    r"|https?://[^\s/\\?#@]+/?", re.I)
# A variable that names a file or folder, when it holds a path: SSH_AUTH_SOCK, SSL_KEY_FILE.
_PLACE_NAME = re.compile(
    r"(?:_(?:sock|socket|file|dir|directory|folder)|^google_application_credentials)\Z", re.I)
# Ordinary words with a credential pattern in them; the rest of the name decides (MONKEY_API_KEY is a secret).
_ORDINARY_WORD = re.compile(
    r"(?<![a-z0-9])(?:keyboard|monkey|keywords?|tokenizers?|authors?|xauthority)(?![a-z0-9])", re.I)
# For JSON-like text that does not parse.
_SPACE = re.compile(r"[ \t\r\n]*")
_STRUCTURE = re.compile(r"[\"'{}\[\]]")
_QUOTE = re.compile(r"[\"']")
_BARE = re.compile(r"[^,}\]\s]*")
# Text a value length limit may have cut, read as Go's agent reads it (privacy_truncated.go):
# replacement markers stay, a data: token becomes its replacement, and a base64 run of at least
# _CUT_RUN characters is omitted. A run starts at a base64 character other than padding or a line
# break, takes line breaks with it, and ends after at most two padding characters.
_CUT = re.compile(
    r"<redacted>|<omitted: (?:[0-9]{1,40} base64 chars|media|data URI)>"
    r"|(?P<data>(?<![A-Za-z0-9+.\-_:])(?i:data:)[^ \t\r\n\v\f\"'<>\\]*(?:[\r\n]+[A-Za-z0-9+/=_\-]+)*)"
    r"|(?P<run>[A-Za-z0-9+/_\-][A-Za-z0-9+/_\-\r\n]*={0,2})")
_CUT_RUN = 8
# The catalog's jwt shape, which Python's backtracking engine would retry from every start in a long
# run of 'eyJ-' that cannot match, so it is scanned by _JwtShape; and the run that scan reads.
_JWT_SHAPE = r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
_JWT_RUN = re.compile(r"[A-Za-z0-9_.-]+")
# The catalog's authorization shape, and the same shape with a Bearer token read to its end: "." and "~" are characters of
# a token (RFC 6750), and one of them stands between two parts of it, not at the end of a sentence.
_AUTHORIZATION_SHAPE = r"\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_=-]{8,}"
_TOKEN_SHAPE = r"\b(?:Bearer\s+[A-Za-z0-9+/_=-]{8,}(?:[.~]+[A-Za-z0-9+/_=-]+)*|Basic\s+[A-Za-z0-9+/_=-]{8,})"


class _JwtShape:
    """The catalog's jwt shape, found in one pass over each run of ``[A-Za-z0-9_.-]``, with the same
    matches ``re.sub`` gives it.

    The token classes exclude the dot, so each segment of a run (split at its dots) is taken whole.
    A match is three consecutive segments: the first holds an ``eyJ`` that starts at a word boundary
    (the start of the segment after a dot, or after a hyphen; at the start of a run, only when the
    character before it is not a word character, as ``\\b`` is defined for ``str``) with at least eight
    characters after it, the other two have at least eight characters. Only the leftmost ``eyJ`` of the
    first segment can have enough characters after it. A failed triple moves on by one segment and a
    match by three, so every segment is read a constant number of times and the scan is linear.
    """

    @staticmethod
    def _start(segment: str, boundary: bool) -> int:
        """The index of the leftmost ``eyJ`` of a segment that starts a token, or -1."""
        at = segment.find("eyJ")
        while at >= 0:
            if boundary if at == 0 else segment[at - 1] == "-":
                return at if len(segment) - at - 3 >= 8 else -1
            at = segment.find("eyJ", at + 1)
        return -1

    def sub(self, replacement: str, text: str) -> str:
        found = self.spans(text)
        if not found:
            return text
        out: List[str] = []
        done = 0  # text before this index is already in `out`
        for start, end in found:
            out.append(text[done:start])
            out.append(replacement)
            done = end
        out.append(text[done:])
        return "".join(out)

    def spans(self, text: str) -> List[Tuple[int, int]]:
        """The (start, end) of every match, left to right, as ``re.finditer`` gives them."""
        spans: List[Tuple[int, int]] = []
        if "eyJ" not in text:
            return spans
        for run in _JWT_RUN.finditer(text):
            body = run.group()
            if "eyJ" not in body:
                continue
            at = base = run.start()
            segments: List[Tuple[int, int]] = []
            for part in body.split("."):
                segments.append((at, at + len(part)))
                at += len(part) + 1
            before = text[base - 1] if base else ""
            first_ok = not (before.isalnum() or before == "_")
            i = 0
            while i + 2 < len(segments):
                (a, b), (c, d), (e, f) = segments[i:i + 3]
                found = -1
                if d - c >= 8 and f - e >= 8:
                    found = self._start(text[a:b], first_ok if i == 0 else True)
                if found < 0:
                    i += 1
                    continue
                spans.append((a + found, f))
                i += 3
        return spans


def _shape_spans(shape: Any, text: str) -> List[Tuple[int, int]]:
    """The (start, end) of every match of a value shape, left to right."""
    if type(shape) is _JwtShape:
        return shape.spans(text)
    return [match.span() for match in shape.finditer(text)]


# W3C tracestate members, as the OpenTelemetry API accepts them.
_TRACESTATE_KEY = re.compile(r"[a-z][_0-9a-z\-*/]{0,255}|[a-z0-9][_0-9a-z\-*/]{0,240}@[a-z][_0-9a-z\-*/]{0,13}")
_TRACESTATE_VALUE = re.compile(r"[\x20-\x2b\x2d-\x3c\x3e-\x7e]{0,255}[\x21-\x2b\x2d-\x3c\x3e-\x7e]")

_NO_HINT = (False, False, False)  # media, audio, image
_SAFE_INTEGER = 2 ** 53 - 1
_PLAIN = (str, bool, int, float, type(None))
_NUMBERS = (int, float, bool)
_SCALARS = (bool, int, float, type(None))
_DROP = object()
_UNPARSED = object()


class _Budget(ValueError):
    """The catalog's depth, node or text limit was reached: the content is not checked, so not sent."""


# The credential pair rule ------------------------------------------------------------------------
#
# A port of the shared spec's reference recognizer (generate_privacy_fixtures.py, class Reference), kept
# close to it so that both read every text the same way.


def _normalize(name):
    return name.translate(_PAIR_FOLD)


_PAIR_FOLD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz", "-_.")

_JSON_SCALAR_CHARS = frozenset("0123456789+-.eEtrufalsn")
_JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")

# The credential pair rule. Every exported string passes known-secret replacement, then the catalog's value shapes, then this rule
# (CredentialPairs at lane/traceai/java-shared-pair-rule-r3 is the reference shape): the value of every credential-named name=value,
# name: value, "name": value or --name value runs to the true end of its value and becomes the placeholder. The value end, the name
# predicate and the name caps follow that source; the rule is written here from the ruling, never from Java output.
#
# Space, for word and value ends, is Java's Character.isWhitespace: U+0009-U+000D, U+001C-U+001F and every Unicode space, line or
# paragraph separator (Zs, Zl, Zp) except the no-break spaces U+00A0, U+2007 and U+202F. U+0085 is not space. The next-pair look
# for an equals sign that is padding uses Java's \s, which is ASCII only: U+0020 and U+0009-U+000D. Positions and the bounded windows
# (8 spaces, 128 name characters, 130 for a quoted name, 512 and 1024 for user information) count code points here and UTF-16 units
# in Java: they differ only when a character outside the BMP falls inside such a window.
_PAIR_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-[]")
_PAIR_NAME_START = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_PAIR_PADDING_FOLLOWERS = frozenset("= \t\n\x0b\x0c\r,;)]}\"'")
_PAIR_LIST_HEADERS = frozenset(("cookie", "setcookie", "authorization", "proxyauthorization"))
# A name, wherever its length is bounded (a pair rule name, a quoted name, a --name, a name after a second '?'), is read through its
# last NAME_CAP characters; when the name runs on past that window the name is not decided and the pair is replaced (fail closed).
_NAME_CAP = 128
# A name after a '?' that holds more '?' marks than this is not decided either (fail closed): each '=' then reads at most
# QUESTION_CAP names of at most NAME_CAP characters, so the second '?' read stays linear with a small constant.
_QUESTION_CAP = 8
# The longest readable gap between a pair name and its separator: plain spaces only.
_GAP_CAP = 8
# The quote spellings of a quoted name: a quote or apostrophe, an escaped quote inside a JSON string, an HTML entity quote.
_ESCAPED_QUOTE, _ENTITY_QUOTE = '\\"', "&quot;"
# '=' percent-encoded, after its '%': the pair rule and the URL path pair rule read it as a separator.
_ENCODED_EQUALS = frozenset(("3D", "3d"))
# The separators between pairs inside one URL path segment.
_PATH_PAIR_SEPARATORS = frozenset(";,&")
# Whitespace spelled as a percent escape (any hex case) and the JSON string escapes of whitespace: an encoded gap between a name and
# its separator is as unreadable as the whitespace it stands for.
_ENCODED_SPACES = frozenset(("20", "09", "0A", "0B", "0C", "0D"))
_ENCODED_NBSP = "%C2%A0"
_JSON_SPACE_ESCAPES = frozenset("tnrfb")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
# A line terminator that Java's '$' (no MULTILINE) accepts before the end of the text.
_JAVA_FINAL_TERMINATORS = ("\r\n", "\n", "\r", "\u0085", "\u2028", "\u2029")
# Phase 1e (I1): a line break is never part of a --name gap; it ends the --name on its line, and the next line is read fresh.
_LINE_BREAKS = frozenset("\n\r\u0085\u2028\u2029\x0c\x0b")
# Phase 1e r2: a quoted name takes '=' and %3D as well as ':' (the Java comparison switches this off to attribute a difference).
_QUOTED_EQUALS = True
# The text rule: credential-named pairs in any text (_Catalog._pairs) and the catalog's vocabulary words. Read at each call.
# While it is off, text that begins as JSON and does not parse has its credential-named members read by _Catalog.members.
_text_rule = False


def _java_space(c):
    if c in "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f":
        return True
    if c in "\u00a0\u2007\u202f":
        return False
    return unicodedata.category(c) in ("Zs", "Zl", "Zp")


def _java_letter_or_digit(c):
    return unicodedata.category(c) in ("Lu", "Ll", "Lt", "Lm", "Lo", "Nd")


def _java_lower(c):
    # Java's Character.toLowerCase is the simple one-to-one mapping; Python's lower() is the full mapping (U+0130 becomes two).
    lowered = c.lower()
    return lowered if len(lowered) == 1 else ("i" if c == "\u0130" else c)


def _next_pair(text, start, spaced):
    """Whether another pair starts at start: [ \\t]{0,8} (spaced only), -{0,2}, a name of 1 to 128 characters that starts with a letter
    or underscore, [ ]{0,8} (spaced only), then ':' or an '=' that is not padding or an empty value. Every part is anchored and
    bounded; the parts cannot overlap, so one forward read decides it with no backtracking."""
    length, i = len(text), start
    if spaced:
        while i < length and text[i] in " \t" and i - start <= 8:
            i += 1
        if i - start > 8:
            return False
    dashes = i
    while i < length and text[i] == "-" and i - dashes <= 2:
        i += 1
    if i - dashes > 2 or i >= length or text[i] not in _PAIR_NAME_START:
        return False
    name = i
    i += 1
    while i < length and text[i] in _PAIR_NAME_CHARS and i - name < 128:
        i += 1
    if i < length and text[i] in _PAIR_NAME_CHARS:
        return False
    if spaced:
        gap = i
        while i < length and text[i] == " " and i - gap <= 8:
            i += 1
        if i - gap > 8:
            return False
    if i >= length:
        return False
    if text[i] == ":":
        return True
    if text[i] != "=":
        return False
    rest = i + 1
    # Only the last one or two characters can be a final terminator; never copy the rest of the text to find out.
    return not (rest >= length or text[rest] in _PAIR_PADDING_FOLLOWERS
                or (length - rest <= 2 and text[rest:] in _JAVA_FINAL_TERMINATORS))


def _pair_value_end(text, start, limit=None):
    """The true end of a name=value value: a pair boundary with no bracket open, or the end of the text. A value that starts with a
    private key header runs to the key's end line; a quoted value is read to its closing quote and then on like any other.

    limit (the sweep's bound; the end of the text when None) ends the read: the result is min(true end, limit). The scan
    never moves past limit; only the bounded look-ahead (_next_pair) reads past it, so the result before limit is the unbounded one."""
    length = len(text)
    limit = length if limit is None else limit
    if start >= limit:
        return limit
    if text.startswith("-----BEGIN", start):
        end = text.find("-----END", start, limit)
        if end < 0:
            return limit
        close = text.find("-----", end + 8, limit)
        return limit if close < 0 else close + 5
    first, i = text[start], start
    if first in "\"'":
        i = start + 1
        while i < limit and text[i] != first:
            i += 2 if text[i] == "\\" else 1
        if i >= limit:
            return limit
        i += 1
    depth = 0
    while i < limit:
        c = text[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(depth - 1, 0)
        elif depth == 0:
            if c in ",;\n\r" and _next_pair(text, i + 1, True):
                return i
            if c == " " and _next_pair(text, i + 1, False):
                return i
        i += 1
    return limit


def _encoded_space_width(text, end, floor):
    """The width of the encoded whitespace that ends at end, read back no further than floor, or 0: a percent escape (%20, %09,
    %0A, %0B, %0C, %0D or %C2%A0, any hex case) or a JSON string escape (\\t, \\n, \\r, \\f, \\b, or \\u and four hex digits of a
    whitespace character). A backslash that an earlier backslash escapes starts no escape. The only look back is over the backslashes
    right before the escape, which no other look reads."""
    if end - 3 >= floor and text[end - 3] == "%" and text[end - 2:end].upper() in _ENCODED_SPACES:
        return 3
    if end - 6 >= floor and text[end - 6:end].upper() == _ENCODED_NBSP:
        return 6
    width = 0
    if end - 2 >= floor and text[end - 2] == "\\" and text[end - 1] in _JSON_SPACE_ESCAPES:
        width = 2
    elif end - 6 >= floor and text[end - 6:end - 4] == "\\u" and all(c in _HEX_DIGITS for c in text[end - 4:end])\
            and chr(int(text[end - 4:end], 16)).isspace():
        width = 6
    if not width:
        return 0
    slashes = 1
    while end - width - slashes >= floor and text[end - width - slashes] == "\\":
        slashes += 1
    return width if slashes % 2 else 0


def _gap_start(text, end, floor):
    """The start of the gap that ends at end, read back no further than floor: whitespace (str.isspace, any length) and encoded
    whitespace (encoded_space_width), in any order. Each gap is read by the one separator after it, so the reads stay linear in
    the text."""
    while end > floor:
        if text[end - 1].isspace():
            end -= 1
            continue
        width = _encoded_space_width(text, end, floor)
        if not width:
            break
        end -= width
    return end


def _escape_before(text, end, floor):
    """Whether a percent escape (a '%' and two hex digits) ends at end: the read-back of a name stops there."""
    return end - 3 >= floor and text[end - 3] == "%" and text[end - 2] in _HEX_DIGITS and text[end - 1] in _HEX_DIGITS


_PERCENT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")


def _escaped_name(text, name_start, name_end, floor):
    """Phase 1e, I2: the name before a separator that ends at a percent escape, read back over name characters and %XX escapes (an
    encoded separator, %3D or %3d, ends it) and percent-decoded ONCE: (decoded, undecided), or None when the name does not end at an
    escape. name_start is where the plain read-back (which stops at any escape, 1d item 1) stopped. The name ends at an escape when a
    %XX other than %3D / %3d is right before name_end, or when the plain read-back stopped at a %25 escape (double encoding: "%255D"). The pair is undecided
    when a %XX remains after the one decode, when the read found no letter, digit or underscore, or when the name runs on past
    NAME_CAP characters."""
    if not ((_escape_before(text, name_end, floor) and text[name_end - 2:name_end] not in _ENCODED_EQUALS) or
            (name_start > floor and _escape_before(text, name_start, floor) and text[name_start - 2:name_start] == "25")):
        # No name ends here (an encoded separator right before this separator, as in %3D%3D, leaves no name at all).
        return None
    start = name_end
    while start > floor and name_end - start < _NAME_CAP:
        if _escape_before(text, start, floor):
            if text[start - 2:start] in _ENCODED_EQUALS:
                break
            start -= 3
        elif text[start - 1] in _PAIR_NAME_CHARS:
            start -= 1
        else:
            break
    overflow = name_end - start >= _NAME_CAP and start > floor and (text[start - 1] in _PAIR_NAME_CHARS or _escape_before(text, start, floor))
    decoded = unquote(text[start:name_end])
    undecided = overflow or bool(_PERCENT_ESCAPE.search(decoded)) or not any(ch.isalnum() or ch == "_" for ch in decoded)
    return decoded, undecided


_DATA_LINE = re.compile(r"[\r\n]+([A-Za-z0-9+/_=\-]+)")
_BASE64_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/_-")


_BASE64_INDEX = {c: k for k, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")}
_BASE64_INDEX.update({"-": 62, "_": 63})


def _padding(body, pad, base64, padded, count):
    """Whether pad '=' characters after body are trailing base64 padding (phase 1e, I4): the URI is ;base64, no padding came before,
    one or two '=', the base64 characters read so far, body and the padding are a multiple of four, the last character before the
    padding is a canonical one (its unused low bits are zero) and the line is no single-dash flag ("-api_key=")."""
    if not base64 or padded or pad > 2 or not body or body.startswith("-") or (count + len(body) + pad) % 4:
        return False
    return _BASE64_INDEX[body[-1]] % (4 if pad == 1 else 16) == 0


def _data_uri_end(text, start, end):
    """Phase 1e, I4: the end of the data URI that DATA matched at text[start:end]. A base64 continuation line belongs to it only if its
    '=' characters are trailing base64 padding: the URI is ;base64, the '=' run (one or two) ends the line, no padding came before,
    and the base64 characters read so far and the padding are a multiple of four. A line followed by ':' or %3D is a pair name, never
    base64 (no rule leaves a separator unread at the end of the text it consumed). The match is cut before the first line that does
    not belong; the text after the cut is read as any other text."""
    head = start + 5
    while head < end and text[head] not in "\r\n":
        head += 1
    metadata, comma, payload = text[start + 5:head].partition(",")
    base64 = bool(comma) and metadata.lower().endswith(";base64")
    decoded = unquote(payload)
    count, padded = sum(1 for ch in decoded if ch in _BASE64_ALPHABET), "=" in decoded
    position = head
    while position < end:
        line = _DATA_LINE.match(text, position, end)
        if line is None:
            break
        after, gap = line.end(), line.end()
        while gap < len(text) and (_dashes_space(text[gap]) or _encoded_space_ahead(text, gap)):
            gap += _encoded_space_ahead(text, gap) or 1
        if gap < len(text) and (text[gap] in "=:" or text[gap:gap + 3] in ("%3D", "%3d")):
            break   # a name, a gap and a separator: a pair, never base64
        body = line.group(1).rstrip("=")
        pad = len(line.group(1)) - len(body)
        if body.startswith("--") or "=" in body or (pad and not _padding(body, pad, base64, padded, count)):
            break   # a --name line, an '=' inside the line, or an '=' that is not trailing base64 padding
        count, padded, position = count + len(body), padded or bool(pad), after
    return position


def _scan_text(pattern, text):
    """The matches of pattern (DATA, or TEXT with its data group) in text, left to right and not overlapping, as re.sub and
    re.finditer read them, with each data URI cut by data_uri_end (I4): (start, end, group name)."""
    position = 0
    while position <= len(text):
        match = pattern.search(text, position)
        if match is None:
            return
        name = match.lastgroup if pattern.groupindex else "data"
        end = _data_uri_end(text, match.start(), match.end()) if name == "data" else match.end()
        yield match.start(), end, name
        position = end if end > match.start() else match.start() + 1


def _substitute(pattern, text, replace):
    """re.sub over scan_text: replace(original, group name) gives each match's text."""
    out, copied = [], 0
    for start, end, name in _scan_text(pattern, text):
        out.append(text[copied:start])
        out.append(replace(text[start:end], name, start))
        copied = end
    out.append(text[copied:])
    return "".join(out)


def _dashes_space(c):
    """Whether c belongs to the gap after a --name (phase 1e, I1): any str.isspace character that is not a line break, NBSP included.
    A line break ends the --name on its line."""
    return c.isspace() and c not in _LINE_BREAKS


def _word_space(c):
    """Whether c ends a --name's value word (phase 1e, I1): any str.isspace character. A small function so that the Java comparison
    can switch the item off (the agent ends the word at Character.isWhitespace, java_space)."""
    return c.isspace()


def _encoded_control(text, start, width):
    """Whether the encoded whitespace of width at start (encoded_space_ahead) stands for a control character (phase 1e, I5): %09,
    %0A, %0B, %0C and %0D in any hex case, the JSON escapes \\t \\n \\r \\f \\b, and a \\u escape of a control. %20, %C2%A0 and a \\u
    escape of a space or separator are encoded spaces, not controls."""
    if text[start] == "%":
        return width == 3 and text[start + 1:start + 3] != "20"
    if width == 2:
        return True
    return unicodedata.category(chr(int(text[start + 2:start + 6], 16))) == "Cc"


def _separator_at(text, k):
    """The width of the pair separator at k ('=', ':' that does not open "://", or %3D / %3d), or 0 (phase 1e, I1)."""
    c = text[k]
    if c == "=" or (c == ":" and not text.startswith("//", k + 1)):
        return 1
    return 3 if c == "%" and text[k + 1:k + 3] in _ENCODED_EQUALS else 0


# the JSON escapes of '=' and ':' after their backslash run, any hex case. The pair rule's sweep reads them as separators.
_ESCAPED_SEPARATOR_TAILS = ("d", "D", "a", "A")


def _escaped_separator_width(text, i):
    """the width of a JSON-escaped '=' or ':' that starts at i, or 0. The separator is a run of one or more backslashes (JSON
    escaping at any nesting depth) followed by the five characters u003d, u003D, u003a or u003A; the width is the run and those five
    characters. Only the sweep reads it (_Catalog.sweep, run once on each final exported string); _separator_at, line_starts_pair,
    _dashes_separator, _data_uri_end and _consumed_end never do. Unlike ':', an escaped ':' before "//" is a separator too (it can only
    over-redact)."""
    j = i
    while j < len(text) and text[j] == "\\":
        j += 1
    if j > i and text[j:j + 4] == "u003" and text[j + 4:j + 5] in _ESCAPED_SEPARATOR_TAILS:
        return j - i + 5
    return 0


def _separator_value_end(text, k, size, limit=None):
    """The true end of the value of the pair whose separator (of size) is at k, as the separator branch reads it: up to 8 spaces after
    the separator, then pair_value_end, or the line end after a list header name (read back over name characters). With a limit (the
    sweep's bound) the result is min(true end, limit) and no scan moves past limit."""
    limit = len(text) if limit is None else limit
    value = k + size
    while value < len(text) and value - k - size < 8 and text[value] == " ":
        value += 1
    name = k
    while name > 0 and k - name < _NAME_CAP and text[name - 1] in _PAIR_NAME_CHARS:
        name -= 1
    if _normalize(text[name:k]) in _PAIR_LIST_HEADERS:
        while value < limit and text[value] not in "\n\r":
            value += 1
        return min(value, limit)
    return _pair_value_end(text, value, limit)


def _pair_name_end(text, val_start, escaped):
    """The end of the pair's name (the start of its pre-separator gap) for a pair value starting at val_start."""
    pos = val_start
    if escaped:
        while pos > 0 and val_start - pos < 8 and text[pos - 1] == " ":
            pos -= 1
        if pos >= 6 and text[pos - 5:pos] in ("u003d", "u003D", "u003a", "u003A") and text[pos - 6] == "\\":
            pos -= 5
            while pos > 0 and text[pos - 1] == "\\":
                pos -= 1
            return _gap_start(text, pos, 0)
        return pos
    while pos > 0:
        if text[pos - 1].isspace():
            pos -= 1
            continue
        width = _encoded_space_width(text, pos, 0)
        if not width:
            break
        pos -= width
    if pos > 0 and text[pos - 1] in "=:":
        return _gap_start(text, pos - 1, 0)
    if pos >= 3 and text[pos - 3] == "%" and text[pos - 2:pos] in _ENCODED_EQUALS:
        return _gap_start(text, pos - 3, 0)
    return pos


def _separator_touched_pairs(text, pair_edits, secret_spans, escaped):
    """Keep pre-secret pair edits whose separator (or pre-separator gap / value) is ended at or crossed by a secret edit."""
    if not pair_edits or not secret_spans:
        return []
    kept, j, count = [], 0, len(secret_spans)
    for start, end, replacement in pair_edits:
        if start >= end:
            continue
        name_end = _pair_name_end(text, start, escaped)
        while j < count and secret_spans[j][1] < name_end:
            j += 1
        if j < count and secret_spans[j][0] < end:
            kept.append((start, end, replacement))
    return kept


def _consumed_end(text, start, stop, decide, limit=None):
    """Phase 1e, I1 (general invariant): no rule leaves an '=', ':' or %3D unread at the end of the text it consumed. While
    text[start:stop] ends at a separator that is a credential or undecided pair (decide(k, size, floor) gives that pair's value end,
    or -1), the replacement runs on to that pair's value end. Each step moves forward.

    A limit below the end of the text (the sweep's bound) ends the read once the replacement reaches it: every later step
    would only move on past it, so the result is min(unbounded end, limit), and each decide reads with the same limit. With no limit
    (the base pass) every step is taken as before, the last decide at the end of the text included."""
    length = len(text)
    limit = length if limit is None else limit
    while stop > start:
        if limit < length and stop >= limit:
            return limit
        if text[stop - 1] in "=:" and _separator_at(text, stop - 1):
            size = 1
        elif stop - 3 >= start and _separator_at(text, stop - 3) == 3:
            size = 3
        else:
            return stop
        end = decide(stop - size, size, start, limit=limit)
        if end <= stop:
            return stop
        stop = end
    return stop


def _dashes_colon_at(text, value):
    """The index of the ':' that ends a --name's gap and starts its value, or -1: that ':' is the pair's separator, never the start of
    "://" user information."""
    return value if text[value] == ":" else -1


def _encoded_space_ahead(text, start):
    """The width of the encoded whitespace (percent escape or JSON string escape, as encoded_space_width) that starts at start, or 0."""
    if text.startswith("%", start):
        if text[start + 1:start + 3].upper() in _ENCODED_SPACES:
            return 3
        return 6 if text[start:start + 6].upper() == _ENCODED_NBSP else 0
    if text.startswith("\\", start):
        if text[start + 1:start + 2] in _JSON_SPACE_ESCAPES and text[start + 1:start + 2]:
            return 2
        digits = text[start + 2:start + 6]
        if text[start + 1:start + 2] == "u" and len(digits) == 4 and all(c in _HEX_DIGITS for c in digits) and chr(int(digits, 16)).isspace():
            return 6
    return 0


def _dashes_separator(text, start):
    """Whether the word after a --name and its gap starts with a separator ('=', ':' or %3D): the pair is then read at the separator,
    as name<gap>=value with the gap rule, not by the --name rule."""
    return start < len(text) and (text[start] in "=:" or (text[start] == "%" and text[start + 1:start + 3] in _ENCODED_EQUALS))


def _flag_dashes(text, i):
    """The dashes of a flag that starts at i (phase 1e r2): 2 for "--", 1 for a single dash followed by a name start (a letter or an
    underscore), else 0. Whether a single-dash flag is a pair is decided by its name: a full credential name of at least two
    characters, never a short flag."""
    if text.startswith("--", i):
        return 2
    return 1 if text.startswith("-", i) and text[i + 1:i + 2] in _PAIR_NAME_START and text[i + 1:i + 2] else 0


def _readable_gap(text, start, end):
    """Whether the gap text[start:end] between a name and its separator is readable: 0 to GAP_CAP plain spaces (U+0020). Any other
    whitespace, encoded whitespace included, or more spaces, leaves the name undecided (its value is replaced)."""
    return end - start <= _GAP_CAP and all(text[k] == " " for k in range(start, end))


def _quote_before(text, end):
    """The quote spelling that ends at end: the HTML entity &quot;, an escaped quote (a quote after an odd run of backslashes, read
    back at most NAME_CAP characters), a quote or an apostrophe; or None."""
    if end >= len(_ENTITY_QUOTE) and text.startswith(_ENTITY_QUOTE, end - len(_ENTITY_QUOTE)):
        return _ENTITY_QUOTE
    if end < 1 or text[end - 1] not in "\"'":
        return None
    if text[end - 1] == '"':
        slashes = 0
        while end - 2 - slashes >= 0 and text[end - 2 - slashes] == "\\" and slashes < _NAME_CAP:
            slashes += 1
        if slashes % 2:
            return _ESCAPED_QUOTE
    return text[end - 1]


def _json_name(text, colon):
    """A quoted name that ends, after a whitespace gap, before the colon: (opening, quote, close, overflow), or None.

    quote is the spelling that closes the name at close (see quote_before); the name is text[opening + len(quote):close]. The opening
    quote is looked for only within the 130 characters before the closing one, never back to the start of the text. When that window
    ends inside the text without one, the name is longer than the cap and is not read: overflow is true and opening is -1. A gap
    that is not readable (readable_gap: a tab or any other whitespace but U+0020, or more than GAP_CAP spaces) leaves the name
    undecided: overflow is true too, and the value is replaced."""
    end = _gap_start(text, colon, 0)
    quote = _quote_before(text, end)
    if quote is None or (len(quote) == 1 and end < 3):
        return None
    close = end - len(quote)
    floor = max(0, close - 130)
    opening = text.rfind(quote, floor, close)
    if opening >= 0:
        return opening, quote, close, not _readable_gap(text, end, colon)
    return (-1, quote, close, True) if floor > 0 else None


def _json_string_end(text, start, limit=None):
    """The index after a quoted string that starts at start (a backslash escapes the next character), or the end of the text. With a
    limit (the sweep's bound) the result is min(that index, limit) and the scan stops at limit."""
    limit = len(text) if limit is None else limit
    quote = text[start]
    i = start + 1
    while i < limit:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return i + 1
        i += 1
    return limit


def _json_member_boundary(text, end):
    """Whether only optional space and then ',', '}', ']' or the end of the text follow end."""
    while end < len(text) and _java_space(text[end]):
        end += 1
    return end >= len(text) or text[end] in ",}]"


def _escaped_string_end(text, start, limit=None):
    """The index after an escaped JSON string inside a JSON string (\\"...\\") that starts at start, or the end of the text. The text is
    read one escape level down: \\\\ is a backslash of the inner string, which escapes the inner character after it, and the first \\"
    that no inner backslash escapes closes the string. With a limit (the sweep's bound) the result is min(that index,
    limit) and the scan stops at limit."""
    length, i, inner_escape = len(text), start + len(_ESCAPED_QUOTE), False
    limit = length if limit is None else limit
    while i < limit:
        if text[i] == "\\" and i + 1 < length:
            outer, i = text[i + 1], i + 2
            if inner_escape:
                inner_escape = False
            elif outer == "\\":
                inner_escape = True
            elif outer == '"':
                return min(i, limit)
        else:
            i += 1
            inner_escape = False
    return limit


def _entity_string_end(text, start, limit=None):
    """The index after a string quoted with &quot; that starts at start (a backslash escapes the next character or &quot;), or the end
    of the text. With a limit (the sweep's bound) the result is min(that index, limit) and the scan stops at limit."""
    length, i, size = len(text), start + len(_ENTITY_QUOTE), len(_ENTITY_QUOTE)
    limit = length if limit is None else limit
    while i < limit:
        if text[i] == "\\":
            i += 1 + (size if text.startswith(_ENTITY_QUOTE, i + 1) else 1)
        elif text.startswith(_ENTITY_QUOTE, i):
            return min(i + size, limit)
        else:
            i += 1
    return limit


def _json_value_end(text, start, list_header=False, quote='"', limit=None):
    """The end of the value of a quoted credential name (the JSON quoted-name ruling).

    (a) A quoted string ends at its closing quote; under a name quoted with &quot; or with an escaped quote (\\"), a value that opens
    with the same spelling is a string that it closes. (b) A number, true, false or null ends there only when optional space and then
    ',', '}', ']' or the end of the text follow it. (c) Anything else (an object or array included) is prose: the value runs to its
    true end, as for name=value, which for a list header (cookie, set-cookie, authorization, proxy-authorization) is the line end.

    With a limit (the sweep's bound) the result is min(that end, limit) and no scan moves past limit."""
    length = len(text)
    if start >= length:
        return start
    limit = length if limit is None else limit
    if start >= limit:
        return limit
    if quote == _ENTITY_QUOTE and text.startswith(_ENTITY_QUOTE, start):
        return _entity_string_end(text, start, limit)
    if quote == _ESCAPED_QUOTE and text.startswith(_ESCAPED_QUOTE, start):
        return _escaped_string_end(text, start, limit)
    first = text[start]
    if first in "\"'":
        return _json_string_end(text, start, limit)
    # The scalar is read only over characters a number or literal can hold, so the probe never runs past this pair's value; Java's
    # scalar runs to the next of ',', '}', ']', space, tab, CR or LF, so anything else after the run makes it no JSON scalar.
    end = start
    while end < limit and text[end] in _JSON_SCALAR_CHARS:
        end += 1
    if end >= limit:
        # The run reaches the limit (with no limit, the end of the text): every reading below ends at or past it, since a scalar
        # character is no line break and no _pair_value_end boundary.
        return limit
    if (end >= length or text[end] in ",}] \t\r\n") and _json_member_boundary(text, end):
        scalar = text[start:end]
        if scalar in ("true", "false", "null") or _JSON_NUMBER.match(scalar):
            return end
    if list_header:
        while start < limit and text[start] not in "\n\r":
            start += 1
        return start
    return _pair_value_end(text, start, limit)



class _EmitBudget(_Budget):
    """Exhaustion that masks the enclosing exported value, not just one member."""


class _PathBudget(_EmitBudget):
    """A name of more than limits.max_depth components: the whole exported value becomes the placeholder (fail closed)."""


class _TextBudget(_PathBudget):
    """A read of the walk's text step (the joined edits, the overlap union) exhausts the text budget (limits.max_text_chars) it is
    charged to, or the overlap union cannot carry a run through a step: the whole exported value becomes the placeholder (fail
    closed), as for the name path budget."""


class _Span(tuple):
    """A span (start, end) the catalog replaced, by position. omission is true for an omission the catalog wrote (a data URI or a
    media value), false for a placeholder. The kind is recorded when the span is written, never read back from its text."""

    def __new__(cls, start, end, omission=False):
        span = tuple.__new__(cls, (start, end))
        span.omission = omission
        return span


def _unquote_plus_positions(raw_value):
    """Decode a query value like unquote_plus, returning (decoded, raw_starts, raw_ends)
    where [raw_starts[j], raw_ends[j]) is the exact slice of raw_value for decoded[j]."""
    out, starts, ends = [], [], []
    buf, b_starts, b_ends = bytearray(), [], []

    def flush():
        if not buf:
            return
        i, n = 0, len(buf)
        while i < n:
            b0 = buf[i]
            if b0 < 0x80:
                size = 1
            elif 0xC2 <= b0 <= 0xDF and i + 1 < n and 0x80 <= buf[i + 1] <= 0xBF:
                size = 2
            elif 0xE0 <= b0 <= 0xEF and i + 2 < n:
                try:
                    bytes(buf[i:i + 3]).decode("utf-8")
                    size = 3
                except UnicodeDecodeError:
                    size = 1
            elif 0xF0 <= b0 <= 0xF4 and i + 3 < n:
                try:
                    bytes(buf[i:i + 4]).decode("utf-8")
                    size = 4
                except UnicodeDecodeError:
                    size = 1
            else:
                size = 1
            ch = bytes(buf[i:i + size]).decode("utf-8", "replace")
            for c in ch:
                out.append(c)
                starts.append(b_starts[i])
                ends.append(b_ends[i + size - 1])
            i += size
        buf.clear()
        b_starts.clear()
        b_ends.clear()

    i, n = 0, len(raw_value)
    while i < n:
        ch = raw_value[i]
        if ch == "+":
            buf.append(0x20)
            b_starts.append(i)
            b_ends.append(i + 1)
            i += 1
        elif ch == "%" and i + 2 < n:
            h1, h2 = raw_value[i + 1], raw_value[i + 2]
            if h1 in "0123456789abcdefABCDEF" and h2 in "0123456789abcdefABCDEF":
                buf.append(int(raw_value[i + 1:i + 3], 16))
                b_starts.append(i)
                b_ends.append(i + 3)
                i += 3
                continue
            flush()
            out.append(ch)
            starts.append(i)
            ends.append(i + 1)
            i += 1
        else:
            flush()
            out.append(ch)
            starts.append(i)
            ends.append(i + 1)
            i += 1
    flush()
    return "".join(out), starts, ends


class _Rewrite:
    """An output text built from kept and replaced pieces, recording by position every span the catalog replaced (each placeholder
    and each data URI omission it writes), whether it is an omission, and the exact source edits (start, end, replacement)."""

    def __init__(self, reference):
        self.reference, self.parts, self.spans, self.length = reference, [], [], 0
        self.src_pos, self.edits = 0, []

    def keep(self, text):
        self.parts.append(text)
        self.length += len(text)
        self.src_pos += len(text)

    def put(self, text, omission=False, src_len=0):
        self.spans.append(_Span(self.length, self.length + len(text), omission))
        self.edits.append((self.src_pos, self.src_pos + src_len, text))
        self.parts.append(text)
        self.length += len(text)
        self.src_pos += src_len

    def region(self, text, runs=(), raw_value=None):
        """Write a part of a URL (the path, the fragment, a decoded query value): each run (start, end) of runs, sorted and disjoint
        (an empty run inserts the placeholder), becomes the placeholder, and each data URI in the original text its omission. Data
        URIs are read in the original text, so a placeholder never cuts one short: where a run and a data URI overlap, the run's
        placeholder is written and the data URI's omission covers the rest of it. One pass over runs and data URIs."""
        data = []
        for start, end, _ in _scan_text(_DATA, text):
            replacement = self.reference.data_uri(text[start:end])
            if replacement is not None:
                data.append((start, end, replacement))
        if raw_value is not None:
            dec, raw_starts, raw_ends = _unquote_plus_positions(raw_value)
            base = self.src_pos
            position, length, d = 0, len(dec), 0
            while position < length:
                while d < len(data) and data[d][1] <= position:
                    d += 1
                if d < len(data) and data[d][0] <= position:
                    end = data[d][1]
                    r_start, r_end = base + raw_starts[position], base + raw_ends[end - 1]
                    repl = data[d][2]
                    self.spans.append(_Span(self.length, self.length + len(repl), True))
                    self.edits.append((r_start, r_end, repl))
                    self.parts.append(repl)
                    self.length += len(repl)
                    position = end
                else:
                    end = data[d][0] if d < len(data) else length
                    self.parts.append(dec[position:end])
                    self.length += end - position
                    for j in range(position, end):
                        rs, re_ = raw_starts[j], raw_ends[j]
                        if raw_value[rs:re_] != dec[j]:
                            self.edits.append((base + rs, base + re_, dec[j]))
                    position = end
            self.src_pos = base + len(raw_value)
            return
        placeholder, position, length, r, d, last = self.reference.redacted, 0, len(text), 0, 0, None
        while True:
            while r < len(runs) and runs[r][1] <= position and not runs[r][0] == runs[r][1] == position:
                r += 1
            if r < len(runs) and runs[r][0] == runs[r][1] == position:
                self.put(placeholder, src_len=0)
                last, r = ("run", r), r + 1
                continue
            while d < len(data) and data[d][1] <= position:
                d += 1
            if position >= length:
                break
            if r < len(runs) and runs[r][0] <= position:
                span_len = runs[r][1] - position
                if last != ("run", r):
                    self.put(placeholder, src_len=span_len)
                    last = ("run", r)
                else:
                    es, ee, et = self.edits[-1]
                    self.edits[-1] = (es, ee + span_len, et)
                    self.src_pos += span_len
                position = runs[r][1]
            elif d < len(data) and data[d][0] <= position:
                end = min(data[d][1], runs[r][0]) if r < len(runs) else data[d][1]
                span_len = end - position
                if last != ("data", d):
                    self.put(data[d][2], omission=True, src_len=span_len)
                    last = ("data", d)
                else:
                    es, ee, et = self.edits[-1]
                    self.edits[-1] = (es, ee + span_len, et)
                    self.src_pos += span_len
                position = end
            else:
                end = min([length] + ([runs[r][0]] if r < len(runs) else []) + ([data[d][0]] if d < len(data) else []))
                self.keep(text[position:end])
                position, last = end, None

    def result(self):
        return "".join(self.parts), self.spans


def _replace_runs(value, runs, spans, replacement=_REDACTED):
    """Replace each (start, end) of runs (sorted, disjoint) with the placeholder. A span a run overlaps is dropped; the others move."""
    if not runs:
        return value, spans
    out, moved, copied, shift, k = [], [], 0, 0, 0
    for start, end in runs:
        while k < len(spans) and spans[k][1] <= start:
            moved.append(_Span(spans[k][0] + shift, spans[k][1] + shift, getattr(spans[k], "omission", False)))
            k += 1
        while k < len(spans) and spans[k][0] < end:
            k += 1
        out.append(value[copied:start])
        out.append(replacement)
        copied = end
        shift += len(replacement) - (end - start)
    moved.extend(_Span(span[0] + shift, span[1] + shift, getattr(span, "omission", False)) for span in spans[k:])
    out.append(value[copied:])
    return "".join(out), moved


def _unicode_unit(text, i):
    digits = text[i + 2:i + 6]
    if text.startswith("\\u", i) and len(digits) == 4 and all(c in _HEX_DIGITS for c in digits):
        return int(digits, 16)
    return None


def _json_escape(text, i):
    """One scalar and the next source position. None marks an invalid escape, including a complete lone surrogate."""
    short = json.decoder.BACKSLASH.get(text[i + 1:i + 2])
    if short is not None:
        return short, i + 2
    unit = _unicode_unit(text, i)
    if unit is None:
        return None, i + 1
    if 0xD800 <= unit <= 0xDBFF:
        low = _unicode_unit(text, i + 6)
        if low is not None and 0xDC00 <= low <= 0xDFFF:
            return chr(0x10000 + ((unit - 0xD800) << 10) + low - 0xDC00), i + 12
    return (None if 0xD800 <= unit <= 0xDFFF else chr(unit)), i + 6


def _spelling_view(text):
    """Offsets include the end sentinel: view[i:j] owns exactly text[offset[i]:offset[j]]."""
    chars, offsets, blocked = [], array('I', [0]), bytearray()
    i = 0
    while i < len(text):
        c = text[i]
        marker = _STABLE_MARKER.match(text, i) if c == '<' else None
        if marker is not None:
            c, end = None, marker.end()
        elif c == '\\':
            c, end = _json_escape(text, i)
        else:
            end = i + 1
        if c is None:
            chars.append(text[i:end])
            offsets.extend(range(i + 1, end + 1))
            blocked.extend(b'\1' * (end - i))
        else:
            chars.append(c)
            offsets.append(end)
            blocked.append(0)
        i = end
    return ''.join(chars), offsets, blocked


def _secret_matches(text, secret, start, end, overlapping=False):
    step = 1 if overlapping else len(secret)
    found = text.find(secret, start, end)
    while found >= 0:
        yield found
        found = text.find(secret, found + step, end)


@functools.lru_cache(maxsize=4)
def _piece_index(secrets: Tuple[str, ...]) -> Tuple[Dict[str, List[int]], Tuple[int, ...]]:
    """For _occurring, by position in secrets: the ones that hold each piece of _PIECE characters within their first eight, and
    the ones too short to be found by a piece."""
    pieces: Dict[str, List[int]] = {}
    for number, secret in enumerate(secrets):
        if len(secret) >= SECRET_MIN_LENGTH:
            for start in range(_PIECE_STEP):
                pieces.setdefault(secret[start:start + _PIECE], []).append(number)
    return pieces, tuple(number for number, secret in enumerate(secrets) if len(secret) < SECRET_MIN_LENGTH)


def _occurring(text: str, secrets: Tuple[str, ...]) -> List[str]:
    """The secrets that occur in text, in their order.

    Many secrets are looked up in one pass: text is read in pieces of six characters, one at every third position. A secret of
    eight characters or more that occurs in text holds one of these pieces whole, at its first, second or third character, so
    only secrets with such a piece are searched for."""
    if len(secrets) <= _FEW_SECRETS:
        return [secret for secret in secrets if secret in text]
    pieces, short = _piece_index(tuple(secrets))
    numbers = set(short)
    for piece in {piece for start in range(0, len(text) - _PIECE + 1, _PIECE_STEP)
                  if (piece := text[start:start + _PIECE]) in pieces}:
        numbers.update(pieces[piece])
    return [secrets[number] for number in sorted(numbers) if secrets[number] in text]


def _spelling_secret_edits(view, offsets, blocked, secrets, replacement):
    secrets = _occurring(view, secrets)
    if not secrets:
        return
    # Keep only the longest match at each start, not a list to sort per occurrence.
    reach = None
    for region in re.finditer(b'\x00+', blocked):
        for secret in secrets:
            for start in _secret_matches(view, secret, *region.span(), overlapping=True):
                if reach is None:
                    reach = array('I', [0]) * len(view)
                reach[start] = max(reach[start], start + len(secret))
    if reach is not None:
        for start, end in enumerate(reach):
            if end:
                yield offsets[start], offsets[end], replacement


def _merged_edits(*streams):
    """A fixed number of start-ordered streams. Overlaps own their union; adjacent edits stay separate."""
    pending = None
    for start, end, replacement in heapq.merge(*streams):
        if pending is not None:
            first, last, previous = pending
            if start < last:
                pending = first, max(last, end), previous if previous == replacement else _REDACTED
                continue
            yield pending
        pending = start, end, replacement
    if pending is not None:
        yield pending


def _project_markers(view, offsets, edits):
    """Recognition-only projection: a new marker owns its whole source edit. Never unescape the projection."""
    chars, projected, markers = [], array('I', [0]), []
    copied = k = 0
    for start, end, replacement in edits:
        while offsets[k] < start:
            k += 1
        if offsets[k] != start:
            raise _EmitBudget('cannot project a partial escape')
        chars.append(view[copied:k])
        projected.extend(offsets[copied + 1:k + 1])
        while offsets[k] < end:
            k += 1
        if offsets[k] != end:
            raise _EmitBudget('cannot project a partial escape')
        first = len(projected) - 1
        chars.append(replacement)
        projected.extend([start] * (len(replacement) - 1))
        projected.append(end)
        markers.append((first, len(projected) - 1))
        copied = k
    chars.append(view[copied:])
    projected.extend(offsets[copied + 1:])
    return ''.join(chars), projected, markers


def _apply_edits(text, edits):
    parts, copied = [], 0
    for start, end, replacement in edits:
        parts.extend((text[copied:start], replacement))
        copied = end
    if not parts:
        return text
    parts.append(text[copied:])
    return ''.join(parts)


def _raw_secret_runs(text, secrets, placeholder):
    """The runs (start, end) of text that the raw known-secret pass of _Catalog.text replaces, by position: secrets longest first
    (then by text), each found left to right without overlap in every stretch of text that holds no placeholder and no run an
    earlier secret took. Replacing these runs with the placeholder gives that pass's result on the same text."""
    taken, found = [], text.find(placeholder)
    while found >= 0:
        taken.append((found, found + len(placeholder)))
        found = text.find(placeholder, found + len(placeholder))
    runs = []
    present = {s for s in _occurring(text, secrets) if len(s) >= SECRET_MIN_LENGTH and s != placeholder}
    for secret in sorted(present, key=lambda s: (-len(s), s)):
        free, position = [], 0
        for start, end in sorted(taken + runs):
            if start > position:
                free.append((position, start))
            position = max(position, end)
        free.append((position, len(text)))
        for first, last in free:
            for at in _secret_matches(text, secret, first, last):
                runs.append((at, at + len(secret)))
    return sorted(runs)


def _escaped_secret_runs(view, offsets, blocked, secrets):
    """The source runs (start, end) of the escaped spellings of the known secrets in a spelling view (_spelling_view of a text):
    every secret found at every position of the view, a match that holds a boundary dropped, and only a match whose source holds at
    least one escape kept (its source is longer than the match). Overlapping matches coalesce into one run; touching runs stay
    apart."""
    reach = None
    for secret in _occurring(view, secrets):
        for found in _secret_matches(view, secret, 0, len(view), overlapping=True):
            end = found + len(secret)
            if offsets[end] - offsets[found] > end - found and not any(blocked[found:end]):
                if reach is None:
                    reach = [0] * len(view)
                reach[found] = max(reach[found], end)
    if reach is None:
        return []
    runs, covered_start, covered_end = [], -1, -1
    for k, end in enumerate(reach):
        if end <= k:
            continue
        if k < covered_end:
            covered_end = max(covered_end, end)
            continue
        if covered_end > covered_start:
            runs.append((offsets[covered_start], offsets[covered_end]))
        covered_start, covered_end = k, end
    if covered_end > covered_start:
        runs.append((offsets[covered_start], offsets[covered_end]))
    return runs


def _secret_occurrences(text, secrets, placeholder, view=None):
    """Every occurrence of the known secrets (secrets: already filtered, eight characters or more, not the placeholder) in text,
    grouped into maximal runs of overlapping occurrences: sorted lists [start, end, raw, count]. Runs that only touch stay apart.

    - Raw occurrences: each secret found at every position (overlapping and self-overlapping matches included); one that holds a
      character of a placeholder already in text (found left to right, without overlap, as _raw_secret_runs finds them) is not kept.
    - Escaped occurrences, with view (_spelling_view of text): each secret found at every position of the view, a match that holds
      a boundary dropped, and only a match whose source holds at least one escape kept (any other match is a raw occurrence
      already); its source interval is the occurrence.
    raw is true for a run that holds at least one raw occurrence; count is the number of occurrences in the run."""
    held, found = [], text.find(placeholder)
    while found >= 0:
        held.append(found)
        found = text.find(placeholder, found + len(placeholder))
    spans = []
    for secret in _occurring(text, secrets):
        for found in _secret_matches(text, secret, 0, len(text), overlapping=True):
            end = found + len(secret)
            # The first placeholder that ends after found; the occurrence is kept when it starts at or after end.
            k = bisect.bisect_left(held, found - len(placeholder) + 1)
            if k == len(held) or held[k] >= end:
                spans.append((found, end, True))
    if view is not None:
        chars, offsets, blocked = view
        for secret in _occurring(chars, secrets):
            for found in _secret_matches(chars, secret, 0, len(chars), overlapping=True):
                end = found + len(secret)
                if offsets[end] - offsets[found] > end - found and not any(blocked[found:end]):
                    spans.append((offsets[found], offsets[end], False))
    runs = []
    for start, end, raw in sorted(spans):
        if runs and start < runs[-1][1]:
            run = runs[-1]
            run[1], run[2], run[3] = max(run[1], end), run[2] or raw, run[3] + 1
        else:
            runs.append([start, end, raw, 1])
    return runs


def _map_spans(spans, edits):
    """The image of each span (start, end) of a text (non-empty) in the text the sorted, disjoint edits (start, end, replacement)
    write from it: (start', end'), the smallest span of the written text that holds every character the span's characters became.

    A span end inside an edit's source moves to that edit's written start (a start) or written end (an end): the replacement is
    then inside the image. Every other position moves by the length change of the edits before it. An edit that writes at a
    position without reading (start == end, as the pair rule writes an empty value) is inside an image only when the span holds the
    characters on both sides of that position. Each image is read with two binary searches over the edits."""
    if not edits:
        return list(spans)
    starts, shifts = [edit[0] for edit in edits], [0]
    for start, end, replacement in edits:
        shifts.append(shifts[-1] + len(replacement) - (end - start))

    def image(position, is_end):
        character = position - 1 if is_end else position
        k = bisect.bisect_right(starts, character) - 1
        if k >= 0 and character < edits[k][1]:
            start, _, replacement = edits[k]
            return start + shifts[k] + (len(replacement) if is_end else 0)
        return character + shifts[k + 1] + (1 if is_end else 0)

    return [(image(start, False), image(end, True)) for start, end in spans]


def _past_path_limits(path: str) -> bool:
    """A path whose names are not checked: longer than PATH_LIMIT characters, or of PATH_PARTS or more
    separators."""
    return len(path) > PATH_LIMIT or path.count(".") + path.count("[") >= PATH_PARTS


class _Catalog:
    """One loaded catalog: its credential-name predicate and its media predicate."""

    def __init__(self, catalog: Mapping[str, Any]) -> None:
        normalization = catalog["normalization"]
        if normalization["case"] != "ascii_lowercase":
            raise ValueError("unsupported privacy catalog normalization")
        self._fold = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz",
                                   "".join(normalization["remove"]))
        credentials = catalog["credentials"]
        self.redacted = credentials["replacement"]
        self.patterns = tuple(item["contains"] for item in credentials["patterns"])
        by_id = {item["id"]: item["contains"] for item in credentials["patterns"]}
        self.exclusions = tuple(
            (re.compile(item["regex"]), tuple(by_id[name] for name in item.get("unless_contains_patterns", ())))
            for item in credentials["exclusions"])
        # Java's Pattern semantics, as the shared reference reads the exclusions: '.' matches no line terminator.
        self.java_exclusions = tuple(
            (re.compile(regex.pattern.replace(".", "[^\\n\\r\\u0085\\u2028\\u2029]")), guards)
            for regex, guards in self.exclusions)
        self.words = frozenset(credentials["vocabulary"]["words"])
        self.contextual = tuple(re.compile(item["path_regex"]) for item in credentials["contextual_exclusions"])
        value_shapes = [{**item, "regex": _TOKEN_SHAPE} if item["regex"] == _AUTHORIZATION_SHAPE else item
                        for item in credentials["value_shapes"]]
        self.shapes = tuple(self._shape(item) for item in value_shapes)
        # The value shapes that can hold a space, so that one of them can run on past the end of a URL.
        self.spaced_shapes = tuple(shape for item, (shape, _) in zip(value_shapes, self.shapes)
                                   if "\\s" in item["regex"])
        # The value shapes as read at a --name's value start: the value after an encoded gap is read as after a plain one,
        # where the shape's leading word boundary holds.
        self.word_shapes = tuple(re.compile(item["regex"][2:] if item["regex"].startswith("\\b") else item["regex"],
                                            re.I if "i" in item["flags"] else 0) for item in value_shapes)
        self.signed = frozenset(self.normalize(name) for name in catalog["signed_url"]["parameters"])
        media = catalog["media"]
        self.prefix_bytes = media["base64_prefix_decoded_bytes"]
        self.threshold = media["unrecognized_base64_min_chars_exclusive"]
        self.base64_fields = frozenset(media["unrecognized_base64_fields"])
        self.base64_marker = media["replacement"]
        self.media_marker = media["other_replacement"]
        self.data_base64_marker = media["data_uri"]["base64_replacement"]
        self.data_marker = media["data_uri"]["other_replacement"]
        self.signatures = tuple(
            (rule["id"], rule.get("min_chars", 0),
             tuple((test["offset"], bytes.fromhex(test["hex"]),
                    bytes.fromhex(test.get("mask", "ff" * (len(test["hex"]) // 2))))
                   for test in rule["tests"]))
            for rule in media["magic"])
        mime = media["mime_siblings"]
        self.mime_names = frozenset(mime["names"])
        self.mime_prefixes = tuple(mime["prefixes"])
        self.mime_exact = frozenset(mime["exact"])
        self.mime_payload = frozenset(mime["payload_fields"])
        image, video = media["image"], media["video"]
        self.image_types = frozenset(image["type_names"])
        self.image_modalities = frozenset(image["modality_names"])
        self.image_payload_fields = frozenset(image["payload_fields"])
        self.video_types = frozenset(video["type_names"])
        self.video_modalities = frozenset(video["modality_names"])
        audio = media["audio"]
        self.audio_fields = frozenset(audio["fields"])
        self.audio_payload = frozenset(audio["payload_fields"])
        self.audio_types = frozenset(audio["type_names"])
        self.audio_metadata = frozenset(audio["metadata_fields"])
        metrics = catalog["scalar_metrics"]
        # Declared counter key -> whether it accepts only nonnegative safe integers.
        self.metrics: Dict[str, bool] = {}
        for container in metrics["containers"]:
            typed = container.get("value_type")
            if typed not in (None, "nonnegative_safe_integer"):
                raise ValueError("unsupported scalar metric type")
            for key in container["keys"]:
                self.metrics[key] = self.metrics.get(key, False) or typed is not None
        decimal = metrics["canonical_decimal"]
        self.decimal = re.compile(decimal["regex"])
        self.decimal_keys = frozenset(decimal["keys"])
        self.decimal_max = decimal["max_chars"]
        self.decimal_base64 = decimal["base64_min_chars"]
        limits = catalog["limits"]
        self.max_depth = limits["max_depth"]
        self.max_nodes = limits["max_nodes"]
        self.max_text = limits["max_text_chars"]
        # The verdicts already given, without and with the text rule.
        self._names: Tuple[Dict[str, bool], Dict[str, bool]] = ({}, {})
        self._parts: Tuple[Dict[str, Tuple[bool, bool]], Dict[str, Tuple[bool, bool]]] = ({}, {})

    def _shape(self, item: Mapping[str, Any]) -> Tuple[Any, Any]:
        """One value shape, and what replaces a match of it."""
        if item["regex"] == _JWT_SHAPE and not item["flags"]:
            return _JwtShape(), self.redacted
        return re.compile(item["regex"], re.I if "i" in item["flags"] else 0), self.redacted

    # Names -------------------------------------------------------------------------------------

    def normalize(self, name: str) -> str:
        return name.translate(self._fold)

    def components(self, path: str) -> List[str]:
        return [part for part in _PARTS.split(path) if part and not part.isdecimal()]

    def leaf(self, path: str) -> str:
        parts = self.components(path)
        return self.normalize(parts[-1]) if parts else ""

    def credential_name(self, name: str) -> bool:
        """The one credential-name predicate: every component of a path, then the folded whole name."""
        names = self._names[_text_rule]
        known = names.get(name)
        if known is None:
            known = self._credential_name(name)
            if len(name) <= 256:
                if len(names) >= 8192:
                    names.clear()
                names[name] = known
        return known

    def _component(self, part: str) -> Tuple[bool, bool]:
        """(excluded, credential-like) for one path component, kept, as components repeat."""
        parts = self._parts[_text_rule]
        known = parts.get(part)
        if known is None:
            folded = self.normalize(part)
            excluded = self.java_excluded(folded)
            known = (excluded, not excluded and (any(pattern in folded for pattern in self.patterns)
                                                 or self.vocabulary(part)))
            if len(part) <= 256:
                if len(parts) >= 8192:
                    parts.clear()
                parts[part] = known
        return known

    def _credential_name(self, name: str) -> bool:
        # A name of more than max_depth components is not read: the whole exported value becomes the placeholder.
        self.path_budget(name)
        parts = self.components(name)
        excluded = False
        # An exclusion covers its own component only, never another credential component. The vocabulary words count as
        # the whole name or a segment of a component.
        for index, part in enumerate(parts):
            part_excluded, credential = self._component(part)
            if part_excluded or (self.contextual and any(
                    regex.fullmatch(".".join(self.normalize(item) for item in parts[:index + 1]))
                    for regex in self.contextual)):
                excluded = True
            elif credential:
                return True
        if excluded:
            return False
        folded = self.normalize(name)
        return not self.java_excluded(folded) and (any(pattern in folded for pattern in self.patterns)
                                                   or self.vocabulary(name))

    def query_name(self, name: str) -> bool:
        return self.normalize(name) in self.signed or self.credential_name(name)

    def secret_variable(self, name: str, value: str) -> bool:
        """Whether the value of an environment variable is a secret.

        A vocabulary word (``pwd``, ``pass``, ``pin``, ...) counts only as the last word of the name, and never for a
        path: ``DB_PASS`` and ``MYSQL_PWD`` hold a secret, ``SINGLE_PASS_MODE`` does not, and ``PWD`` is the name every
        shell gives the current folder.
        """
        if _PLAIN_VALUE.fullmatch(value) or (_PLACE_NAME.search(name) and _PATH_START.match(value)):
            return False
        name = _ORDINARY_WORD.sub("", name)
        if not self.credential_name(name):
            return False
        folded = self.normalize(name)
        if any(pattern in folded for pattern in self.patterns):
            return True
        last = (re.findall(r"[^\W_]+", name) or [""])[-1]
        return self.vocabulary(last) and not _PATH_START.match(value)

    # Media -------------------------------------------------------------------------------------

    def signature(self, value: str) -> Optional[str]:
        """The media signature at the start of base64 text. Decodes at most 32 bytes, never the media."""
        compact = value.replace("\r", "").replace("\n", "")
        prefix = compact[:(self.prefix_bytes * 8 + 5) // 6]
        try:
            decoded = base64.b64decode(prefix.translate(_URL_SAFE) + "=" * (-len(prefix) % 4),
                                       validate=True)[:self.prefix_bytes]
        except (ValueError, binascii.Error):
            return None
        for rule, min_chars, tests in self.signatures:
            if len(value) < min_chars:
                continue
            for offset, expected, mask in tests:
                actual = decoded[offset:offset + len(expected)]
                if len(actual) != len(expected) or any((a & m) != (e & m) for a, e, m in zip(actual, expected, mask)):
                    break
            else:
                return rule
        return None

    def hint(self, name: str, value: Any) -> Tuple[bool, bool, bool]:
        """The (media, audio, image) context a MIME, type or modality value gives its parent object."""
        folded = self.leaf(name)
        if folded not in self.mime_names and folded not in ("type", "modality"):
            return _NO_HINT
        if type(value) is list:
            found = [self._hint(folded, item) for item in value if type(item) is str]
            return any(h[0] for h in found), any(h[1] for h in found), any(h[2] for h in found)
        if type(value) is not str:
            return _NO_HINT
        return self._hint(folded, value)

    def _hint(self, folded: str, value: str) -> Tuple[bool, bool, bool]:
        mime = value.split(";", 1)[0].strip().lower()
        if folded in self.mime_names:
            media = mime in self.mime_exact or any(mime.startswith(prefix) for prefix in self.mime_prefixes)
            return media, mime.startswith("audio/"), mime.startswith("image/")
        if folded == "type":
            # Image and video types establish media context; audio types establish audio context.
            kind = self.normalize(mime)
            image = kind in self.image_types
            return image or kind in self.video_types, self.normalize(value) in self.audio_types, image
        image = mime in self.image_modalities
        return image or mime in self.video_modalities, False, image

    @staticmethod
    def hint_parent(path: str) -> str:
        parts = [part for part in _PARTS.split(path) if part]
        while parts and parts[-1].isdecimal():
            parts.pop()
        return ".".join(parts[:-1])

    def index_hints(self, items: Iterable[Tuple[str, Any]], path: str = "",
                    hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = None) -> Dict[str, Tuple[bool, bool, bool]]:
        """One hint index for native and flattened objects, attributes and query pairs.

        Pairs rather than a mapping, so duplicate query hints combine instead of the last one winning.
        """
        indexed = dict(hints or {})
        for name, item in items:
            full_name = path + "." + name if path else name
            if type(item) is str or (type(item) is list and any(type(value) is str for value in item)):
                # The hint reads the leaf of the full name through the budgeted path parser.
                self.path_budget(full_name)
            found = self.hint(name, item)
            if found[0] or found[1]:
                parent = self.hint_parent(full_name)
                previous = indexed.get(parent, _NO_HINT)
                indexed[parent] = (previous[0] or found[0], previous[1] or found[1], previous[2] or found[2])
        return indexed

    def context(self, path: str, media: bool = False, audio: bool = False,
                hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = None) -> Tuple[bool, bool, bool]:
        """(media, audio, payload) at ``path``.

        Hints apply at their exact indexed parent; metadata fields reset inherited context. An audio
        field's own samples are payload, its named children are not, unless an explicit payload
        field starts payload ancestry, which only a metadata field ends.
        """
        hints = hints or {}
        root = hints.get("", _NO_HINT)
        media, audio = media or root[0], audio or root[1]
        payload = direct_audio = False
        prefix = ""
        for part in _PARTS.split(path):
            if not part:
                continue
            prefix = prefix + "." + part if prefix else part
            if not part.isdecimal():
                name = self.normalize(part)
                if name in self.audio_metadata:
                    media = audio = payload = False
                direct_audio = name in self.audio_fields
                audio = audio or direct_audio
                if (media and name in self.mime_payload) or (audio and name in self.audio_payload):
                    payload = True
            found = hints.get(prefix, _NO_HINT)
            media, audio = media or found[0], audio or found[1]
        return media, audio, payload or direct_audio

    def image_payload(self, path: str, hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = None) -> bool:
        """A catalog image payload field under an image type, modality or MIME declaration."""
        hints = hints or {}
        image = hints.get("", _NO_HINT)[2]
        payload = False
        prefix = ""
        for part in _PARTS.split(path):
            if not part:
                continue
            prefix = prefix + "." + part if prefix else part
            if not part.isdecimal():
                name = self.normalize(part)
                field = name in self.image_payload_fields
                if name in self.audio_metadata and not field:
                    image = payload = False
                if image and field:
                    payload = True
            image = image or hints.get(prefix, _NO_HINT)[2]
        return payload

    def scalar_metric(self, value: Any, path: str, media: bool = False, audio: bool = False,
                      hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = None) -> bool:
        """A declared usage counter's own value: the media its spelling implies (audio, bytes) does not apply.

        Only the exact complete key, a valid scalar for it, and no MIME or type hint, inherited or on
        any ancestor. Signatures, data URIs and credential rules still apply.
        """
        typed = self.metrics.get(path)
        if typed is None or media or audio:
            return False
        hints = hints or {}
        found = hints.get("", _NO_HINT)
        if found[0] or found[1]:
            return False
        prefix = ""
        for part in _PARTS.split(path):
            if not part:
                continue
            prefix = prefix + "." + part if prefix else part
            found = hints.get(prefix, _NO_HINT)
            if found[0] or found[1]:
                return False
        kind = type(value)
        if not typed:
            return kind in (bool, int, float, str)
        if kind is int:
            return 0 <= value <= _SAFE_INTEGER
        if kind is float:
            return 0 <= value <= _SAFE_INTEGER and value == int(value)
        if kind is str and path in self.decimal_keys:
            return (0 < len(value) <= self.decimal_max and self.decimal.fullmatch(value) is not None
                    and not (len(value) >= self.decimal_base64 and _BASE64.fullmatch(value))
                    and int(value) <= _SAFE_INTEGER)
        return False

    def omitted(self, value: str) -> str:
        return self.base64_marker.replace("{length}", str(len(value)))

    def media_string(self, value: str, path: str, media: bool = False, audio: bool = False,
                     hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = None, framed: bool = True) -> Optional[str]:
        """The one media predicate for text: its replacement, or None when it is not media."""
        if value == self.redacted or value == HIDDEN or _OMISSION.fullmatch(value):
            return None
        if framed:
            replacement = self.data_uri(value)
            if replacement is not None:
                return replacement
        encoded = _BASE64.fullmatch(value) is not None
        payload = self.context(path, media, audio, hints)[2] and not self.scalar_metric(value, path, media, audio, hints)
        if (encoded and self.signature(value)) or payload:
            return self.omitted(value) if encoded else self.media_marker
        if encoded and self.image_payload(path, hints):
            return self.omitted(value)
        if encoded and self.leaf(path) in self.base64_fields and len(value) > self.threshold:
            return self.omitted(value)
        return None

    def data_uri(self, value: str) -> Optional[str]:
        """A whole value that begins with data: and holds a comma is one data URI."""
        if value[:5].lower() != "data:":
            return None
        metadata, comma, payload = value[5:].partition(",")
        if not comma:
            return None
        payload = unquote(payload)  # '+' is a base64 character here, not a space.
        if metadata.lower().endswith(";base64") and (not payload or _BASE64.fullmatch(payload)):
            return self.data_base64_marker.replace("{length}", str(len(payload)))
        return self.data_marker

    def data_text(self, value: str, framed: bool = False) -> str:
        """Data URIs in text; only free text needs delimiter-limited, nonrecursive scanning."""
        if framed:
            replacement = self.data_uri(value)
            if replacement is not None:
                return replacement
        return _substitute(_DATA, value, lambda original, _name, _start: self.data_uri(original) or original)

    # URLs and text -----------------------------------------------------------------------------

    def userinfo_span(self, base: str) -> Optional[Tuple[int, int]]:
        """Where ``user:password`` of ``http(s)://user:password@`` starts, and its ``@``, read in one pass; or None."""
        scheme = _SCHEME.match(base)
        if scheme is None:
            return None
        at = base.find("@", scheme.end())
        if at < 0:
            return None
        info = base[scheme.end():at]
        if "/" in info or ":" not in info[1:-1] or any(char.isspace() for char in info):
            return None
        return scheme.end(), at

    def url_value(self, original: str, pairs: bool = True) -> str:
        """One already-framed URL; its query values are never delimited as prose. pairs: see framed_url_with_edits."""
        return self.framed_url_with_edits(original, pairs)[0]

    def is_url_value(self, value: str) -> bool:
        """The whole value is one URL, not prose that starts with one.

        A literal data URI in the query owns its delimiters, so only those values are masked for
        this check; credential and audio redaction never are, since they could hide later prose.
        """
        if _URL.fullmatch(value):
            return True
        if not _URL_START.match(value):
            return False
        target, hashmark, fragment = value.partition("#")
        base, question, raw_query = target.partition("?")
        if not question:
            return False
        pairs = []
        for pair in raw_query.split("&"):
            raw_name, equals, raw_value = pair.partition("=")
            if equals and self.data_uri(unquote_plus(raw_value)) is not None:
                raw_value = self.data_marker
            pairs.append(raw_name + equals + raw_value)
        candidate = base + question + "&".join(pairs) + hashmark + fragment
        return candidate != value and _URL.fullmatch(candidate) is not None

    def text(self, value: str, secrets: Tuple[str, ...], framed: bool = False, structured: bool = False,
             budget: Optional[List[int]] = None) -> str:
        """URLs and data URIs in text, then known secrets (longest first), then credential shapes, then the pair rule, then the
        overlap union (close_overlaps).

        ``structured`` marks the re-dumped JSON of a structured string: each of its leaf strings went through the pair
        rule on its own, so the rule does not read it again. ``budget`` is the walk's budget: the joined-edit and overlap-union
        reads are charged to its text budget, and exhaustion makes the whole exported value the placeholder.
        """
        def token(original: str, group: str, start: int) -> str:
            if group == "data":
                return self.data_text(original)
            # Keep enclosing single quotes in prose; apostrophes inside a URL are URL characters.
            closing_quote = ""
            if start and value[start - 1] == "'" and original.endswith("'"):
                original, closing_quote = original[:-1], "'"
            return self.url_value(original, start not in crossed) + closing_quote

        # Where the URLs begin that a known secret or a value shape runs on past (crossed_urls).
        crossed: FrozenSet[int] = frozenset()
        # The tokens the catalog rewrites, recorded for the overlap union only: (start, original, group, written).
        written: List[Tuple[int, str, str, str]] = []

        def recorded(original: str, group: str, start: int) -> str:
            replacement = token(original, group, start)
            if replacement != original:
                written.append((start, original, group, replacement))
            return replacement

        redacted = self.redacted
        # The overlap union (close_overlaps) reads the text as this call receives it. Each step below records its edits on the
        # text it reads, only when that text holds a run of occurrences to close; no step reads anything else for it.
        source: str = value
        steps: List[Any] = []
        # The pair rule's writes, recorded when there is a run to close.
        edits: List[Tuple[int, int, str]] = []
        if not (framed and self.is_url_value(value)):
            joined: Any = []
            view: Any = None
            if not structured:
                # An escaped spelling of a known secret that a raw replacement overlaps is replaced whole, together with that
                # replacement, before the raw steps run (joined_edits). Every other text reaches the raw steps unchanged.
                joined, view = self.joined_edits(value, secrets, budget)
                value = _apply_edits(value, joined)
            runs = self.overlap_runs(source, secrets, budget, escaped=not structured, view=view)
            joined_pairs: List[Tuple[int, int, str]] = []
            if joined and not structured:
                url_spans = [_Span(start, end) for start, end, _ in _scan_text(_TEXT, source)]
                self._pairs(source, url_spans, False, edits=joined_pairs)
                joined_pairs = _separator_touched_pairs(source, joined_pairs, [(s, e) for s, e, _ in joined], False)
            record_all = bool(runs) or bool(joined_pairs)
            if record_all:
                steps.append((source, joined, (), value))
            before = value
            if not _text_rule:
                crossed = self.crossed_urls(value, secrets)
            value = _substitute(_TEXT, value, recorded if record_all else token)
            if record_all:
                steps.append((before,) + self.catalog_edits(before, written) + (value,))
            before = value
            raw_spans = _raw_secret_runs(before, secrets, redacted) if secrets else []
            pre_pairs: List[Tuple[int, int, str]] = []
            pre_sweep: List[Tuple[int, int, str]] = []
            if not structured and raw_spans:
                self._pairs(before, (), False, edits=pre_pairs)
                pre_pairs = _separator_touched_pairs(before, pre_pairs, raw_spans, False)
                if "\\" in before:
                    self._pairs(before, (), True, edits=pre_sweep)
                    pre_sweep = _separator_touched_pairs(before, pre_sweep, raw_spans, True)
            track = record_all or bool(pre_pairs) or bool(pre_sweep)
            pair_step_start = len(steps)
            for secret in _occurring(value, secrets):
                if secret in value:
                    value = redacted.join(part.replace(secret, redacted) for part in value.split(redacted))
            if track:
                steps.append((before, [(start, end, redacted) for start, end in raw_spans], (), value))
            for shape, replacement in self.shapes:
                before = value
                value = shape.sub(replacement, value)
                if track:
                    steps.append((before, [tuple(span) + (replacement,) for span in _shape_spans(shape, before)], (), value))
            if structured:
                return self.close_overlaps(value, runs, steps)
            if not track:
                return self.credential_pairs(value)
            # credential_pairs(value), with its writes recorded.
            before = value
            self._pairs(value, (), False, edits=edits)
            value = _apply_edits(value, edits)
            steps.append((before, edits, (), value))
            value, close_writes = self._close_overlaps_edits(value, runs, steps)
            if close_writes:
                steps.append(("", close_writes, (), value))
            if joined_pairs:
                value, jp_writes = self._close_pair_edits(value, joined_pairs, steps)
                if jp_writes:
                    steps.append(("", jp_writes, (), value))
            if pre_pairs:
                value, pp_writes = self._close_pair_edits(value, pre_pairs, steps[pair_step_start:])
                if pp_writes:
                    steps.append(("", pp_writes, (), value))
            if pre_sweep:
                post_sweep: List[Tuple[int, int, str]] = []
                self._pairs(value, (), True, edits=post_sweep)
                value, _ = self._close_pair_edits(value, pre_sweep, steps[pair_step_start:], covered=post_sweep)
            return value
        # A whole URL value at a framed site: the catalog pass records by position each span it replaced; known secrets
        # and value shapes move those spans (a span one of them overlaps is gone), and the pair rule then runs over the
        # URL text, skipping only the spans still recorded. The skip never looks at placeholder text.
        runs = self.overlap_runs(source, secrets, budget, escaped=False)
        value, spans = self.framed_url(value)
        if runs:
            catalog = [] if value == source else [(0, source, "url", value)]
            steps.append((source,) + self.catalog_edits(source, catalog) + (value,))
        raw_spans = _raw_secret_runs(value, secrets, redacted) if secrets else []
        pre_pairs = []
        if raw_spans:
            self._pairs(value, spans, False, edits=pre_pairs)
            pre_pairs = _separator_touched_pairs(value, pre_pairs, raw_spans, False)
        track = bool(runs) or bool(pre_pairs)
        pair_step_start = len(steps)
        for secret in _occurring(value, secrets):
            if secret not in value:
                continue
            found_runs, offset = [], 0
            for part in value.split(redacted):
                found_runs.extend((offset + found, offset + found + len(secret))
                                  for found in _secret_matches(part, secret, 0, len(part)))
                offset += len(part) + len(redacted)
            before = value
            value, spans = _replace_runs(value, found_runs, spans, redacted)
            if track:
                steps.append((before, [(start, end, redacted) for start, end in found_runs], (), value))
        for shape, _ in self.shapes:
            shape_runs = _shape_spans(shape, value)
            before = value
            value, spans = _replace_runs(value, shape_runs, spans, redacted)
            if track:
                steps.append((before, [(start, end, redacted) for start, end in shape_runs], (), value))
        if not track:
            return self.credential_pairs(value, spans)
        # credential_pairs(value, spans), with its writes recorded.
        before = value
        self._pairs(value, spans, False, edits=edits)
        value = _apply_edits(value, edits)
        steps.append((before, edits, (), value))
        value, close_writes = self._close_overlaps_edits(value, runs, steps)
        if close_writes:
            steps.append(("", close_writes, (), value))
        if pre_pairs:
            value, _ = self._close_pair_edits(value, pre_pairs, steps[pair_step_start:])
        return value

    def secret_spans(self, text: str, secrets: Tuple[str, ...]) -> List[Tuple[int, int]]:
        """Where the known secrets stand in text, as they are and in JSON's escaped spelling."""
        known = tuple(secret for secret in secrets if len(secret) >= SECRET_MIN_LENGTH and secret != self.redacted)
        if not known:
            return []
        view = _spelling_view(text) if "\\" in text else None
        return [(run[0], run[1]) for run in _secret_occurrences(text, known, self.redacted, view)]

    def crossed_urls(self, text: str, secrets: Tuple[str, ...]) -> FrozenSet[int]:
        """Where the URLs of text begin that a known secret or a value shape crosses the start or the end of, such as a scheme and
        its value with a space between them. Of such a URL the URL pass reads the user information and the query only: replacing a
        pair of its path or its fragment could take out a part of the secret or the shape, and the rest would not be recognized."""
        spans: List[Tuple[int, int]] = []
        if _TEXT.search(text) is not None:
            spans.extend(self.secret_spans(text, secrets))
            for shape in self.spaced_shapes:
                spans.extend(_shape_spans(shape, text))
        if not spans:
            return frozenset()
        spans.sort()
        crossed = set()
        index, reach = 0, 0
        for first, last, group in _scan_text(_TEXT, text):
            # reach is the furthest end of the spans that begin before the URL.
            while index < len(spans) and spans[index][0] < first:
                reach = max(reach, spans[index][1])
                index += 1
            crosses = reach > first
            while index < len(spans) and spans[index][0] < last:
                reach = max(reach, spans[index][1])
                index += 1
            if group == "url" and (crosses or reach > last):
                crossed.add(first)
        return frozenset(crossed)

    def without_credentials_past_urls(self, text: str, secrets: Tuple[str, ...]) -> str:
        """text without the credentials that begin inside a URL and run on past its end, such as a private key or a scheme and
        its value with a space between them: the URL pass would replace the part inside the URL alone. One that shares characters
        with a known secret stays, as the secret is replaced whole later."""
        if _TEXT.search(text) is None:
            return text
        spans = self.outside_secrets(
            sorted(span for shape in self.spaced_shapes for span in _shape_spans(shape, text)), text, secrets)
        if not spans:
            return text
        urls = [(first, last) for first, last, group in _scan_text(_TEXT, text) if group == "url"]
        # reach: where the URL ends that goes on behind the credential replaced last.
        out, kept, reach, url = [], 0, 0, 0
        for start, end in spans:
            if start < kept:
                continue
            while url < len(urls) and urls[url][1] <= start:
                url += 1
            last = reach if start < reach else urls[url][1] if url < len(urls) and urls[url][0] <= start else end
            if last < end:
                out += (text[kept:start], self.redacted)
                kept, reach = end, _URL_REST.match(text, end).end()
        return "".join(out) + text[kept:] if out else text

    def outside_secrets(self, spans: List[Tuple[int, int]], text: str, secrets: Tuple[str, ...]) -> List[Tuple[int, int]]:
        """The spans (start, end) of text that share no character with a known secret."""
        if not spans:
            return spans
        # The spans of the secrets do not overlap, so only the last one that begins before a span's end can reach it.
        known = [(-1, -1)] + sorted(self.secret_spans(text, secrets))
        return [(start, end) for start, end in spans if known[bisect.bisect_left(known, (end, 0)) - 1][1] <= start]

    def behind_personal_markers(self, text: str, secrets: Tuple[str, ...]) -> str:
        """text with the credentials replaced that a URL with a marker of personal data (``http://<IP_ADDRESS>/...``) would keep:
        the user information of the URLs inside it, and a credential that runs on past its end. The URL pass reads such a URL as
        one; read up to the marker, what follows it would be text."""
        if len(text) > self.max_text or _PERSONAL_MARKER.search(text) is None:
            return text
        text = self.without_credentials_past_urls(text, secrets)
        logins = []
        for first, last, group in _scan_text(_TEXT, text):
            if group == "url" and _PERSONAL_MARKER.search(text, first, last):
                logins += [(first + start, first + end) for start, end in self.inner_logins(text[first:last])]
        out, kept = [], 0
        for start, end in self.outside_secrets(logins, text, secrets):
            if start >= kept:
                out += (text[kept:start], self.redacted)
                kept = end
        return "".join(out) + text[kept:] if out else text

    def overlap_runs(self, text, secrets, budget=None, escaped=True, view=None):
        """The runs of overlapping known-secret occurrences in text (as text() receives it) that the overlap union closes: the runs
        of _secret_occurrences that hold at least one raw occurrence. A run of escaped occurrences alone is left to export_text.
        escaped (a text that is neither a whole URL value nor a JSON document, which joined_edits reads) adds the escaped
        occurrences when the text holds a backslash, read on the spelling view joined_edits built for this same text (view), or on
        one built here when none is given.

        A text with no known secret of eight characters or more is not read. Otherwise the occurrence read is charged to the text
        budget (len(text)) exactly when one of these runs holds two or more occurrences, once per text; exhaustion raises
        _TextBudget, and the whole exported value becomes the placeholder."""
        redacted = self.redacted
        if not secrets:
            return []
        present = _occurring(text, secrets)
        if escaped and "\\" in text:
            view = view if view is not None else _spelling_view(text)
            present += _occurring(view[0], secrets)
        else:
            view = None
        filtered = tuple(sorted({s for s in present if len(s) >= SECRET_MIN_LENGTH and s != redacted}))
        if not filtered:
            return []
        runs = [run for run in _secret_occurrences(text, filtered, redacted, view) if run[2]]
        if budget is not None and any(run[3] >= 2 for run in runs):
            self.charge_text(budget, len(text), "overlapping secrets")
        return runs

    @staticmethod
    def charge_text(budget, length, what):
        """Charge a read of the walk's text step to the text budget; exhaustion makes the whole exported value the placeholder."""
        budget[1] -= length
        if budget[1] < 0:
            raise _TextBudget("privacy text budget (" + what + ")")

    def catalog_edits(self, text, written):
        """The URL and data URI catalog's rewrites of text (_substitute over _TEXT, or framed_url over a whole URL value) as edits on
        text: (edits, opaque). written holds each rewritten token (start, original, group, replacement), in order.

        A token's edits are exact when they are known by position:
        - a URL token whose userinfo and sensitive query value edits (url_edits, an enclosing closing single quote handled as in
          text()) write exactly the catalog's replacement: those edits;
        - a token the catalog replaced whole with the placeholder or an omission marker: one edit over the token.
        Any other rewrite (a URL path or fragment pair, a data URI inside a query value, anything else whose positions are not
        recorded) is one edit over the whole token, listed in opaque too. The token is the smallest unit located in the output for
        such a rewrite: a URL token as _TEXT frames it (an enclosing closing single quote stays outside it, as in text()), or the
        whole value for a whole URL value. The overlap union writes a run that meets it as one placeholder over the whole token."""
        edits, opaque = [], []
        for start, original, group, replacement in written:
            # text() keeps an enclosing closing single quote after the URL it rewrites; the quote is no part of the token's edit.
            closing = "'" if group == "url" and start and text[start - 1] == "'" and original.endswith("'") else ""
            end = start + len(original) - len(closing)
            replacement = replacement[:len(replacement) - len(closing)]
            if group == "url":
                core = original[:len(original) - len(closing)]
                rewritten, _, fine = self.framed_url_with_edits(core)
                if rewritten == replacement and _apply_edits(core, fine) == replacement:
                    edits.extend((start + first, start + last, piece) for first, last, piece in fine)
                    continue
            edits.append((start, end, replacement))
            if not _STABLE_MARKER.fullmatch(replacement):
                opaque.append((start, end))
        return edits, opaque

    def close_overlaps(self, value, runs, steps):
        """The overlap union, after every step of text(): each run of overlapping known-secret occurrences (overlap_runs, on the
        text text() received) becomes ONE placeholder in the result, and nothing outside the runs changes but the tokens the
        fail-closed rule below replaces whole.

        steps holds each step's edits on the text it read, in order: (before, edits, opaque, after), with
        _apply_edits(before, edits) == after (checked; a step that does not satisfy it fails closed: _TextBudget, and the whole
        exported value becomes the placeholder). Each run is carried through every step by position (_map_spans), so its image in
        value holds exactly what its characters became. A run is written as one placeholder over its image unless at some step one
        edit's source holds the whole run (the run is then inside that edit's placeholder, omission marker or quoted placeholder,
        and nothing of it is left).

        Fail closed: a run whose span meets an opaque catalog edit (catalog_edits: a token whose rewrite is not known by position)
        is not kept at that step, even when that edit's source holds the whole run. _map_spans moves a span end inside an edit to
        the edit's written start or end, so the run's image then holds the whole written token (the URL token, or the whole URL
        value), and the token becomes one placeholder together with the rest of the run.
        Images that overlap are written as one placeholder; images that touch stay apart. With no run, value is returned as is."""
        return self._close_overlaps_edits(value, runs, steps)[0]

    def _close_overlaps_edits(self, value, runs, steps):
        if not runs:
            return value, []
        redacted = self.redacted
        spans = [(start, end) for start, end, _, _ in runs]
        keep = [False] * len(spans)
        for before, edits, opaque, after in steps:
            if _apply_edits(before, edits) != after:
                raise _TextBudget("overlap union: a step's edits do not write its result")
            starts = [edit[0] for edit in edits]
            for i, (start, end) in enumerate(spans):
                if any(first < end and start < last for first, last in opaque):
                    # The image widens to the whole written token below; the token is replaced whole.
                    continue
                k = bisect.bisect_right(starts, start) - 1
                if (
                    k >= 0
                    and edits[k][0] <= start
                    and end <= edits[k][1]
                    and (_STABLE_MARKER.fullmatch(edits[k][2]) or (len(edits[k][2]) >= 2 and edits[k][2][0] == edits[k][2][-1] in ('"', "'") and _STABLE_MARKER.fullmatch(edits[k][2][1:-1])))
                ):
                    keep[i] = True
            spans = _map_spans(spans, edits)
        writes: List[List[int]] = []
        for (start, end), kept in zip(spans, keep):
            if kept or start >= end:
                continue
            if writes and start < writes[-1][1]:
                writes[-1][1] = max(writes[-1][1], end)
            else:
                writes.append([start, end])
        edits = [(start, end, redacted) for start, end in writes if value[start:end] != redacted]
        return _apply_edits(value, edits), edits

    def _close_pair_edits(self, value, pair_edits, steps, covered=None):
        """Close any credential-pair value left exposed because a known secret ended at or crossed its separator."""
        if not pair_edits:
            return value, []
        redacted = self.redacted
        spans = [(start, end) for start, end, _ in pair_edits]
        replacements = [replacement for _, _, replacement in pair_edits]
        keep = [False] * len(spans)
        touched = [False] * len(spans)
        for _, edits, opaque, _ in steps:
            if not edits:
                continue
            starts = [edit[0] for edit in edits]
            for i, (start, end) in enumerate(spans):
                if keep[i]:
                    continue
                if opaque and any(first < end and start < last for first, last in opaque):
                    touched[i] = True
                    continue
                k = bisect.bisect_right(starts, start) - 1
                if k >= 0 and edits[k][0] <= start and end <= edits[k][1]:
                    keep[i] = True
                    continue
                if (k >= 0 and edits[k][1] > start) or (k + 1 < len(edits) and edits[k + 1][0] < end):
                    touched[i] = True
            spans = _map_spans(spans, edits)
        if covered:
            cov_starts = [edit[0] for edit in covered]
            for i, (start, end) in enumerate(spans):
                if keep[i]:
                    continue
                k = bisect.bisect_right(cov_starts, start) - 1
                if k >= 0 and covered[k][0] <= start and end <= covered[k][1]:
                    keep[i] = True
        writes: List[List[Any]] = []
        for (start, end), kept, was_touched, rep in zip(spans, keep, touched, replacements):
            if kept or start >= end:
                continue
            written = redacted if was_touched else rep
            if writes and start < writes[-1][1]:
                writes[-1][1] = max(writes[-1][1], end)
                writes[-1][2] = redacted
            else:
                writes.append([start, end, written])
        edits = [(start, end, written) for start, end, written in writes if value[start:end] != written]
        return _apply_edits(value, edits), edits

    def joined_edits(self, text, secrets, budget=None):
        """The joined edits of a text before its raw steps (text(), a text that is not a whole URL value and not a JSON document), as
        sorted, disjoint source edits (start, end, placeholder), and the spelling view read for them (None when the text is not
        read), which overlap_runs reads again. An escaped spelling of a known secret that a raw replacement overlaps is replaced
        whole, together with that replacement, as ONE placeholder.

        All three sets are read on this same text:
        - escaped runs: the view matches of the escaped-spelling read (the same decoder, boundaries and secret filter) whose source
          holds at least one escape, overlapping ones coalesced (_escaped_secret_runs);
        - raw secret runs: the runs the raw secret pass replaces (_raw_secret_runs);
        - URL credential edits: the URL catalog's userinfo and sensitive query value edits (url_edits) of each URL token of the
          text that an escaped run overlaps, a token's enclosing single quotes and omission markers handled as in spelling_edits.
        They are merged by position (overlapping edits become one over their union; touching edits stay apart). Each merged edit
        that holds an escaped run and a raw secret run or URL credential edit is returned; nothing else is, so an escaped run that
        no raw replacement overlaps is left to export_text.

        A text with no backslash, or with no known secret of eight characters or more, is not read. Otherwise the read is charged
        to the text budget (len(text)) before the view is built; exhaustion raises _TextBudget, and the whole exported value
        becomes the placeholder."""
        redacted = self.redacted
        if "\\" not in text or not any(len(secret) >= SECRET_MIN_LENGTH and secret != redacted for secret in secrets):
            return [], None
        if budget is not None:
            self.charge_text(budget, len(text), "escaped spellings")
        view = _spelling_view(text)
        present = tuple(secret for secret in _occurring(view[0], secrets)
                        if len(secret) >= SECRET_MIN_LENGTH and secret != redacted)
        escaped = _escaped_secret_runs(view[0], view[1], view[2], present)
        if not escaped:
            return [], view
        raw = _raw_secret_runs(text, secrets, redacted)
        omissions = [match.start() for match in _OMISSION.finditer(text)]
        for start, end, group in _scan_text(_TEXT, text):
            if group != "url" or not any(first < end and start < last for first, last in escaped):
                continue
            # Enclosing single quotes in prose stay outside the token, as in text().
            if start and text[start - 1] == "'" and text[end - 1] == "'":
                end -= 1
            for first, last, _ in self.url_edits(text[start:end]):
                if first >= last:
                    continue
                source_start, source_end = start + first, start + last
                for marker in omissions:
                    if source_start <= marker < source_end:
                        source_end = marker
                        break
                if source_end > source_start:
                    raw.append((source_start, source_end))
        # Each merged group: [start, end, holds an escaped run, holds a raw replacement].
        merged: List[List[Any]] = []
        items = [(first, last, True) for first, last in escaped] + [(first, last, False) for first, last in raw]
        for first, last, is_escaped in sorted(items):
            if merged and first < merged[-1][1]:
                held = merged[-1]
                held[1], held[2], held[3] = max(held[1], last), held[2] or is_escaped, held[3] or not is_escaped
            else:
                merged.append([first, last, is_escaped, not is_escaped])
        return [(first, last, redacted) for first, last, has_escaped, has_raw in merged if has_escaped and has_raw], view

    def members(self, text: str, secrets: Tuple[str, ...] = ()) -> str:
        """Credential-named members of JSON-like text that does not parse become ``<redacted>``.

        A JSON body cut by a length limit, or the repr of a Python mapping, still names its
        credentials. One linear pass; every other character is kept as it was. A known secret that
        begins inside a member's value and runs on past its end is replaced with it, whole.
        """
        out: List[str] = []
        last = 0
        known = self.secret_spans(text, secrets)
        starts = [span[0] for span in known]
        size = len(text)
        match = _QUOTE.search(text)
        while match is not None:
            start = match.start()
            end = _quoted_end(text, start)
            if end is None:
                break
            colon = _SPACE.match(text, end).end()
            if colon < size and text[colon] == ":" and self.credential_name(text[start + 1:end - 1]):
                value = _SPACE.match(text, colon + 1).end()
                stop = _value_end(text, value)
                # The spans do not overlap, so only the last one that begins before stop can hold it.
                held = bisect.bisect_left(starts, stop) - 1
                if held >= 0 and known[held][0] >= value:
                    stop = max(stop, known[held][1])
                out.append(text[last:value])
                out.append(text[start] + self.redacted + text[start])
                last = end = stop
            match = _QUOTE.search(text, end)
        if not out:
            return text
        out.append(text[last:])
        return "".join(out)

    def quoted_media(self, text: str) -> str:
        """Media in JSON-like text that does not parse, found in one pass over its quoted strings.

        A body cut by a length limit, or the repr of a Python mapping, keeps its quoted strings and
        member names but no structure to walk. A quoted base64 value there is omitted when it starts
        with a catalog media signature, when it is longer than the catalog's threshold for
        unrecognized base64, or when it is a payload by the catalog's names: the value of an audio
        field; or of a MIME payload field, an audio payload field or an image payload field, in an
        object that a MIME, type or modality value earlier in it, or an audio field above it, gave
        that context. A hint written after its payload is not seen. Every other character is kept.
        """
        out: List[str] = []
        last = 0
        size = len(text)
        # One frame per open object or array: its bracket, the member it is the value of, and its
        # media, audio and image context. Brackets past the depth limit share the deepest frame.
        frames: List[List[Any]] = [["{", "", False, False, False]]
        deeper = 0
        member = ""  # The member the next value in the innermost object belongs to.
        match = _STRUCTURE.search(text)
        while match is not None:
            start = match.start()
            char = text[start]
            if char == "{" or char == "[":
                parent = frames[-1]
                owner = member if parent[0] == "{" else parent[1]
                media, audio, image = parent[2], parent[3], parent[4]
                if owner in self.audio_metadata:
                    media = audio = False
                    image = image and owner in self.image_payload_fields
                audio = audio or owner in self.audio_fields
                if len(frames) <= self.max_depth:
                    frames.append([char, owner, media, audio, image])
                else:
                    deeper += 1
                member = ""
                match = _STRUCTURE.search(text, start + 1)
                continue
            if char == "}" or char == "]":
                if deeper:
                    deeper -= 1
                elif len(frames) > 1:
                    frames.pop()
                member = ""
                match = _STRUCTURE.search(text, start + 1)
                continue
            end = _quoted_end(text, start)
            if end is not None:
                colon = _SPACE.match(text, end).end()
                if colon < size and text[colon] == ":":
                    member = self.leaf(text[start + 1:end - 1])
                    match = _STRUCTURE.search(text, end)
                    continue
            # A value; a string a cut left open runs to the end of the text.
            stop = size if end is None else end - 1
            frame = frames[-1]
            name = member if frame[0] == "{" else frame[1]
            value = _unescaped(text[start + 1:stop])
            if frame[0] == "{" and (name in self.mime_names or name == "type" or name == "modality"):
                found = self._hint(name, value)
                frame[2], frame[3], frame[4] = frame[2] or found[0], frame[3] or found[1], frame[4] or found[2]
            payload = (name in self.audio_fields or (frame[2] and name in self.mime_payload)
                       or (frame[3] and name in self.audio_payload) or (frame[4] and name in self.image_payload_fields))
            if (value and value != HIDDEN and _BASE64.fullmatch(value) is not None
                    and (payload or len(value) > self.threshold or self.signature(value))):
                out.append(text[last:start + 1])
                out.append(self.omitted(value))
                last = stop
            if end is None:
                break
            match = _STRUCTURE.search(text, end)
        if not out:
            return text
        out.append(text[last:])
        return "".join(out)

    def cut_text(self, text: str) -> str:
        """Text that a value length limit may have cut, already checked as complete text.

        A cut value no longer shows where media begins or ends, so, as Go's agent does, every base64
        run of eight or more characters is omitted, words and numbers included, and a data: token
        becomes its replacement even without its comma. Replacement markers stay.
        """
        def token(match: "re.Match[str]") -> str:
            original = match.group(0)
            if match.lastgroup == "data":
                return self.data_uri(original) or self.data_marker
            if match.lastgroup == "run" and len(original) >= _CUT_RUN:
                return self.omitted(original)
            return original

        return _CUT.sub(token, text)

    # The credential pair rule ------------------------------------------------------------------

    def path_budget(self, name):
        """Java's PrivacyCatalog.path budget: a name of more than max_depth components (each non-empty run between '.', '[' and ']',
        numeric ones included) is not read."""
        if name.count(".") + name.count("[") + name.count("]") >= self.max_depth and\
                sum(1 for part in re.split(r"[.\[\]]+", name) if part) > self.max_depth:
            raise _PathBudget("privacy path budget")

    def vocabulary(self, name):
        """Whether a segment of the name is one of the catalog's vocabulary words: PrivacyCatalog.vocabulary, which reads UTF-16
        units. A segment is split at every unit that is not a letter or digit (a surrogate, half of a character outside the BMP,
        is neither) and at a lowercase unit followed by an uppercase one. The words belong to the text rule."""
        if not _text_rule:
            return False
        # A segment that is a word lowercases to it unit by unit, so the word is then a substring of the lowercased name (U+0130 is
        # the one non-ASCII unit java_lower maps to one of the words' letters). Without one, no unit loop is needed.
        lowered = name.replace("\u0130", "i").lower()
        if not any(word in lowered for word in self.words):
            return False
        units = name.encode("utf-16-le")
        units = [int.from_bytes(units[k:k + 2], "little") for k in range(0, len(units), 2)]
        word, previous = [], None
        for unit in units + [ord("-")]:
            c = chr(unit)
            letter = not 0xD800 <= unit <= 0xDFFF and _java_letter_or_digit(c)
            boundary = not letter or (previous is not None and c.isupper() and previous.islower())
            if boundary and word:
                if "".join(word) in self.words:
                    return True
                word = []
            if letter:
                word.append(_java_lower(c))
            previous = None if 0xD800 <= unit <= 0xDFFF else c
        return False

    def java_excluded(self, folded):
        """excluded() with Java's Pattern semantics: '.' matches no line terminator (LF, CR, U+0085, U+2028, U+2029)."""
        return any(regex.fullmatch(folded) and not any(marker in folded for marker in guards)
                   for regex, guards in self.java_exclusions)

    def pair_name(self, name):
        """A credential name for the pair rule, with the command-line and bracket spellings undone first: --password,
        -Ddb.password and user[password]."""
        if not name:
            return False
        stripped = name.lstrip("-")
        if stripped.startswith("D") and len(stripped) > 1 and name.startswith("-D"):
            stripped = stripped[1:]
        stripped = stripped.replace("[", ".").replace("]", ".")
        return bool(stripped) and (self.credential_name(stripped) or self.credential_name(name))

    def separator_pair(self, text, i, size, floor, credential):
        """The separator branch's decision for the separator (of size) at i, the name read back no further than floor: (pair, name,
        overflow). pair is true when the name is a credential name or undecided (a gap that is not readable, a name past its window,
        or a name that ends at a percent escape and stays undecided after one decode, I2)."""
        name_end = _gap_start(text, i, floor)
        readable = _readable_gap(text, name_end, i)
        name_start = name_end
        # The read-back stops at any %XX escape (the hex digits of %3D are name characters, but they are not part of a name).
        while (name_start > floor and name_end - name_start < _NAME_CAP and text[name_start - 1] in _PAIR_NAME_CHARS
               and not _escape_before(text, name_start, floor)):
            name_start -= 1
        # The window is full and the name runs on before it: the name is not read, the pair is replaced.
        overflow = (name_end - name_start >= _NAME_CAP and name_start > floor and text[name_start - 1] in _PAIR_NAME_CHARS
                    and not _escape_before(text, name_start, floor))
        if overflow:
            # The window alone may already hold more than max_depth components (the whole value is then the placeholder).
            self.path_budget(text[name_start:name_end])
        # A name that ends at a percent escape is decoded once (I2): undecided when a %XX remains after the one decode or the read
        # found nothing.
        escaped = None if overflow else _escaped_name(text, name_start, name_end, floor)
        name = text[name_start:name_end] if escaped is None else escaped[0]
        # A gap that is not readable leaves the name undecided: the pair is replaced (fail closed).
        pair = ((name_end - name_start >= 2 and (overflow or not readable or credential(text[name_start:name_end])))
                or (escaped is not None and (escaped[1] or not readable or credential(escaped[0]))))
        return pair, name, overflow

    def flag_ahead(self, text, start, credential):
        """Whether another flag starts at start, so that a --name before it has no value word (phase 1e r2): a "--", or a single-dash
        flag with a full credential name of two or more characters, then plain whitespace (a line break included) and more text.
        Anything else (an encoded gap, the end of the text) leaves the single-dash word the --name's value (fail closed)."""
        dashes = _flag_dashes(text, start)
        if dashes != 1:
            return dashes == 2
        end = start + 1
        while end < len(text) and text[end] in _PAIR_NAME_CHARS and end - start <= _NAME_CAP:
            end += 1
        if end - start < 3 or end - start > _NAME_CAP or end >= len(text) or not text[end].isspace():
            return False
        after = end
        while after < len(text) and text[after].isspace():
            after += 1
        return after < len(text) and credential(text[start:end])

    def line_starts_pair(self, text, start, credential):
        """STOP 1: whether the line read fresh at start begins with a pair, by any rule: a name (bare, dashed, bracketed or with %XX
        escapes other than encoded whitespace, or quoted with a quote, an apostrophe, an escaped quote or &quot;), a gap (horizontal or
        encoded whitespace) and a separator; or another flag (flag_ahead). Bounded by the name windows; read once for the one --name before the line."""
        length = len(text)
        k = -1
        for quote in (_ENTITY_QUOTE, _ESCAPED_QUOTE, '"', "'"):
            if text.startswith(quote, start):
                close = text.find(quote, start + len(quote), min(length, start + len(quote) + 130))
                if close < 0:
                    return False
                k = close + len(quote)
                break
        if k < 0:
            if self.flag_ahead(text, start, credential):
                return True
            name = start
            while name < length and text[name] == "-" and name - start < 2:
                name += 1
            k = name
            while k < length and k - name < _NAME_CAP:
                if text[k] in _PAIR_NAME_CHARS:
                    k += 1
                elif (k + 3 <= length and _escape_before(text, k + 3, k) and text[k + 1:k + 3] not in _ENCODED_EQUALS
                      and not _encoded_space_ahead(text, k)):
                    k += 3
                else:
                    break
            if k == name:
                return False
        while k < length and (_dashes_space(text[k]) or _encoded_space_ahead(text, k)):
            k += _encoded_space_ahead(text, k) or 1
        return k < length and bool(_separator_at(text, k))

    def credential_pairs(self, text, skip=()):
        """Replace the value of every credential-named pair with the placeholder, in one left-to-right pass linear in the text.

        name=value / name: value: the value runs to its true end (pair_value_end); for the list headers cookie, set-cookie,
        authorization and proxy-authorization it is the rest of the line. "name": value follows the JSON quoted-name ruling
        (json_value_end) and becomes a quoted placeholder, the name quoted with a quote, an apostrophe, an escaped quote (\\"name\\")
        or &quot;. --name value takes the next word (a quoted word to its closing quote). The user information of
        scheme://user:password@host is replaced. A placeholder already in the value is no exception.

        A name read within a bounded window (NAME_CAP characters back from '=' or ':', 130 for a quoted name, 128 after --) that runs
        on past the window is not decided: the pair is replaced (fail closed).

        skip holds the spans (start, end) the catalog itself replaced in a whole URL value, recorded by position during the catalog
        pass: a pair whose value starts inside one is left as the catalog wrote it, and the read goes on after the span. An omission
        span (Span.omission: a data URI or media omission the catalog wrote) shields nothing: a credential pair's value that starts
        in one is replaced to its true end.

        The separator of name=value is '=', ':' or %3D (%3d). The gap between a name and its separator is read back whole; one that
        is not readable (readable_gap) leaves the name undecided, and its pair is replaced.

        This is the base pass alone. JSON-escaped separators are read by sweep, which runs once on each final exported
        string after every other step (scrub), never inside this rule."""
        return self._pairs(text, skip, False)

    def sweep(self, text, document=False):
        """hide the value of a credential pair written with a JSON-escaped '=' or ':' (a backslash run and u003d, u003D, u003a
        or u003A: _escaped_separator_width). Only the export emit (emit) calls it, once on each final exported string, after every
        other step of the export pass (cut_text, the attribute name collision and the tracestate checks included), so every step
        before it reads exactly the text it reads without it, and it only replaces spans of its input with the placeholder: the
        result never hides less than without it. document is true for an emitted string that parses as a JSON object or array: a
        value then stops at the close of its enclosing JSON string, and a separator inside an object key is not read (the document
        stays valid JSON with the same keys). A value never touches an omission marker: one that starts at a marker writes nothing,
        and one that runs into a marker stops before it. A value that starts at or runs into a placeholder is replaced (the
        placeholder with it)."""
        return self._pairs(text, (), True, document)

    def _pairs(self, text, skip, escaped, document=False, edits=None):
        """One pass of the pair rule. escaped is false for the base pass (credential_pairs). escaped is true for the sweep:
        every base branch is off, and at each JSON-escaped separator the quoted '=' branch (after a quoted name that is a credential
        or undecided pair) or else the separator branch runs with the separator's width, exactly as for %3D. The sweep's end rule
        (sweep_bound) is computed before the value is read: it skips the pair, or gives the bound every value-end read then stops at,
        so each read covers only the text it may write and the sweep stays linear. document is read by the sweep only (see sweep).
        Without the text rule there are no pairs: the text is returned as it is and edits stays empty."""
        if not _text_rule:
            return text
        length, out, copied, known, i = len(text), [], 0, {}, 0
        # The ':' that follows a --name and its gap: the pair's separator, never the start of "://" user information.
        dashes_colon = -1
        redacted = self.redacted
        skip = [span for span in skip if not getattr(span, "omission", False)]
        starts = [span[0] for span in skip]

        def credential(name):
            if name not in known:
                known[name] = self.pair_name(name)
            return known[name]

        def skipped(position):
            k = bisect.bisect_right(starts, position) - 1
            return skip[k][1] if k >= 0 and position < skip[k][1] else -1

        # The sweep's end rule. The positions of the omission markers are found once, on the first sweep value, and read
        # with a forward pointer (mark_at); the last scan for the close of an enclosing JSON string is kept (close_from, close_at,
        # close_key), so the rule stays linear.
        marks, mark_at = None, 0
        close_from, close_at, close_key = length + 1, -1, False

        def document_close(begin):
            """The close of the JSON string that holds begin, and whether that string is an object key. Read from begin, a backslash
            steps over the character after it and the first other '"' is the close (the end of the text when there is none); the
            string is a key when optional JSON whitespace and ':' follow its close. A later begin inside the last scan gives the same
            close (a value start never follows a backslash, so both reads step alike from it), so that scan is reused."""
            nonlocal close_from, close_at, close_key
            if not (close_from <= begin <= close_at and text[begin - 1] != "\\"):
                k = begin
                while k < length and text[k] != '"':
                    k += 2 if text[k] == "\\" else 1
                close_from, close_at, close_key = begin, min(k, length), False
                if close_at < length:
                    after = close_at + 1
                    while after < length and text[after] in " \t\n\r":
                        after += 1
                    close_key = after < length and text[after] == ":"
            return close_at, close_key

        def sweep_bound(begin):
            """The bound of a sweep value that starts at begin, or -1 when nothing is written; computed before any read of the value.
            In a document the value stops at the close of its JSON string, and a separator in an object key (the close is followed by
            optional JSON whitespace and ':') writes nothing. A value never touches an omission marker ("<omitted", with no colon, so a
            bare "<omitted>" counts too): one that starts at a marker writes nothing; one that runs into a marker stops before it. There
            is no stop at a placeholder: a value that starts at or runs into one is replaced, the placeholder with it. Every value-end
            read of the pair then runs with this bound as its limit, which gives min(true end, bound): exactly the end the rule cuts
            the true end back to, with no read past the bound (the skip decisions read nothing of the value)."""
            nonlocal marks, mark_at
            bound = length
            if document:
                close, key = document_close(begin)
                if key:
                    return -1
                bound = close
            if marks is None:
                marks, found = [], text.find("<omitted")
                while found >= 0:
                    marks.append(found)
                    found = text.find("<omitted", found + 1)
            # The value starts strictly increase over one pass (each starts after the separator it follows, past the last write), so the
            # pointer only moves forward; a start before the last one (never taken) would be found again by bisection.
            if mark_at > 0 and marks[mark_at - 1] >= begin:
                mark_at = bisect.bisect_left(marks, begin)
            while mark_at < len(marks) and marks[mark_at] < begin:
                mark_at += 1
            if mark_at < len(marks):
                if marks[mark_at] == begin:
                    return -1
                bound = min(bound, marks[mark_at])
            return bound

        def quoted_pair(quoted):
            """Whether the quoted name of json_name's result is a credential or undecided pair, and the name: a name past its window is
            not read (undecided); a name that ends at a percent escape is decoded once (I2), undecided when a %XX remains or it
            holds nothing."""
            opening, quote, close, overflow = quoted
            name = "" if opening < 0 else text[opening + len(quote):close]
            plain = len(name)
            while plain > 0 and name[plain - 1] in _PAIR_NAME_CHARS and not _escape_before(name, plain, 0):
                plain -= 1
            escaped = _escaped_name(name, plain, len(name), 0) if opening >= 0 else None
            return overflow or credential(name) or (escaped is not None and (escaped[1] or credential(escaped[0]))), name

        def equals_value_end(k, size, name, limit=None):
            """The value end of a quoted name with '=' or %3D at k (phase 1e r2): up to 8 spaces after the separator, then the true end
            of the value (pair_value_end), or the line end for a list header name. With a limit (the sweep's bound) the result is
            min(that end, limit)."""
            limit = length if limit is None else limit
            value = k + size
            while value < length and value - k - size < 8 and text[value] == " ":
                value += 1
            if _normalize(name) in _PAIR_LIST_HEADERS:
                while value < limit and text[value] not in "\n\r":
                    value += 1
                return min(value, limit)
            return _pair_value_end(text, value, limit)

        def decide(k, size, floor, read_end=True, limit=None):
            """Phase 1e, I1: a separator inside or at the end of consumed text (read back no further than floor) is handed to the
            branch that reads it at k: the quoted-name branch for a ':' after a quoted name, or for an '=' or %3D after a quoted name
            that is a credential or undecided pair (phase 1e r2), else the separator branch. The end of that pair's value when it
            is a credential or undecided pair (k itself when read_end is false), else -1. With a limit (the sweep's bound) a value
            end is min(that end, limit) and no scan moves past limit."""
            quoted = _json_name(text, k)
            if quoted is not None and quoted[0] >= floor:
                pair, name = quoted_pair(quoted)
                if size == 1 and text[k] == ":":
                    if not pair:
                        return -1
                    if not read_end:
                        return k
                    bound = length if limit is None else limit
                    value = k + 1
                    while value < bound and _java_space(text[value]):
                        value += 1
                    return _json_value_end(text, value, _normalize(name) in _PAIR_LIST_HEADERS, quoted[1], limit)
                if pair and _QUOTED_EQUALS:
                    return equals_value_end(k, size, name, limit) if read_end else k
            if not self.separator_pair(text, k, size, floor, credential)[0]:
                return -1
            return _separator_value_end(text, k, size, limit) if read_end else k

        def quoted_equals(k):
            """Whether the '=' or %3D at k follows a quoted name that is a credential or undecided pair (phase 1e r2)."""
            quoted = _json_name(text, k) if k > 0 and _QUOTED_EQUALS else None
            return quoted is not None and quoted_pair(quoted)[0]

        def word_end(begin, value):
            """The end of a --name's value word that starts at value; the replacement starts at begin (value, or an encoded control in
            the gap before it, I5). The word ends at any str.isspace character (I1); a quoted word runs to its closing quote and on to
            the word end; a value shape that starts at value is the value whole (I3). Each separator in the word or at its end is
            handed to the branch that reads it; for a credential or undecided pair the replacement runs on to that pair's value end
            (the first and the last such separator; each read is linear)."""
            value_end = word = value
            if text[value] in "\"'":
                value_end = value + 1
                while value_end < length and text[value_end] != text[value]:
                    value_end += 2 if text[value_end] == "\\" else 1
                value_end = word = min(length, value_end + 1)
            shape_end = value
            for shape in self.word_shapes:
                match = shape.match(text, value)
                if match:
                    shape_end = max(shape_end, match.end())
            first = last = -1
            while value_end < length and (value_end < shape_end or not _word_space(text[value_end])):
                size = _separator_at(text, value_end) if value_end >= word else 0
                if size and decide(value_end, size, begin, read_end=False) >= 0:
                    first = value_end if first < 0 else first
                    last = value_end
                value_end += 1
            # A separator after the word and a gap on its line (plain or encoded whitespace) is read too: the word is that pair's name
            # (an unreadable gap leaves it undecided, 1c and 1d), so its value is never left behind the replaced word.
            ahead = value_end
            while ahead < length and (_dashes_space(text[ahead]) or _encoded_space_ahead(text, ahead)):
                ahead += _encoded_space_ahead(text, ahead) or 1
            if ahead > value_end and ahead < length and _separator_at(text, ahead) and decide(ahead, _separator_at(text, ahead), begin,
                                                                                             read_end=False) >= 0:
                first = ahead if first < 0 else first
                last = ahead
            for k in sorted({first, last} - {-1}):
                value_end = max(value_end, decide(k, _separator_at(text, k), begin))
            return _consumed_end(text, begin, value_end, decide)

        while i < length:
            c = text[i]
            start, stop, replacement, userinfo = -1, -1, redacted, False
            # The sweep reads JSON-escaped separators only. A position with none moves on; a backslash run is passed whole,
            # so each run is read once. At an escaped separator c is a backslash, so no base branch below can fire.
            width = _escaped_separator_width(text, i) if escaped else 0
            if escaped and not width:
                if c == "\\":
                    while i < length and text[i] == "\\":
                        i += 1
                else:
                    i += 1
                continue
            quoted = _json_name(text, i) if c == ":" and i > 0 else None
            if quoted is not None:
                opening, quote, close, overflow = quoted
                # A name past its window is not read; a name before an unreadable gap is read (the list-header rule still applies)
                # but undecided: its value is replaced either way.
                # A quoted name that ends at a percent escape is decoded once (I2); undecided when a %XX remains or it holds nothing.
                pair, name = quoted_pair(quoted)
                if pair:
                    value = i + 1
                    while value < length and _java_space(text[value]):
                        value += 1
                    if skip and skipped(value) >= 0:
                        i = max(skipped(value), i + 1)
                        continue
                    header = _normalize(name) in _PAIR_LIST_HEADERS
                    end = _json_value_end(text, value, header, quote)
                    if not header:
                        end = _consumed_end(text, value, end, decide)
                    if end > value:
                        start, stop, replacement = value, end, quote + redacted + quote
                if start < 0:
                    i += 1
                    continue
            elif c == ":" and text.startswith("//", i + 1) and i != dashes_colon:
                limit, end = min(length, i + 3 + 512), i + 3
                while end < limit and text[end] not in "/?# \t\r\n":
                    end += 1
                at = text.rfind("@", i + 3, end)
                if at < i + 3:
                    # A password may hold '/', '?' or '#': a user:password form before a later '@' in the same word runs to it.
                    word = i + 3
                    while word < length and word - i < 1024 and not _java_space(text[word]):
                        word += 1
                    later = text.rfind("@", i + 3, word)
                    colon = text.find(":", i + 3, later) if later > i + 3 else -1
                    if later > i + 3 and colon > i + 3:
                        at = later
                if at < i + 3:
                    i += 3
                    continue
                start, stop, userinfo = i + 3, at, True
            elif (c == "=" or (c == "%" and text[i + 1:i + 3] in _ENCODED_EQUALS)) and quoted_equals(i):
                # Phase 1e r2: a quoted name with '=' or %3D ("password"=TAIL, 'password'%3DTAIL, \\"password\\"=TAIL,
                # &quot;password&quot;=TAIL) that is a credential or undecided pair: the value runs to its true end.
                size = 1 if c == "=" else 3
                value = i + size
                while value < length and value - i - size < 8 and text[value] == " ":
                    value += 1
                if skip and skipped(value) >= 0:
                    i = max(skipped(value), i + 1)
                    continue
                name = quoted_pair(_json_name(text, i))[1]
                start = value
                stop = equals_value_end(i, size, name)
                if _normalize(name) not in _PAIR_LIST_HEADERS:
                    stop = _consumed_end(text, value, stop, decide)
            elif c in "=:" or (c == "%" and text[i + 1:i + 3] in _ENCODED_EQUALS):
                # The separator: '=', ':', or '=' percent-encoded (%3D or %3d). The gap before it is read back whole.
                size = 1 if c in "=:" else 3
                pair, name, overflow = self.separator_pair(text, i, size, copied, credential)
                if pair:
                    value = i + size
                    while value < length and value - i - size < 8 and text[value] == " ":
                        value += 1
                    if skip and skipped(value) >= 0:
                        # A span the catalog replaced: never read its value end (that read would run on over the rest of the URL).
                        i = max(skipped(value), i + 1)
                        continue
                    start = value
                    if not overflow and _normalize(name) in _PAIR_LIST_HEADERS:
                        stop = value
                        while stop < length and text[stop] not in "\n\r":
                            stop += 1
                    else:
                        # The value runs to its true end; a separator at the end of it is read too (I1, general invariant).
                        stop = _consumed_end(text, value, _pair_value_end(text, value), decide)
            elif width and quoted_equals(i):
                # The sweep: an escaped '=' or ':' after a quoted name that is a credential or undecided pair, read as the
                # quoted '=' / %3D branch reads its separator, with the escaped separator's width.
                value = i + width
                while value < length and value - i - width < 8 and text[value] == " ":
                    value += 1
                name = quoted_pair(_json_name(text, i))[1]
                # The sweep's end rule first (sweep_bound): a document's string close and key skip, never over an omission marker. A
                # pair it skips reads nothing of its value; else every read stops at the bound.
                bound = sweep_bound(value)
                if bound < 0:
                    i += width
                    continue
                start = value
                stop = equals_value_end(i, width, name, bound)
                if _normalize(name) not in _PAIR_LIST_HEADERS:
                    stop = _consumed_end(text, value, stop, decide, bound)
            elif width:
                # The sweep: an escaped '=' or ':' read as the separator branch reads '=', ':' or %3D, with the escaped
                # separator's width; the name is read back from the start of the backslash run.
                pair, name, overflow = self.separator_pair(text, i, width, copied, credential)
                if not pair:
                    # No position inside the run or its five characters can write: a later backslash in the run has a backslash
                    # before it, so it has neither a quoted name nor a name to read back, and the five characters hold no backslash.
                    # Pass them whole (the output is what a step of one gives; the scan stays linear in a long backslash run).
                    i += width
                    continue
                value = i + width
                while value < length and value - i - width < 8 and text[value] == " ":
                    value += 1
                # The sweep's end rule first (sweep_bound), as above.
                bound = sweep_bound(value)
                if bound < 0:
                    i += width
                    continue
                start = value
                if not overflow and _normalize(name) in _PAIR_LIST_HEADERS:
                    stop = value
                    while stop < bound and text[stop] not in "\n\r":
                        stop += 1
                else:
                    stop = _consumed_end(text, value, _pair_value_end(text, value, bound), decide, bound)
            elif c == "-" and (i == 0 or text[i - 1].isspace() or _encoded_space_width(text, i, 0)) and _flag_dashes(text, i):
                # A --name, or (phase 1e r2) a single-dash flag with a full credential name: -password, never -p or a cluster -abc
                # that is no credential name.
                dashes = _flag_dashes(text, i)
                end = i + dashes
                while end < length and text[end] in _PAIR_NAME_CHARS and end - i < _NAME_CAP + dashes:
                    end += 1
                overflow = end - i >= _NAME_CAP + dashes and end < length and text[end] in _PAIR_NAME_CHARS
                while overflow and end < length and text[end] in _PAIR_NAME_CHARS:
                    end += 1
                if overflow:
                    self.path_budget(text[i:end])
                # The gap (phase 1e): horizontal whitespace (str.isspace less the line breaks, NBSP included, I1) and encoded whitespace
                # (I3), in any order. A line break after the gap is read by STOP 1. An encoded control in the gap starts the value (I5).
                if (end < length and end - i - dashes >= (1 if dashes == 2 else 2)
                        and (_dashes_space(text[end]) or text[end] in _LINE_BREAKS or _encoded_space_ahead(text, end))
                        and (overflow or credential(text[i:end]))):
                    value, control, gap_end, spaced = end, -1, end, False
                    while value < length:
                        if _dashes_space(text[value]):
                            value += 1
                            spaced = spaced or control >= 0
                            continue
                        width = _encoded_space_ahead(text, value)
                        if not width:
                            break
                        if control < 0 and _encoded_control(text, value, width):
                            control = value
                        value += width
                        gap_end = value
                    if _dashes_separator(text, value):
                        # A separator after the gap: the pair is name<gap>=value, read at the separator (its gap rule included).
                        dashes_colon = _dashes_colon_at(text, value)
                        i = value
                        continue
                    # An encoded control in the gap starts the value: it is replaced from the control to the end of the value word
                    # (I5); with no value word, the gap from the control to its last encoded character.
                    begin, value_end = (control if control >= 0 else value), -1
                    if value < length and text[value] in _LINE_BREAKS:
                        # STOP 1: after ONE line break the next line is read fresh. A pair that starts it is read by its own branch; else
                        # its first word is the value. A blank line in between (two or more line breaks) ends the --name.
                        line = value + (2 if text.startswith("\r\n", value) else 1)
                        # The next line's leading gap: horizontal and encoded whitespace, as after the --name (an encoded control in it
                        # starts the value, I5). A line that holds encoded whitespace and nothing else is no blank line: the read goes on
                        # over its line break to the next line (fail closed).
                        encoded = False
                        while line < length:
                            if _dashes_space(text[line]):
                                line += 1
                                continue
                            if encoded and text[line] in _LINE_BREAKS:
                                line += 2 if text.startswith("\r\n", line) else 1
                                encoded = False
                                continue
                            width = _encoded_space_ahead(text, line)
                            if not width:
                                break
                            if control < 0 and _encoded_control(text, line, width):
                                control = line
                            line, encoded = line + width, True
                        if line >= length or text[line] in _LINE_BREAKS or _dashes_separator(text, line):
                            # A blank line or the end: no value. A separator that starts the line is read at the separator, its name
                            # and the line break before it read back as an unreadable gap (fail closed), as before the ruling.
                            if line >= length or text[line] in _LINE_BREAKS:
                                i = end
                            else:
                                dashes_colon, i = _dashes_colon_at(text, line), line
                            continue
                        if self.line_starts_pair(text, line, credential):
                            if control >= 0:
                                start, stop = control, gap_end
                            else:
                                i = line
                                continue
                        else:
                            begin = control if control >= 0 else line
                            value_end = word_end(begin, line)
                    elif control >= 0 and not spaced and value < length:
                        # An encoded control right before the word starts it: the word runs from the control to its end, a "--" in
                        # it included (I5, as in the draft).
                        value_end = word_end(begin, value)
                    elif value >= length or self.flag_ahead(text, value, credential):
                        # No word, or the next word is another flag (a --name, or a single-dash credential flag and a gap).
                        if control >= 0:
                            start, stop = control, gap_end
                    else:
                        value_end = word_end(begin, value)
                    if value_end > begin:
                        start, stop = begin, value_end
                if start < 0:
                    i = end
                    continue
            if start >= 0 and skip:
                span_end = skipped(start)
                # User information that runs on past the catalog's own (to a later '@') is replaced whole, the span with it.
                if span_end >= 0 and not (userinfo and stop > span_end):
                    i = max(span_end, i + 1)
                    continue
            if start >= copied and stop >= start:
                if edits is None:
                    out.extend((text[copied:start], replacement))
                else:
                    edits.append((start, stop, replacement))
                copied = stop
                i = max(stop, i + 1)
                continue
            i += 1
        if not out:
            return text
        out.append(text[copied:])
        return "".join(out)

    def after_question(self, text, marks, end):
        """Whether a name after a '?' is a credential name: each name text[q + 1:end] for a '?' q in marks (the '?' marks before end,
        after the previous '=' or the name start) is read, each within NAME_CAP characters. A name longer than NAME_CAP, or one
        that holds more than QUESTION_CAP '?' marks, is not decided: True (fail closed). At most QUESTION_CAP * NAME_CAP characters
        are read for one '=', all of them between the previous '=' and this one."""
        if not marks:
            return False
        if end - marks[0] - 1 > _NAME_CAP or len(marks) > _QUESTION_CAP:
            return True
        return any(self.query_name(unquote_plus(text[q + 1:end])) for q in marks)

    def question_name(self, raw_name, name=None):
        """Whether a raw query name, or the part of it after any '?' (a pair after a second '?'), is a credential name. The whole name
        is read whole; a part after a '?' is read as after_question reads it."""
        if self.query_name(unquote_plus(raw_name) if name is None else name):
            return True
        marks, at = [], raw_name.find("?")
        while at >= 0 and len(marks) <= _QUESTION_CAP:
            marks.append(at)
            at = raw_name.find("?", at + 1)
        return self.after_question(raw_name, marks, len(raw_name))

    def tail_pairs(self, segment, out=None):
        """Catalog rule for the part of a URL after its '#': split at '&' like a query; a credential-named pair's value (the name
        read whole or after a '?') is replaced to the next '&'. In any other pair, see second_question. With out (a Rewrite), the
        fragment is written there (data URIs read in the original fragment, see Rewrite.region); else its text is returned."""
        runs, offset = [], 0
        for piece in segment.split("&"):
            raw_name, equals, raw_value = piece.partition("=")
            value, end = offset + len(raw_name) + len(equals), offset + len(piece)
            if equals and self.question_name(raw_name):
                runs.append((value, end))
            elif equals:
                cut = self.second_question_cut(raw_value)
                if cut >= 0:
                    runs.append((value + cut, end))
            offset = end + 1
        rewrite = out if out is not None else _Rewrite(self)
        rewrite.region(segment, runs)
        return None if out is not None else rewrite.result()[0]

    def second_question_cut(self, raw_value):
        """Where second_question cuts the value (after the credential pair's '='), or -1. One forward pass: the '?' marks since the
        last '=' are kept (at most QUESTION_CAP + 1 of them), and each '=' decides its names once (after_question), reading only
        characters between the previous '=' and itself, so each character is read a bounded number of times."""
        i = raw_value.find("?")
        if i < 0:
            return -1
        marks, length = [], len(raw_value)
        while i < length:
            c = raw_value[i]
            if c == "?":
                if len(marks) <= _QUESTION_CAP:
                    marks.append(i)
            elif c == "=":
                if marks and self.after_question(raw_value, marks, i):
                    return i + 1
                marks = []
            i += 1
        return -1

    def inner_logins(self, url: str) -> List[Tuple[int, int]]:
        """The user information (start, end) of each http(s) address that begins inside url."""
        found = []
        for scheme in _SCHEME.finditer(url):
            end = _AUTHORITY_END.search(url, scheme.end())
            span = self.userinfo_span(url[scheme.start():end.start() if end else len(url)])
            if span is not None:
                found.append((scheme.start() + span[0], scheme.start() + span[1]))
        return found

    def path_pairs(self, base, out, logins=()):
        """The URL path pair rule. Each path segment is read whole, every '=' and every %3D (%3d) in it: a pair's name runs back to
        the previous ';', ',', '&', '=' or %3D of the segment (the first separator also reads the name back to the segment start),
        percent-decoded once. A credential name's value is replaced to the next pair in the segment (a ';', ',' or '&' that a name
        and '=' or %3D follow) or the segment end ('/', or the end of the path, which '?' and '#' end); the read goes on there. The
        scheme and authority of an absolute URL are not path segments. The text goes to out with its data URIs (Rewrite.region)."""
        path = 0
        if base[:7].lower() == "http://" or base[:8].lower() == "https://":
            path = base.find("/", base.index("//") + 2)
            if path < 0:
                path = len(base)
        runs, position = [], path
        while position < len(base):
            end = base.find("/", position + 1)
            end = len(base) if end < 0 else end
            # base[position] is the '/' that opens the segment (or the first character of a relative reference that has none).
            first = position + 1 if base.startswith("/", position) else position
            k, name, decided = first, first, False
            while k < end:
                c = base[k]
                if c in _PATH_PAIR_SEPARATORS:
                    k += 1
                    name = k
                    continue
                size = 1 if c == "=" else 3 if c == "%" and base[k + 1:k + 3] in _ENCODED_EQUALS else 0
                if not size:
                    k += 1
                    continue
                credential = k > name and self.credential_name(unquote(base[name:k]))
                if not decided and not credential and k > first:
                    credential = self.credential_name(unquote(base[first:k]))
                decided = True
                if credential:
                    value_end = self.path_value_end(base, k + size, end)
                    runs.append((k + size, value_end))
                    k = name = value_end
                else:
                    k = name = k + size
            position = end
        if logins:
            joined: List[Tuple[int, int]] = []
            for start, end in sorted(runs + logins):
                if joined and start < joined[-1][1]:
                    joined[-1] = (joined[-1][0], max(joined[-1][1], end))
                else:
                    joined.append((start, end))
            runs = joined
        out.region(base, runs)

    @staticmethod
    def path_value_end(base, start, end):
        """The end of a path pair's value in base[start:end] (one segment): the next ';', ',' or '&' that a non-empty name and then
        '=' or %3D follow, or the segment end. Each look stops at the next separator, so each character is read at most twice."""
        k = start
        while k < end:
            if base[k] not in _PATH_PAIR_SEPARATORS:
                k += 1
                continue
            j = k + 1
            while j < end and base[j] not in _PATH_PAIR_SEPARATORS and base[j] != "=" and not (
                    base[j] == "%" and base[j + 1:j + 3] in _ENCODED_EQUALS):
                j += 1
            if j < end and j > k + 1 and base[j] not in _PATH_PAIR_SEPARATORS:
                return k
            k = j
        return end

    def query_values(self, raw_query, escaped=False, pairs=True):
        """Query pieces and the catalog edit within each raw value. Percent-decoding is for decisions, not offsets. Without pairs a
        pair after a second '?' is not read."""
        parsed = []
        for pair in raw_query.split("&"):
            raw_name, equals, raw_value = pair.partition("=")
            name = unquote_plus(raw_name)
            if escaped:
                self.path_budget(name)  # even a name with no '='
            parsed.append((raw_name, equals, raw_value, name, unquote_plus(raw_value)))
        hints = self.index_hints((name, decoded) for _, equals, _, name, decoded in parsed if equals)
        for raw_name, equals, raw_value, name, decoded in parsed:
            cut, replacement = 0, None
            if equals and (raw_value or not escaped):
                if (self.question_name(raw_name, name) if pairs else self.query_name(name)) or _past_path_limits(name):
                    replacement = self.redacted
                else:
                    replacement = self.media_string(decoded, name, hints=hints)
                    if replacement is None:
                        cut = self.second_question_cut(raw_value) if pairs else -1
                        if cut >= 0:
                            replacement = self.redacted
            yield raw_name + equals, raw_value, decoded, cut, replacement

    def framed_url_with_edits(self, original, pairs=True):
        """Scrub one already-framed URL, returning (text, spans, source_edits). Without pairs the credential-named pairs of the
        path, of the fragment and after a second '?' are left as they are."""
        out = _Rewrite(self)
        target, hashmark, fragment = original.partition("#")
        base, question, raw_query = target.partition("?")
        info = self.userinfo_span(base)
        if info is not None:
            out.keep(base[:info[0]])
            out.put(self.redacted, src_len=info[1] - info[0])
            out.keep("@")
            base = base[info[1] + 1:]
        logins: List[Tuple[int, int]] = []
        if pairs and not _text_rule:
            # A pair of the path can take the scheme of an address inside this one, so the user information of that address is
            # replaced with it. A pair of the fragment or after a second '?' ends at an '&', which user information can hold.
            logins = self.inner_logins(base)
            rest = raw_query + hashmark + fragment
            pairs = not any("&" in rest[start:end] for start, end in self.inner_logins(rest))
        # Without the text rule a path is read only behind a scheme: /data/session_date=2026-01-01/part-0 is a file.
        if pairs and (_text_rule or _SCHEME.match(original)):
            self.path_pairs(base, out, logins)
        else:
            out.region(base, logins)
        out.keep(question)
        for index, (prefix, raw_value, decoded, cut, replacement) in enumerate(self.query_values(raw_query, pairs=pairs)):
            if index:
                out.keep("&")
            out.keep(prefix)
            if replacement is not None:
                out.keep(raw_value[:cut])
                out.put(replacement, omission=replacement != self.redacted, src_len=len(raw_value) - cut)
            elif self.data_text(decoded, framed=True) != decoded:
                # Do not recurse through text()/URL decoding: a query
                # adds one serialization layer, not an unbounded scan
                # of nested percent-encoded URLs. The decoded value is
                # written with each data URI replaced; only those are spans.
                out.region(decoded, raw_value=raw_value)
            else:
                out.keep(raw_value)
        # A credential-named pair after the '#' is replaced as a query pair is; so is one after a second '?' (above).
        out.keep(hashmark)
        if hashmark and pairs:
            self.tail_pairs(fragment, out)
        elif hashmark:
            out.region(fragment)
        text, spans = out.result()
        return text, spans, out.edits

    def framed_url(self, original):
        """Scrub one already-framed URL. Returns the text and the spans (start, end) the catalog itself replaced in it, by position."""
        text, spans, _ = self.framed_url_with_edits(original)
        return text, spans

    def map_key(self, name, secrets, budget=None):
        """A map key goes through the export rules of a string value at a framed site that need no context: a whole data URI or
        magic-byte media value, then the URL catalog and data URIs, known secrets, value shapes, the pair rule and the overlap
        union (joined edits first), charged to the walk's budget."""
        replacement = self.media_string(name, "", framed=True)
        return replacement if replacement is not None else self.text(name, secrets, framed=True, budget=budget)

    # The export emit --------------------------------------------------------------------

    def document(self, text):
        """Whether an emitted string is a JSON document: after leading whitespace it starts with '{' or '[' and parses as an object or
        array. Anything that does not parse (or cannot be parsed) is prose, which the sweep reads with no document stop: that only
        hides more."""
        if not text.lstrip().startswith(("{", "[")):
            return False
        try:
            parsed = _parse_json(text)[0]
        except Exception:
            return False
        return type(parsed) is dict or type(parsed) is list

    def spelling_url_edits(self, view, offsets, markers=None):
        marker = 0
        for start, end, group in _scan_text(_TEXT, view):
            if group != 'url':
                continue
            if markers is None:
                if offsets[end] - offsets[start] == end - start:
                    continue  # identical spelling: already read by the URL catalog
            else:
                while marker < len(markers) and markers[marker][1] <= start:
                    marker += 1
                if marker == len(markers) or markers[marker][0] >= end:
                    continue  # only tokens that a new marker could have reframed
            if start and view[start - 1] == "'" and view[end - 1] == "'":
                end -= 1
            for first, last, replacement in self.url_edits(view[start:end], escaped=True):
                yield start + first, start + last, replacement

    def url_edits(self, token, escaped=False):
        """The URL catalog's userinfo and sensitive query value edits on one URL token, as (start, end, replacement) positions in
        the token, not its rendered URL: the userinfo edit owns user:password only (not the scheme or '@'); a sensitive query value
        edit owns the value only (not its name, '=', the next pair or the fragment), from a second '?' pair's value to the value's
        end for a credential pair after a second '?'. An empty value is no edit. Path pairs, fragment pairs and data URIs inside a
        value are not part of this read. escaped is true for a token read on a spelling view (query_values(escaped=True)); false
        reads the query as framed_url reads it, so the edits on a raw token are framed_url's userinfo and query value edits."""
        base, question, query = token.partition('#')[0].partition('?')
        info = self.userinfo_span(base)
        if info is not None:
            yield info[0], info[1], self.redacted
        if question:
            pos = len(base) + 1
            for prefix, value, _, cut, replacement in self.query_values(query, escaped=escaped):
                pos += len(prefix)
                if replacement is not None and cut < len(value):
                    yield pos + cut, pos + len(value), replacement
                pos += len(value) + 1

    def spelling_edits(self, text, secrets, budget, sweep=()):
        if '\\' not in text:
            return sweep
        self.charge_spelling(budget, len(text))
        view, offsets, blocked = _spelling_view(text)

        def urls(decoded, source, markers=None):
            for start, end, replacement in self.spelling_url_edits(decoded, source, markers):
                first, last = source[start], source[end]
                marker = _OMISSION.search(text, first, last)
                if marker:
                    last = marker.start()
                if last > first:
                    yield first, last, replacement

        hits = list(_merged_edits(_spelling_secret_edits(view, offsets, blocked, secrets, self.redacted)))
        edits = _merged_edits(hits, urls(view, offsets), sweep)
        if not hits or ('@' not in view and '?' not in view):
            return edits
        # A secret may own a quote or space *inside* userinfo/a query. Writing its marker can join two URL
        # fragments. Read those newly framed tokens before export, with the marker mapped to its source
        # owner. URL edits only mask interiors of those tokens; they cannot join two more tokens.
        edits = list(edits)
        self.charge_spelling(budget, len(view) + sum(len(r) for _, _, r in edits))
        projection, source, markers = _project_markers(view, offsets, edits)
        return _merged_edits(edits, urls(projection, source, markers))

    @staticmethod
    def charge_spelling(budget, length):
        budget[1] -= length
        if budget[1] < 0:
            raise _EmitBudget("privacy text budget (escaped spellings)")

    def export_text(self, text, secrets, budget, document=False):
        if '\\' not in text:
            return text  # neither additional reader can write
        if document:
            # The base (including raw cross-member matches) is complete. Edit logical owners,
            # not the container's escape layer; the existing sweep still sees a valid document.
            text = _apply_edits(text, self.document_spelling_edits(text, secrets, budget))
            return self.sweep(text, True)
        sweep = []
        self._pairs(text, (), True, edits=sweep)
        return _apply_edits(text, self.spelling_edits(text, secrets, budget, sweep))

    def document_spelling_edits(self, text, secrets, budget, depth=0):
        """Plan edits to the quoted owners of an already validated document. Keep all other lexemes, including whitespace.

        Reserve a slot at each member's value: if a later key collides, the first value is masked and the later member removed.
        Both decisions precede rendering; duplicate keys are never written into a serialized document.
        """
        self.charge_spelling(budget, len(text))
        if depth > self.max_depth:
            raise _EmitBudget('privacy document depth')
        edits, decoder = [], json.JSONDecoder()

        def string(pos, level, key=False):
            logical, end = json.decoder.scanstring(text, pos + 1)
            if not key and '\\' in logical and self.document(logical):
                changes = self.document_spelling_edits(logical, secrets, budget, level + 1)
            else:
                changes = list(self.spelling_edits(logical, secrets, budget))
            if changes:
                # Compose offsets through this JSON token's actual spelling, never through a re-dump.
                at = pos + 1
                offsets = array('I', [at])
                while at < end - 1:
                    at = _json_escape(text, at)[1] if text[at] == '\\' else at + 1
                    offsets.append(at)
                edits.extend((offsets[a], offsets[b], json.dumps(r, ensure_ascii=False)[1:-1]) for a, b, r in changes)
            return end, _apply_edits(logical, changes) if key else None

        def visit(pos, level):
            if level > self.max_depth:
                raise _EmitBudget('privacy document depth')
            if text[pos] == '"':
                return string(pos, level)[0]
            if text[pos] not in '[{':
                return decoder.raw_decode(text, pos)[1]  # scalar only; never parse a suffix per opening delimiter
            obj = text[pos] == '{'
            members = {}
            comma = pos
            pos = _SPACE.match(text, pos + 1).end()
            while text[pos] not in ']}':
                if obj:
                    before = len(edits)
                    colon, name = string(pos, level, key=True)
                    value = _SPACE.match(text, _SPACE.match(text, colon).end() + 1).end()
                    slot = len(edits)
                    edits.append(None)
                    end = visit(value, level + 1)
                    if name in members:
                        first_slot, first, stop = members[name]
                        edits[first_slot] = first, stop, json.dumps(self.redacted)
                        edits[before:] = [(comma, end, '')]
                    else:
                        members[name] = slot, value, end
                else:
                    end = visit(pos, level + 1)
                comma = _SPACE.match(text, end).end()
                if text[comma] != ',':
                    return comma + 1
                pos = _SPACE.match(text, comma + 1).end()
            return pos + 1

        visit(_SPACE.match(text).end(), depth)
        # A collision may have replaced a whole first value after its children were planned.
        result, copied = [], 0
        for edit in edits:
            if edit is not None and edit[0] >= copied:
                result.append(edit)
                copied = edit[1]
        return result

    def emit(self, value, secrets=(), budget=None):
        """Final exported value, with one snapshot and the walk's remaining budget shared by all descendants."""
        try:
            return self._emit(value, secrets, budget if budget is not None else [self.max_nodes, self.max_text])
        except _EmitBudget:
            return self.redacted

    def _emit(self, value, secrets, budget):
        kind = type(value)
        if kind is str:
            return self.export_text(value, secrets, budget, '\\' in value and self.document(value))
        if kind is dict:
            out: Dict[Any, Any] = {}
            for name, item in value.items():
                key = self.export_text(name, secrets, budget) if type(name) is str else name
                clean = self._emit(item, secrets, budget)
                out[key] = self.redacted if key in out else clean
            return out
        if kind is list:
            return [self._emit(item, secrets, budget) for item in value]
        if kind is tuple:
            return tuple(self._emit(item, secrets, budget) for item in value)
        return value

    # The walk ----------------------------------------------------------------------------------

    def scrub(self, value: Any, path: str = "", siblings: Optional[Mapping[str, Any]] = None,
              secrets: Tuple[str, ...] = (), _media: bool = False, _audio: bool = False, _depth: int = 0,
              _budget: Optional[List[int]] = None, _hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = None,
              framed: bool = True, _cut: bool = False, _root: bool = True) -> Any:
        """One plain-data value through the catalog, with ``path`` as its structural key.

        ``secrets`` is ordered longest first. ``_cut`` marks a value a value length limit may have
        cut: each text in it then also goes through cut_text. A name (the path, a map key, a pair
        name in text) of more than max_depth components makes the whole value ``<redacted>``. Raises
        _Budget past the catalog's other limits, and TypeError for a value that is not plain data;
        nothing is ever turned into text. The walk never sweeps: every decision of the
        export pass reads its output as it is; only emit, after the last of them, sweeps.
        """
        if _root:
            try:
                return self.scrub(value, path, siblings, secrets, _media, _audio, _depth, _budget, _hints, framed, _cut,
                                  _root=False)
            except _PathBudget:
                return self.redacted
        budget = _budget if _budget is not None else [self.max_nodes, self.max_text]
        budget[0] -= 1
        # The name path budget first: a path of more than max_depth components exports the whole value as the placeholder.
        self.path_budget(path)
        if _depth > self.max_depth or budget[0] < 0:
            raise _Budget("privacy structure budget")
        if _past_path_limits(path):
            raise _Budget("privacy path budget")
        if self.credential_name(path):
            return self.redacted
        # Hints are indexed once per object; context is recomputed in path order, so a metadata
        # field resets ancestry and a later local MIME hint starts its own scope.
        hints = _hints if _hints is not None else {}
        if siblings:
            hints = self.index_hints(siblings.items(), hints=hints)
        kind = type(value)
        if kind is dict:
            if len(value) > budget[0]:
                raise _Budget("privacy structure budget")
            for name in value:
                if type(name) is not str:
                    raise TypeError("privacy: object keys must be text")
                budget[1] -= len(name)
            if budget[1] < 0:
                raise _Budget("privacy text budget")
            hints = self.index_hints(value.items(), path, hints)
            out: Dict[str, Any] = {}
            for name, item in value.items():
                clean = self.scrub(item, path + "." + name if path else name, None, secrets, _media, _audio,
                                   _depth + 1, budget, hints, _cut=_cut, _root=False)
                key = self.map_key(name, secrets, budget)
                # Two keys that are one after scrubbing: one key is kept, in the first one's place, and its value
                # is the placeholder.
                out[key] = self.redacted if key in out else clean
            return out
        media, audio, payload = self.context(path, _media, _audio, hints)
        if kind is list or kind is tuple:
            if len(value) > budget[0]:
                raise _Budget("privacy structure budget")
            if payload and value and all(type(item) in _NUMBERS for item in value):
                return self.media_marker
            if (not payload and all(type(item) in _SCALARS for item in value)
                    and not self.credential_name(path + ".0")):
                # Numbers outside a payload stay as they are, as walking each one would leave them;
                # every index path has the same name verdict. Spend what that walk would.
                budget[0] -= len(value)
                if value and (_depth + 1 > self.max_depth or budget[0] < 0):
                    raise _Budget("privacy structure budget")
                return list(value)
            return [self.scrub(item, path + "." + str(index), None, secrets, _media, _audio, _depth + 1, budget, hints,
                               _cut=_cut, _root=False)
                    for index, item in enumerate(value)]
        if kind is not str:
            if kind not in _SCALARS:
                raise TypeError("privacy: not plain data")
            if value is not None and payload and not self.scalar_metric(value, path, _media, _audio, hints):
                return self.media_marker
            return value
        budget[1] -= len(value)
        if budget[1] < 0:
            raise _Budget("privacy text budget")
        cut = _cut and value != HIDDEN
        if _depth:
            value = self.behind_personal_markers(value, secrets)
        replacement = self.media_string(value, path, _media, _audio, hints, framed)
        if replacement is not None:
            return replacement
        structured = False
        if value.lstrip().startswith(("{", "[")):
            parsed, duplicated = _parse_json(value)
            if parsed is _UNPARSED:
                # Cut JSON or a Python repr: its credential members, then the media in its strings. With the text rule
                # the members are read as quoted names, with the rest of the text.
                value = self.quoted_media(value if _text_rule else self.members(value, secrets))
            else:
                structured = True
                clean = self.scrub(parsed, "", None, secrets, media, audio, _depth + 1, budget, _root=False)
                # A duplicate member's discarded value was never checked: render the checked copy.
                if duplicated or clean != parsed:
                    value = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
        value = self.text(value, secrets, framed=framed, structured=structured, budget=budget)
        # A cut value is checked as complete text first, then lexically, as the whole text it is now.
        return self.cut_text(value) if cut else value


def _quoted_end(text: str, start: int) -> Optional[int]:
    """The index after the closing quote of the quoted token at ``start``; None when it never closes."""
    quote = text[start]
    index = start + 1
    while True:
        close = text.find(quote, index)
        if close < 0:
            return None
        # An odd run of backslashes right before the quote escapes it.
        slashes = 0
        probe = close - 1
        while probe > start and text[probe] == "\\":
            slashes += 1
            probe -= 1
        if slashes % 2 == 0:
            return close + 1
        index = close + 1


def _unescaped(raw: str) -> str:
    """A quoted token's text with the escapes that base64 or a MIME type can carry undone."""
    if "\\" not in raw:
        return raw
    return raw.replace("\\/", "/").replace("\\n", "\n").replace("\\r", "\r")


def _value_end(text: str, start: int) -> int:
    """The end of the JSON-like value at ``start``: a quoted token, a bracketed group or a bare word."""
    size = len(text)
    if start >= size:
        return size
    char = text[start]
    if char == '"' or char == "'":
        end = _quoted_end(text, start)
        return size if end is None else end
    if char == "{" or char == "[":
        depth = 0
        index = start
        while True:
            found = _STRUCTURE.search(text, index)
            if found is None:
                return size
            index = found.start()
            char = text[index]
            if char == '"' or char == "'":
                end = _quoted_end(text, index)
                if end is None:
                    return size
                index = end
                continue
            if char == "{" or char == "[":
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
    return _BARE.match(text, start).end()


def _parse_json(value: str) -> Tuple[Any, bool]:
    """Parsed JSON and whether an object repeated a member name; _UNPARSED when it is not JSON."""
    duplicated: List[bool] = []

    def members(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        found: Dict[str, Any] = {}
        for name, item in pairs:
            if name in found:
                duplicated.append(True)
            found[name] = item
        return found

    try:
        return json.loads(value, object_pairs_hook=members), bool(duplicated)
    except ValueError:
        return _UNPARSED, False


# Known secrets -----------------------------------------------------------------------------------


def _ordered(values: Iterable[Any]) -> Tuple[str, ...]:
    """Known secrets longest first, then by text: at least eight characters, never the marker itself."""
    return tuple(sorted({value for value in values
                         if type(value) is str and len(value) >= SECRET_MIN_LENGTH and value != _REDACTED},
                        key=lambda value: (-len(value), value)))


# The whitespace of JavaScript's String.prototype.trim and of its \s (fi-core reads markers with them). It differs from
# str.isspace: U+FEFF is whitespace here, U+001C to U+001F and U+0085 are not.
_JS_SPACE = "\t\n\v\f\r " + "".join(map(chr, (0x00A0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F,
                                                0x3000, 0xFEFF)))
_MARKER = re.compile(r"\[REDACTED(?:_[A-Z]+)*\]")
_MARKER_SCHEME = re.compile("[%s]*([^%s]+)[%s]+" % ((re.escape(_JS_SPACE),) * 3))
# Matched in ASCII only, as JavaScript's i flag without the u flag matches them.
_SCHEME_WORDS = frozenset(("bearer", "basic", "token", "digest", "negotiate", "ntlm", "aws4-hmac-sha256"))


def _redaction_marker(value: Any) -> bool:
    """A bracketed marker that redaction writes in place of a hidden value (``[REDACTED]``, ``[REDACTED_EMAIL]``, ...), as the
    whole value once surrounding whitespace is trimmed, also inside JSON string literals (up to limits.max_depth + 1 of them).

    Like the placeholder it is never a known secret: it stands for a value already hidden, and a registered marker would
    replace every later copy of the marker. fi-core's isRedactionMarker, read the same way. Never raises: when the catalog
    cannot be loaded, a marker inside a JSON string literal is not recognized (no content is sent then).
    """
    if type(value) is not str or "[REDACTED" not in value:
        return False
    text = value.strip(_JS_SPACE)
    if text.startswith('"'):
        try:
            max_depth = _catalog().max_depth
        except Exception:
            return False
        layer = 0
        while text.startswith('"') and layer <= max_depth:
            try:
                parsed = json.loads(text)
            except ValueError:
                return False
            if type(parsed) is not str:
                return False
            text = parsed.strip(_JS_SPACE)
            layer += 1
    return _MARKER.fullmatch(text) is not None


def _scheme_marker(value: Any) -> bool:
    """A credential scheme word and a bracketed marker as its credential (``Bearer [REDACTED]``, ``Token [REDACTED]``).

    Like a marker it stands for a value already hidden, so it is never a known secret; a first word that is not a scheme word
    leaves a value like any other. fi-core's isSchemeMarker, read the same way.
    """
    if type(value) is not str or "[REDACTED" not in value:
        return False
    scheme = _MARKER_SCHEME.match(value)
    if scheme is None:
        return False
    word = scheme.group(1)
    return word.isascii() and word.lower() in _SCHEME_WORDS and _redaction_marker(value[scheme.end():])


def _hidden_marker(value: Any) -> bool:
    """A redaction marker, alone or after a credential scheme word: it stands for a value already hidden."""
    return _redaction_marker(value) or _scheme_marker(value)


class _KnownSecrets:
    """The process-wide known secrets, replaced in every string the agent sends to Future AGI.

    Redaction markers, alone or after a scheme word, are never registered and never read back.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: "OrderedDict[str, None]" = OrderedDict()
        self._snapshot: Optional[Tuple[str, ...]] = ()

    def register(self, value: Any) -> None:
        if type(value) is not str or len(value) < SECRET_MIN_LENGTH or value == _REDACTED or _hidden_marker(value):
            return
        with self._lock:
            if value in self._values:
                self._values.move_to_end(value)
                return
            self._values[value] = None
            while len(self._values) > SECRET_LIMIT:
                self._values.popitem(last=False)
            self._snapshot = None

    def snapshot(self) -> Tuple[str, ...]:
        snapshot = self._snapshot
        if snapshot is None:
            with self._lock:
                snapshot = self._snapshot
                if snapshot is None:
                    snapshot = self._snapshot = _ordered(
                        value for value in self._values if not _hidden_marker(value))
        return snapshot


_KNOWN = _KnownSecrets()


def register_secret(value: Any) -> None:
    """Redact ``value`` (at least eight characters) in everything the agent sends to Future AGI.

    The placeholder and bracketed redaction markers (``[REDACTED]``, ``[REDACTED_EMAIL]``, ..., trimmed of whitespace and
    read through JSON string literals, alone or after a scheme word such as ``Bearer``) are ignored.
    """
    _KNOWN.register(value)


def seed_known_secrets(
    api_key: Optional[str] = None,
    secret_key: Optional[str] = None,
    *extra_secrets: Optional[str],
) -> None:
    """Register the Future AGI keys, optional destination tokens, and credential-named environment values.

    Python has no transport capture, so these are the only values it registers. A key passed to a
    client in code, or a credential a client builds while it runs, is caught only by the name it is
    recorded under or by its shape.
    """
    known = _KNOWN
    try:
        catalog = _catalog()
        for name, value in list(os.environ.items()):
            try:
                credential = catalog.secret_variable(name, value)
            except _PathBudget:
                # A name of more than max_depth components is not read: its value is registered (fail closed).
                credential = True
            if credential:
                known.register(value)
    except Exception:
        logger.debug("traceAI: could not read credential-named environment values", exc_info=True)
    remember_send_keys(secret_key, api_key)
    known.register(api_key)
    known.register(secret_key)
    for secret in extra_secrets:
        known.register(secret)


# The catalog -------------------------------------------------------------------------------------

_catalog_lock = threading.Lock()
_loaded: Optional[_Catalog] = None
_load_error: Optional[str] = None


def _catalog() -> _Catalog:
    """The catalog, loaded once. When it cannot be loaded, every check fails, so no content is sent."""
    global _loaded, _load_error
    catalog = _loaded
    if catalog is not None:
        return catalog
    with _catalog_lock:
        if _loaded is None:
            if _load_error is not None:
                raise RuntimeError(_load_error)
            try:
                with open(CATALOG_PATH, "rb") as handle:
                    _loaded = _Catalog(json.loads(handle.read().decode("utf-8")))
            except Exception as error:
                _load_error = f"the privacy catalog could not be loaded ({type(error).__name__})"
                raise RuntimeError(_load_error) from None
        return _loaded


def scrub(value: Any, path: str = "", siblings: Optional[Mapping[str, Any]] = None,
          secrets: Iterable[str] = (), framed: bool = True, cut: bool = False) -> Any:
    """``value`` through the catalog, as the export sanitizer checks one attribute value.

    ``path`` is its key, ``siblings`` maps the other keys of its object to their values (MIME and
    type hints), ``secrets`` are known secrets, ``framed`` is False only for free text, and ``cut``
    is True for a value that a value length limit may have cut. The value is exported as it is: the
    walk, then the export emit.
    """
    catalog = _catalog()
    snapshot = _ordered(secrets)
    budget = [catalog.max_nodes, catalog.max_text]
    clean = catalog.scrub(value, path, siblings, snapshot, framed=framed, _cut=cut, _budget=budget)
    return catalog.emit(clean, snapshot, budget)


class CutKeys(NamedTuple):
    """The keys whose value a value length limit may have cut, per attribute object of one span."""

    span: FrozenSet[str] = frozenset()
    events: Tuple[FrozenSet[str], ...] = ()
    links: Tuple[FrozenSet[str], ...] = ()


def cut_keys(attributes: Optional[Mapping[str, Any]], limit: Optional[int]) -> FrozenSet[str]:
    """The keys of an attribute object that a value length limit of ``limit`` may have cut.

    The SDK cuts a text value, or each text in a sequence value, to exactly ``limit`` characters, so
    a text at least that long may have been longer. Read without calling application code.
    """
    if limit is None or not attributes:
        return frozenset()
    found = set()
    for key, value in attributes.items():
        if type(key) is not str:
            if not isinstance(key, str):
                continue
            key = str.__str__(key)
        values = value if type(value) is list or type(value) is tuple else (value,)
        if any(isinstance(item, str) and str.__len__(item) >= limit for item in values):
            found.add(key)
    return frozenset(found)


# Spans -------------------------------------------------------------------------------------------

# Sanitized resources by identity: a route sends the same resource with every span.
_resources: Dict[int, Tuple[Any, Tuple[str, ...], Any]] = {}
_warned = False


def _warn(cause: Optional[str] = None) -> None:
    """The one warning for content that could not be checked; ``cause`` names a catalog that did not load."""
    global _warned
    if not _warned:
        _warned = True
        if cause:
            logger.warning("traceAI: %s, so spans reach Future AGI with only their ids, timing and status code",
                           cause)
        else:
            logger.warning("traceAI: the content of a span could not be checked for Future AGI, so only its "
                           "ids, timing and status code were sent")
    logger.debug("traceAI: privacy check failed", exc_info=True)


def _plain_text(value: Any) -> str:
    kind = type(value)
    if kind is str:
        return value
    if issubclass(kind, str):
        return str.__str__(value)
    raise TypeError("privacy: not text")


def _attribute(value: Any) -> Any:
    """An attribute value OpenTelemetry can export, or _DROP."""
    kind = type(value)
    if kind is str or kind is bool or kind is int or kind is float or kind is dict:
        return value
    if kind is list:
        kinds = {type(item) for item in value if item is not None}
        if len(kinds) > 1 or not kinds <= {str, bool, int, float}:
            return _DROP
        return tuple(value)
    return _DROP


class _Walker:
    """The sanitizer for one span: the catalog and a snapshot of the known secrets."""

    def __init__(self, catalog: _Catalog, secrets: Tuple[str, ...]) -> None:
        self.catalog = catalog
        self.secrets = secrets

    def budget(self) -> List[int]:
        return [self.catalog.max_nodes, self.catalog.max_text]

    def native(self, value: Any, depth: int = 0) -> Any:
        """Plain data for the walk, read without calling application code; _DROP for anything else."""
        kind = type(value)
        if kind is str:
            return self.catalog.behind_personal_markers(value, self.secrets)
        if kind in _PLAIN:
            return value
        if depth >= self.catalog.max_depth:
            return _DROP
        if kind is list or kind is tuple:
            items = []
            for item in value:
                item = self.native(item, depth + 1)
                if item is _DROP:
                    return _DROP
                items.append(item)
            return items
        if kind is dict:
            out = {}
            for key, item in value.items():
                item = self.native(item, depth + 1)
                if type(key) is not str or item is _DROP:
                    return _DROP
                out[key] = item
            return out
        if issubclass(kind, (bytes, bytearray, memoryview)):
            return self.catalog.media_marker
        # Subclasses of plain types: their base value, without their own methods.
        if issubclass(kind, str):
            return self.catalog.behind_personal_markers(str.__str__(value), self.secrets)
        if issubclass(kind, int):
            return int.__int__(value)
        if issubclass(kind, float):
            return float.__float__(value)
        return _DROP

    def _walk_text(self, value: Any, budget: List[int]) -> str:
        """A text through the walk alone (no export emit): what a decision of the export pass reads."""
        text = self.catalog.behind_personal_markers(_plain_text(value), self.secrets)
        clean = self.catalog.scrub(text, "", None, self.secrets, _budget=budget)
        if type(clean) is not str:
            raise TypeError("privacy: text became structure")
        return clean

    def text(self, value: Any) -> str:
        """An exported text: the walk, then the export emit."""
        budget = self.budget()
        return self.catalog.emit(self._walk_text(value, budget), self.secrets, budget)

    def attributes(self, attributes: Optional[Mapping[str, Any]], session_id: Optional[str] = None,
                   cut: FrozenSet[str] = frozenset()) -> Dict[str, Any]:
        """One exported attribute object: the walk (_walk_attributes), then the export emit over the exact object that is
        exported. Each name is swept as prose and each value is emitted; a name that two names become after the sweep keeps the
        first one's place, and its value is the placeholder, as for the walk's own collisions."""
        catalog = self.catalog
        out: Dict[str, Any] = {}
        budgets: Dict[str, List[int]] = {}
        for name, clean in self._walk_attributes(attributes, session_id, cut, budgets).items():
            budget = budgets[name]
            try:
                key = catalog.export_text(name, self.secrets, budget)
            except _EmitBudget:
                key = clean = catalog.redacted
            if key in out:
                out[key] = catalog.redacted
            elif (key == SESSION_ID or key in _IDENTIFIERS) and type(clean) is str and _IDENTIFIER_MARKER.fullmatch(clean):
                out[key] = clean  # the text rules would read "API_KEY:" as the name of a value
            else:
                out[key] = catalog.emit(clean, self.secrets, budget)
        return out

    def _identifier(self, item: str, clean: Any) -> Any:
        """The exported value of a session, user or conversation id. One that holds a credential gets a marker of its own,
        so that two ids stay two ids."""
        if _IDENTIFIER_MARKER.fullmatch(item):
            return item
        redacted = self.catalog.redacted
        if type(clean) is str and clean.count(redacted) > item.count(redacted):
            return f"<redacted:{id_marker_digits(item)}>"
        return clean

    def _walk_attributes(self, attributes: Optional[Mapping[str, Any]], session_id: Optional[str] = None,
                         cut: FrozenSet[str] = frozenset(), budgets: Optional[Dict[str, List[int]]] = None) -> Dict[str, Any]:
        """One attribute object: every value checked with its key as path and the others as siblings.

        An attribute that cannot be checked is dropped alone. ``session_id`` is the session.id value
        that keeps its value: it skips only the name rule. ``cut`` holds the keys whose value a value
        length limit may have cut.
        """
        if not attributes:
            return {}
        native: Dict[str, Any] = {}
        for key, value in attributes.items():
            if type(key) is not str:
                if not issubclass(type(key), str):
                    continue
                key = str.__str__(key)
            item = self.native(value)
            if item is not _DROP:
                native[key] = item
        catalog = self.catalog
        try:
            hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = catalog.index_hints(native.items())
        except _PathBudget:
            # A hint name of more than max_depth components: every value read with these siblings is
            # <redacted> whole.
            hints = None
        out: Dict[str, Any] = {}
        for key, item in native.items():
            try:
                budget = self.budget()
                name = catalog.scrub(key, "", None, self.secrets, _budget=budget)
                was_cut = key in cut
                if session_id is not None and key == SESSION_ID and item == session_id:
                    clean = self._identifier(
                        item, catalog.scrub(item, "", None, self.secrets, _budget=budget, _cut=was_cut))
                elif hints is None:
                    clean = catalog.redacted
                else:
                    clean = catalog.scrub(item, key, None, self.secrets, _depth=1, _budget=budget, _hints=hints,
                                          _cut=was_cut)
                    if key in _IDENTIFIERS and type(item) is str:
                        clean = self._identifier(item, clean)
            except Exception as error:
                logger.debug("traceAI: an attribute could not be checked for Future AGI and was not sent (%s)",
                             type(error).__name__)
                continue
            clean = _attribute(clean)
            if clean is not _DROP and type(name) is str:
                # Two keys that are one after scrubbing: one key is kept, in the first one's place, and its
                # value is the placeholder.
                if budgets is not None and name not in out:
                    budgets[name] = budget
                out[name] = catalog.redacted if name in out else clean
        return out

    def context(self, context: Optional[trace_api.SpanContext]) -> Optional[trace_api.SpanContext]:
        """The span context with its tracestate entries checked; an entry that cannot be kept is left out."""
        if context is None or not context.trace_state:
            return context
        entries: List[Tuple[str, str]] = []
        seen = set()
        emitted = set()
        changed = False
        catalog = self.catalog
        for key, value in context.trace_state.items():
            # Every decision reads the walk's output, as without the export emit.
            key_budget, value_budget = self.budget(), self.budget()
            clean_key = self._walk_text(key, key_budget)
            clean = catalog.scrub(_plain_text(value), key, None, self.secrets, _budget=value_budget)
            if clean_key != key or clean != value:
                changed = True
            if (type(clean) is not str or clean_key in seen or not _TRACESTATE_KEY.fullmatch(clean_key)
                    or not _TRACESTATE_VALUE.fullmatch(clean)):
                changed = True
                continue
            seen.add(clean_key)
            # Then the export emit over the member that is kept, and the same checks again on the emitted member: one that fails
            # them (or repeats an emitted key) is left out.
            out_key = catalog.emit(clean_key, self.secrets, key_budget)
            out_value = catalog.emit(clean, self.secrets, value_budget)
            if out_key != clean_key or out_value != clean:
                changed = True
            if (type(out_value) is not str or out_key in emitted or not _TRACESTATE_KEY.fullmatch(out_key)
                    or not _TRACESTATE_VALUE.fullmatch(out_value)):
                changed = True
                continue
            emitted.add(out_key)
            entries.append((out_key, out_value))
        if not changed:
            return context
        return trace_api.SpanContext(context.trace_id, context.span_id, context.is_remote, context.trace_flags,
                                     trace_api.TraceState(entries))

    def resource(self, resource: Optional[Resource]) -> Optional[Resource]:
        """Cache the exported resource per object and secret snapshot. An unchanged one is passed on as it is."""
        if resource is None:
            return None
        cached = _resources.get(id(resource))
        if cached is not None and cached[0] is resource and cached[1] is self.secrets:
            return cached[2]
        attributes = dict(resource.attributes)
        clean = self.attributes(attributes)
        schema = resource.schema_url
        clean_schema = self.text(schema) if schema else schema
        result = resource if clean == attributes and clean_schema == schema else Resource(clean, clean_schema)
        if len(_resources) >= 16:
            _resources.clear()
        _resources[id(resource)] = (resource, self.secrets, result)
        return result

    def scope(self, scope: Optional[InstrumentationScope]) -> Optional[InstrumentationScope]:
        if scope is None:
            return None
        name = self.text(scope.name)
        version = self.text(scope.version) if scope.version else scope.version
        schema = self.text(scope.schema_url) if scope.schema_url else scope.schema_url
        raw = getattr(scope, "attributes", None)
        attributes = dict(raw) if raw else None
        clean = self.attributes(attributes) if attributes else attributes
        if name == scope.name and version == scope.version and schema == scope.schema_url and clean == attributes:
            return scope
        if clean is None:
            return InstrumentationScope(name, version, schema)
        return InstrumentationScope(name, version, schema, clean)

    def span(self, span: ReadableSpan, session_id: Optional[str] = None, cut: Optional[CutKeys] = None) -> ReadableSpan:
        cut = cut or CutKeys()

        def nth(keys: Tuple[FrozenSet[str], ...], index: int) -> FrozenSet[str]:
            return keys[index] if index < len(keys) else frozenset()

        status = span.status
        if status.description is not None:
            status = Status(status.status_code, self.text(status.description))
        return ReadableSpan(
            name=self.text(span.name), context=self.context(span.context), parent=self.context(span.parent),
            resource=self.resource(span.resource), attributes=self.attributes(span.attributes, session_id, cut.span),
            events=[Event(self.text(event.name), self.attributes(event.attributes, cut=nth(cut.events, index)),
                          timestamp=event.timestamp)
                    for index, event in enumerate(span.events)],
            links=[Link(self.context(link.context), self.attributes(link.attributes, cut=nth(cut.links, index)))
                   for index, link in enumerate(span.links)],
            kind=span.kind, status=status, start_time=span.start_time, end_time=span.end_time,
            instrumentation_scope=self.scope(span.instrumentation_scope),
        )


def _bare(context: Optional[trace_api.SpanContext]) -> Optional[trace_api.SpanContext]:
    if context is None or not context.trace_state:
        return context
    return trace_api.SpanContext(context.trace_id, context.span_id, context.is_remote, context.trace_flags)


def _unchecked(span: ReadableSpan, walker: Optional[_Walker]) -> Optional[ReadableSpan]:
    """Identity and timing only: ids without tracestate, kind, times and the status code."""
    try:
        resource = Resource.get_empty()
        if walker is not None:
            try:
                resource = walker.resource(span.resource) or resource
            except Exception:
                resource = Resource.get_empty()
        return ReadableSpan(
            name=_UNCHECKED, context=_bare(span.context), parent=_bare(span.parent), resource=resource,
            attributes={}, events=[], links=[], kind=span.kind, status=Status(span.status.status_code),
            start_time=span.start_time, end_time=span.end_time, instrumentation_scope=None,
        )
    except Exception:
        return None


def sanitize_span(span: ReadableSpan, session_id: Optional[str] = None,
                  cut: Optional[CutKeys] = None) -> Optional[ReadableSpan]:
    """The copy of ``span`` that Future AGI receives, with the catalog applied.

    ``span`` is already the agent's detached copy, after the TraceConfig hide settings; it is not
    changed. ``session_id`` is the session.id value that keeps its value although its name is
    credential-like; it is still checked for media, URLs, known secrets and credential shapes.
    ``cut`` holds the keys whose value the provider's value length limit may have cut. When the span
    cannot be checked, the copy keeps only its identity and timing; None when even that cannot be
    built.
    """
    try:
        walker = _Walker(_catalog(), _KNOWN.snapshot())
    except Exception:
        # A catalog file that is missing or unreadable, for example in a zipped or frozen app that
        # did not collect the package's data files, is named in the one warning.
        _warn(_load_error)
        return _unchecked(span, None)
    try:
        return walker.span(span, session_id, cut)
    except Exception:
        _warn()
        return _unchecked(span, walker)


def check_text(text: str) -> str:
    """One text with the catalog and the known secrets applied; the placeholder when it cannot be checked."""
    try:
        walker = _Walker(_catalog(), _KNOWN.snapshot())
        return walker.text(walker.catalog.without_credentials_past_urls(text, walker.secrets))
    except Exception:
        logger.debug("traceAI: a text could not be checked", exc_info=True)
        return _REDACTED


def _after_fork() -> None:
    """No thread survives fork, so none of its locks may stay held in the child."""
    global _catalog_lock
    _catalog_lock = threading.Lock()
    _KNOWN._lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
