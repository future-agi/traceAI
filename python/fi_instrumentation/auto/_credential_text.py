"""The credential rule on one text: which parts of it are hidden.

``TextRule.edits`` reads the original text and returns the parts to replace; nothing is written until
every reader has seen the same text. The same readers then run on the text with one level of escapes
undone (a JSON string inside a string, a URL-encoded body, HTML entities, typographic quotes), up to
four levels, and their edits are carried back to the original (``View``).

The rule is written down in ``spec/auto-instrumentation/README.md``. Pairs of a name and a value are read
in ``_credential_pairs``, names and values in ``_credential_words``.
"""

import bisect
import re
from typing import Callable, FrozenSet, Iterable, Iterator, List, Match, Optional, Sequence, Tuple
from urllib.parse import unquote_plus

from fi_instrumentation.auto._credential_pairs import (
    QUOTE, Edit, PairReader, is_closed, member_end, quoted_end, scheme_before)
from fi_instrumentation.auto._credential_words import (
    AMBIGUOUS, AUTHORIZATION, BLANKS, CLEAR, COOKIE, MARK, PASSWORD, PIN, SECRET, STANDARD, UUID, CredentialWords, Kind,
    Span, ambiguous_value, fold, is_date_like, is_digest, is_digits, is_path, is_pin, is_wordy, line_end, looks_like_token,
    lower, names_a_secret, shape_spans, weak_value, with_user)

Decoder = Callable[[Match[str]], Optional[str]]


def merged(edits: Iterable[Edit]) -> List[Edit]:
    """Edits in order; overlapping ones become one over their union, with the replacement of the first."""
    out: List[Edit] = []
    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], -edit[1], -len(edit[2]))):
        if out and start < out[-1][1]:
            if end > out[-1][1]:
                out[-1] = (out[-1][0], end, out[-1][2])
        else:
            out.append((start, end, replacement))
    return out


def apply_edits(text: str, edits: Iterable[Edit]) -> str:
    parts: List[str] = []
    copied = 0
    for start, end, replacement in merged(edits):
        parts += (text[copied:start], replacement)
        copied = end
    return "".join(parts) + text[copied:] if parts else text


# Views -------------------------------------------------------------------------------------------


class View:
    """A text with some of its characters rewritten, and where each character comes from.

    ``decode`` gives the character a match stands for, '' for a match that is left out, and None for one
    that stays as it is.
    """

    def __init__(self, source: str, pattern: "re.Pattern[str]", decode: Decoder, parent: "Optional[View]" = None) -> None:
        self._parent = parent
        parts: List[str] = []
        # For each rewritten match: where it stands here, where the text goes on here, and its span in the source.
        self._at: List[int] = []
        self._after: List[int] = []
        self._spans: List[Span] = []
        copied = length = 0
        for match in pattern.finditer(source):
            character = decode(match)
            if character is None:
                continue
            start, end = match.span()
            parts += (source[copied:start], character)
            length += start - copied
            self._at.append(length)
            length += len(character)
            self._after.append(length)
            self._spans.append((start, end))
            copied = end
        self.changed = bool(parts)
        self.text = "".join(parts) + source[copied:] if parts else source

    def _source(self, at: int) -> Span:
        """The characters of the source that the character at ``at`` stands for."""
        index = bisect.bisect_right(self._at, at) - 1
        if index < 0:
            return at, at + 1
        if at < self._after[index]:
            return self._spans[index]
        start = self._spans[index][1] + at - self._after[index]
        return start, start + 1

    def original(self, start: int, end: int) -> Span:
        first, last = self._source(start)[0], self._source(end - 1)[1]
        return self._parent.original(first, last) if self._parent else (first, last)


_TYPOGRAPHIC = {"\u201c": "\"", "\u201d": "\"", "\u201e": "\"", "\u00ab": "\"", "\u00bb": "\"", "\u2018": "'", "\u2019": "'",
                "\u201a": "'", "\uff1d": "=", "\uff1a": ":"}
_ENTITIES = {"quot": "\"", "amp": "&", "lt": "<", "gt": ">", "apos": "'", "nbsp": " "}
_CONTROLS = {"n": "\n", "r": "\r", "t": "\t"}
_ESCAPE = re.compile(
    r"""\\u([0-9A-Fa-f]{4})|\\x([0-9A-Fa-f]{2})|\\(["'/\\nrt`])|%([2-7][0-9A-Fa-f])"""
    r"""|&(quot|amp|lt|gt|apos|nbsp|\#[0-9]{1,5}|\#x[0-9A-Fa-f]{1,5});"""
    "|(\x1b\\[[0-9;]{0,16}m|[\u200b-\u200d\u2060\ufeff]"
    "|</?(?:b|strong|i|em|u|code|span|font|kbd)(?:[ \t][^<>]{0,200})?>)"
    "|([" + "".join(_TYPOGRAPHIC) + "\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000])")
_LEVELS = 4


def _decode_escape(match: Match[str]) -> Optional[str]:
    unicode, byte, character, percent, entity, gone, special = match.groups()
    if gone:
        return ""
    if special:
        return _TYPOGRAPHIC.get(special, " ")
    if character:
        return _CONTROLS.get(character, character)
    if entity in _ENTITIES:
        return _ENTITIES[entity]
    if entity:
        code = int(entity[2:], 16) if entity[1] in "xX" else int(entity[1:])
    else:
        code = int(unicode or byte or percent, 16)
    return chr(code) if 32 <= code < 127 or code == 160 else None


def _views(text: str) -> Iterator[Tuple[str, Optional[View]]]:
    """The text, then the same text with one more level of escapes undone each time."""
    yield text, None
    view = None
    if text.isascii() and not any(mark in text for mark in "\\%&\x1b<"):
        return
    for _ in range(_LEVELS):
        view = View(view.text if view else text, _ESCAPE, _decode_escape, view)
        if not view.changed:
            return
        yield view.text, view


# URLs --------------------------------------------------------------------------------------------

_OMISSION = r"<omitted: [^<>]{1,60}>"
_URL_TOKEN = re.compile(
    "(?:[hH][tT][tT][pP][sS]?://|[/?](?<![^" + BLANKS + "].))(?:<redacted>|" + _OMISSION + "|[^" + BLANKS + "\"<>\\\\])+")
_USER_INFO_END = re.compile("<redacted>|[" + BLANKS + "/?#\"<>\\\\]")
_USER_WORD_END = re.compile("[" + BLANKS + "\"'<>\\\\`]")
_PORT = re.compile(r"[0-9]{1,5}|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\{[A-Za-z_][A-Za-z0-9_]*\}|PORT|<[a-z_]+>")
_IMAGE_VERSION = re.compile("sha256:|v[0-9]|[0-9]+[.][0-9]+[.][0-9]+(?![.0-9])")
_VARIABLE = re.compile(r"\$\{?[A-Za-z_]+\}?|\{[A-Za-z_]+\}|<[a-z_]+>")

# Command lines and other forms --------------------------------------------------------------------

_FLAG = re.compile(
    r"""-(?<![^ \t\r\n\v\f"'`(\[]-)(-?)([A-Za-z][A-Za-z0-9_.-]{0,127})(?:[ \t]+(?:\\\r?\n[ \t]*)?)(?=[^ \t\r\n])""")
_FLAG_PLACE = re.compile("[A-Z][A-Z_]*")
_COMMAND_LINE = re.compile(
    r"[ \t]*(?:[$>#%] )?(?:(?:sudo|env|time|nohup)[ \t]+)*(?:[A-Z_][A-Z0-9_]*=[^ \t]*[ \t]+)*[a-z./~][A-Za-z0-9_./~+-]*(?:[ \t]|$)")
_COMMAND_WORDS = frozenset(("run", "add", "pass", "in", "a", "at", "e"))
_CALL_PAIR = re.compile(r"""\([ \t]*(["'])([^"'\r\n]{2,128})\1[ \t]*,[ \t]*(["'])([^"'\r\n]+)\3""")
_SETTERS = ("setHeader", "SetHeader", "setRequestHeader", "SetRequestHeader", ".header", ".Header", ".Add", "addHeader",
            "AddHeader", "setenv", "putenv", "define", "setdefault", "getenv", ".get", ".set", ".put", ".append", ".fetch")
_FLAG_ITEM = re.compile(
    r"""(["'])--?([A-Za-z][A-Za-z0-9_.-]{1,127})\1[ \t]*,[ \t\r\n]*(["'])([^"'\r\n-][^"'\r\n]*)\3""")
_NAME_VALUE = re.compile(
    r"""(?<![A-Za-z0-9_-])["']?(?:name|key)["']?[ \t]*[:=][ \t]*(["'])([^"'\r\n]{2,128})\1[ \t\r\n,;]*"""
    r"""["']?value["']?[ \t]*[:=][ \t]*(["'])([^"'\r\n]+)\3""")
_YAML_VALUE = re.compile(
    r"""(?:^|\n)[ \t]*(?:- )?(?:name|key):[ \t]*["']?([A-Za-z_][A-Za-z0-9_.-]{1,127})["']?[ \t]*\r?\n"""
    r"""[ \t]*value:[ \t]*["']?([^"'\r\n]+)""")
_TWO_ITEMS = re.compile(
    r"""[\[(](?<![A-Za-z0-9_].)[ \t]*(["'])([^"'\r\n]{2,128})\1[ \t]*,[ \t]*(["'])([^"'\r\n]+)\3[ \t]*[\])]""")
_FORM_DATA = re.compile(r"""name="([^"\r\n]{2,128})"(?:;[^\r\n]*)?\r?\n(?:[A-Za-z-]+:[^\r\n]*\r?\n)*\r?\n([^\r\n]+)(?=\r?\n--)""")
_PASSWORD_CALL = re.compile(r"""(?:\.p|[a-z]P)assword\([ \t]*(["'])([^"'\r\n]+)\1[ \t]*\)""")
_AUTH_PAIR = re.compile(
    r"""auth(?<![A-Za-z0-9_]auth)[ \t]*=[ \t]*\([ \t]*(["'])[^"'\r\n]*\1[ \t]*,[ \t]*(["'])([^"'\r\n]+)\2[ \t]*\)""")
_OTHER_LANGUAGES = ("passwort", "kennwort", "mot de passe", "contrase\u00f1a", "contrasena", "senha", "wachtwoord",
                    "has\u0142o", "heslo", "\u043f\u0430\u0440\u043e\u043b\u044c", "\u5bc6\u7801",
                    "\u30d1\u30b9\u30ef\u30fc\u30c9")
_OTHER_LANGUAGE_PAIR = re.compile("(?<![A-Za-z0-9_])(?:" + "|".join(_OTHER_LANGUAGES) + ")[ \t]*[:=][ \t]*([!-~]{6,})", re.I)
_ENTRY = re.compile(
    r"""<[A-Za-z][A-Za-z0-9_:-]*[ \t][^<>]*?(?:name|key)=(["'])([^"'<>\r\n]{2,128})\1[^<>]*>([^<>\r\n]+)</""")
_TAG = re.compile(
    r"<(?:[A-Za-z0-9_]+:)?([A-Za-z_][A-Za-z0-9_.-]{0,127})(?:[ \t][^<>]*)?>(?:[ \t\r\n]*<!\[CDATA\[)?([^<>\]]+)(?:\]\]>[ \t\r\n]*)?</")
_USER_TAG = re.compile(r"<(?:user|username|login)>[^<>]+</[a-z]+>[ \t\r\n]*\Z", re.I)
_NETRC = re.compile(
    r"(?:^|\n)[ \t]*(?:machine[ \t]+[^ \t\r\n]+|default)[ \t\r\n]+login[ \t]+[^ \t\r\n]+[ \t\r\n]+"
    r"(?:account[ \t]+[^ \t\r\n]+[ \t\r\n]+)?password[ \t]+([^ \t\r\n]+)")
_BLANK_VALUE = re.compile("[ ]([A-Za-z0-9+/_=.-]{16,})(?![A-Za-z0-9+/_=-])")
_BLANK_NAME = re.compile("(?<![A-Za-z0-9_.-])[A-Za-z_][A-Za-z0-9_-]{4,63}\\Z")
_IS = re.compile("[ ](?:[iI][sS][ ]?:?|->|:[ ][iI][sS])[ ]+[\"'`]?([^ \t\r\n\"'`]+)")
_IS_NAME = re.compile("(?<![A-Za-z0-9])(?:password|passwd|passphrase|api key|access token|secret key)\\Z", re.I)
_COUNTED = re.compile("[0-9]+[a-z]+$")
_SQL_PASSWORD = re.compile("(?:IDENTIFIED BY|(?<=[ \n])PASSWORD|(?<=^)PASSWORD)[ \t]+'([^'\r\n]+)'")
_C_DEFINE = re.compile("#define[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]+\"([^\"\r\n]+)\"")
_OPENSSL_PASS = re.compile("-pass(?:in|out)[ \t]+pass:([^ \t\r\n\"']+)")
_CURL_USER = re.compile("[ \t](?:-u|--user)[ \t]+[\"']?[^ \t\r\n:\"'$]+:([^ \t\r\n\"']+)")
_CURL = re.compile("curl(?<![A-Za-z0-9_]curl)(?=[ \t])")
_CLI_PASSWORD = re.compile("(?:password|passwd)[ ]'([^' \r\n]+)'(?=[ ])")

_LOOSE_NAME = re.compile("\"([^\"\\\\\r\n]{1,128})\"[ \t\r\n]*:[ \t\r\n]*")
_JSON_BLANKS = re.compile("[ \t\r\n]*")
_ANY_QUOTE = re.compile("[\"']")
_BARE_MEMBER_END = re.compile("[,}\\] \t\r\n\v\f]")


class TextRule:
    """The credential rule for text, with the names of one catalog."""

    def __init__(self, words: CredentialWords, signed: FrozenSet[str]) -> None:
        self.words = words
        self._signed = signed

    def is_query_name(self, name: str) -> bool:
        """A query name that hides any value: a published credential name, or a part of a signed URL."""
        return fold(name) in self._signed or self.words.is_published_name(name)

    def edits(self, text: str, cut: bool = False, whole_url: bool = False, known: Sequence[Span] = ()) -> List[Edit]:
        """What the rule replaces in a text. ``cut`` marks JSON that does not parse, ``whole_url`` a value that is one
        URL, and ``known`` the known secrets in it, which stand for one word each."""
        out: List[Edit] = []
        for shown, view in _views(text):
            found = self._read(shown, cut, view is not None, whole_url and view is None, known if view is None else ())
            found = [edit for edit in found if edit[0] < edit[1]]
            out += [(*view.original(start, end), mark) for start, end, mark in found] if view else found
        return out

    def document_edits(self, text: str) -> List[Edit]:
        """Names and values that stand beside each other in a JSON text: ``name`` and ``value`` members, ``["--token", "x"]``.
        The members themselves are read by their own names."""
        out: List[Edit] = []
        for pair in _NAME_VALUE.finditer(text) if "value" in text else ():
            kind, value = self.words.kind(pair.group(2)), pair.group(4)
            reader = PairReader(self.words, value)
            if (kind.cls == AUTHORIZATION and reader.authorization(0, len(value), True, False, True)
                    or kind.cls == COOKIE and reader.cookie(0, len(value))
                    or kind.cls in (CLEAR, SECRET, PIN) and value != MARK and self.words.hides_quoted(value, kind)):
                out.append((*pair.span(4), MARK))
        items = list(_FLAG_ITEM.finditer(text)) if '"-' in text else []
        items += [item for item in _TWO_ITEMS.finditer(text) if self.words.is_mixed(item.group(4))]
        for item in items:
            kind = self.words.kind(item.group(2))
            if kind.cls in (CLEAR, SECRET, PIN) and self.words.hides_quoted(item.group(4), kind):
                out.append((*item.span(4), MARK))
        return out

    def _read(self, text: str, cut: bool, is_view: bool, whole_url: bool, known: Sequence[Span]) -> List[Edit]:
        shapes = shape_spans(text)
        urls = self.urls(text)
        out = [(start, end, MARK) for start, end in shapes] + self.user_info(text)
        for url in urls:
            out += self.query(text, *url)
        if whole_url:
            out += self.query(text, 0, len(text))  # a data URI in its query may hold blanks
        words = [*shapes, *known]
        if words:
            # A known shape is one word, so that a blank or a quote in it does not end a URL.
            masked = _masked(text, words)
            out += self.user_info(masked)
            for url in self.urls(masked):
                out += self.query(masked, *url)
        if cut:
            out += self._loose_members(text) if is_view else self._members(text)
        reader = PairReader(self.words, text, urls)
        return out + reader.edits() + self._flags(reader) + self._forms(reader)

    # URLs ------------------------------------------------------------------------------------

    @staticmethod
    def urls(text: str) -> List[Span]:
        return [found.span() for found in _URL_TOKEN.finditer(text)] if "/" in text or "?" in text else []

    def query(self, text: str, start: int, end: int) -> List[Edit]:
        """The credential values in the query of one URL."""
        question = text.find("?", start, end)
        fragment = text.find("#", start, end)
        if question < 0 or 0 <= fragment < question:
            return []
        end = fragment if fragment >= 0 else end
        pairs = []
        at = question + 1
        while at <= end:
            stop = text.find("&", at, end)
            stop = end if stop < 0 else stop
            equals = text.find("=", at, stop)
            if equals >= 0 and text[equals + 1:stop] != MARK:
                pairs.append((equals + 1, stop, unquote_plus(text[at:equals])))
            at = stop + 1
        out: List[Edit] = []
        user = None
        for first, last, name in pairs:
            if self.is_query_name(name):
                out.append((first, last, MARK))
            elif first < last and self.words.is_new_name(name):
                if user is None:
                    user = any(fold(other) in self.words.users and a < b for a, b, other in pairs)
                kind = self.words.kind(name)
                if user and kind.last == "pass":
                    kind = Kind(CLEAR, "pass", False, kind.upper, True, name)
                if self.words.hides_quoted(unquote_plus(text[first:last]), kind):
                    out.append((first, last, MARK))
        return out

    def user_info(self, text: str) -> List[Edit]:
        """``user:password`` in ``scheme://user:password@host``."""
        out: List[Edit] = []
        slashes = text.find("://")
        word: Tuple[int, int, int] = (0, -1, -1)  # a word without blanks: from, to, its last @
        while slashes >= 0:
            start = slashes + 3
            scheme = scheme_before(text, slashes)
            next_slashes = text.find("://", start)
            if not scheme:
                slashes = next_slashes
                continue
            stop = len(text)
            for mark in _USER_INFO_END.finditer(text, start):
                if mark.group() != MARK:
                    stop = mark.start()
                    break
            at = text.rfind("@", start, stop)
            colon = text.find(":", start, stop)
            if at < 0 and 0 <= colon and text[start] != "[" and stop < len(text) and text[stop] in "/?#" and not _PORT.fullmatch(
                    text, colon + 1, stop):
                # An @ later in the word: the password holds a slash, a question mark or a hash.
                if not word[0] <= stop < word[1]:
                    end = _USER_WORD_END.search(text, stop)
                    last = end.start() if end else len(text)
                    word = (stop, last, text.rfind("@", stop, last))
                at = word[2] if word[2] >= stop else -1
            if at >= 0 and self._is_user_info(text, lower(scheme), start, at):
                out.append((start, at, MARK))
            slashes = next_slashes
        return out

    def _is_user_info(self, text: str, scheme: str, start: int, at: int) -> bool:
        info = text[start:at]
        if not info or info == MARK or info.endswith(":" + MARK):
            return False
        user, colon, password = info.partition(":")
        if not colon:
            return looks_like_token(info) or UUID.fullmatch(info) is not None
        if scheme.endswith(("http", "https")):
            return scheme in ("http", "https") or not _VARIABLE.fullmatch(password or "-")
        if _IMAGE_VERSION.match(text, at + 1, at + 24):
            return False  # docker://alpine:3.20@sha256:...
        if not password:
            return looks_like_token(user) or UUID.fullmatch(user) is not None
        words = self.words
        return not (words.is_placeholder(password, words.fixed)
                    or words.is_placeholder(user, frozenset()) and lower(password) in words.nouns
                    or lower(password) in words.word_placeholders and lower(user) in words.user_placeholders)

    # Cut JSON --------------------------------------------------------------------------------

    def _members(self, text: str) -> List[Edit]:
        """JSON cut by a length limit, or the repr of a Python mapping: one pass over its quoted strings; each published
        credential name loses its value, and an open string or bracket runs to the end."""
        out: List[Edit] = []
        quote = _ANY_QUOTE.search(text)
        while quote:
            start = quote.start()
            end = quoted_end(text, start)
            if end is None:
                break
            colon = _skip_json_blanks(text, end)
            if text.startswith(":", colon) and self.words.is_published_name(text[start + 1:end - 1]):
                value = _skip_json_blanks(text, colon + 1)
                end = _member_value_end(text, value)
                if text[value:value + 1] in ("{", "["):
                    # An unbalanced round bracket in it must not end the value early.
                    end = max(end, member_end(text, value, groups=False))
                out.append((value, end, text[start] + MARK + text[start]))
            quote = _ANY_QUOTE.search(text, end)
        return out

    def _loose_members(self, text: str) -> List[Edit]:
        """Cut JSON with its escapes undone: the quotes around the outer string are gone, so a name may stand anywhere."""
        out: List[Edit] = []
        at = 0
        for name in _LOOSE_NAME.finditer(text):
            if name.start() < at or not self.words.is_published_name(name.group(1)):
                continue
            start = name.end()
            at = end = _member_value_end(text, start)
            if text.startswith("\"", start):
                end = end - 1 if text.endswith("\"", 0, end) and end > start + 1 else end
                start += 1
            if start < end:
                out.append((start, end, MARK))
        return out

    # Command lines ---------------------------------------------------------------------------

    def _flags(self, reader: PairReader) -> List[Edit]:
        """``--name value`` and ``-name value``."""
        out: List[Edit] = []
        text, line = reader.text, reader.line
        if "-" not in text:
            return out
        for flag in _FLAG.finditer(text):
            kind = self.words.kind(flag.group(2))
            if not kind.cls or kind.cls == AUTHORIZATION or not flag.group(1) and not (
                    kind.cls in (CLEAR, SECRET) and len(flag.group(2)) > 3):
                continue
            start = flag.end()
            limit = line_end(text, start)
            opened = QUOTE.match(text, start)
            quote = opened.group() if opened else ""
            if quote and quote == line.open_quote(flag.start()):
                continue
            if quote:
                start += len(quote)
                end = reader.quote_close(quote, start, limit)
                end = limit if end < 0 else end
            else:
                end = reader.word_end(start, limit)
            value = text[start:end]
            if not value or value == MARK or text[start] in "-\\":
                continue
            if kind.cls == COOKIE:
                out += reader.cookie(start, end)
            elif self._hides_flag(reader, flag, kind, value, bool(quote), end, limit):
                out.append((start, end, MARK))
        return out

    def _hides_flag(self, reader: PairReader, flag: Match[str], kind: Kind, value: str, quoted: bool, end: int, limit: int) -> bool:
        words, text = self.words, reader.text
        if kind.cls == PIN:
            return is_pin(value, kind) or ambiguous_value(value, kind)
        if kind.cls == AMBIGUOUS:
            return ambiguous_value(value, kind)
        if quoted:
            return words.hides_quoted(value, kind)
        if (words.is_placeholder(value, words.plain) or words.is_placeholder(value, words.flag_words)
                or _FLAG_PLACE.fullmatch(value.rstrip(".,;]")) or is_path(value) or names_a_secret(value) or is_date_like(value)
                or words.is_reference(value, text[end - len(value):min(limit, end + 160)], flag.group(2))):
            return False
        if kind.cls == SECRET:
            return weak_value(value, True)
        if words.is_mixed(value):
            return True
        if is_digits(value):
            return len(value) > 3
        if len(value) <= 3 or not value.isascii() or not value.isalpha() or not value.islower() or value in words.sentence:
            return False
        after = text[end:min(limit, end + 160)].split()
        return (not after or lower(after[0]).strip(".,") not in words.after_words) and self._is_command(reader, flag.start())

    def _is_command(self, reader: PairReader, at: int) -> bool:
        """The line begins like a command, and no sentence about the flag stands before it."""
        text = reader.text
        start = max(reader.line.start(at), at - 2000)
        quote = reader.line.open_quote(at)
        if quote:
            start = max(start, text.rfind(quote, start, at) + 1)
        before = text[start:at]
        reader.spend(len(before))
        return _COMMAND_LINE.match(before) is not None and not any(
            lower(word).strip(".,:") in self.words.flag_words and word not in _COMMAND_WORDS for word in before.split())

    # Other forms -----------------------------------------------------------------------------

    def _forms(self, reader: PairReader) -> List[Edit]:
        """Forms without a separator between name and value: calls, lists, tags, form data, sentences."""
        text = reader.text
        low = text.lower()
        out: List[Edit] = []

        def named(name: str, start: int, end: int) -> None:
            kind = self.words.kind(name)
            if kind.cls == AUTHORIZATION:
                out.extend(reader.authorization(start, end, True, False, True))
            elif kind.cls == COOKIE:
                out.extend(reader.cookie(start, end))
            elif kind.cls and text[start:end] != MARK and self.words.hides_quoted(text[start:end], kind):
                out.append((start, end, MARK))

        def password(start: int, end: int) -> None:
            if text[start:end] != MARK and self.words.hides_quoted(text[start:end], PASSWORD):
                out.append((start, end, MARK))

        if "(" in text and "," in text:
            for call in _CALL_PAIR.finditer(text):
                if text.endswith(_SETTERS, max(0, call.start() - 20), call.start()):
                    named(call.group(2), *call.span(4))
        if "\"-" in text or "'-" in text:
            for item in _FLAG_ITEM.finditer(text):
                named(item.group(2), *item.span(4))
        if "value" in text:
            for pair in _NAME_VALUE.finditer(text):
                named(pair.group(2), *pair.span(4))
            for pair in _YAML_VALUE.finditer(text):
                named(pair.group(1), *pair.span(2))
        if "name=\"" in text and "\n--" in text:
            for pair in _FORM_DATA.finditer(text):
                named(pair.group(1), *pair.span(2))
        if "," in text and ("[" in text or "(" in text):
            for pair in _TWO_ITEMS.finditer(text):
                if " " in pair.group(4) or self.words.is_mixed(pair.group(4)):
                    named(pair.group(2), *pair.span(4))
        if "assword(" in text:
            for call in _PASSWORD_CALL.finditer(text):
                password(*call.span(2))
        if "auth" in text and "(" in text:
            for pair in _AUTH_PAIR.finditer(text):
                password(*pair.span(3))
        if "</" in text:
            if "name=" in text or "key=" in text:
                for entry in _ENTRY.finditer(text):
                    named(entry.group(2), *entry.span(3))
            out += self._tags(text)
        if "login" in text and "password" in text:
            out += [(*found.span(1), MARK) for found in _NETRC.finditer(text)]
        if any(word in low for word in _OTHER_LANGUAGES):
            out += self._other_languages(text)
        if "IDENTIFIED BY" in text or "PASSWORD" in text:
            for found in _SQL_PASSWORD.finditer(text):
                password(*found.span(1))
        if "#define" in text:
            for found in _C_DEFINE.finditer(text):
                if self.words.kind(found.group(1)).cls == CLEAR:
                    password(*found.span(2))
        if " pass:" in text or "\tpass:" in text:
            for found in _OPENSSL_PASS.finditer(text):
                password(*found.span(1))
        if "curl" in text:
            for start, end in self._curl_users(reader):
                password(start, end)
        if "password '" in text or "passwd '" in text:
            for found in _CLI_PASSWORD.finditer(text):
                if self.words.is_mixed(found.group(1)):
                    password(*found.span(1))
        return out + self._blank_values(text) + self._sentences(text)

    def _tags(self, text: str) -> List[Edit]:
        """``<password>x</password>``."""
        out: List[Edit] = []
        for tag in _TAG.finditer(text):
            kind = self.words.kind(tag.group(1))
            if not kind.cls:
                continue
            if kind.last == "pass" and _USER_TAG.search(text[max(0, tag.start() - 200):tag.start()]):
                kind = with_user(kind)
            start, end = tag.span(2)
            whole = tag.group(2)
            value = whole.strip()
            start += len(whole) - len(whole.lstrip())
            end = start + len(value)
            if (value and not value.endswith(":") and "\n" not in value
                    and not (kind.cls == CLEAR and kind.last == "pass" and kind.owner and " " in value)
                    and self.words.hides_quoted(value, kind)):
                out.append((start, end, MARK))
        return out

    def _other_languages(self, text: str) -> List[Edit]:
        out: List[Edit] = []
        for pair in _OTHER_LANGUAGE_PAIR.finditer(text):
            value = pair.group(1)
            if (is_closed(text, pair.end()) and self.words.is_mixed(value) and not STANDARD.fullmatch(value)
                    and not self.words.is_reference(value, value, "")):
                out.append((*pair.span(1), MARK))
        return out

    @staticmethod
    def _curl_users(reader: PairReader) -> List[Span]:
        """``curl -u user:x``."""
        text, commands = reader.text, {}
        out: List[Span] = []
        for user in _CURL_USER.finditer(text):
            line = reader.line.start(user.start())
            if line not in commands:
                command = _CURL.search(text, line, reader.line.end(user.start()))
                commands[line] = command.end() if command else len(text)
            if commands[line] <= user.start():
                out.append(user.span(1))
        return out

    def _blank_values(self, text: str) -> List[Edit]:
        """aws_secret_access_key wJalr..., the token 9f3c...: a name, one blank and a value that looks like a credential."""
        out: List[Edit] = []
        done = 0
        for found in _BLANK_VALUE.finditer(text):
            name = _BLANK_NAME.search(text, max(0, found.start() - 65), found.start())
            if name is None or name.start() < done:
                continue
            done = found.end()
            if self.words.kind(name.group()).cls in (CLEAR, SECRET):
                value = found.group(1).rstrip(".,;:!?")
                if looks_like_token(value) and not is_digest(value) and not is_wordy(value) and not is_path(value):
                    out.append((found.start(1), found.start(1) + len(value), MARK))
        return out

    def _sentences(self, text: str) -> List[Edit]:
        """``password is x``, when x looks like a credential and ends the sentence."""
        out: List[Edit] = []
        for found in _IS.finditer(text):
            if not _IS_NAME.search(text, max(0, found.start() - 16), found.start()):
                continue
            value = found.group(1).rstrip(".,;:!?")
            start = found.start(1)
            if (is_closed(text, start + len(value)) and self.words.is_mixed(value)
                    and not self.words.is_placeholder(value, self.words.plain)
                    and not STANDARD.fullmatch(value) and not _COUNTED.match(value)):
                out.append((start, start + len(value), MARK))
        return out


def _masked(text: str, spans: Iterable[Span]) -> str:
    return apply_edits(text, [(start, end, "x" * (end - start)) for start, end, _ in merged(
        (start, end, "") for start, end in spans)])


def _skip_json_blanks(text: str, at: int) -> int:
    return _JSON_BLANKS.match(text, at).end()  # type: ignore[union-attr]


def _member_value_end(text: str, start: int) -> int:
    """The end of the JSON-like value at ``start``: a quoted string, a bracketed group or a bare word."""
    first = text[start:start + 1]
    if not first:
        return start
    if first in "\"'":
        return quoted_end(text, start) or len(text)
    if first in "{[(":
        return member_end(text, start)
    end = _BARE_MEMBER_END.search(text, start)
    return end.start() if end else len(text)
