"""The pairs of the credential rule: ``name=value``, ``name: value``, a quoted name, a header line.

``PairReader`` reads one text from left to right, separator by separator. Most names are no credential
names and cost one look. For the others the name says how much its value has to look like a credential
(``_credential_words``), and the text around the pair says where the value ends and whether a sentence
goes on after it. The rule is written down in ``spec/auto-instrumentation/README.md``.

Every method that looks back or ahead either reads its line once (``_Line``) or counts what it reads
(``spend``), so the work stays linear in the length of the text.
"""

import bisect
import itertools
import re
from typing import Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import unquote

from fi_instrumentation.auto._credential_words import (
    ALNUM, AMBIGUOUS, AUTHORIZATION, BLANKS, BRACKETED, CLEAR, COOKIE, DIGITS, IDENTIFIER, LETTERS, MARK, NO_KIND, PIN,
    SECRET, SPACE, STANDARD, SYMBOLS, UUID, CredentialWords, Kind, Span, ambiguous_value, fold, is_date_like, is_digits,
    is_folder, is_pass_number, is_path, is_pin, line_end, looks_like_token, lower, names_a_secret, weak_value, with_user)

Edit = Tuple[int, int, str]

_NAME = "".join(sorted(ALNUM)) + "_.-[]"
_BARE_NAME = "".join(sorted(ALNUM)) + "_.-"
_NAME_SET = frozenset(_BARE_NAME + "[")
_NAME_LIMIT = 128
_OPENERS = frozenset("[({")

_SEPARATOR = re.compile(r"===?|!==?|:=|=>|=|:")
_COMPARISONS = frozenset(("==", "===", "!=", "!=="))
QUOTE = re.compile("\"\"\"|'''|[\"'`]")
_QUOTED_VALUE = re.compile("""(?:[bfruBFRUL]{1,2}|[@$]{1,2})?(?="|')""")
_STOP_IN_QUOTES = {quote: re.compile("[\\\\\n" + quote + "]") for quote in ("\"", "'", "`")}
_PAIR_AHEAD = re.compile(
    "[ \t]{0,128}(\"\"\"|'''|[\"'`])?[A-Za-z_-][A-Za-z0-9_.\\[\\]-]{0,127}(?:\\1)?[ \t]{0,8}(?!://)(?:[:=]|!=)")
_WORD_STOP = re.compile("[" + BLANKS + "()\\[\\]{},;&\\\\<|\"`']")
_SETTING_STOP = re.compile("[ \t,;&)\\]}\"'`<\\\\]")
_BLANK_RUN = re.compile("[ \t]*")
_LETTER_TAIL = re.compile("[A-Za-z]{2,12}\\Z")
_NO_TYPE = re.compile("[=\"'\r\n]")
_FIRST_WORD = re.compile("[ \t]{1,128}([a-z]+)(?=[ \t\r\n]|\\Z)")
_QUOTE_IN_LINE = re.compile("[^\r\n\"'`]{0,2000}[\"'`]")
_DEFAULT_IN_LINE = re.compile(r"[^\r\n]{0,2000}?(?:[ ]or[ ]|\|\||[?(])")
_PLAIN_VALUE = re.compile(r"[ \t]{0,128}([A-Za-z0-9_][A-Za-z0-9_.:+=()\[\]{}-]{0,255})(?:[ \t\r\n]|\Z)")
# Less than eight characters, or less than twenty without a digit: no secret-like or ambiguous name hides it.
_ORDINARY_VALUE = re.compile("[ \t]{0,128}(?:[A-Za-z0-9_.-]{1,7}|[A-Za-z_.:=+-]{1,19})[,;]?(?:[ \t\r\n]|\\Z)")
_VALUE_TAG = re.compile(r"(?:!![a-z]+|&[A-Za-z_][A-Za-z0-9_]*)[ \t]+(?=[^ \t\r\n])|string\([0-9]+\)[ ]+(?=\")")
_USER_BEFORE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:user|user[ _-]?name|usr|uid|login|e-?mail|user[ _-]?id)[\"'`*]{0,3}[ \t]*(?:=>|[:=])[* \t]*"
    r"[\"'`]?[^" + BLANKS + r",;&\"'`(){}=]{1,80}[\"'`]?[ \t]*(?:[,;&/]|and|or)?[ \t]*(?:\r?\n)?[ \t]*(?:- )?[\"'`*:]{0,2}\n?\Z",
    re.I)
_PASS_BEFORE = re.compile(
    r"(?:pass|password|passcode|pwd)[\"']?[ \t]*(?:=>|[:=])[ \t]*[\"']?[^" + BLANKS
    + r",;&\"'{}()=]{1,80}[\"']?[ \t]*[,;&]?[ \t]*[\"':]{0,2}\n?\Z", re.I)
_LOOK_BACK = 160
_LOOK_AHEAD = 2000

_ENV_START = re.compile("[ \t]*(?:- )?[\"']?")
_ENV_COMMANDS = ("-e", "--env", "export", "set", "ENV", "ARG", "environment:")
_SHELL_START = re.compile(r"[ \t]*(?:\$ |> )?(?:env[ \t]+)?")
_ASSIGNMENTS = re.compile("(?:[A-Z_][A-Z0-9_]*=[^ \t]*[ \t]+)*")
_PAIR_BELOW = re.compile("\r?\n[ \t]*[A-Za-z_]+:[ \t\r\n]")
_PAIR_LINE = re.compile(r"""[ \t]*(?:- )?["']?[A-Za-z_][A-Za-z0-9_.-]*["']?[ \t]*:(?:[ \t]+[^ \t].*)?""")
_SECTION = re.compile(r"""(?:^|\n)[ \t]*\[[A-Za-z0-9_. :"-]+\][ \t]*\r?\n""")
_CURL_HEADER = re.compile("(?:-H|--header)[ \t]*[\"']\\Z")
_HEADER_NAME = re.compile("[Xx]-")
_SCHEME_WORD = re.compile("[A-Za-z][A-Za-z0-9-]*")
_PARAMETER = re.compile("[A-Za-z][A-Za-z0-9_-]*=")
_LONG_PARAMETER = re.compile(r"""=\\*["']?(?:[^ "',\\]|\\[^"']){6,}""")
_COOKIE_CHARACTERS = "!#$%&'*+.^_`|~0-9A-Za-z-"
_COOKIE_PART = re.compile("([" + _COOKIE_CHARACTERS + "]+)=([^;" + BLANKS + "]+)")
_COOKIE_PARTS = re.compile("(?<![" + _COOKIE_CHARACTERS + "])" + _COOKIE_PART.pattern)
_COOKIE_ATTRIBUTES = frozenset(("samesite", "path", "domain", "max-age", "expires", "version"))
_COOKIE_SESSIONS = frozenset(("sid", "ssid", "jsessionid", "phpsessid", "connect.sid"))
_PADDED = re.compile("[A-Za-z0-9+/]{8,}={1,2}")
_WRAPPER = re.compile(
    r"""(?:await[ ]+|new[ ]+)?(?:[A-Za-z_][A-Za-z0-9_]*(?:\.|::))*"""
    r"""(?:SecretStr|SecretString|SecretBytes|Secret|Some|str|String|bytes|b64decode|new|from)\([ ]*b?(["'])([^"'\r\n]+)\1""")
_DEFAULT = re.compile(
    r"""(?:[ ](?:or|\|\||\?\?)[ ]+|(?:getenv|get|env|fetch|getOrDefault|getProperty)\([ ]*["'][^"'\r\n]+["'][ ]*,[ ]*"""
    r"""|\?[ ]*["'][^"'\r\n]*["'][ ]*:[ ]*)(["'`])([^"'`\r\n]+)\1""")
_JOINED_STRING = re.compile(r"""[ ]*[+.]?[ ]*(["'])([^"'\r\n]{4,})\1""")
_STRUCTURE = re.compile("[\"'{}\\[\\]()]")
_JSON_STRUCTURE = re.compile("[\"'{}\\[\\]]")
_QUOTED_ITEM = re.compile(r"""(["'])([^"'\r\n]*)\1([ \t]*:)?""")
_SCHEMA_MEMBER = re.compile(r"""["']?(?:type|description|minLength|required|valueFrom)["']?[ \t]*:""")
_ONLY_STRINGS = re.compile(
    r"""\([ \t\r\n]*b?(["'])[^"'\r\n]*\1(?:[ \t\r\n]*,[ \t\r\n]*b?(["'])[^"'\r\n]*\2)*[ \t\r\n,]*\)""")
_ITEM_BREAK = re.compile("[][(){},; \t\r\n]+")
_DUMP_BEFORE = re.compile("[A-Za-z_]:[^ \t:\"']*[ ]+\\Z")
_DUMP_AFTER = re.compile("[ ]+[A-Za-z_][A-Za-z0-9_]*:[^ \t]")
_NAMED_DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}\r\n]{4,})\}")
_IDENTIFIERS = re.compile("[A-Za-z_][A-Za-z_.]*")
_CALL = re.compile(IDENTIFIER + r"(?:\." + IDENTIFIER + ")*(?:\\([\"')A-Za-z]|\\[[\"'])")
_ATTRIBUTE_ACCESS = re.compile(IDENTIFIER + r"(?:\." + IDENTIFIER + ")+")
_CAPITALS = re.compile("[A-Z][A-Z_]+")
_APP_PASSWORD = re.compile("[a-z]{4}(?: [a-z]{4}){3}(?![A-Za-z0-9 ])")
_BLOCK_MARKS = frozenset(("|", ">", "|-", ">-", "|+", ">+"))
_LINE_QUOTE = re.compile("[\"'\\\\]")
_LINE_BRACKET = re.compile(r"[()\[\]{}]")
_HOST_CHARACTERS = "".join(sorted(ALNUM)) + ".-"
_SCHEME_CHARACTERS = _HOST_CHARACTERS + "+"
_HOST = re.compile(r"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,12}")
_PORT_BEFORE_PATH = re.compile(r":[0-9]{1,5}\Z")
_ADDRESS_STOP = re.compile("<redacted>|[" + BLANKS + "\"<>\\\\'`]")
_BEFORE_PAIR = frozenset(" \t\"'`*]")
_AFTER_STRING = ("", ",", ":", "}", "]", ")", " ", "\r", "\n")
_JOINS_QUOTES = ALNUM | frozenset("\"'\\")
_TAG_START = LETTERS | frozenset("/!%")
_DIGIT = frozenset(DIGITS)
_URL_NAMES = frozenset(("session", "key", "pass", "signature", "sessionid", "cookie"))
_URL_VALUE_END = re.compile("[&#;]")


class WorkLimit(ValueError):
    """The text needs more work than its length allows; nothing of it can be shown."""


def quoted_end(text: str, start: int) -> Optional[int]:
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


def member_end(text: str, start: int, groups: bool = True) -> int:
    """The end of the object, array or group that opens at ``start``; the end of the text when it stays open. Without
    ``groups`` a round bracket is a character like any other."""
    depth, at = 0, start
    structure = _STRUCTURE if groups else _JSON_STRUCTURE
    while True:
        found = structure.search(text, at)
        if found is None:
            return len(text)
        at = found.end()
        mark = found.group()
        if mark in "\"'":
            at = quoted_end(text, found.start()) or len(text)
        elif mark in "{[(":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return at


def scheme_before(text: str, end: int, floor: int = 0) -> str:
    """The scheme that ends at ``end``, right before ``://``; '' when there is none."""
    return _tail(text, max(floor, end - _LOOK_BACK), end, _SCHEME_CHARACTERS).lstrip(DIGITS + "+.-")


def after_blanks(text: str, at: int, limit: Optional[int] = None) -> int:
    return _BLANK_RUN.match(text, at, len(text) if limit is None else at + limit).end()  # type: ignore[union-attr]


def pair_ahead(text: str, at: int) -> bool:
    """A name and a separator start here, after blanks and one quote."""
    return _PAIR_AHEAD.match(text, at) is not None


def is_closed(text: str, at: int) -> bool:
    """No sentence goes on: the end of the line, list punctuation, a comment, a flag or another pair."""
    after = after_blanks(text, at)
    if after >= len(text) or text[after] in "\r\n,;)]}(|&<>\"'`#" or text.startswith(("//", "\\n", "\\r", "\\\"", "--"), after):
        return True
    if text[after] == "." and (after + 1 >= len(text) or text[after + 1] in SPACE):
        return True
    return after > at and (text[after] == "-" or pair_ahead(text, after))


class _Line:
    """The line that holds a position: its ends, and what is open there. Each part is read once from left to right."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._has_return = "\r" in text
        self._start, self._end = 0, -1
        self._reset()

    def _reset(self) -> None:
        start = self._start
        self._quote, self._quote_next, self._quote_asked = "", start, start
        self._open: List[str] = []
        self._open_next = start
        self._assigned = _SHELL_START.match(self._text, start).end() if self._end >= 0 else 0  # type: ignore[union-attr]

    def _seek(self, at: int) -> None:
        if self._start <= at <= self._end:
            return
        start = self._text.rfind("\n", 0, at) + 1
        if self._has_return:
            start = max(start, self._text.rfind("\r", start, at) + 1)
        self._start, self._end = start, line_end(self._text, at)
        self._reset()

    def start(self, at: int) -> int:
        self._seek(at)
        return self._start

    def end(self, at: int) -> int:
        self._seek(at)
        return self._end

    def before(self, at: int) -> str:
        """The line up to ``at`` without its outer blanks, as far as it matters: a few characters."""
        start = self.start(at)
        return self._text[start:at].strip(" \t") if at - start <= _LOOK_BACK else self._text[at - _LOOK_BACK:at].strip(" \t")

    def open_quote(self, at: int) -> str:
        """The double or single quote that is open; an apostrophe or an inch mark after a letter or digit opens nothing."""
        self._seek(at)
        if at < self._quote_asked:
            self._quote, self._quote_next = "", self._start
        text, quote, position = self._text, self._quote, self._quote_next
        while position < at:
            found = _LINE_QUOTE.search(text, position, at)
            if found is None:
                break
            mark = found.start()
            position = mark + 1
            if text[mark] == "\\":
                position += 1
            elif quote == text[mark]:
                quote = ""
            elif not quote and (mark == 0 or text[mark - 1] not in ALNUM):
                quote = text[mark]
        self._quote, self._quote_next, self._quote_asked = quote, max(position, at), at
        return quote

    def open_bracket(self, at: int) -> str:
        """The bracket that is open, or ''."""
        self._seek(at)
        if at < self._open_next:
            self._open, self._open_next = [], self._start
        for found in _LINE_BRACKET.finditer(self._text, self._open_next, at):
            if found.group() in "([{":
                self._open.append(found.group())
            elif self._open:
                self._open.pop()
        self._open_next = at
        return self._open[-1] if self._open else ""

    def starts_setting(self, at: int) -> bool:
        """A name here is a setting: first on its line, after ``export`` or ``-e``, after other ``X=y`` words, or after ';'."""
        text, start = self._text, self.start(at)
        if at > start and text[at - 1] == ";" or _ENV_START.fullmatch(text, start, at):
            return True
        if at < self._assigned:
            self._reset()
        if self._assigned <= at:
            self._assigned = _ASSIGNMENTS.match(text, self._assigned, at).end()  # type: ignore[union-attr]
            if self._assigned == at:
                return True
        tail = text[max(start, at - 64):at]
        if tail[-1:] in ("\"", "'"):
            tail = tail[:-1]
        command = tail.rstrip(" \t")
        if command == tail:
            return False
        for word in _ENV_COMMANDS:
            if command.endswith(word):
                first = len(command) - len(word)
                if first and command[first - 1] in " \t\"'" or not first and at - start <= 64:
                    return True
        return False


class _Name(NamedTuple):
    text: str
    end: int
    quote: str  # around the name
    bracket: str  # around the name: x["name"] or [name] =>
    spaced: bool  # a blank stands between the name and its separator


class _Pair(NamedTuple):
    sign: str
    start: int  # of the name, with a first word such as "API" in "API key"
    end: int  # of the name
    value: int  # right after the separator
    quote: str  # around the name
    bracket: str  # around the name: x["name"] or [name] =>
    kind: Kind
    name: str
    tight: bool
    dash: bool  # /password:x


class PairReader:
    """Reads the pairs of one text. ``urls`` are the URLs of the text, in order."""

    def __init__(self, words: CredentialWords, text: str, urls: Sequence[Span] = ()) -> None:
        self.words = words
        self.text = text
        self.line = _Line(text)
        self._urls = urls
        self._address: Tuple[int, int, Optional[Span]] = (0, 0, None)
        # The last word that nothing interrupts, and the limit that cut it, if one did.
        self._plain_word: Tuple[int, int, Optional[int]] = (0, 0, None)
        self._first_section: Optional[int] = None
        self._cookies = (0, -1, 0)  # read from, read to, and where the first credential between them stands
        self._closed: Dict[str, Tuple[int, int, int]] = {}  # for each quote: read from, limit, where it closes
        self._work = 1_000_000 + 64 * len(text)

    def spend(self, characters: int) -> None:
        self._work -= characters
        if self._work < 0:
            raise WorkLimit("privacy: a text needs too much work")

    # Where a value ends ----------------------------------------------------------------------

    def word_end(self, start: int, limit: int) -> int:
        """The end of a value without quotes: a blank, a delimiter before another pair, an unbalanced closer, an escaped
        line break or quote."""
        first, last, cut_at = self._plain_word
        if first < start < last <= limit and cut_at in (None, limit):
            self.spend(4)
            return last
        text, at, depth, plain, cut_at = self.text, start, 0, True, limit
        while text.startswith(MARK, at):
            at += len(MARK)
        end = max(at, limit)
        count = 0
        for stop in _WORD_STOP.finditer(text, at, limit):
            count += 32
            i = stop.start()
            c = text[i]
            if c in SPACE:
                end = i
                break
            if c in "([{":
                depth += 1
            elif c in ")]}":
                if depth == 0:
                    end = i
                    break
                depth -= 1
            elif c in ",;&" and (i + 1 >= limit or text[i + 1] in SPACE or pair_ahead(text, i + 1)):
                end = i
                break
            elif (c == "\\" and text[i + 1:i + 2] in ("n", "r", "t", "\"", "'", "\\") or c == "&" and text.startswith("&quot;", i)
                  or c == "<" and text.startswith("/", i + 1) or c == "|" and text[i + 1:i + 2] in ("", " ")):
                end = i
                break
            elif c in "\"`" or c == "'" and (i + 1 >= limit or text[i + 1] not in ALNUM):
                end = i
                break
            plain = False
        self.spend(count + (end - start) // 16 + 1)
        if plain:
            self._plain_word = (start, end, limit if end == max(at, limit) else None)
        while end > start and text[end - 1] in ",;":
            end -= 1
        return end

    def quote_close(self, quote: str, start: int, limit: int) -> int:
        """The closing quote after ``start``, or -1; one that stays open for more than three lines closes nowhere."""
        read_from, read_limit, close = self._closed.get(quote, (0, -1, 0))
        if limit == read_limit and read_from <= start and (close < 0 or start <= close):
            return close
        close = self._find_close(quote, start, limit)
        if close >= 0 or self.text.find("\n", start, limit) < 0:
            self._closed[quote] = (start, limit, close)
        return close

    def _string_end(self, open_quote: str, start: int) -> int:
        """Where the string closes that the pair stands in, or the end of the text: a value goes no further."""
        if open_quote:
            close = self.quote_close(open_quote, start, self.line.end(start))
            if close >= 0 and self.text[close + 1:close + 2] in _AFTER_STRING:
                return close
        return len(self.text)

    def _find_close(self, quote: str, start: int, limit: int) -> int:
        text = self.text
        if len(quote) > 1:
            close = text.find(quote, start, limit)
            self.spend(((close if close >= 0 else limit) - start) // 16 + 1)
            return close
        lines, at = 0, start
        while at < limit:
            stop = _STOP_IN_QUOTES[quote].search(text, at, limit)
            if stop is None:
                break
            at = stop.end()
            if text[at - 1] == quote:
                self.spend((at - start) // 16 + 1)
                return at - 1
            if text[at - 1] == "\\":
                at += 1
                self.spend(8)
            else:
                lines += 1
                if lines > 3:
                    break
        self.spend((min(at, limit) - start) // 16 + 1)
        return -1

    def _setting_end(self, start: int, end: int, limit: int, upper: bool) -> int:
        """``name=value`` in a settings line: the value may hold blanks. It runs to the next pair, a comment or the end of the
        line; when the rest is a command or a sentence it ends at its first word."""
        text, words = self.text, self.words
        last = limit
        for stop in _SETTING_STOP.finditer(text, start, limit):
            self.spend(32)
            i = stop.start()
            c = text[i]
            if c in ",;&" and (i + 1 >= limit or pair_ahead(text, i + 1)):
                last = i
                break
            if c in " \t" and (text[i + 1:i + 2] in ("#", " ", "\t") or pair_ahead(text, i + 1)):
                last = i
                break
            if c in ")]}\"'`<" and not (upper and i < end) or text.startswith(("\\n", "\\r", "\\\"", "&quot;"), i):
                last = i
                break
        while last > start and text[last - 1] in " \t":
            last -= 1
        rest = text[end:last]
        self.spend(len(rest))
        if last < end or any(mark in rest for mark in (" -", " /", "|", "&&", ">", ", ")):
            return end
        parts = rest.split()
        if parts and (lower(parts[0]) in words.commands or rest[-1] in ".?"
                      or any(lower(part).strip(".,") in words.sentence for part in parts)):
            return end
        return last

    def _capital_setting_end(self, start: int, limit: int) -> int:
        """DB_PASSWORD=ab)c"d: only a blank, an escape or a closing tag ends the word."""
        text, end = self.text, limit
        for stop in _WORD_STOP.finditer(text, start, limit):
            self.spend(16)
            i = stop.start()
            if (text[i] in SPACE or text.startswith(("\\n", "\\r", "\\\"", "\\'", "&quot;", "</"), i)
                    or text[i] in ",;&" and pair_ahead(text, i + 1)):
                end = i
                break
        while end > start and text[end - 1] in ",;":
            end -= 1
        return end

    # What stands around a pair ---------------------------------------------------------------

    def _user_before(self, at: int) -> bool:
        return _USER_BEFORE.search(self.text[max(0, at - _LOOK_BACK):at]) is not None

    def _pass_before(self, at: int) -> bool:
        return _PASS_BEFORE.search(self.text[max(0, at - _LOOK_BACK):at]) is not None

    def _url_at(self, at: int) -> Optional[Span]:
        """The URL that holds a position: one of the text's URLs, or an address of another scheme or without one."""
        index = bisect.bisect_right(self._urls, (at, len(self.text) + 1)) - 1
        if index >= 0 and at < self._urls[index][1]:
            return self._urls[index]
        if not self._is_near_slash(at):
            return None
        start, end, address = self._address
        if not start <= at < end:
            start, end = self._run_around(at, end if at >= end else 0)
            address = self._address_in(start, end)
            self._address = (start, end, address)
        return address if address is not None and address[0] <= at < address[1] else None

    def _is_near_slash(self, at: int) -> bool:
        """Whether a slash may stand in the run around ``at``: without one it is no address."""
        text = self.text
        stop = _ADDRESS_STOP.search(text, at, at + _LOOK_AHEAD)
        if stop is None or stop.group() == MARK or text.find("/", at, stop.start()) >= 0:
            return True
        slash = text.rfind("/", max(0, at - _LOOK_AHEAD), at)
        if slash < 0:
            return False
        between = _ADDRESS_STOP.search(text, slash, at)
        return between is None or between.group() == MARK

    def _run_around(self, at: int, start: int) -> Span:
        """The run without blanks, quotes and angle brackets that holds ``at`` or ends there; a marker belongs to it."""
        for stop in _ADDRESS_STOP.finditer(self.text, start):
            if stop.group() == MARK:
                continue
            if stop.start() >= at:
                return start, stop.start()
            start = stop.end()
        return start, len(self.text)

    def _address_in(self, start: int, end: int) -> Optional[Span]:
        """scheme://rest, or host.tld/rest, in one run."""
        text, first = self.text, start
        slash = text.find("/", start, end)
        while slash >= 0:
            floor = max(first, slash - _LOOK_AHEAD)
            if text.startswith("//", slash) and slash > first and text[slash - 1] == ":" and slash + 2 < end:
                scheme = scheme_before(text, slash - 1, floor)
                if scheme:
                    return slash - 1 - len(scheme), end
            if slash + 1 < end:
                port = _PORT_BEFORE_PATH.search(text, max(first, slash - 6), slash)
                stop = port.start() if port else slash
                host = _tail(text, floor, stop, _HOST_CHARACTERS)
                if _HOST.fullmatch(host) and text[stop - len(host) - 1:stop - len(host)] not in ("/", "_", "@"):
                    return stop - len(host), end
            first = slash + 1
            slash = text.find("/", first, end)
        return None

    def _in_settings_block(self, pair: _Pair, end: int) -> bool:
        """The pair stands alone on its line among other ``name: value`` lines, or below a ``[section]`` line."""
        text, start = self.text, self.line.start(pair.start)
        if self.line.before(pair.start) not in ("", "-"):
            return False
        if pair.sign == "=":
            if self._first_section is None:
                section = _SECTION.search(text)
                self._first_section = section.end() if section else len(text) + 1
            return self._first_section <= start
        if pair.sign != ":":
            return False
        stop = start
        while stop > 0:
            first = text.rfind("\n", 0, stop) + 1
            if self._is_pair_line(first, stop):
                return True
            if text[first:stop].strip():
                break
            stop = first - 1
        while end < len(text):
            stop = text.find("\n", end)
            stop = len(text) if stop < 0 else stop
            if text[end:stop].strip():
                return self._is_pair_line(end, stop)
            end = stop + 1
        return False

    def _is_pair_line(self, start: int, end: int) -> bool:
        self.spend(end - start + 16)
        return _PAIR_LINE.fullmatch(self.text[start:end].rstrip("\r")) is not None

    def _in_tight_dump(self, start: int, end: int) -> bool:
        """{Host:db Password:x} or map[a:b password:x]: tight pairs side by side."""
        if self.line.open_bracket(start) not in ("[", "{"):
            return False
        before = self.text[max(self.line.start(start), start - _LOOK_AHEAD):start]
        return _DUMP_BEFORE.search(before) is not None or _DUMP_AFTER.match(self.text[end:end + 80]) is not None

    # Values ----------------------------------------------------------------------------------

    def _names_something(self, value: str, start: int, limit: int, name: str) -> bool:
        """The value at ``start`` is code that names a value. Little of what follows it matters."""
        rest = self.text[start:min(limit, start + len(value) + _LOOK_BACK)]
        return self.words.is_reference(value, rest, name)

    def authorization(self, start: int, end: int, quoted: bool, tight: bool, header: bool, curl: bool = False) -> List[Edit]:
        """An ``Authorization`` value up to the end of its line or its closing quote: a scheme word and a credential."""
        text, words = self.text, self.words
        scheme = _SCHEME_WORD.match(text, start, end)
        self.spend((end - start) // 16 + 1)
        if scheme is None or scheme.end() >= end or text[scheme.end()] not in " \t":
            stop = end if quoted else self.word_end(start, end)
            value = text[start:stop]
            if (not value or words.is_placeholder(value, words.plain)
                    or self._names_something(value, start, end, "authorization") or is_path(value)):
                return []
            if (quoted and " " not in value or tight or curl and stop >= end or looks_like_token(value)
                    or header and is_closed(text, stop) and text[stop:stop + 1] != "," and words.is_mixed(value)
                    and len(value) >= 8 and not STANDARD.fullmatch(value)):
                return [(start, stop, MARK)]
            return []
        name = lower(scheme.group())
        at = after_blanks(text, scheme.end())
        stop = self.word_end(at, end)
        value = text[at:stop]
        if (not value or value[0] in "<[{(" or value.startswith("${") or words.is_placeholder(value, words.plain)
                or self._names_something(value, at, end, "")):
            return []
        alone = after_blanks(text, stop) >= end or text[stop:stop + 1] in (",", ";")
        mixed = words.is_mixed(value)
        whole, first = [(start, end, MARK)], [(start, stop, MARK)]
        if name in ("bearer", "basic"):
            return first if alone or mixed or quoted else []
        known = name in words.schemes
        if (known or header) and _PARAMETER.match(value) and _LONG_PARAMETER.search(text, at, end):
            hides = known and name != "token" or not alone or words.is_mixed(value.split("=", 1)[1].strip("\"'"))
            return whole if hides else []
        standard = STANDARD.fullmatch(value) is not None
        if known:
            return first if (mixed and not standard or header and alone and ":" in value[1:-1]
                             or (quoted or curl) and alone and value[-1:] not in ".?") else []
        return whole if header and alone and (mixed and len(value) >= 8 and not standard or UUID.search(value)) else []

    def cookie(self, start: int, end: int) -> List[Edit]:
        """A cookie header, hidden when one of its parts holds a credential; ``Path=/`` and ``theme=dark`` hold none."""
        text = self.text
        first, last = after_blanks(text, start), end
        while last > first and text[last - 1] in " \t":
            last -= 1
        if not _COOKIE_PART.match(text, first, last) or _PADDED.fullmatch(text, first, last):
            if 0 <= text.find(" ", first, last):
                return []  # a sentence about cookies
            value = text[first:last]
            self.spend(len(value))
            return [(start, start + len(value), MARK)] if weak_value(value) or looks_like_token(value) else []
        read_from, read_to, credential = self._cookies
        if read_to != end or not read_from <= start <= credential:
            # The same line may name many cookies; it is read once.
            credential = self._cookie_credential(first, end)
            self._cookies = (start, end, credential)
        return [(start, end, MARK)] if credential < end else []

    def _cookie_credential(self, start: int, end: int) -> int:
        """Where the first ``name=value`` of a cookie header stands that holds a credential; ``end`` when none does."""
        words = self.words
        self.spend(end - start)
        first = _COOKIE_PART.match(self.text, start, end)
        for part in itertools.chain((first,), _COOKIE_PARTS.finditer(self.text, first.end(), end)) if first else ():
            name, item = lower(part.group(1)), part.group(2).strip("\"',")
            kind = words.kind(part.group(1))
            session = name in _COOKIE_SESSIONS
            if not kind.cls and not session and len(item) < 8 or name in _COOKIE_ATTRIBUTES or item == MARK:
                continue
            if words.is_placeholder(item, words.plain):
                continue
            if (looks_like_token(item) and not is_date_like(item) or weak_value(item, True)
                    or len(item) > 3 and (session or kind.cls and (
                        kind.last in ("session", "token", "sid", "auth") or words.is_mixed(item)))):
                return part.start()
        return end

    def _may_hold_default(self, at: int) -> bool:
        """The rest of the line has a quote and one of ``or``, ``||``, ``?`` and ``(``."""
        return _QUOTE_IN_LINE.match(self.text, at) is not None and _DEFAULT_IN_LINE.match(self.text, at) is not None

    def _defaults(self, start: int, end: int, kind: Kind) -> List[Edit]:
        """password = os.getenv("X", "secret"), = a or "secret", = SecretStr("secret"): the text that is used."""
        text = self.text
        end = min(end, start + _LOOK_AHEAD)
        if not self._may_hold_default(start):
            return []
        self.spend(end - start)

        def is_open(at: int) -> bool:
            before = text[start:at]
            return sum(before.count(c) for c in "([{") != sum(before.count(c) for c in ")]}")

        spans = [found.span(2) for found in _DEFAULT.finditer(text, start, end)
                 if found.group()[0] not in " ?" or not is_open(found.start())]
        wrapper = _WRAPPER.match(text, start, end)
        if wrapper:
            spans.append(wrapper.span(2))
        return [(first, last, MARK) for first, last in spans if self.words.hides_quoted(text[first:last], kind)]

    def _bracketed(self, start: int, kind: Kind, quote: str, tight: bool) -> List[Edit]:
        """The value begins with a bracket: all of it is hidden when a word in it is a credential."""
        text, words = self.text, self.words
        end = member_end(text, start)
        self.spend(end - start)
        if text[end - 1:end] not in (")", "]", "}"):
            return []
        value = text[start:end]
        if _SCHEMA_MEMBER.search(value) or value[0] == "(" and not _ONLY_STRINGS.fullmatch(value):
            return []  # a JSON schema, an expression
        strings = [item.group(2) for item in _QUOTED_ITEM.finditer(value) if not item.group(3)]
        clear = kind.cls == CLEAR
        if strings:
            hides = any(len(item) > 1 and words.hides_quoted(item, kind) and not (clear and " " in item) for item in strings)
        elif value[0] == "(":
            hides = False
        else:
            items = [item for item in _ITEM_BREAK.split(value) if item]
            hides = (any(words.is_mixed(item) and not words.is_reference(item, item, "") for item in items)
                     or tight and len(items) == 1 and value[0] == "[" and items[0].isascii() and items[0].isalpha()
                     and items[0].islower() and items[0] not in words.plain
                     ) if clear else kind.cls == SECRET and any(weak_value(item) for item in items)
        return [(start, end, quote + MARK + quote)] if hides else []

    def _lines_after(self, end: int) -> Iterator[Tuple[int, int, int]]:
        """(first character that is no blank, end, start) of each line after the one that ends at ``end``."""
        text = self.text
        while end < len(text):
            start = end + (2 if text.startswith("\r\n", end) else 1)
            end = line_end(text, start)
            self.spend((end - start) // 16 + 8)
            yield after_blanks(text, start), end, start

    def _value_below(self, end: int, kind: Kind) -> List[Edit]:
        """Nothing stands after the name: one word on the next line, or a list of words."""
        text = self.text
        if end < len(text) and _PAIR_BELOW.match(text, end):
            return []  # the next line is a pair of its own
        lines: Iterator[Tuple[int, int, int]] = itertools.islice(self._lines_after(end), 40)
        skipped = []
        found = None
        for line in lines:
            if self._holds_text(line):
                found = line
                break
            skipped.append(line)
        if found is None:
            return []
        if len(skipped) > 2 and all(first >= last for first, last, _ in skipped[:3]):
            # Three empty lines: the value belongs to the name only when hardly any other line is empty.
            rest = list(lines)
            if len(skipped) + sum(not self._holds_text(line) for line in rest) > 3:
                return []
            lines = iter(rest)
        if not text.startswith("- ", found[0]):
            return self._single_value(found[0], found[1], kind)
        edits: List[Edit] = []
        for line in itertools.chain((found,), lines):
            if not self._holds_text(line):
                continue
            first, last, _ = line
            if not text.startswith("- ", first):
                break
            at = after_blanks(text, first + 1)
            value = text[at:last].rstrip(" \t").strip("\"'")
            if " " not in value and self.words.is_mixed(value):
                at = text.index(value, at)
                edits.append((at, at + len(value), MARK))
        return edits

    def _holds_text(self, line: Tuple[int, int, int]) -> bool:
        return line[0] < line[1] and not self.text.startswith("```", line[0])

    def _single_value(self, first: int, last: int, kind: Kind) -> List[Edit]:
        text, words = self.text, self.words
        if text[first] in "\"'" and not text.startswith(("\"\"\"", "'''"), first):
            close = self.quote_close(text[first], first + 1, last)
            if close > 0 and after_blanks(text, close + 1) >= last - 1 and words.hides_quoted(text[first + 1:close], kind):
                return [(first + 1, close, MARK)]
            return []
        value = text[first:last].rstrip(" \t")
        if (" " in value or not words.is_mixed(value) or words.is_placeholder(value, words.plain)
                or words.is_reference(value, value, kind.name) or is_date_like(value)):
            return []
        return [(first, first + len(value), MARK)]

    def _block_below(self, end: int, pair: _Pair) -> List[Edit]:
        """YAML ``|`` and ``>``: the deeper lines after it."""
        start = self.line.start(pair.start)
        indent = after_blanks(self.text, start) - start
        spans: List[Span] = []
        for first, last, line in self._lines_after(end):
            if first < last:
                if first - line <= indent:
                    break
                spans.append((first, last))
        value = " ".join(self.text[first:last] for first, last in spans)
        if not value or self.words.is_label(value) or self.words.is_placeholder(value, self.words.plain):
            return []
        return [(first, last, MARK) for first, last in spans]

    def _quoted(self, pair: _Pair, at: int, quote: str, open_quote: str) -> Tuple[List[Edit], int]:
        """The edits of a value in quotes, and where the reader goes on when there is none."""
        text, words, kind = self.text, self.words, pair.kind
        start = at + len(quote)
        limit = self._string_end(open_quote if open_quote != quote else "", start)
        end = self.quote_close(quote, start, limit)
        if end < 0:
            limit = min(limit, self.line.end(at))
            self.spend((limit - start) // 16 + 1)
            # A text that was cut off inside the value: all of the rest belongs to it.
            cut = kind.cls in (AUTHORIZATION, COOKIE) or (pair.quote != "" and not pair.bracket and limit == len(text)
                                                          and words.hides_quoted(text[start:limit], kind))
            end = limit if cut else self.word_end(start, limit)
        value, after = text[start:end], end + len(quote)
        if value == MARK:
            return [], end
        if value.startswith(MARK) and value[len(MARK)] in ALNUM:
            return [(start, end, MARK)], 0
        if kind.cls == AUTHORIZATION:
            return self.authorization(start, end, True, False, True), 0
        if kind.cls == COOKIE:
            return self.cookie(start, end), 0
        if not value:
            return [], 0
        if not words.hides_quoted(value, kind):
            return self._defaults(at, line_end(text, end), kind) if kind.cls in (CLEAR, PIN) else [], 0
        if text.startswith(quote, end) and kind.cls == CLEAR and text[after:after + 1] in _JOINS_QUOTES:
            # 'a'b and 'a''b' are one value.
            after = max(after, self.word_end(after, line_end(text, after)))
            while after < len(text) and text[after] not in SPACE and text[after] not in ",;)]}":
                after += 1
            edits = [(start, after, MARK + quote)]
        else:
            edits = [(start, end, MARK)]
        if text[after:after + 1] in (" ", "+"):
            joined = _JOINED_STRING.search(text, after, min(line_end(text, after), max(after + _LOOK_AHEAD, after)))
            if joined and "+" in joined.group() and not text[after:joined.start()].strip(" +"):
                edits.append((*joined.span(2), MARK))
        return edits, 0

    def _bare(self, pair: _Pair, start: int, limit: int, url: Optional[Span], open_quote: str) -> List[Edit]:
        """The edits of a value without quotes."""
        text, words, kind = self.text, self.words, pair.kind
        if open_quote:
            close = self.quote_close(open_quote, start, limit)
            limit = close if close >= 0 else limit
        end = self._url_value_end(start, limit, url) if url else self.word_end(start, limit)
        value = text[start:end]
        self.spend(8 * len(value))
        quote = pair.quote if pair.sign == ":" and not pair.bracket else ""
        mark = quote + MARK + quote
        clear = kind.cls == CLEAR
        if not value:
            if (clear and pair.sign in (":", "=") and not url and not open_quote
                    and after_blanks(text, start) >= line_end(text, start)):
                return self._value_below(line_end(text, start), kind)
            return []
        if clear and pair.sign == ":" and value in _BLOCK_MARKS:
            return self._block_below(line_end(text, start), pair)
        before = text[pair.start - 1:pair.start]
        if value[0] in _OPENERS and kind.cls in (CLEAR, SECRET) and (not url or before == ";"):
            close = text.find("}", start, limit) + 1 if before == ";" and value[0] == "{" and pair.tight and clear else 0
            if close:  # Pwd={a;b}
                inner = text[start + 1:close - 1]
                return [(start, close, mark)] if not words.kind(inner).cls and lower(inner) not in words.plain else []
            if value[0] != "{" or not words.is_template(value):
                edits = self._bracketed(start, kind, pair.quote if pair.sign == ":" else "", pair.tight)
                if edits or not BRACKETED.fullmatch(value.rstrip(".,;:!?")):
                    return edits
        raw = unquote(value) if url else value
        setting = (pair.tight and not url and self.line.starts_setting(pair.start) and text[end:end + 1] != ","
                   and (kind.upper or fold(raw) != fold(pair.name)))
        if kind.cls == PIN:
            part = text[end:end + 1] in (".", ",", "/") and text[end + 1:end + 2] in _DIGIT  # 4821.5
            hides = is_pin(raw, kind) and not part or ambiguous_value(raw, kind)
            return [(start, end - (raw[-1] in ".!?"), mark)] if hides else []
        if (kind.cls in (CLEAR, SECRET) and not pair.tight and _HEADER_NAME.match(pair.name)
                and (open_quote or self.line.before(pair.start) in ("", ">", "<", "-")) and after_blanks(text, end) >= limit):
            hides = not (words.is_placeholder(raw, words.plain) or self._names_something(raw, start, limit, pair.name)
                         or is_digits(raw))
            return [(start, end, mark)] if hides else []  # a header line with one word
        if kind.cls == SECRET and not (setting and kind.upper and (kind.owner or kind.last == "secret" or words.is_mixed(raw))):
            return [(start, end, mark)] if self._hides_secret(pair, raw, start, end, limit) else []
        if kind.cls == AMBIGUOUS and not (setting and kind.upper and kind.last == "credential"):
            hides = (ambiguous_value(raw, kind) or pair.tight and kind.last == "pass" and weak_value(raw, True)
                     or url is not None and not kind.owner and kind.last in _URL_NAMES and not is_digits(raw)
                     and weak_value(raw, True))
            return [(start, end, mark)] if hides else []
        return [(first, last, mark) for first, last in self._clear_value(pair, raw, start, end, limit, setting, open_quote)]

    def _url_value_end(self, start: int, limit: int, url: Span) -> int:
        """In a URL a value ends at ``& # ; ?``, and in its path also at ``/``."""
        text = self.text
        stops = "&#;?"
        if text.find("?", url[0], start) < 0 and text.find("#", url[0], start) < 0:
            stops += "/"
        self.spend((start - url[0]) // 16 + 1)
        end = start
        while end < limit and text[end] not in stops:
            end += 1
        self.spend(end - start)
        return end

    def _hides_secret(self, pair: _Pair, raw: str, start: int, end: int, limit: int) -> bool:
        words, text = self.words, self.text
        if (raw.startswith("$") or words.is_placeholder(raw, words.plain)
                or self._names_something(raw, start, limit, pair.name)):
            return False
        if pair.tight:
            return weak_value(raw, True)
        if pair.kind.last == "auth" and raw.count(":") == 1 and not raw.startswith(":"):
            return False
        return weak_value(raw) and (is_closed(text, end) or looks_like_token(raw))

    def _clear_value(self, pair: _Pair, raw: str, start: int, end: int, limit: int, setting: bool, open_quote: str) -> List[Span]:
        """The value of a clear name, or of a secret-like one in capitals in a settings line."""
        text, words, kind = self.text, self.words, pair.kind
        default = _NAMED_DEFAULT.match(text, start, limit)  # ${NAME:-value}
        if default:
            word = default.group(1)
            if lower(word) not in words.plain and word[0] not in "?+$" and not is_path(word):
                return [(start, default.end())]
        if words.is_dummy_key(raw, kind):
            return []
        number = raw.rstrip(".,;:!?")
        if is_digits(number) and number != raw:
            end = start + len(number)
            raw = number
        if kind.last == "pwd" and is_folder(raw) and text[pair.start - 1:pair.start] != ";" and not self._user_before(pair.start):
            return []
        if is_digits(raw):
            return [(start, end)] if self._hides_digits(pair, raw, end) else []
        if is_date_like(raw) or kind.last != "pwd" and is_path(raw):
            return []
        if self._is_code(pair, raw, start, limit, setting):
            return []
        if setting and not open_quote:
            line = self.line.before(pair.start)
            if line in ("", "export", "set", "-") or line.endswith(";"):  # the value may hold blanks
                last = self._setting_end(start, end, limit, kind.upper)
                if last > end:
                    return [(start, last)] if line.endswith(";") or not words.is_label(text[start:last]) else []
                rest = text[start:min(limit, end + _LOOK_AHEAD)]
                self.spend(len(rest))
                if not words.is_mixed(raw) and (
                        lower(raw).strip(".,") in words.sentence and rest[end - start:].strip() or words.is_label(rest)):
                    return []
                if kind.upper:
                    end = max(self._capital_setting_end(start, limit), end)
                    raw = text[start:end]
        if raw[:1] in _OPENERS and not BRACKETED.fullmatch(raw.rstrip(".,;:!?")):
            return []
        if pair.tight:
            return [(start, end)] if self._hides_tight(pair, raw, setting) else []
        return self._spaced_value(pair, raw, start, end, limit, open_quote)

    def _hides_digits(self, pair: _Pair, raw: str, end: int) -> bool:
        kind = pair.kind
        if kind.plural or len(raw) < 4 or kind.last == "pass" and is_pass_number(raw):
            return False
        if kind.last == "passcode" or is_closed(self.text, end):
            return True
        return pair.tight and not (len(raw) == 4 and pair.sign == ":" and kind.name != "")

    def _is_code(self, pair: _Pair, raw: str, start: int, limit: int, setting: bool) -> bool:
        """The value names something in a program; a settings line names nothing but a call."""
        text, words = self.text, self.words
        if not setting:
            return (self._names_something(raw, start, limit, pair.name)
                    or _IDENTIFIERS.fullmatch(raw) is not None and self.line.open_bracket(pair.start) == "("
                    and not self._user_before(pair.start))
        if _CALL.match(text, start, limit):
            return True
        return not pair.kind.upper and _ATTRIBUTE_ACCESS.fullmatch(raw) is not None and raw.split(".")[0] in words.roots

    def _hides_tight(self, pair: _Pair, raw: str, setting: bool) -> bool:
        words = self.words
        if self.text[pair.start - 1:pair.start] == "-" and _CAPITALS.fullmatch(raw):
            return False  # --password=PASS
        if raw in ("0", "1") or words.is_placeholder(raw, words.fixed if setting and pair.kind.upper else words.plain):
            return False
        return setting or not names_a_secret(raw)

    def _spaced_value(self, pair: _Pair, raw: str, start: int, end: int, limit: int, open_quote: str) -> List[Span]:
        """The value after ``:`` or a spaced ``=``: a sentence may follow, so one plain word is no credential."""
        text, words, kind = self.text, self.words, pair.kind
        if words.is_placeholder(raw, words.plain) or raw.startswith(("http://", "https://", "--", "!")):
            return []
        if len(raw) == 4 and kind.last == "password" and _is_small(raw):  # an app password: four groups of four letters
            group = _APP_PASSWORD.match(text, start)
            if group and self._is_plain_words(group.group()):
                return [(start, group.end())]
        closed = is_closed(text, end)
        if (words.is_mixed(raw) and not names_a_secret(raw) and not (pair.sign == ":" and STANDARD.fullmatch(raw))):
            if closed:
                hides = not kind.plural or looks_like_token(raw) or after_blanks(text, end) >= limit
            else:
                hides = looks_like_token(raw) or not kind.plural and "a" <= raw[0] <= "z" and (
                    raw[-1] in _DIGIT or raw[-1] in SYMBOLS) and re.search("[0-9]", raw) is not None
            return [(start, end)] if hides else []
        word = raw.rstrip(".,;:!?")
        one = self._is_plain_words(word)
        if one and len(raw) >= 24:
            return [(start, end)]
        if not one or len(word) <= 3:
            return []
        if pair.sign in (":", "=") and not open_quote and limit - start <= _LOOK_AHEAD:
            rest = text[start:limit].rstrip(" \t")
            self.spend(len(rest))
            if self._is_plain_words(rest) and self._in_settings_block(pair, limit):
                return [(start, start + len(rest))]
        if ((closed or raw[-1:] in (".", ",", ";")) and self.line.open_bracket(pair.start) != "("
                and self._user_before(pair.start)):
            return [(start, end)]
        dump = (pair.sign == ":" and start == pair.end + len(pair.quote) + 1 and self._in_tight_dump(pair.start, end)
                or pair.bracket == "[" or pair.sign == "=>" and text[pair.start - 1:pair.start] == ":")
        return [(start, end)] if dump or pair.dash else []

    def _is_plain_words(self, value: str) -> bool:
        """Words of small letters and nothing else, none of them a word of a sentence."""
        parts = value.split()
        return all(_is_small(part) for part in parts) and not any(part in self.words.sentence for part in parts)

    # The pairs -------------------------------------------------------------------------------

    def edits(self) -> List[Edit]:
        text, first_look = self.text, self.words.first_look
        out: List[Edit] = []
        done = 0
        for separator in _SEPARATOR.finditer(text):
            at = separator.start()
            if at < done:
                continue
            sign = separator.group()
            before = text[at - 1:at]
            if before in _NAME_SET:
                # The common case: the name stands right before the separator, without quotes.
                quote, bracket, end = "", "", at
                name = text[at - _NAME_LIMIT if at > _NAME_LIMIT else 0:at]
                name = name[len(name.rstrip(_NAME)):]
            elif before == "\"" or before == "'":
                quote, bracket, end = before, "", at - 1
                name = text[end - _NAME_LIMIT if end > _NAME_LIMIT else 0:end]
                name = name[len(name.rstrip(_NAME)):]
            elif before in _BEFORE_PAIR:
                quote, bracket, end, name = self._name_before(at, sign)
            elif sign == "=":
                quote, bracket, end, name = "", "", at, ""  # password: list[str] = "x" has its name before the type
            else:
                continue
            if "[" in name and "]" not in name[name.rindex("["):]:
                name = name[name.rindex("[") + 1:]  # map[password:x
            kind = first_look(name)
            typed = sign == "=" and not quote and (kind is None or kind.cls in ("", AMBIGUOUS)) and self._annotated_kind(end - len(name), at)
            if kind is None and not typed:
                continue
            if before == "`" and sign != ":" or self._is_no_separator(sign, at, separator.end()):
                continue
            edits, goes_on = self._pair(sign, separator.end(), _Name(name, end, quote, bracket, before in " \t"), kind or NO_KIND,
                                        typed or NO_KIND)
            out += edits
            done = max(done, goes_on or max((edit[1] for edit in edits), default=0))
        return out

    def _is_no_separator(self, sign: str, at: int, after: int) -> bool:
        text = self.text
        if sign == ":":
            return text.startswith(("//", ":"), after) or text.endswith(":", 0, at)
        if sign == "=":
            return (text.startswith("~", after) and text[after + 1:after + 2] in ("", " ", "\t", "/", "\"", "'")
                    or at > 0 and text[at - 1] in "<>~+*/|^:-")
        return False

    def _name_before(self, at: int, sign: str) -> Tuple[str, str, int, str]:
        """(quote, bracket, end, name) of a name with blanks, stars, a quote or a bracket before the separator."""
        text = self.text
        end = at - len(_tail(text, max(0, at - _NAME_LIMIT), at, " \t"))
        end -= len(_tail(text, max(0, end - 3), end, "*"))  # **password**: x
        quote, bracket = "", ""
        if text[end - 1:end] == "]":
            inner = text[end - 2:end - 1] if end > 1 else ""
            if inner in ("\"", "'"):
                quote, bracket, end = inner, "\"", end - 2  # x["name"]
            elif sign == "=>":
                bracket, end = "[", end - 1  # [name] =>
        if not quote and not bracket and text[end - 1:end] in ("\"", "'", "`"):
            quote = text[end - 1]
            end -= 1
        name = _tail(text, max(0, end - _NAME_LIMIT), end, _BARE_NAME if bracket else _NAME)
        return quote, bracket, end, name

    def _name_kind(self, name: str, kind: Kind, start: int) -> Tuple[Kind, int]:
        """A name of two words: ``API key`` is a clear name, ``cache key`` and ``next token`` are none."""
        text, words = self.text, self.words
        if not name or text[start - 1:start] != " ":
            return kind, start
        found = _LETTER_TAIL.search(text, max(0, start - 13), start - 1)
        if found is None:
            return kind, start
        first = found.start()
        if first and (text[first - 1] in ALNUM or text[first - 1] == "_"):
            return kind, start
        word = found.group()
        both, low = fold(word + name), lower(word)
        if both in words.two_words or both[-1:] == "s" and both[:-1] in words.two_words:
            return words.kind(word + "_" + name), first
        if kind.cls == PIN and low in words.pin_owners:
            return Kind(PIN, "pin", False, False, True, name), start
        if kind.last == "key" and (low in words.not_key or low == "public"):
            return Kind(AMBIGUOUS, "key", False, False, True, name), start
        if kind.cls == SECRET and low in words.not_token:
            return Kind(AMBIGUOUS, kind.last, False, False, False, name), start
        return kind, start

    def _annotated_kind(self, end: int, at: int) -> Optional[Kind]:
        """password: String = "x". The clear name before the ':' of the type, if there is one."""
        text, start = self.text, max(0, end - 200)
        colon = text.rfind(":", max(start, at - 128), at)
        if colon < 0:
            return None
        type_name = text[colon + 1:at]
        if not type_name or len(type_name.lstrip(" \t")) > 60 or _NO_TYPE.search(type_name):
            return None
        before = text[start:colon].rstrip(" \t")
        before = before[:-1] if before.endswith("?") else before
        name = before[len(before.rstrip(_BARE_NAME)):][-_NAME_LIMIT:].lstrip(DIGITS + ".-")
        kind = self.words.kind(name) if name else NO_KIND
        return kind if kind.cls in (CLEAR, PIN) else None

    def _pair(self, sign: str, value: int, found_name: _Name, kind: Kind, annotated: Kind) -> Tuple[List[Edit], int]:
        """The edits of one pair, and where the reader goes on: 0 stands for the end of the edits."""
        text, line = self.text, self.line
        name, end, quote, bracket, spaced = found_name
        name_start = end - len(name)
        kind, start = self._name_kind(name, kind, name_start)
        if quote and not text.endswith(quote, 0, start) and not text.endswith(quote, 0, name_start):
            return [], 0
        typed = annotated.cls != "" and kind.cls in ("", AMBIGUOUS)
        if typed:
            kind = annotated
        if not kind.cls:
            return [], 0
        if not quote and not _HEADER_NAME.match(name) and self._is_ordinary(sign, kind, value):
            return [], 0
        follows = text[value:value + 1]
        if sign == ":":
            if quote and spaced and text.find("?", line.start(start), start) >= 0:
                self.spend((start - line.start(start)) // 16)
                return [], 0  # a ? "SECRET_KEY" : "API_KEY"
            if not quote and start and text[start - 1] == ":" and follows and follows not in " \t":
                return [], 0  # user:password:generate
        around = start - len(quote)
        if ((kind.last == "pass" and kind.cls == AMBIGUOUS or kind.cls == PIN) and self._user_before(around)
                or kind.cls == PIN and self._pass_before(around)):
            kind = with_user(kind)._replace(name=name)
        dash = sign == ":" and start > 1 and text[start - 1] == "/" and text[start - 2] in " \t"
        if dash and kind.last == "pass":
            kind = Kind(CLEAR, "pass", False, False, True, name)
        at, joined = self._value_start(sign, value)
        url = self._url_at(value) if value < len(text) else None
        limit = line_end(text, at) if joined else line.end(at)
        if url:
            limit = min(limit, url[1])
        tight = (sign == "=" or dash) and (at == value or joined == "tight") and not spaced
        open_quote = "" if quote else line.open_quote(start)
        value_quote = ""
        if not url:
            prefix = _QUOTED_VALUE.match(text, at)
            found = QUOTE.match(text, prefix.end() if prefix else at)
            if found:
                value_quote, at = found.group(), found.start()
                if value_quote == open_quote and (at + 1 >= len(text) or text[at + 1] in " \t\r\n),;]}.:+>|"):
                    return [], 0  # it closes the text the name stands in
        if text.startswith(MARK, at):
            stop = self.word_end(at, limit)
            rest = at + len(MARK)
            # Text right after a marker is a rest of the value.
            return [(at, stop, MARK)] if rest < stop and text[rest] in ALNUM else [], rest
        if not value_quote and text.startswith("<", at) and text[at + 1:at + 2] in _TAG_START:
            close = text.find(">", at, limit)
            self.spend(((close if close >= 0 else limit) - at) // 16 + 1)
            inner = text[at + 1:close]
            if (close < 0 or kind.cls != CLEAR or " " in inner or not self.words.is_mixed(inner)
                    or self.words.kind(inner).cls):
                return [], 0  # a tag or <your key>
        pair = _Pair(sign, start, end, value, quote, bracket, kind, name, tight, dash)
        if value_quote:
            return self._quoted(pair, at, value_quote, open_quote)
        if typed:
            return self._defaults(at, limit, kind), 0
        if sign in _COMPARISONS:
            return [], 0
        if kind.cls in (AUTHORIZATION, COOKIE) and text.startswith(("[", "("), at) and not url:
            edits = self._header_list(at, kind, tight)
            if edits:
                return edits, 0
        if kind.cls == AUTHORIZATION:
            return self._bare_authorization(pair, at, limit, url, open_quote), 0
        if kind.cls == COOKIE:
            return self._bare_cookie(pair, at, limit, url, open_quote), 0
        edits = self._bare(pair, at, limit, url, open_quote)
        if not edits and not url and kind.cls == CLEAR:
            edits = self._defaults(at, line_end(text, at), kind)
        return edits, 0

    def _is_ordinary(self, sign: str, kind: Kind, value: int) -> bool:
        """A first look that needs nothing around the pair, and is true for most pairs of an ordinary text."""
        if kind.cls == CLEAR:
            # After a blank comes a word such as "the" or "required", and no string that could be a default.
            word = _FIRST_WORD.match(self.text, value) if sign in ":=" else None
            return word is not None and word.group(1) in self.words.no_value and not self._may_hold_default(value)
        if kind.cls not in (AMBIGUOUS, SECRET) or kind.upper or kind.last == "pass":
            return False
        if _ORDINARY_VALUE.match(self.text, value):
            return True
        found = _PLAIN_VALUE.match(self.text, value)
        if found is None:
            return False
        words = [found.group(1)]
        if _LINE_BRACKET.search(words[0]):
            words += _LINE_BRACKET.split(words[0])  # an unbalanced bracket would end the value
        if kind.cls == SECRET:
            return not any(weak_value(word, True) for word in words)
        index = bisect.bisect_right(self._urls, (value, len(self.text) + 1)) - 1
        in_url = index >= 0 and value < self._urls[index][1] or self._is_near_slash(value)
        return not in_url and not any(ambiguous_value(word, kind) for word in words)

    def _value_start(self, sign: str, value: int) -> Tuple[int, str]:
        """The first character of the value, and how a line continuation joins it: '', 'spaced' or 'tight'."""
        text = self.text
        at = value + len(text[value:value + 3]) - len(text[value:value + 3].lstrip("*_"))  # **Password:** x
        at = after_blanks(text, at, 128) if at > value and text[at:at + 1] in (" ", "\t") else after_blanks(text, value, 128)
        joined = ""
        if text.startswith(("\\\r", "\\\n"), at):
            joined = "tight" if at == value else "spaced"
            at = after_blanks(text, at + (3 if text.startswith("\r\n", at + 1) else 2), 128)
        tag = _VALUE_TAG.match(text, at) if sign in (":", "=>") else None  # !!str x, &anchor x, string(9) "x"
        return (tag.end() if tag else at), joined

    def _header_list(self, start: int, kind: Kind, tight: bool) -> List[Edit]:
        """{"set-cookie": ["a=b; Path=/", "sid=x"]}: each string of the list is a header value of its own. Without quotes
        (map[Cookie:[a=b; sid=x]]) the value runs to the closing bracket."""
        text = self.text
        closer = "]" if text[start] == "[" else ")"
        edits: List[Edit] = []
        at = start
        while at < len(text) and (at == start or text[at] == ","):
            at += 1
            while at < len(text) and text[at] in SPACE:
                at += 1
            prefix = _QUOTED_VALUE.match(text, at)
            if prefix is None:
                limit = line_end(text, at)
                close = text.find(closer, at, limit)
                end = close if close >= 0 else limit
                self.spend((end - at) // 16 + 1)
                edits += self.authorization(at, end, False, tight, True) if kind.cls == AUTHORIZATION else self.cookie(at, end)
                break
            first = prefix.end() + 1
            close = self.quote_close(text[first - 1], first, len(text))
            end = close if close >= 0 else line_end(text, first)
            edits += self.authorization(first, end, True, False, True) if kind.cls == AUTHORIZATION else self.cookie(first, end)
            self.spend(end - at)
            at = end + 1
            while at < len(text) and text[at] in SPACE:
                at += 1
        return edits

    def _header_end(self, open_quote: str, start: int, limit: int) -> int:
        """Where a header value without quotes ends: with the string it stands in, or with the line."""
        close = self.quote_close(open_quote, start, limit) if open_quote else -1
        if close < 0 or self.text[close - 1] == "=" and self.text[close + 1:close + 2] in ALNUM:
            return limit  # the quote opens the value of another pair
        return close

    def _bare_authorization(self, pair: _Pair, start: int, limit: int, url: Optional[Span], open_quote: str) -> List[Edit]:
        if url:
            return []
        end = self._header_end(open_quote, start, limit)
        line = self.line.before(pair.start)
        header = bool(open_quote) or line in (">", "<", "--header", "-H") or not line.strip("*`\"'- ")
        curl = _CURL_HEADER.search(self.text[max(0, pair.start - 24):pair.start]) is not None
        edits = self.authorization(start, end, False, pair.tight, header, curl)
        return [(first, last, pair.quote + mark + pair.quote) for first, last, mark in edits]

    def _bare_cookie(self, pair: _Pair, start: int, limit: int, url: Optional[Span], open_quote: str) -> List[Edit]:
        text = self.text
        if start >= limit and not url:  # the value stands below the name
            start = limit
            while start < len(text) and text[start] in SPACE:
                start += 1
            self.spend(start - limit)
            return self.cookie(start, line_end(text, start))
        if not pair.tight and not url:
            return self.cookie(start, self._header_end(open_quote, start, limit))
        end = self.word_end(start, limit)
        if url:
            stop = _URL_VALUE_END.search(text, start, end)
            end = stop.start() if stop else end
        value = text[start:end]
        return self.cookie(start, end) if "=" in value.rstrip("=") or weak_value(value, True) else []


def _is_small(word: str) -> bool:
    return word.isascii() and word.isalpha() and word.islower()


def _tail(text: str, start: int, end: int, characters: str) -> str:
    """The end of text[start:end] that holds nothing but ``characters``."""
    part = text[start:end]
    return part[len(part.rstrip(characters)):]
