"""What the name of a credential looks like, and what a credential looks like by itself.

This is the word part of the credential rule that every traceAI agent follows. The rule is written down
in ``spec/auto-instrumentation/README.md``; its examples are ``credential-rule-fixtures.jsonl`` next to
it, and its word lists are ``wire/credential-rule.json``, a byte-identical copy of the file in ``spec``.

A name alone rarely decides. ``password`` is a clear name and hides almost every value; ``key``,
``session`` or ``pass`` are ordinary words too, and hide a value only when the value looks like a
credential. Characters are ASCII and written out, so that every language reads the same ones.
"""

import functools
import re
from typing import Any, Callable, Iterable, List, Mapping, NamedTuple, Optional, Tuple

from fi_instrumentation.instrumentation.pii_redaction import _MODEL_PROVIDER_KEY

Span = Tuple[int, int]

MARK = "<redacted>"
UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
LOWER = "abcdefghijklmnopqrstuvwxyz"
DIGITS = "0123456789"
LETTERS = frozenset(LOWER + UPPER)
ALNUM = LETTERS | frozenset(DIGITS)
SYMBOLS = frozenset("!@#$%^&*")
# Every Unicode blank, line breaks and the byte order mark, for character classes.
BLANKS = " \t\r\n\v\f\x1c-\x1f\x85\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
SPACE = frozenset(" \t\r\n\v\f\x1c\x1d\x1e\x1f\x85\u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff") | frozenset(
    map(chr, range(0x2000, 0x200B)))

CLEAR, SECRET, AMBIGUOUS, PIN, AUTHORIZATION, COOKIE = "C", "S", "A", "P", "H", "K"

_TO_LOWER = str.maketrans(UPPER, LOWER)
_FOLD = str.maketrans(UPPER, LOWER, "-_.")


def lower(text: str) -> str:
    """ASCII lower case; every other letter stays as it is."""
    return text.lower() if text.isascii() else text.translate(_TO_LOWER)


def fold(name: str) -> str:
    return name.translate(_FOLD)


def is_digits(text: str) -> bool:
    return text.isascii() and text.isdigit()


class Kind(NamedTuple):
    """What a name says about its value. ``cls`` is empty for a name of no credential."""

    cls: str = ""
    last: str = ""  # the word that decides, singular and without digits
    plural: bool = False
    upper: bool = False  # written in capitals, as environment variables are
    owner: bool = False  # another word says whose it is: db_pass, card_pin, cache_key
    name: str = ""


NO_KIND = Kind()
PASSWORD = Kind(CLEAR, "password")

# Shapes ------------------------------------------------------------------------------------------

_JWT_RUN = re.compile(r"[A-Za-z0-9_.-]+")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
# Each shape begins with its literal, which lets the regex engine skip to it, and then looks back.
# (what a text must hold in lower case, shape)
_WORD_SHAPES: Tuple[Tuple[Tuple[str, ...], Any], ...] = tuple((needles, re.compile(pattern)) for needles, pattern in (
    (("sk-",), r"sk-(?<![A-Za-z0-9_]sk-)[A-Za-z0-9_-]{20,}"),
    (("akia", "asia"), r"A(?<![A-Za-z0-9_]A)(?:KIA|SIA)[A-Z0-9]{16}(?![A-Za-z0-9_])"),
    (("live", "test", "prod"), r"[spr](?<![A-Za-z0-9_].)k[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}"),
    (("ghp_", "gho_", "ghu_", "ghs_", "ghr_"), r"gh(?<![A-Za-z0-9_]gh)[pousr]_[A-Za-z0-9]{36,}"),
    (("github_pat_",), r"github_pat_(?<![A-Za-z0-9_]github_pat_)[A-Za-z0-9_]{20,}"),
    (("xox",), r"xox(?<![A-Za-z0-9_]xox)[abprs]-[A-Za-z0-9-]{10,}"),
    (("aiza",), r"AIza(?<![A-Za-z0-9_]AIza)[0-9A-Za-z_-]{35}"),
    (("glpat-",), r"glpat-(?<![A-Za-z0-9_]glpat-)[A-Za-z0-9_-]{20,}"),
    (("gsk_", "xai-", "r8_", "tgp_v1_", "pa-", "hf_", "fw_", "csk-", "pplx-"), "(?<![A-Za-z0-9_])" + _MODEL_PROVIDER_KEY),
))
_BEARER = re.compile("[bB](?<![A-Za-z0-9_].)[eE][aA][rR][eE][rR][ \t]+(?=[A-Za-z0-9._~+/=-]*[0-9])[A-Za-z0-9._~+/=-]{16,}")
_SCHEME_SHAPES = (
    # The long s stands for s here because released versions read it that way.
    (("bearer", "basic", "ba\u017fic"),
     re.compile("[bB](?<![A-Za-z0-9_].)(?:[eE][aA][rR][eE][rR]|[aA][sS\u017f][iI][cC])[" + BLANKS + "]+[A-Za-z0-9+/_=-]{8,}")),
    (("bearer",), _BEARER),
)
_SHAPE_START = re.compile(
    "sk-|A[KS]IA|[spr]k[-_]|gh[pousr]_|github_pat_|xox|AIza|glpat-|gsk_|xai-|r8_|tgp_v1_|pa-|hf_|fw_|csk-|pplx-|eyJ"
    "|[bB][eEaA]|-----BEGIN ")
_PEM_BEGIN = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
# Every other private key block, and only when key data follows its header.
_OTHER_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----")
_OTHER_PEM_END = re.compile(r"-----END [A-Z ]{0,32}PRIVATE KEY(?: BLOCK)?-----")
_PEM_BLANKS = re.compile("[" + BLANKS + r"\\nr]*")
_PEM_DATA = re.compile("[A-Za-z0-9+/]{16}")
_PEM_HEADER = re.compile(r"[A-Za-z-]+: ")
_PEM_DATA_IN_LINE = re.compile("[" + BLANKS + r"\\nr][A-Za-z0-9+/]{16}")


def _jwt_spans(text: str) -> List[Span]:
    """The JSON web tokens of a text, in one pass over each run of token characters.

    A regular expression would start again at each ``eyJ`` of a long run that is no token. A dot ends a
    segment, so a token is three segments in a row: the first holds an ``eyJ`` at a word start with
    eight more characters, and only the leftmost one can have them.
    """
    spans: List[Span] = []
    for run in _JWT_RUN.finditer(text):
        body = run.group()
        if "eyJ" not in body:
            continue
        at = run.start()
        segments: List[Span] = []
        for part in body.split("."):
            segments.append((at, at + len(part)))
            at += len(part) + 1
        glued = text[run.start() - 1:run.start()] in ALNUM
        i = 0
        while i + 2 < len(segments):
            (start, end), (second, second_end), (third, third_end) = segments[i:i + 3]
            found = -1
            if second_end - second >= 8 and third_end - third >= 8:
                found = text.find("eyJ", start, end)
                while found >= 0 and (glued and i == 0 if found == start else text[found - 1] != "-"):
                    found = text.find("eyJ", found + 1, end)
            if found < 0 or end - found < 11:
                i += 1
                continue
            spans.append((found, third_end))
            i += 3
    return spans


def _holds_key_data(text: str, at: int) -> bool:
    """Whether base64 follows a private key header, after any ``Name: value`` lines."""
    while True:
        start, at = at, _PEM_BLANKS.match(text, at).end()  # type: ignore[union-attr]
        while at > start and text[at - 1] in "nr":  # letters of the data, not of an escaped line break
            at -= 1
        if _PEM_DATA.match(text, at):
            return True
        header = _PEM_HEADER.match(text, at)
        if header is None:
            return False
        end = line_end(text, header.end())
        if _PEM_DATA_IN_LINE.search(text, header.end() - 1, end):
            return True
        at = end


def _private_key_spans(text: str) -> List[Span]:
    """Private key blocks, each to its END line or to the end of the text."""
    spans: List[Span] = []
    begin = _PEM_BEGIN.search(text)
    while begin:
        close = _PEM_END.search(text, begin.end())
        end = close.end() if close else len(text)
        spans.append((begin.start(), end))
        begin = _PEM_BEGIN.search(text, end)
    begin = _OTHER_PEM_BEGIN.search(text)
    while begin:
        end = begin.end()
        if _holds_key_data(text, end):
            stop = text.find("-----END ", end)
            close = _OTHER_PEM_END.match(text, stop) if stop >= 0 else None
            end = close.end() if close else stop if stop >= 0 else len(text)
            spans.append((begin.start(), end))
        begin = _OTHER_PEM_BEGIN.search(text, end)
    return spans


def shape_spans(text: str) -> List[Span]:
    """Every known credential shape in a text, wherever it stands and whatever its name is."""
    low = text.lower()
    spans = [match.span() for needles, shape in _SCHEME_SHAPES + _WORD_SHAPES
             if any(needle in low for needle in needles) for match in shape.finditer(text)]
    if "eyJ" in text:
        spans += _jwt_spans(text)
    if "PRIVATE KEY" in text:
        spans += _private_key_spans(text)
    return spans


def is_shape(value: str) -> bool:
    """The whole value is one known shape."""
    if not _SHAPE_START.match(value):
        return False
    if any(shape.fullmatch(value) for _, shape in _WORD_SHAPES) or _JWT.fullmatch(value):
        return True
    if any(shape.fullmatch(value) for _, shape in _SCHEME_SHAPES):
        return True
    return value.startswith("-----BEGIN ") and (0, len(value)) in _private_key_spans(value)


# Values ------------------------------------------------------------------------------------------

_END_MARKS = ".,;:!?"
UUID = re.compile("[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
STANDARD = re.compile(
    "[A-Z]{2,6}[ -]?[0-9.]+|(?:[Oo]?[Aa]uth|SAML|saml|HTTP|http|[Rr]bac|RBAC|[Ll]evel|[Aa]rgon)[0-9](?:[.][0-9])?")
IDENTIFIER = r"[A-Za-z_$][A-Za-z0-9_$]*"

_ANY_DIGIT = re.compile("[0-9]")
_ANY_LOWER = re.compile("[a-z]")
_ANY_UPPER = re.compile("[A-Z]")
_SYMBOL = re.compile("[!@#$%^&*]")
_ASCII_WORD = re.compile("[!-~]+")
_LONG_RUN = re.compile("[A-Za-z0-9]{16,}")
_RUN = re.compile("[A-Za-z0-9]+")
_CHANGE = re.compile("(?<=[A-Za-z])[0-9]|(?<=[0-9])[A-Za-z]|(?<=[a-z])[A-Z]")
_LETTER_BY_DIGIT = re.compile("[A-Za-z][0-9]|[0-9][A-Za-z]")
_ANY_LETTER_BY_DIGIT = re.compile("[A-Za-z\x7f-\u04ff][0-9]|[0-9][A-Za-z\x7f-\u04ff]")
_FILE_END = re.compile(r"/[^/]*\.[A-Za-z][A-Za-z0-9]{0,4}\Z")
_LONG_TOKEN = re.compile("[A-Za-z0-9+/=_-]{20,}")
_HASH_NAME = re.compile("0[xX]|sha(?:1|256|384|512)[:-]")
_SYLLABLES = re.compile("[A-Za-z][a-z]{2,}")
_VOWEL = re.compile("[aeiouyAEIOUY]")
_HEXADECIMAL = re.compile("[0-9a-f-]+|[0-9A-F-]+")
_SESSION_ID = re.compile("session[_-]?id$")
_CODE_CHARACTERS = re.compile("[()\\[\\]{}<>\"'`$]")
_PADDED_BASE64 = re.compile("[A-Za-z0-9+/]{8,}={1,2}")
_JOINED_WORDS = re.compile("[A-Za-z]+(?:[-_./:][A-Za-z0-9.]+)+")
_NAME_WITH_NUMBER = re.compile("[A-Za-z][a-z]{2,}(?:[A-Z][a-z]{2,})+[0-9]{0,4}|[A-Z][a-z]{3,}[0-9]{1,4}")
_DATE = re.compile("[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?(?![0-9A-Za-z-])|[0-9]{4}-[0-9]{2}-[0-9]{2}T")
_AMOUNT = re.compile("[0-9]+(?:[.,][0-9]+)*(?:%|ms|s|m|h|d|x|px|kb|mb|gb|min|sec|chars)?")
_DATE_AT_END = re.compile("[-/_.][0-9]{4}-[0-9]{2}-[0-9]{2}$")
_TEMPLATE = re.compile(
    r"\$\{([^{}]*)\}|\$\([^()]*\)?"
    r"|\$\{?[A-Za-z_][A-Za-z0-9_]*(?:(?:->|::)[A-Za-z0-9_]+|\[[^\]]*\]?|:[A-Za-z_][A-Za-z0-9_]*)*\}?|\$[0-9]"
    r"|\{\{[^{}]*\}\}|\{[A-Za-z_][A-Za-z0-9_.]*(?:\[[^\]]*\]|\([^()]*\))?(?:![rsa])?(?::[^{}]{0,12})?\}"
    r"|\#\{[^{}]*\}|\\\([^()]*\)|%\([^()]*\)s?|%[A-Za-z_][A-Za-z0-9_.:()]*%|%[a-z](?![A-Za-z0-9])|%[0-9](?![A-Za-z0-9])"
    r"|@[A-Za-z_][A-Za-z0-9_.]*@|<%[^%]*%>")
_TEMPLATE_DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_.]*:-?([^{}]+)\}")
BRACKETED = re.compile(r"<[^<>]*>|\{[^{}]*\}|\[[^\[\]]*\]|\([^()]*\)")
_REFERENCE_MARKS = ("enc[", "!vault", "!secret", "!ref", "!env", "!sub")
_TOOL_WORD = re.compile(r"\^[A-Z]+\^?|(?:FILE|PASS|FUZZ|USER|KEY|VALUE|STRING)[0-9]?")
_TO_FILL_IN = ("your-", "your_", "your ", "my-api-key", "enter ", "insert ")
_DIGIT_OR_SYMBOL = re.compile("[0-9!@#$%^&*]")
_LATIN_CYRILLIC_WORD =re.compile("[!-~\u00c0-\u04ff]+")
_NO_PASSWORD_START = re.compile("[@&*]|[A-Z]&[A-Z]")
_PLAIN_NAME = re.compile("[A-Za-z_./:@ -]+")
_SECRET_NAME_WORDS = frozenset(("password", "passwd", "secret", "token", "key", "credentials", "apikey", "pwd"))
_VAULT_ADDRESS = re.compile(
    r"(?:file|vault|op|env|arn|ref\+[a-z0-9]+|awssm|gcpsm|keyvault|doppler|secretsmanager|ssm):[A-Za-z/_]")
_PATH_CHARACTERS = re.compile(r"[A-Za-z0-9_.,:$~@%+\\/{}-]+")
_PATH_START = re.compile(r"(?:~|\.\.?)[/\\]|[A-Za-z]:[/\\][A-Za-z_]|\$[A-Za-z_{][A-Za-z0-9_}]*[/\\]")
_ABSOLUTE_PATH = re.compile(r"/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?")
_RELATIVE_PATH = re.compile(
    r"[a-z_][a-z0-9_-]*(?:/[a-z_][a-z0-9_.-]*){2,}"
    r"|[A-Za-z0-9_./-]+\.(?:pem|key|crt|cer|p12|pfx|jks|pub|ppk|txt|json|gpg)")
_POINTER = re.compile("[&*]'?[A-Za-z_]")
_GENERIC_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*(?:\[[A-Za-z_(\[]|<[A-Z a-z])")
_OPTIONAL_TYPE = re.compile(r"(?:Uint|Int|Float|BigInt|Utf)[0-9]+(?:Array|String)?$|" + IDENTIFIER + r"\?$")
_DOTTED = re.compile(IDENTIFIER + r"(?:(?:\.|\?\.|->|::|!\.|\?->)" + IDENTIFIER + ")*")
_DOT = re.compile(r"\?\.|!\.|\?->|->|::|\.")
_INDEX = re.compile(r"""["':$A-Za-z_-]|[0-9]{1,3}\]""")
_OR_NOTHING = re.compile(r"[ ]*[|][ ]*(?:undefined|null|None|string|str)(?![A-Za-z0-9_])")
_COUNTED = re.compile("[0-9]+[a-z]{1,5}")
_NOT_LATIN = re.compile("[\u0500-\U0010ffff]")
_VALIDATION = re.compile("[a-z_]+(?::[^|]*)?(?:[|][a-z_]+(?::[^|]*)?)+")
_FRACTION = re.compile("[0-9]+[.,/][0-9]+")

_NAME_PARTS = re.compile(r"[.\[\]]+")
_CAMEL = re.compile("(?<=[a-z])(?=[A-Z])")
_VERSION = re.compile("v[0-9]{1,2}")


def line_end(text: str, at: int) -> int:
    end = text.find("\n", at)
    end = len(text) if end < 0 else end
    carriage = text.find("\r", at, end)
    return end if carriage < 0 else carriage


def _has_kinds(value: str) -> bool:
    return bool(_ANY_LOWER.search(value) and _ANY_UPPER.search(value) and _ANY_DIGIT.search(value))


def looks_like_token(value: str) -> bool:
    """One word that looks like a credential whatever its name is."""
    value = value.rstrip(_END_MARKS)
    if len(value) < 8 or not _ASCII_WORD.fullmatch(value):
        return False
    if is_shape(value):
        return True
    if not _ANY_DIGIT.search(value):
        return False
    if value.startswith(("./", "~/", "http://", "https://")) or _FILE_END.search(value) or MAIL.fullmatch(value):
        return False
    for run in _LONG_RUN.findall(value):
        # A run of letters alone or digits alone has no change in it, so it never passes.
        if not run.isalpha() and not run.isdigit() and len(_CHANGE.findall(run)) * 5 >= len(run):
            return True
    if not _has_kinds(value):
        return False
    changes = len(_CHANGE.findall(value))
    if changes * 4 >= len(value) and _LONG_TOKEN.fullmatch(value):
        return True
    return len(value) <= 64 and changes >= 3 and _SYMBOL.search(value, 1, len(value) - 1) is not None


def is_digest(value: str) -> bool:
    """A hash with a word, a path or a prefix around it, or a 0x number: it names a thing."""
    if _HASH_NAME.match(value):
        return True
    runs = _RUN.findall(value)
    run = max(runs, key=len, default="")
    return (len(run) >= 16 and _HEXADECIMAL.fullmatch(run) is not None
            and any(part != run and len(part) > 1 and part.isalpha() for part in runs))


def is_wordy(value: str) -> bool:
    """A name built of words, such as iPhone15ProMax256GB: half of its characters stand in words with a vowel."""
    in_words = sum(len(word) for word in _SYLLABLES.findall(value) if _VOWEL.search(word))
    return in_words * 2 >= sum(map(len, _RUN.findall(value))) or re.match("(?:SHA|MD)[0-9]+with", value) is not None


def is_date_like(value: str) -> bool:
    if _DATE.match(value) or _DATE_AT_END.search(value):
        return True
    return not is_digits(value) and _AMOUNT.fullmatch(lower(value)) is not None


def ambiguous_value(value: str, kind: Kind) -> bool:
    """Whether a value is a credential although its name is an ordinary word: ``key``, ``session``, ``pass``."""
    value = value.rstrip(_END_MARKS)
    if is_shape(value):
        return True
    if not looks_like_token(value) or is_digest(value) or is_wordy(value) or is_date_like(value):
        return False
    # A session, a cache key or an RSA key may have a plain hexadecimal id.
    if _HEXADECIMAL.fullmatch(value) and (kind.owner or kind.last == "session" or _SESSION_ID.search(lower(kind.name))):
        return False
    if kind.last in ("pass", "pin") or _LONG_RUN.search(value):
        return True
    return len(value) >= 20 and not _SYMBOL.search(value)


def weak_value(value: str, tight: bool = False) -> bool:
    """Whether a value fits a name such as ``secret`` or ``token``: a UUID, or letters and digits mixed.

    Symbols count only when the value is ``tight``: right after ``=`` or in quotes.
    """
    if value.endswith("..."):
        return False  # shown cut already
    value = value.rstrip(_END_MARKS)
    if UUID.fullmatch(value) or looks_like_token(value) and not is_digest(value) and not is_wordy(value):
        return True
    if len(value) < 8 or not _ASCII_WORD.fullmatch(value) or is_date_like(value) or MAIL.fullmatch(value):
        return False
    if value.startswith("0x") or _CODE_CHARACTERS.search(value):
        return False
    if len(value) >= 20 and value.isalpha() and value.islower() or len(value) >= 24 and is_digits(value):
        return True
    if not _LETTER_BY_DIGIT.search(value) or _NAME_WITH_NUMBER.fullmatch(value) and is_wordy(value):
        return False
    return value.isalnum() or _PADDED_BASE64.fullmatch(value) is not None or tight and not _JOINED_WORDS.fullmatch(value)


def is_path(value: str) -> bool:
    """A file, a folder, or the address of a secret in a vault."""
    if _VAULT_ADDRESS.match(value):
        return True
    if not _PATH_CHARACTERS.fullmatch(value) or looks_like_token(value.rsplit("/", 1)[-1]) or looks_like_token(value):
        return False
    return bool(_PATH_START.match(value) or _ABSOLUTE_PATH.fullmatch(value) or _RELATIVE_PATH.fullmatch(value))


def is_folder(value: str) -> bool:
    return value[:1] in "/~." or "/" in value or "\\" in value or is_path(value)


def segments(name: str) -> List[str]:
    """The words of a name in small letters: dbPassword_2 gives db, password, 2."""
    return [lower(word) for run in _RUN.findall(name) for word in _CAMEL.split(run)]


def components(path: str) -> List[str]:
    """The parts of a dotted or bracketed path, without its numbers."""
    return [part for part in _NAME_PARTS.split(path) if part and not is_digits(part)]


def names_a_secret(value: str) -> bool:
    """db-password, RESET_PASSWORD, auth/resetPassword: the name of a secret, not the secret."""
    value = value.rstrip(",;)!.")
    if not _PLAIN_NAME.fullmatch(value):
        return False
    words = segments(value)
    return len(words) > 1 and any(word in _SECRET_NAME_WORDS for word in words)


def is_pin(value: str, kind: Kind) -> bool:
    value = value.strip(" \t").rstrip(_END_MARKS)
    return kind.owner and 4 <= len(value) <= 8 and is_digits(value)


def is_pass_number(value: str) -> bool:
    """A count under ``pass``: 12 passed, 0.8."""
    return is_digits(value) and len(value) < 6 or _FRACTION.fullmatch(value) is not None


def _suffixes(words: Iterable[str]) -> frozenset:
    return frozenset(word[at:] for word in words for at in range(1, len(word)))


def _remember_short(read: Callable[[str], Any]) -> Callable[[str], Any]:
    """What ``read`` says about a name, kept for the names seen last. A long name is read each time, so that the names of
    one text cannot fill the memory."""
    remembered = functools.lru_cache(maxsize=8192)(read)
    return lambda name: remembered(name) if len(name) <= 256 else read(name)


class CredentialWords:
    """The names and values of the rule, read with the word lists of ``wire/credential-rule.json``."""

    def __init__(self, credentials: Mapping[str, Any], lists: Mapping[str, List[str]]) -> None:
        words = {name: frozenset(entries) for name, entries in lists.items()}
        by_id = {item["id"]: item["contains"] for item in credentials["patterns"]}
        self._patterns = tuple(by_id.values())
        self._exclusions = tuple(
            (re.compile(item["regex"]), tuple(by_id[name] for name in item.get("unless_contains_patterns", ())))
            for item in credentials["exclusions"])
        self._new_words = words["new_words"] | words["glued_pass"]
        self._endless_words = words["new_words"]  # one more character may follow them
        self._glued_pass = words["glued_pass"]
        self._clear = words["clear_set"]
        self._glued = tuple(sorted(words["glued"]))
        self._variants = words["variant"]
        self._verbs = words["verbs"]
        self._labels = words["labels"]
        self._pass_owners = words["pass_owner"]
        self._stores = words["stores"]
        self._authorization = words["auth_names"]
        self._cookies = words["cookie_names"]
        self._sentence_password = words["sentence"] | words["password_words"]
        self._dummies = words["key_dummy"]
        self._algorithms = words["algorithms"]
        self._validation = words["states"] | words["types"] | {"bail", "confirmed", "min", "max"}
        self.roots = words["roots"]  # os, self, config, request: where a dotted name begins in code
        self.pin_owners = words["pin_owner"]
        self.not_key = words["not_key"]
        self.not_token = words["not_token"]
        self.users = words["user_names"]
        self.nouns = words["nouns"]
        self.sentence = words["sentence"]
        self.commands = words["commands"]
        self.schemes = words["schemes"]
        self.flag_words = words["flag_words"]
        self.after_words = words["after_words"]
        self.fixed = words["states"] | words["types"]  # states and types: never a value
        self.plain = words["plain"]  # those, and the words people write in place of a value
        self.no_value = words["plain"] | words["sentence"]
        self._fixed_or_password =self.fixed | words["password_words"]
        self.user_placeholders = words["nouns"] | {"username", "name", "benutzer", "usuario"}
        self.word_placeholders = words["nouns"] | words["password_words"]
        # Names of two words with a blank between them: "API key: x".
        self.two_words = words["clear_set"] - {"pwd", "password", "passwd", "passphrase", "passcode"}
        ends = _suffixes(self.two_words)
        self._second_words = ends | {word + "s" for word in ends} | {"s"}
        self._any_word = re.compile("|".join(sorted({*self._patterns, *words["new_words"]})))
        self.kind = _remember_short(self._kind)
        self.first_look = _remember_short(self._first_look)
        self.is_published_name = _remember_short(self._is_published_name)

    # Names -----------------------------------------------------------------------------------

    def _excluded(self, folded: str) -> bool:
        return any(regex.fullmatch(folded) and not any(guard in folded for guard in guards)
                   for regex, guards in self._exclusions)

    def is_excluded(self, part: str) -> bool:
        """A part of a name that holds a pattern and is no credential: ``max_tokens``, ``key_id``, ``author``."""
        return self._excluded(fold(part))

    def _is_published_name(self, name: str) -> bool:
        """A name that hides any value in JSON, URL queries and attributes: it contains a pattern of the catalog."""
        excluded = False
        for part in components(name):
            folded = fold(part)
            if self._excluded(folded):
                excluded = True
            elif any(pattern in folded for pattern in self._patterns):
                return True
        folded = fold(name)
        return not excluded and not self._excluded(folded) and any(pattern in folded for pattern in self._patterns)

    def is_new_name(self, name: str) -> bool:
        """``pwd``, ``pass``, ``passphrase``, ``passcode`` or ``pin`` as a word of the name, also as pins or pin2: its
        value decides."""
        return any(word in self._new_words or word[:-1] in self._endless_words
                   for part in components(name) if not self._excluded(fold(part)) for word in segments(part))

    def _first_look(self, name: str) -> Optional[Kind]:
        """The kind of a name before a separator, or None when no word before it can make it a credential name either."""
        folded = fold(name)
        kind = self.kind(name) if self._any_word.search(folded) else NO_KIND
        return kind if kind.cls or folded in self._second_words else None

    def _kind(self, name: str) -> Kind:
        name = name.lstrip("-")
        if name.startswith("D") and "." in name:
            name = name[1:]  # java -Ddb.password=x
        name = name.strip(".[]-_")
        if len(name) < 2 or not (self.is_published_name(name) or self.is_new_name(name)):
            return NO_KIND
        folded = fold(name)
        if folded in self._authorization:
            return Kind(AUTHORIZATION, name=name)
        if folded in self._cookies:
            return Kind(COOKIE, name=name)
        parts = components(name)
        part = parts[-1] if parts else name
        words = segments(part)
        if len(parts) > 1 and words and all(word in self._variants for word in words):
            words = segments(parts[-2]) + words  # pwd.old
        upper = re.search("[A-Z]", part) is not None and re.search("[a-z]", part) is None
        if not words:
            return NO_KIND
        if words[0] in self._verbs or any(word in self._labels for item in parts for word in segments(item)):
            return Kind(AMBIGUOUS, words[-1], False, upper, False, name)
        while len(words) > 1 and (is_digits(words[-1]) or words[-1] in self._variants or _VERSION.fullmatch(words[-1])):
            words.pop()
        if "for" in words[1:]:
            words = words[:words.index("for", 1)]
        last = words[-1]
        plural = len(last) > 3 and last.endswith("s") and not last.endswith("ss")
        if plural:
            last = last[:-1]
        last = last.rstrip(DIGITS) or last
        words[-1] = last
        if words[-2:] == ["public", "key"] or last == "publickey" or "sha" in words and words[0] in ("pin", "ping"):
            return NO_KIND  # a public key, a certificate pin
        return self._word_kind(words, plural, upper, name, parts)

    def _word_kind(self, words: List[str], plural: bool, upper: bool, name: str, parts: List[str]) -> Kind:
        last = words[-1]
        before = words[-2] if len(words) > 1 else ""
        if any("".join(words[-count:]) in self._clear for count in (1, 2, 3)) or any(
                last.endswith(end) and last[:-len(end)] not in self._verbs for end in self._glued):
            return Kind(CLEAR, last, plural, upper, False, name)
        if last in self._glued_pass:
            return Kind(CLEAR, "pass", False, upper, True, name)
        if last == "pass":
            owner = bool(before) and (before in self._pass_owners or upper) or any(
                fold(part) in self._stores for part in parts[:-1])
            return Kind(CLEAR if owner else AMBIGUOUS, "pass", plural, upper, owner, name)
        if last == "pin":
            outer = segments(parts[-2])[-1:] if len(parts) > 1 else []
            return Kind(PIN, "pin", plural, upper, before in self.pin_owners or outer != [] and outer[0] in self.pin_owners, name)
        if (last in ("token", "secret", "auth") and not plural and before not in self.not_token
                and words[0] not in self.not_token):
            return Kind(SECRET, last, plural, upper, bool(before), name)
        header = "-" in (parts[-1] if parts else name)
        if last == "key" and before and before not in self.not_key and not plural and (upper or header):
            return Kind(SECRET, last, plural, upper, True, name)
        if last in ("session", "signature") and header and before:
            return Kind(SECRET, last, plural, upper, True, name)
        if last in ("credential", "sid", "jsessionid", "phpsessid") and not before:
            return Kind(SECRET, last, plural, upper, False, name)
        return Kind(AMBIGUOUS, last, plural, upper, before in self.not_key, name)

    # Values that hold no secret --------------------------------------------------------------

    def is_template(self, value: str) -> bool:
        """Only a template: nothing but its frame is left without the variables. ``${NAME:-word}`` holds a value."""
        if value[:1] == "`" and len(value) > 1:
            return True
        if _TEMPLATE.search(value) is None:
            return False
        default = _TEMPLATE_DEFAULT.search(value)
        if default:
            word = default.group(1)
            if len(word) > 3 and lower(word) not in self.plain and word[0] not in "?+":
                return False
        return sum(map(len, _RUN.findall(_TEMPLATE.sub("", value)))) < 4

    def is_placeholder(self, value: str, words: frozenset) -> bool:
        """Nothing secret can be read here: a word of ``words``, an algorithm, a template, a mask."""
        value = value.strip(" \t")
        if value.endswith("...") and len(value) < 12:
            return True
        value = value.rstrip(_END_MARKS)
        low = lower(value)
        if len(value) < 2 or low in words or low in self._algorithms or low.startswith(_REFERENCE_MARKS):
            return True
        if self.is_template(value):
            return True
        if BRACKETED.fullmatch(value):
            inner = value[1:-1]
            return not self.is_mixed(inner) or self.kind(inner).cls != "" or self.is_template(inner)
        if len(value) <= 3 and all(c in "|>-+?!/.\\*" for c in value):
            return True  # YAML block marks and dashes
        if value == value[0] * len(value) and value[0] in "*xX.-_#" or not value.strip("\u2022\u2026*."):
            return True
        return _TOOL_WORD.fullmatch(value) is not None or low.startswith(_TO_FILL_IN) or value.startswith("/^")

    def is_mixed(self, value: str) -> bool:
        """A weaker look, for clear names only: hunter2, p@ssword."""
        value = value.rstrip(_END_MARKS)
        if len(value) < 5 or not (_DIGIT_OR_SYMBOL.search(value) or _SHAPE_START.match(value) or UUID.fullmatch(value)):
            return False
        if not _LATIN_CYRILLIC_WORD.fullmatch(value) or not re.search("[A-Za-z]", value):
            return False
        if lower(value) in self._algorithms or is_date_like(value):
            return False
        if looks_like_token(value) or UUID.fullmatch(value):
            return True
        if len(value) < 6:
            return False
        if _ANY_LETTER_BY_DIGIT.search(value):
            return True
        return (_SYMBOL.search(value, 1, len(value) - 1) is not None and not MAIL.fullmatch(value)
                and not _NO_PASSWORD_START.match(value))

    def is_reference(self, value: str, rest: str, name: str) -> bool:
        """Code that names a value instead of holding it. ``rest`` is the text from the value to the end of its line."""
        value = value.rstrip(",;)!?")
        if _POINTER.match(value):
            return True  # &str, *string, a YAML alias
        if value[:1] in LETTERS or value[:1] == "_":
            if _GENERIC_TYPE.match(rest):
                return True  # Optional[str], Vec<String>
        if _OPTIONAL_TYPE.match(value):
            return True
        found = _DOTTED.match(value)
        if found is None:
            return False
        after = rest[found.end():found.end() + 1]
        if after and after in "(`" or after == "[" and _INDEX.match(rest, found.end() + 1):
            return True
        if found.end() != len(value):
            return False
        if _OR_NOTHING.match(rest, found.end()):
            return True
        folded = fold(value)
        if folded == fold((components(name) or [""])[-1]) or folded == fold(name):
            return True
        parts = [part for part in _DOT.split(value) if part]
        if len(parts) > 1 and (not re.search("[0-9]", "".join(parts)) or parts[0] in self.roots
                               or self.kind(parts[-1]).cls in (CLEAR, SECRET)):
            return True
        return names_a_secret(value)

    def is_label(self, value: str) -> bool:
        """Text for a person: words that end like a sentence, hold a small word of one, or name the password."""
        if _NOT_LATIN.search(value) and any(c > "\u04ff" and c not in SPACE for c in value):
            return True
        words = value.split()
        if len(words) < 2 or any(self.is_mixed(word) and not _COUNTED.fullmatch(word) for word in words):
            return False
        low = {lower(word).strip(".,;:!?\u00bf\u00a1\"'()") for word in words}
        return value.rstrip()[-1:] in ".?\u3002\uff1f" or bool(low & self._sentence_password) or low <= self.plain

    def is_validation(self, value: str) -> bool:
        """``required|min:8``."""
        return _VALIDATION.fullmatch(value) is not None and lower(re.split("[|:]", value)[0]) in self._validation

    def is_dummy_key(self, value: str, kind: Kind) -> bool:
        return kind.last in ("key", "apikey", "token") and lower(value) in self._dummies

    # Values in quotes ------------------------------------------------------------------------

    def hides_quoted(self, value: str, kind: Kind) -> bool:
        """Whether a value in quotes is hidden; also a JSON string and an attribute under a new name."""
        if kind.cls == PIN:
            return is_pin(value, kind) or ambiguous_value(value, kind)
        if kind.cls == SECRET:
            return weak_value(value, True)
        if kind.cls != CLEAR:
            return ambiguous_value(value, kind)
        if (self.is_dummy_key(value, kind) or self.is_placeholder(value, self._fixed_or_password) or self.is_label(value)
                or self.is_validation(value) or is_path(value) or names_a_secret(value)):
            return False
        if is_digits(value):
            if len(value) < 3 or kind.plural and kind.last != "passcode":
                return False
        elif is_date_like(value):
            return False
        if kind.last == "pwd" and is_folder(value):
            return False
        return kind.last != "pass" or not is_pass_number(value) and (kind.upper or len(value.split()) < 2)

    def hides_member(self, value: Any, name: str, user: bool = False) -> bool:
        """Whether a string or number under a new name is hidden: a JSON member or an attribute.

        ``user`` is true when a user name stands in the same object, which makes ``pass`` a password.
        """
        if not name or isinstance(value, bool) or not isinstance(value, (str, int, float)) or not self.is_new_name(name):
            return False
        kind = self.kind(name)
        if user:
            kind = with_user(kind)
        if isinstance(value, str):
            return value != "" and kind.cls != "" and self.hides_quoted(value, kind)
        number = str(value)
        if not is_digits(number):
            return False
        if kind.cls == PIN:
            return is_pin(number, kind)
        return kind.cls == CLEAR and not kind.plural and len(number) >= (6 if kind.last == "pass" else 4)


def with_user(kind: Kind) -> Kind:
    """``pass`` and ``pin`` next to a user name are a password and a PIN of someone."""
    if kind.last == "pass" and kind.cls == AMBIGUOUS:
        return kind._replace(cls=CLEAR, plural=False, owner=True)
    if kind.cls == PIN:
        return kind._replace(last="pin", plural=False, owner=True)
    return kind
