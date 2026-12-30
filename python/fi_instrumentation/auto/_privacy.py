"""The shared privacy rules, applied to the copy of a span the zero-code agent sends to Future AGI.

Two files next to this module hold them, byte-identical copies of the ones in ``spec/auto-instrumentation``:
``wire/privacy.json``, the names, media signatures and limits every traceAI zero-code agent shares, and
``wire/credential-rule.json``, the word lists of the credential rule. They are loaded once, on first use, and
applied everywhere the copy carries content: attribute keys and values (also the values inside JSON text in an
attribute), span and event names, the status description, event and link attributes, resource and instrumentation
scope attributes, and tracestate entries.

- Credentials become ``<redacted>``: a value under a credential name (``api_key``, ``authorization``, ``password``,
  ``token``, ...), a credential in text (``DB_PASSWORD=...``, ``--token ...``, ``Authorization: Bearer ...``),
  credential and signed-URL query values, ``user:password@`` in a URL, and every known key shape. The name says how
  much a value in text has to look like a credential, so that ``The key: practice`` and ``{"pass": true}`` keep
  their words. ``_credential_text`` holds this rule.
- Known secrets (the Future AGI keys and the values of credential-named environment variables, registered when the
  agent starts) become ``<redacted>`` wherever they appear, also when JSON string escapes spell them. A bracketed
  redaction marker (``[REDACTED]``, ``Bearer [REDACTED]``, ...) is never a known secret.
- Data URIs, base64 media recognized by its first bytes, and media or audio payloads become ``<omitted: ...>``.

Every rule reads the original text and names the parts to replace; they are written once, and overlapping parts
become one. A text in which nothing is replaced stays as it is, byte for byte, and so does the spelling of JSON
around a replaced value.

The application's own processors and exporters never see this copy. Work is bounded by the catalog's depth, node and
text limits, and by a limit on the path of a value (its attribute key and the member names above it): a path longer
than PATH_LIMIT characters or with more than PATH_PARTS components is not checked, and its attribute is left out. A
name of more than the catalog's max_depth components (a path, a key, a hint name or a query name) makes the whole
value ``<redacted>``, and so does a text that needs more work than its length allows. Content that cannot be checked
within those limits, or whose type is not plain data, is dropped without being turned into text; a span that cannot
be checked at all keeps only its identity and timing.
"""

import base64
import binascii
import bisect
import json
import logging
import os
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, NamedTuple, Optional, Tuple
from urllib.parse import unquote, unquote_plus

from opentelemetry import trace as trace_api
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import Link, Status

from fi_instrumentation.auto._credential_pairs import WorkLimit, quoted_end
from fi_instrumentation.auto._credential_text import Edit, TextRule, View, apply_edits, merged
from fi_instrumentation.auto._credential_words import SPACE, CredentialWords, Span, segments, shape_spans
from fi_instrumentation.instrumentation._id_marker import id_marker_digits, remember_send_keys

logger = logging.getLogger("fi_instrumentation.auto")

#: The catalog the predicates come from, shipped next to this module (not an importable package).
CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wire", "privacy.json")
#: The word lists of the credential rule, shipped with it.
WORDS_PATH = os.path.join(os.path.dirname(CATALOG_PATH), "credential-rule.json")
#: What the TraceConfig hide settings write (``REDACTED_VALUE``). It is a stronger policy's result
#: and is never treated as media, although its spelling decodes like the start of an audio frame.
HIDDEN = "__REDACTED__"
#: The key traceAI's context helpers and integrations record a session id under.
SESSION_ID = "session.id"
# The other ids that Future AGI groups spans by.
_IDENTIFIERS = frozenset(("user.id", "gen_ai.conversation.id", "conversation.id"))
# What TraceConfig (redact_secrets_in_identifier) writes for an id that holds a credential.
_IDENTIFIER_MARKER = re.compile("<API_KEY:[0-9a-f]{12}>")
#: The process-wide known secrets: at most this many values (least recently registered go first),
#: each at least this long.
SECRET_LIMIT = 1024
SECRET_MIN_LENGTH = 8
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
# One URI token, including stable replacement markers. A relative reference starts at a text
# boundary; apostrophes are legal URI characters.
_URL = re.compile(
    r'''(?:https?://|(?<!\S)[/?])(?:<redacted>|<omitted: (?:[0-9]+ base64 chars|media|data URI)>|[^\s"<>\\])+''',
    re.I)
# URL framing goes first, so a literal data URI in a query cannot swallow later parameters.
_TEXT = re.compile(rf"(?P<url>{_URL.pattern})|(?P<data>{_DATA.pattern})", re.I)
_URL_START = re.compile(r"(?:https?://|[/?])", re.I)
_PARTS = re.compile(r"[.\[\]]+")
_URL_SAFE = str.maketrans("-_", "+/")
# For JSON-like text that does not parse.
_SPACE = re.compile(r"[ \t\r\n]*")
_STRUCTURE = re.compile(r"[\"'{}\[\]]")
# Text a value length limit may have cut, read as Go's agent reads it (privacy_truncated.go):
# replacement markers stay, a data: token becomes its replacement, and a base64 run of at least
# _CUT_RUN characters is omitted. A run starts at a base64 character other than padding or a line
# break, takes line breaks with it, and ends after at most two padding characters.
_CUT = re.compile(
    r"<redacted>|<omitted: (?:[0-9]{1,40} base64 chars|media|data URI)>"
    r"|(?P<data>(?<![A-Za-z0-9+.\-_:])(?i:data:)[^ \t\r\n\v\f\"'<>\\]*(?:[\r\n]+[A-Za-z0-9+/=_\-]+)*)"
    r"|(?P<run>[A-Za-z0-9+/_\-][A-Za-z0-9+/_\-\r\n]*={0,2})")
_CUT_RUN = 8

# W3C tracestate members, as the OpenTelemetry API accepts them.
_TRACESTATE_KEY = re.compile(r"[a-z][_0-9a-z\-*/]{0,255}|[a-z0-9][_0-9a-z\-*/]{0,240}@[a-z][_0-9a-z\-*/]{0,13}")
_TRACESTATE_VALUE = re.compile(r"[\x20-\x2b\x2d-\x3c\x3e-\x7e]{0,255}[\x21-\x2b\x2d-\x3c\x3e-\x7e]")

_NO_HINT = (False, False, False)  # media, audio, image
_SAFE_INTEGER = 2 ** 53 - 1
_PLAIN = (str, bool, int, float, type(None))
_NUMBERS = (int, float, bool)
_SCALARS = (bool, int, float, type(None))
_DROP = object()

# A user name next to a value under ``pass`` makes that value a password.
_USER_NAME = re.compile(r"(?:user|user_?name|login|e-?mail|uid|usr|user_?id)\Z", re.I)
_USER_MEMBER = re.compile(
    r'"(?:user|user_?name|login|e-?mail|uid|usr|user_?id)"[ \t\r\n]*:[ \t\r\n]*"[^" ]+"', re.I)
_PRIVATE_KEY = re.compile(r"-----(BEGIN|END) (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
_DECODER = json.JSONDecoder()


class _Budget(ValueError):
    """The catalog's depth, node or text limit was reached: the content is not checked, so not sent."""


class _PathBudget(ValueError):
    """A name of more than max_depth components: the whole exported value becomes the placeholder."""


# Data URIs in text -------------------------------------------------------------------------------

# Whitespace written as a percent escape or a JSON string escape.
_ENCODED_BLANK = re.compile(r"%(?:20|09|0[A-Da-d]|[Cc]2%[Aa]0)|\\(?:[tnrfb]|u(?:0009|000[A-Da-d]|0020|00[aA]0|2028|2029|3000))")
_LINE_BREAKS = frozenset("\n\r\u0085\u2028\u2029\x0c\x0b")
_DATA_LINE = re.compile(r"[\r\n]+([A-Za-z0-9+/_=\-]+)")
_BASE64_INDEX = {c: k for k, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")}
_BASE64_INDEX.update({"-": 62, "_": 63})


def _padding(body: str, pad: int, base64_uri: bool, padded: bool, count: int) -> bool:
    """Whether ``pad`` '=' characters after ``body`` are trailing base64 padding: the URI is ;base64, no padding came
    before, the base64 characters read so far, body and the padding are a multiple of four, the last character before
    the padding is a canonical one (its unused low bits are zero) and the line is no single-dash flag ("-api_key=")."""
    if not base64_uri or padded or pad > 2 or not body or body.startswith("-") or (count + len(body) + pad) % 4:
        return False
    return _BASE64_INDEX[body[-1]] % (4 if pad == 1 else 16) == 0


def _data_uri_end(text: str, start: int, end: int) -> int:
    """The end of the data URI that DATA matched at text[start:end].

    A base64 continuation line belongs to it only if its '=' characters are trailing base64 padding. A line followed by
    ':' or '=' is a pair name, never base64. The match is cut before the first line that does not belong, and the text
    after the cut is read as any other text.
    """
    head = start + 5
    while head < end and text[head] not in "\r\n":
        head += 1
    metadata, comma, payload = text[start + 5:head].partition(",")
    base64_uri = bool(comma) and metadata.lower().endswith(";base64")
    decoded = unquote(payload)
    count, padded = sum(1 for ch in decoded if ch in _BASE64_INDEX), "=" in decoded
    position = head
    while position < end:
        line = _DATA_LINE.match(text, position, end)
        if line is None:
            break
        after = gap = line.end()
        while gap < len(text):
            blank = _ENCODED_BLANK.match(text, gap)
            if blank is None and not (text[gap].isspace() and text[gap] not in _LINE_BREAKS):
                break
            gap = blank.end() if blank else gap + 1
        if text[gap:gap + 1] in ("=", ":") or text[gap:gap + 3] in ("%3D", "%3d"):
            break
        body = line.group(1).rstrip("=")
        pad = len(line.group(1)) - len(body)
        if body.startswith("--") or "=" in body or (pad and not _padding(body, pad, base64_uri, padded, count)):
            break
        count, padded, position = count + len(body), padded or bool(pad), after
    return position


def _scan_text(pattern: "re.Pattern[str]", text: str) -> Iterable[Tuple[int, int, str]]:
    """The matches of ``pattern`` (_DATA, or _TEXT with its data group), left to right: (start, end, group name)."""
    position = 0
    while True:
        match = pattern.search(text, position)
        if match is None:
            return
        name = (match.lastgroup or "data") if pattern.groupindex else "data"
        end = _data_uri_end(text, match.start(), match.end()) if name == "data" else match.end()
        yield match.start(), end, name
        position = max(end, match.start() + 1)


_QUERY_ESCAPE = re.compile(r"\+|%[0-7][0-9A-Fa-f]")


def _decode_query(match: "re.Match[str]") -> str:
    escape = match.group()
    return " " if escape == "+" else chr(int(escape[1:], 16))


# Known secrets in text ---------------------------------------------------------------------------

# One JSON string escape, an escape that is none, and the markers, which no secret reaches into.
_SPELLING = re.compile(
    r'\\(?:u[dD][89abAB][0-9A-Fa-f]{2}\\u[dD][c-fC-F][0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|["\\/bfnrt])|\\|<redacted>|'
    + _OMISSION.pattern)
_BOUNDARY = "\ufdd0"  # a code point that is no character


def _decode_spelling(match: "re.Match[str]") -> str:
    spelling = match.group()
    if spelling[0] != "\\" or len(spelling) == 1 or len(spelling) == 6 and spelling[2:4].lower() in _SURROGATES:
        return _BOUNDARY
    return str(json.decoder.scanstring(spelling + '"', 0)[0])


_SURROGATES = frozenset("d" + c for c in "89abcdef")


def _secret_spans(text: str, secrets: Tuple[str, ...]) -> List[Span]:
    """Every occurrence of the known secrets, also one that JSON string escapes spell; none holds a part of a marker."""
    spans: List[Span] = []
    if not secrets:
        return spans
    markers = [marker.start() for marker in re.finditer(_REDACTED, text)]
    for secret in secrets:
        at = text.find(secret)
        while at >= 0:
            end = at + len(secret)
            # The first marker that ends after the occurrence begins.
            index = bisect.bisect_left(markers, at - len(_REDACTED) + 1)
            if index == len(markers) or markers[index] >= end:
                spans.append((at, end))
            at = text.find(secret, at + 1)
    if "\\" in text:
        view = View(text, _SPELLING, _decode_spelling)
        for secret in secrets:
            at = view.text.find(secret)
            while at >= 0:
                start, end = view.original(at, at + len(secret))
                if end - start > len(secret):
                    spans.append((start, end))
                at = view.text.find(secret, at + 1)
    return spans


def _past_path_limits(path: str) -> bool:
    return len(path) > PATH_LIMIT or path.count(".") + path.count("[") >= PATH_PARTS


class _Catalog:
    """One loaded catalog: its credential rule and its media predicate."""

    def __init__(self, catalog: Mapping[str, Any], word_lists: Mapping[str, List[str]]) -> None:
        normalization = catalog["normalization"]
        if normalization["case"] != "ascii_lowercase":
            raise ValueError("unsupported privacy catalog normalization")
        self._fold = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz",
                                   "".join(normalization["remove"]))
        credentials = catalog["credentials"]
        self.redacted = credentials["replacement"]
        self.patterns = tuple(item["contains"] for item in credentials["patterns"])
        self.variable_words = frozenset(credentials["vocabulary"]["words"])
        self.signed = frozenset(self.normalize(name) for name in catalog["signed_url"]["parameters"])
        self.words = CredentialWords(credentials, word_lists)
        self.rule = TextRule(self.words, self.signed)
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

    # Names -------------------------------------------------------------------------------------

    def normalize(self, name: str) -> str:
        return name.translate(self._fold)

    def components(self, path: str) -> List[str]:
        return [part for part in _PARTS.split(path) if part and not part.isdecimal()]

    def leaf(self, path: str) -> str:
        parts = self.components(path)
        return self.normalize(parts[-1]) if parts else ""

    def path_budget(self, name: str) -> None:
        """A name of more than max_depth components (each run between '.', '[' and ']', numbers included) is not read."""
        if name.count(".") + name.count("[") + name.count("]") >= self.max_depth and\
                sum(1 for part in _PARTS.split(name) if part) > self.max_depth:
            raise _PathBudget("privacy path budget")

    def hidden_name(self, path: str) -> bool:
        """A path whose value is hidden whatever it is."""
        self.path_budget(path)
        return bool(self.words.is_published_name(path))

    def vocabulary(self, name: str) -> bool:
        """Whether a word of the name is ``pwd``, ``pass``, ``passphrase``, ``passwd``, ``passcode`` or ``pin``."""
        return any(word in self.variable_words for word in segments(name))

    def credential_name(self, name: str) -> bool:
        """Whether the name of an environment variable says that it holds a credential."""
        return self.hidden_name(name) or any(
            self.vocabulary(part) for part in self.components(name) if not self.words.is_excluded(part))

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

    # Text --------------------------------------------------------------------------------------

    def string_edits(self, value: str, path: str, secrets: Tuple[str, ...], media: bool, audio: bool,
                     hints: Dict[str, Tuple[bool, bool, bool]], framed: bool, depth: int, budget: List[int]) -> List[Edit]:
        """What is replaced in one string value: all of it when it is media, else what text_edits finds."""
        budget[1] -= len(value)
        if budget[1] < 0:
            raise _Budget("privacy text budget")
        replacement = self.media_string(value, path, media, audio, hints, framed)
        if replacement is not None:
            return [(0, len(value), replacement)]
        media, audio, _ = self.context(path, media, audio, hints)
        return self.text_edits(value, secrets, media, audio, framed, depth, budget)

    def text_edits(self, text: str, secrets: Tuple[str, ...], media: bool, audio: bool, framed: bool, depth: int,
                   budget: List[int]) -> List[Edit]:
        """The media, known secrets and credentials of a text. JSON is read by its members, everything else as text."""
        start = 0
        while start < len(text) and text[start] in SPACE:
            start += 1
        opens = text[start:start + 1]
        if opens and opens in "{[\"" and _is_json(text[start:]):
            try:
                return _Document(self, text, secrets, budget).edits(start, media, audio, depth)
            except _TooDeep:
                pass  # read as text, like JSON that does not parse
        cut = opens in ("{", "[")
        known = _secret_spans(text, secrets)
        whole_url = framed and self.is_url_value(text)
        edits = [(first, last, self.redacted) for first, last in known]
        edits += self._media_edits(text, whole_url)
        if cut:
            edits += self.quoted_media(text)
        return edits + self.rule.edits(text, cut, whole_url, known)

    def _media_edits(self, text: str, whole_url: bool) -> List[Edit]:
        """Data URIs in a text, and media in the queries of its URLs."""
        if whole_url:
            return self._url_media(text, 0, len(text))
        edits: List[Edit] = []
        if "data:" not in text.lower():
            for start, end in self.rule.urls(text):
                if text.find("=", start, end) >= 0:
                    edits += self._url_media(text, start, end)
            return edits
        for start, end, group in _scan_text(_TEXT, text):
            if group == "url":
                edits += self._url_media(text, start, end)
            else:
                edits += self._data_uris(text[start:end], start)
        return edits

    def _data_uris(self, text: str, offset: int) -> List[Edit]:
        edits: List[Edit] = []
        for start, end, _ in _scan_text(_DATA, text) if "data:" in text.lower() else ():
            replacement = self.data_uri(text[start:end])
            if replacement is not None:
                edits.append((offset + start, offset + end, replacement))
        return edits

    def _url_media(self, text: str, start: int, end: int) -> List[Edit]:
        """Media in one URL. Its query is one flat object; a value is decoded once, never as another URL."""
        url = text[start:end]
        target, _, fragment = url.partition("#")
        base, _, query = target.partition("?")
        edits = self._data_uris(base, start) + self._data_uris(fragment, end - len(fragment))
        pairs = []
        at = start + len(base) + 1
        for pair in query.split("&"):
            name, equals, value = pair.partition("=")
            if equals:
                name = unquote_plus(name)
                self.path_budget(name)
                pairs.append((name, value, unquote_plus(value), at + len(pair) - len(value)))
            at += len(pair) + 1
        hints = self.index_hints((name, decoded) for name, _, decoded, _ in pairs)
        for name, value, decoded, at in pairs:
            if _past_path_limits(name):
                edits.append((at, at + len(value), self.redacted))
                continue
            replacement = self.media_string(decoded, name, hints=hints)
            if replacement is not None:
                edits.append((at, at + len(value), replacement))
            elif "data:" in decoded.lower():
                view = View(value, _QUERY_ESCAPE, _decode_query)
                for first, last, marker in self._data_uris(view.text, 0):
                    first, last = view.original(first, last)
                    edits.append((at + first, at + last, marker))
        return edits

    def quoted_media(self, text: str) -> List[Edit]:
        """Media in JSON-like text that does not parse, found in one pass over its quoted strings.

        A body cut by a length limit, or the repr of a Python mapping, keeps its quoted strings and
        member names but no structure to walk. A quoted base64 value there is omitted when it starts
        with a catalog media signature, when it is longer than the catalog's threshold for
        unrecognized base64, or when it is a payload by the catalog's names: the value of an audio
        field; or of a MIME payload field, an audio payload field or an image payload field, in an
        object that a MIME, type or modality value earlier in it, or an audio field above it, gave
        that context. A hint written after its payload is not seen. Every other character is kept.
        """
        edits: List[Edit] = []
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
            end = quoted_end(text, start)
            if end is not None:
                colon = _skip_blanks(text, end)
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
                edits.append((start + 1, stop, self.omitted(value)))
            if end is None:
                break
            match = _STRUCTURE.search(text, end)
        return edits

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

    def member_name(self, name: str, secrets: Tuple[str, ...]) -> List[Edit]:
        """What is replaced in the name of an object member: known key shapes and known secrets."""
        return [(start, end, self.redacted) for start, end in shape_spans(name) + _secret_spans(name, secrets)]

    def attribute_name(self, name: str, secrets: Tuple[str, ...]) -> str:
        """The key of an attribute. It may be a URL, so credentials in one are replaced too."""
        edits = self.member_name(name, secrets) + self.rule.user_info(name)
        for start, end in self.rule.urls(name):
            edits += self.rule.query(name, start, end)
        return apply_edits(name, edits)

    # The walk ----------------------------------------------------------------------------------

    def scrub(self, value: Any, path: str = "", siblings: Optional[Mapping[str, Any]] = None,
              secrets: Tuple[str, ...] = (), _media: bool = False, _audio: bool = False, _depth: int = 0,
              _budget: Optional[List[int]] = None, _hints: Optional[Dict[str, Tuple[bool, bool, bool]]] = None,
              framed: bool = True, _cut: bool = False) -> Any:
        """One plain-data value through the catalog, with ``path`` as its structural key.

        ``secrets`` is ordered longest first. ``_cut`` marks a value a value length limit may have
        cut: each text in it then also goes through cut_text. A name (the path, a member name, a query name)
        of more than max_depth components, or a text that needs too much work, makes the whole value ``<redacted>``.
        Raises _Budget past the catalog's other limits, and TypeError for a value that is not plain data;
        nothing is ever turned into text.
        """
        budget = _budget if _budget is not None else [self.max_nodes, self.max_text]
        try:
            hints = self.index_hints(siblings.items(), hints=_hints) if siblings else _hints or {}
            return self._scrub(value, path, secrets, _media, _audio, _depth, budget, hints, framed, _cut, False)
        except (_PathBudget, WorkLimit):
            return self.redacted

    def _scrub(self, value: Any, path: str, secrets: Tuple[str, ...], media: bool, audio: bool, depth: int, budget: List[int],
               hints: Dict[str, Tuple[bool, bool, bool]], framed: bool, cut: bool, user: bool) -> Any:
        budget[0] -= 1
        # The name path budget first: a path of more than max_depth components exports the whole value as the placeholder.
        self.path_budget(path)
        if depth > self.max_depth or budget[0] < 0:
            raise _Budget("privacy structure budget")
        if _past_path_limits(path):
            raise _Budget("privacy path budget")
        if self.hidden_name(path):
            return self.redacted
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
            # Hints are indexed once per object; context is recomputed in path order, so a metadata
            # field resets ancestry and a later local MIME hint starts its own scope.
            hints = self.index_hints(value.items(), path, hints)
            user = any(type(item) is str and item and " " not in item and _USER_NAME.match(name) for name, item in value.items())
            out: Dict[str, Any] = {}
            for name, item in value.items():
                clean = self._scrub(item, path + "." + name if path else name, secrets, media, audio, depth + 1, budget, hints,
                                    True, cut, user)
                key = apply_edits(name, self.member_name(name, secrets))
                # Two keys that are one after scrubbing: one key is kept, in the first one's place, and its value
                # is the placeholder.
                out[key] = self.redacted if key in out else clean
            return out
        if kind is list or kind is tuple:
            if len(value) > budget[0]:
                raise _Budget("privacy structure budget")
            payload = self.context(path, media, audio, hints)[2]
            if payload and value and all(type(item) in _NUMBERS for item in value):
                return self.media_marker
            if not payload and all(type(item) in _SCALARS for item in value) and not self.words.is_new_name(path):
                # Numbers outside a payload stay as they are, as walking each one would leave them;
                # every index path has the same name verdict. Spend what that walk would.
                budget[0] -= len(value)
                if value and (depth + 1 > self.max_depth or budget[0] < 0):
                    raise _Budget("privacy structure budget")
                return list(value)
            return [self._scrub(item, path + "." + str(index), secrets, media, audio, depth + 1, budget, hints, True, cut, user)
                    for index, item in enumerate(value)]
        if kind is not str and kind not in _SCALARS:
            raise TypeError("privacy: not plain data")
        if self.words.hides_member(value, path, user):
            return self.redacted
        if kind is not str:
            if value is not None and self.context(path, media, audio, hints)[2] and not self.scalar_metric(
                    value, path, media, audio, hints):
                return self.media_marker
            return value
        clean = apply_edits(value, self.string_edits(value, path, secrets, media, audio, hints, framed, depth, budget))
        # A cut value is checked as complete text first, then lexically, as the whole text it is now.
        return self.cut_text(clean) if cut and value != HIDDEN else clean


# JSON text ---------------------------------------------------------------------------------------


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def _skip_blanks(text: str, at: int) -> int:
    return _SPACE.match(text, at).end()  # type: ignore[union-attr]


class _TooDeep(ValueError):
    """The JSON of a text has more levels than the catalog's max_depth."""


class _Node(NamedTuple):
    """One value of a JSON text: its place, and what it is. An object holds (name, start, end, node) of each member."""

    start: int
    end: int
    value: Any
    members: Optional[List[Tuple[str, int, int, "_Node"]]] = None
    items: Optional[List["_Node"]] = None

    def plain(self) -> Any:
        """What a hint reads of it: a string, or the strings of an array."""
        return [item.value for item in self.items] if self.items is not None else self.value


class _Document:
    """One JSON text and what is replaced in it, by position, so that blanks, numbers, escapes, the order of members and
    repeated names stay as they are."""

    def __init__(self, catalog: _Catalog, text: str, secrets: Tuple[str, ...], budget: List[int]) -> None:
        self._catalog = catalog
        self._text = text
        self._secrets = secrets
        self._budget = budget
        self._edits: List[Edit] = []
        self._holds_key = "PRIVATE KEY-----" in text
        # (start, end, the brackets open around it) of every value that is written as one, when the text holds a key.
        self._atoms: List[Tuple[int, int, str]] = []

    def edits(self, start: int, media: bool, audio: bool, depth: int) -> List[Edit]:
        catalog = self._catalog
        if depth >= catalog.max_depth:
            raise _Budget("privacy structure budget")  # JSON in the strings of JSON
        root = self._parse(start, 0)
        self._walk(root, "", media, audio, depth + 1, {}, False, "")
        for atom_start, end, closers in self._atoms:
            marks = [mark.group(1) for mark in _PRIVATE_KEY.finditer(self._text, atom_start, end)]
            if "BEGIN" in marks and "END" not in marks[marks.index("BEGIN"):] and closers != self._text[end:].strip(" \t\r\n"):
                # A private key without its END line: nothing after it is shown.
                return [edit for edit in self._edits if edit[0] < end] + [(end, len(self._text), closers)]
        whole = [(first, last, catalog.redacted) for first, last in _secret_spans(self._text, self._secrets)]
        return self._edits + whole + catalog.rule.document_edits(self._text)

    def _parse(self, at: int, depth: int) -> _Node:
        """The value that starts at ``at``. The text is known to be valid JSON."""
        text, budget = self._text, self._budget
        if depth > self._catalog.max_depth:
            raise _TooDeep("privacy structure depth")
        budget[0] -= 1
        if budget[0] < 0:
            raise _Budget("privacy structure budget")
        opens = text[at]
        if opens == '"':
            value, end = json.decoder.scanstring(text, at + 1)
            return _Node(at, end, value)
        if opens not in "{[":
            value, end = _DECODER.raw_decode(text, at)
            return _Node(at, end, value)
        members: List[Tuple[str, int, int, _Node]] = []
        items: List[_Node] = []
        position = _skip_blanks(text, at + 1)
        while text[position] not in "}]":
            if opens == "{":
                name, end = json.decoder.scanstring(text, position + 1)
                budget[1] -= len(name)
                node = self._parse(_skip_blanks(text, _skip_blanks(text, end) + 1), depth + 1)
                members.append((name, position, end, node))
            else:
                node = self._parse(position, depth + 1)
                items.append(node)
            position = _skip_blanks(text, node.end)
            if text[position] == ",":
                position = _skip_blanks(text, position + 1)
        if budget[1] < 0:
            raise _Budget("privacy text budget")
        if opens == "{":
            return _Node(at, position + 1, None, members=members)
        return _Node(at, position + 1, None, items=items)

    def _walk(self, node: _Node, path: str, media: bool, audio: bool, depth: int, hints: Dict[str, Tuple[bool, bool, bool]],
              user: bool, closers: str) -> None:
        catalog, value = self._catalog, node.value
        catalog.path_budget(path)
        if _past_path_limits(path):
            raise _Budget("privacy path budget")
        hidden = catalog.hidden_name(path) if path else False
        if self._holds_key and (hidden or type(value) is str):
            self._atoms.append((node.start, node.end, closers))
        if hidden or path and value is not None and catalog.words.hides_member(value, path, user):
            self._replace(node, catalog.redacted)
        elif node.members is not None:
            self._walk_members(node, node.members, path, media, audio, depth, hints, "}" + closers)
        elif node.items is not None:
            payload = catalog.context(path, media, audio, hints)[2]
            if payload and node.items and all(type(item.value) in _NUMBERS for item in node.items):
                self._replace(node, catalog.media_marker)
                return
            for index, item in enumerate(node.items):
                self._walk(item, path + "." + str(index), media, audio, depth + 1, hints, user, "]" + closers)
        elif type(value) is str:
            self._map(node.start, node.end, value, catalog.string_edits(
                value, path, self._secrets, media, audio, hints, True, depth, self._budget))
        elif value is not None and catalog.context(path, media, audio, hints)[2] and not catalog.scalar_metric(
                value, path, media, audio, hints):
            self._replace(node, catalog.media_marker)
        elif self._secrets and any(secret in self._text[node.start:node.end] for secret in self._secrets):
            self._replace(node, catalog.redacted)  # a number that holds a known secret

    def _walk_members(self, node: _Node, members: List[Tuple[str, int, int, _Node]], path: str, media: bool, audio: bool, depth: int,
                      hints: Dict[str, Tuple[bool, bool, bool]], closers: str) -> None:
        catalog = self._catalog
        hints = catalog.index_hints(((name, item.plain()) for name, _, _, item in members), path, hints)
        first = members[0][1] if members else node.end
        user = _USER_MEMBER.search(self._text, first, first + 400) is not None
        for name, start, end, item in members:
            self._map(start, end, name, catalog.member_name(name, self._secrets))
            self._walk(item, path + "." + name if path else name, media, audio, depth + 1, hints, user, closers)

    def _replace(self, node: _Node, marker: str) -> None:
        """A whole value becomes a marker; a string keeps its quotes."""
        if type(node.value) is str and node.value:
            self._edits.append((node.start + 1, node.end - 1, marker))
        else:
            self._edits.append((node.start, node.end, '"' + marker + '"'))

    def _map(self, start: int, end: int, logical: str, edits: List[Edit]) -> None:
        """Carry the edits of a string to its spelling in the text."""
        if not edits:
            return
        if end - start - 2 == len(logical):
            self._edits += [(start + 1 + first, start + 1 + last, _escaped(marker)) for first, last, marker in edits]
            return
        view = View(self._text[start + 1:end - 1], _SPELLING, lambda match: "?" * (1 if match.group()[0] == "\\" else len(match.group())))
        for first, last, marker in merged(edits):
            if first < last:
                first, last = view.original(first, last)
                self._edits.append((start + 1 + first, start + 1 + last, _escaped(marker)))


def _escaped(marker: str) -> str:
    return json.dumps(marker, ensure_ascii=False)[1:-1]


def _unescaped(raw: str) -> str:
    """A quoted token's text with the escapes that base64 or a MIME type can carry undone."""
    if "\\" not in raw:
        return raw
    return raw.replace("\\/", "/").replace("\\n", "\n").replace("\\r", "\r")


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
                credential = catalog.credential_name(name)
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
                _loaded = _Catalog(_read_json(CATALOG_PATH), _read_json(WORDS_PATH))
            except Exception as error:
                _load_error = f"the privacy catalog could not be loaded ({type(error).__name__})"
                raise RuntimeError(_load_error) from None
        return _loaded


def _read_json(path: str) -> Any:
    with open(path, "rb") as handle:
        return json.loads(handle.read().decode("utf-8"))


def scrub(value: Any, path: str = "", siblings: Optional[Mapping[str, Any]] = None,
          secrets: Iterable[str] = (), framed: bool = True, cut: bool = False) -> Any:
    """``value`` through the catalog, as the export sanitizer checks one attribute value.

    ``path`` is its key, ``siblings`` maps the other keys of its object to their values (MIME and
    type hints), ``secrets`` are known secrets, ``framed`` is False only for free text, and ``cut``
    is True for a value that a value length limit may have cut.
    """
    return _catalog().scrub(value, path, siblings, _ordered(secrets), framed=framed, _cut=cut)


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
            return str.__str__(value)
        if issubclass(kind, int):
            return int.__int__(value)
        if issubclass(kind, float):
            return float.__float__(value)
        return _DROP

    def text(self, value: Any) -> str:
        """An exported text."""
        clean = self.catalog.scrub(_plain_text(value), "", None, self.secrets, _budget=self.budget())
        if type(clean) is not str:
            raise TypeError("privacy: text became structure")
        return clean

    def attributes(self, attributes: Optional[Mapping[str, Any]], session_id: Optional[str] = None,
                   cut: FrozenSet[str] = frozenset()) -> Dict[str, Any]:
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
                was_cut = key in cut
                kept_session = session_id is not None and key == SESSION_ID and item == session_id
                if kept_session:
                    clean = catalog.scrub(item, "", None, self.secrets, _budget=budget, _cut=was_cut)
                elif hints is None:
                    clean = catalog.redacted
                else:
                    clean = catalog.scrub(item, key, None, self.secrets, _depth=1, _budget=budget, _hints=hints,
                                          _cut=was_cut)
                if type(item) is str and (kept_session or key in _IDENTIFIERS):
                    # A credential in an id is hidden, and two sessions stay two sessions.
                    if _IDENTIFIER_MARKER.fullmatch(item):
                        clean = item
                    elif shape_spans(item) or _secret_spans(item, self.secrets):
                        clean = f"<redacted:{id_marker_digits(item)}>"
                name = catalog.attribute_name(key, self.secrets)
            except Exception as error:
                logger.debug("traceAI: an attribute could not be checked for Future AGI and was not sent (%s)",
                             type(error).__name__)
                continue
            clean = _attribute(clean)
            if clean is not _DROP:
                # Two keys that are one after scrubbing: one key is kept, in the first one's place, and its
                # value is the placeholder.
                out[name] = catalog.redacted if name in out else clean
        return out

    def context(self, context: Optional[trace_api.SpanContext]) -> Optional[trace_api.SpanContext]:
        """The span context with its tracestate entries checked; an entry that cannot be kept is left out."""
        if context is None or not context.trace_state:
            return context
        entries: List[Tuple[str, str]] = []
        seen = set()
        changed = False
        for key, value in context.trace_state.items():
            clean_key = self.text(key)
            clean = self.catalog.scrub(_plain_text(value), key, None, self.secrets, _budget=self.budget())
            if clean_key != key or clean != value:
                changed = True
            if (type(clean) is not str or clean_key in seen or not _TRACESTATE_KEY.fullmatch(clean_key)
                    or not _TRACESTATE_VALUE.fullmatch(clean)):
                changed = True
                continue
            seen.add(clean_key)
            entries.append((clean_key, clean))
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


def _after_fork() -> None:
    """No thread survives fork, so none of its locks may stay held in the child."""
    global _catalog_lock
    _catalog_lock = threading.Lock()
    _KNOWN._lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
