"""PII redaction compared with the earlier release's redaction and with the prior one.

``earlier_redact_pii_in_string`` below is the earlier release's Python redaction,
kept unchanged as a test oracle: its patterns, card check, email scan and pass order.
``prior_redaction`` is the redaction this change starts from (credentials first,
then SSN, the baseline card rule, IPv4 and phone, after the email scan), kept
unchanged as a second oracle.

* A fixed table of inputs gives the exact output of ``redact_pii_in_string`` and
  the exact output of the earlier oracle for each input, with the reason when they
  differ. A second table does the same against the prior oracle.
* For every input of a seeded corpus, each maximal piece of the input that the
  prior oracle replaces, when it is at least six characters long and holds at
  least four decimal digits, must not occur more often in
  ``redact_pii_in_string``'s output than in the prior oracle's own output
  (non-overlapping occurrences). A piece the earlier oracle replaces is held to
  the same rule, except where the prior oracle keeps it too.
"""

import json
import random
import re
from functools import lru_cache
from typing import Optional

import pytest

from fi_instrumentation.instrumentation import pii_redaction
from fi_instrumentation.instrumentation.pii_redaction import redact_pii_in_string


# ===========================================================================
# The earlier release's behaviour, kept unchanged from its pii_redaction.py. These
# copies are the oracle; they do not follow later changes to the module.
# ===========================================================================
_EARLIER_QUICK_CHECK = re.compile(
    r"\b\d{3}[\-\.\s]?\d{2}[\-\.\s]?\d{4}\b"  # SSN-like
    r"|\b(?:\d[ \-]*?){13,19}\b"  # credit-card-like
    r"|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"  # IPv4
    r"|(?:sk|pk)[-_](?:live|test|prod)[-_]"  # API key prefix
    r"|\(?\+?\d{1,4}\)?[\s\-\.]?\(?\d"  # phone-like
)

_EARLIER_EMAIL_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_EARLIER_EMAIL_DOMAIN_CHARS = _EARLIER_EMAIL_LETTERS | frozenset("0123456789.-")
_EARLIER_EMAIL_LOCAL_CHARS = _EARLIER_EMAIL_DOMAIN_CHARS | frozenset("_%+")


def _earlier_is_word_character(char: str) -> bool:
    # Python's Unicode regex word class is alphanumeric characters plus _.
    return char == "_" or char.isalnum()


def _earlier_email_match_end(text: str, domain_start: int) -> Optional[int]:
    """Find the greedy domain/TLD end in one contiguous domain-character run."""
    match_end = None
    after_dot = False
    tld_length = 0
    index = domain_start
    while index < len(text):
        char = text[index]
        if char not in _EARLIER_EMAIL_DOMAIN_CHARS:
            break
        if char == ".":
            # The domain prefix before the separating dot must be nonempty.
            after_dot = index > domain_start
            tld_length = 0
        elif after_dot and char in _EARLIER_EMAIL_LETTERS:
            tld_length += 1
            end = index + 1
            if tld_length >= 2 and (
                end == len(text) or not _earlier_is_word_character(text[end])
            ):
                # A later valid dot wins, just as the greedy domain prefix did.
                match_end = end
        else:
            after_dot = False
            tld_length = 0
        index += 1
    return match_end


def _earlier_redact_email_addresses(text: str) -> str:
    """The earlier release's email scan, unchanged."""
    parts: list[str] = []
    local_start: Optional[int] = None
    copied_until = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char in _EARLIER_EMAIL_LOCAL_CHARS:
            if local_start is None:
                previous_is_word = index > 0 and _earlier_is_word_character(text[index - 1])
                if previous_is_word != _earlier_is_word_character(char):
                    local_start = index
            index += 1
            continue
        if char == "@" and local_start is not None:
            end = _earlier_email_match_end(text, index + 1)
            if end is not None:
                parts.append(text[copied_until:local_start])
                parts.append("<EMAIL_ADDRESS>")
                copied_until = end
                index = end
                local_start = None
                # Resume at the match end, not the domain-run end. Word
                # boundaries still use original text, never replacement text.
                continue
        local_start = None
        index += 1
    if not parts:
        return text
    parts.append(text[copied_until:])
    return "".join(parts)


_EARLIER_SSN_RE = re.compile(
    r"\b\d{3}[\-\.\s]\d{2}[\-\.\s]\d{4}\b"
)

_EARLIER_CREDIT_CARD_RE = re.compile(
    # Prefer a complete 17-19 digit card over its first four groups. The
    # generic candidate otherwise stops at the word boundary after digit 16.
    r"\b\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}\b"
    r"|\b(?:\d[ \-]*?){13,19}\b"
)

_EARLIER_PHONE_RE = re.compile(
    r"(?:(?<!\w)|(?<=\\[ntr]))"
    r"(?:\+?1[\s\-\.]?)?\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4}\b"
)

_EARLIER_IP_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"
)

_EARLIER_API_KEY_RE = re.compile(
    r"\b(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}\b"
)

_EARLIER_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_EARLIER_SSN_RE, "<SSN>"),
    (_EARLIER_CREDIT_CARD_RE, "<CREDIT_CARD>"),
    (_EARLIER_API_KEY_RE, "<API_KEY>"),
    (_EARLIER_IP_RE, "<IP_ADDRESS>"),
    (_EARLIER_PHONE_RE, "<PHONE_NUMBER>"),
]


def _earlier_luhn_ok(digits: str) -> bool:
    """Standard Luhn checksum over decimal digits, including Unicode decimal digits."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        digit = int(ch)
        if i % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _earlier_is_card_like(candidate: str) -> bool:
    """Require 13-19 digits, plausible grouping and a valid Luhn checksum."""
    digits = "".join(char for char in candidate if char.isdecimal())
    if not 13 <= len(digits) <= 19:
        return False
    if " " in candidate or "-" in candidate:
        groups = candidate.strip().replace("-", " ").split()
        if not all(group.isdecimal() for group in groups):
            return False
        full_groups = all(4 <= len(group) <= 6 for group in groups)
        short_final_group = (
            all(len(group) == 4 for group in groups[:-1])
            and 1 <= len(groups[-1]) <= 4
        )
        if not (full_groups or short_final_group):
            return False
    return _earlier_luhn_ok(digits)


def _earlier_redact_credit_cards(text: str) -> str:
    """Replace card-shaped, Luhn-valid candidates, leaving other numbers intact."""
    def replace(match: re.Match[str]) -> str:
        candidate = match.group(0)
        if _earlier_is_card_like(candidate):
            return "<CREDIT_CARD>"
        # A valid 16-digit card may be followed by a separate short number
        # (or the area code of a phone). Trying the longer candidate must not
        # remove the existing protection for that complete 16-digit card.
        if re.fullmatch(r"\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}", candidate):
            prefix = candidate[:19]
            if _earlier_is_card_like(prefix):
                return "<CREDIT_CARD>" + candidate[19:]
        return candidate

    return _EARLIER_CREDIT_CARD_RE.sub(replace, text)


def earlier_redact_pii_in_string(text: str) -> str:
    """The earlier release's redact_pii_in_string, unchanged: the frozen oracle."""
    if not text or ("@" not in text and not _EARLIER_QUICK_CHECK.search(text)):
        return text
    if "@" in text:
        text = _earlier_redact_email_addresses(text)
    for pattern, replacement in _EARLIER_PII_PATTERNS:
        if pattern is _EARLIER_CREDIT_CARD_RE:
            text = _earlier_redact_credit_cards(text)
        else:
            text = pattern.sub(replacement, text)
    return text


# ===========================================================================
# The same frozen passes as replaced spans, so each character the oracle replaces is
# known by its position in the input. The fixture table checks that the spans
# give the oracle's own output.
# ===========================================================================
def _earlier_email_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    local_start: Optional[int] = None
    index = 0
    while index < len(text):
        char = text[index]
        if char in _EARLIER_EMAIL_LOCAL_CHARS:
            if local_start is None:
                previous_is_word = index > 0 and _earlier_is_word_character(text[index - 1])
                if previous_is_word != _earlier_is_word_character(char):
                    local_start = index
            index += 1
            continue
        if char == "@" and local_start is not None:
            end = _earlier_email_match_end(text, index + 1)
            if end is not None:
                spans.append((local_start, end))
                index = end
                local_start = None
                continue
        local_start = None
        index += 1
    return spans


def _earlier_card_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for match in _EARLIER_CREDIT_CARD_RE.finditer(text):
        candidate = match.group(0)
        if _earlier_is_card_like(candidate):
            spans.append(match.span())
        elif re.fullmatch(r"\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}", candidate):
            if _earlier_is_card_like(candidate[:19]):
                spans.append((match.start(), match.start() + 19))
    return spans


def _pattern_spans(pattern):
    return lambda text: [match.span() for match in pattern.finditer(text)]


_EARLIER_SPAN_PASSES = (
    ("<SSN>", _pattern_spans(_EARLIER_SSN_RE)),
    ("<CREDIT_CARD>", _earlier_card_spans),
    ("<API_KEY>", _pattern_spans(_EARLIER_API_KEY_RE)),
    ("<IP_ADDRESS>", _pattern_spans(_EARLIER_IP_RE)),
    ("<PHONE_NUMBER>", _pattern_spans(_EARLIER_PHONE_RE)),
)


def _tracked_redaction(text: str, quick_check, span_passes) -> tuple[str, set[int]]:
    """An oracle's output for *text* and the positions of *text* it replaced."""
    replaced: set[int] = set()
    if not text or ("@" not in text and not quick_check.search(text)):
        return text, replaced
    passes = span_passes
    if "@" in text:
        passes = (("<EMAIL_ADDRESS>", _earlier_email_spans),) + passes
    # The input position of each character of the current text; None in a token.
    origin: list[Optional[int]] = list(range(len(text)))
    for token, spans in passes:
        parts: list[str] = []
        new_origin: list[Optional[int]] = []
        copied = 0
        for start, end in spans(text):
            parts.append(text[copied:start])
            new_origin.extend(origin[copied:start])
            parts.append(token)
            new_origin.extend([None] * len(token))
            replaced.update(position for position in origin[start:end] if position is not None)
            copied = end
        parts.append(text[copied:])
        new_origin.extend(origin[copied:])
        text = "".join(parts)
        origin = new_origin
    return text, replaced


def earlier_redaction(text: str) -> tuple[str, set[int]]:
    """The earlier oracle's output for *text* and the positions of *text* it replaced."""
    return _tracked_redaction(text, _EARLIER_QUICK_CHECK, _EARLIER_SPAN_PASSES)


# ===========================================================================
# The redaction this change starts from, kept unchanged as the prior oracle. Its
# email scan is the earlier release's, unchanged. These copies do not follow
# later changes to the module.
# ===========================================================================
_PRIOR_JSON_ESCAPE_BOUNDARY = r"(?:(?<!\w)|(?<=\\[ntr]))"

_PRIOR_QUICK_CHECK = re.compile(
    r"\d{3}[\-\.\s]?\d{2}[\-\.\s]?\d{4}\b"
    r"|(?:\d[ \-]*?){13,19}\b"
    r"|\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]"
    r"|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}"
    r"|sk-[A-Za-z0-9]{20}"
    r"|gh[pousr]_[A-Za-z0-9]{20}"
    r"|github_pat_[A-Za-z0-9_]{20}"
    r"|xox[abprs]-[A-Za-z0-9-]{10}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{10,4096}\."
    r"|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----"
    r"|\(?\+?\d{1,4}\)?[\s\-\.]?\(?\d"
)

_PRIOR_SSN_RE = re.compile(
    _PRIOR_JSON_ESCAPE_BOUNDARY + r"\d{3}[\-\.\s]\d{2}[\-\.\s]\d{4}\b"
)

_PRIOR_CREDIT_CARD_RE = re.compile(
    _PRIOR_JSON_ESCAPE_BOUNDARY + r"\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}\b"
    r"|" + _PRIOR_JSON_ESCAPE_BOUNDARY + r"(?:\d[ \-]*?){13,19}\b"
)

_PRIOR_PHONE_RE = re.compile(
    _PRIOR_JSON_ESCAPE_BOUNDARY +
    r"(?:\+?1[\s\-\.]?)?\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4}\b"
)

_PRIOR_IP_RE = re.compile(
    _PRIOR_JSON_ESCAPE_BOUNDARY + r"(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"
)

_PRIOR_API_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\s\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----"
    r"|" + _PRIOR_JSON_ESCAPE_BOUNDARY + r"(?:"
    r"(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,256}"
    r"|sk-or-v\d+-[A-Za-z0-9_-]{16,256}"
    r"|sk-(?:proj|svcacct|ant)-[A-Za-z0-9_-]{20,256}"
    r"|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{20,256}"
    r"|sk-[A-Za-z0-9]{20,256}"
    r"|gh[pousr]_[A-Za-z0-9]{36,256}"
    r"|github_pat_[A-Za-z0-9_]{20,256}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,256}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048}"
    r")(?:\b|$|(?=[\\\"\'\s,}\].)]))",
)

_PRIOR_BEARER_TOKEN_RE = re.compile(
    _PRIOR_JSON_ESCAPE_BOUNDARY
    + r"[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16,2048}"
    + r"(?:\b|$|(?=[\\\"\'\s,}\].)]))"
)


def _prior_is_card_like(candidate: str) -> bool:
    """Require 13-19 digits, plausible grouping and a valid Luhn checksum."""
    digits = "".join(char for char in candidate if char.isdecimal())
    if not 13 <= len(digits) <= 19:
        return False
    if " " in candidate or "-" in candidate:
        groups = candidate.strip().replace("-", " ").split()
        if not all(group.isdecimal() for group in groups):
            return False
        full_groups = all(4 <= len(group) <= 6 for group in groups)
        short_final_group = (
            all(len(group) == 4 for group in groups[:-1])
            and 1 <= len(groups[-1]) <= 4
        )
        if not (full_groups or short_final_group):
            return False
    return _earlier_luhn_ok(digits)


def _prior_card_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for match in _PRIOR_CREDIT_CARD_RE.finditer(text):
        candidate = match.group(0)
        if _prior_is_card_like(candidate):
            spans.append(match.span())
        elif re.fullmatch(r"\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}", candidate):
            if _prior_is_card_like(candidate[:19]):
                spans.append((match.start(), match.start() + 19))
    return spans


_PRIOR_SPAN_PASSES = (
    ("<API_KEY>", _pattern_spans(_PRIOR_API_KEY_RE)),
    ("Bearer <API_KEY>", _pattern_spans(_PRIOR_BEARER_TOKEN_RE)),
    ("<SSN>", _pattern_spans(_PRIOR_SSN_RE)),
    ("<CREDIT_CARD>", _prior_card_spans),
    ("<IP_ADDRESS>", _pattern_spans(_PRIOR_IP_RE)),
    ("<PHONE_NUMBER>", _pattern_spans(_PRIOR_PHONE_RE)),
)


def prior_redaction(text: str) -> tuple[str, set[int]]:
    """The prior oracle's output for *text* and the positions of *text* it replaced."""
    return _tracked_redaction(text, _PRIOR_QUICK_CHECK, _PRIOR_SPAN_PASSES)


# ===========================================================================
# Characters and the test card.
# ===========================================================================
NBSP = chr(0xA0)
NARROW_NBSP = chr(0x202F)
FULL_WIDTH_ONE = chr(0xFF11)
FULL_WIDTH_FOUR = chr(0xFF14)
ARABIC_INDIC_ONE = chr(0x661)
MATH_BOLD_ONE = chr(0x1D7CF)
BACKSLASH = chr(92)
CARD = "4111111111111111"

# Values in credential shapes, assembled from parts so the source holds no
# literal in a credential format. All are synthetic.
LEGACY_KEY = "sk" + "-" + "abcdefghijklmnopqrst"
CLOUD_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
CHAT_TOKEN = "xox" + "b-" + "abcdefghij"
CHAT_TOKEN_DIGITS = "xox" + "b-" + "1234567890"
ROUTER_KEY = "sk-or" + "-v1-" + "abcdefghijklmnop"
BEARER = "Bear" + "er " + "abcdefghijklmnop"
LONG_BODY_KEY = "sk" + "_live_" + "a" * 257


def _card_in_groups(separator: str, last: str = CARD[15]) -> str:
    """The test card in four groups of four, its last digit written as *last*."""
    return separator.join((CARD[:4], CARD[4:8], CARD[8:12], CARD[12:15] + last))


# ===========================================================================
# The fixture table: input, exact output of redact_pii_in_string, exact output
# of the earlier release's redaction, and why they differ when they do.
# ===========================================================================
FIXTURES = (
    (
        "email-then-ssn",
        "alice@example.com.123-45-6789",
        "<EMAIL_ADDRESS>.<SSN>",
        "<EMAIL_ADDRESS>.<SSN>",
        "",
    ),
    (
        "card-ending-in-full-width-digit",
        "card " + CARD[:15] + FULL_WIDTH_ONE + " today",
        "card <CREDIT_CARD> today",
        "card <CREDIT_CARD> today",
        "",
    ),
    (
        "grouped-card-ending-in-full-width-digit",
        "card " + _card_in_groups(" ", FULL_WIDTH_ONE) + " today",
        "card <CREDIT_CARD> today",
        "card <CREDIT_CARD> today",
        "",
    ),
    (
        "card-ending-in-arabic-indic-digit",
        "card " + CARD[:15] + ARABIC_INDIC_ONE + " today",
        "card <CREDIT_CARD> today",
        "card <CREDIT_CARD> today",
        "",
    ),
    (
        "card-with-math-bold-digit-inside",
        "card " + CARD[:7] + MATH_BOLD_ONE + CARD[8:] + " today",
        "card <CREDIT_CARD> today",
        "card <CREDIT_CARD> today",
        "",
    ),
    (
        "hyphen-grouped-card-ending-in-math-bold-digit",
        "card " + _card_in_groups("-", MATH_BOLD_ONE) + " today",
        "card <CREDIT_CARD> today",
        "card <CREDIT_CARD> today",
        "",
    ),
    (
        "card-starting-with-full-width-digit",
        "card " + FULL_WIDTH_FOUR + CARD[1:] + " today",
        "card <CREDIT_CARD> today",
        "card <CREDIT_CARD> today",
        "",
    ),
    (
        "card-with-full-width-digit-inside",
        "card " + CARD[:7] + FULL_WIDTH_ONE + CARD[8:] + " today",
        "card <CREDIT_CARD> today",
        "card <CREDIT_CARD> today",
        "",
    ),
    (
        "tab-grouped-card",
        "card " + _card_in_groups("\t") + " today",
        "card <CREDIT_CARD> today",
        "card " + _card_in_groups("\t") + " today",
        "Card groups joined by a tab are one card; the earlier release joins groups"
        " only by a space or a hyphen.",
    ),
    (
        "no-break-space-grouped-card",
        "card " + _card_in_groups(NBSP) + " today",
        "card <CREDIT_CARD> today",
        "card " + _card_in_groups(NBSP) + " today",
        "Card groups joined by a no-break space are one card; the earlier release"
        " joins groups only by a space or a hyphen.",
    ),
    (
        "card-after-json-escape",
        "note" + BACKSLASH + "n" + CARD,
        "note" + BACKSLASH + "n<CREDIT_CARD>",
        "note" + BACKSLASH + "n" + CARD,
        "A card can start right after a JSON escape; the earlier release starts a"
        " card only at a word boundary, and the escape letter touches the digits.",
    ),
    (
        "card-and-phone-joined-by-a-space",
        CARD + " 212-555-0199",
        "<CREDIT_CARD>",
        "<CREDIT_CARD> <PHONE_NUMBER>",
        "The card's whole joined digit run becomes one card token, phone included;"
        " the earlier release replaces the card and the phone separately.",
    ),
    (
        "card-and-phone-separated-by-a-comma",
        CARD + ", 212-555-0199",
        "<CREDIT_CARD>, <PHONE_NUMBER>",
        "<CREDIT_CARD>, <PHONE_NUMBER>",
        "",
    ),
    (
        "ssn",
        "ssn 123-45-6789",
        "ssn <SSN>",
        "ssn <SSN>",
        "",
    ),
    (
        "ipv4",
        "host 192.168.1.1",
        "host <IP_ADDRESS>",
        "host <IP_ADDRESS>",
        "",
    ),
    (
        "email-with-digits",
        "mail user42@example.com",
        "mail <EMAIL_ADDRESS>",
        "mail <EMAIL_ADDRESS>",
        "",
    ),
    (
        "email-with-card-digits-as-local-part",
        CARD + "@example.com",
        "<EMAIL_ADDRESS>",
        "<EMAIL_ADDRESS>",
        "",
    ),
    (
        "plain-sentence",
        "The meeting moved to Tuesday.",
        "The meeting moved to Tuesday.",
        "The meeting moved to Tuesday.",
        "",
    ),
)


@pytest.mark.parametrize(
    "text,head_expected,earlier_expected,reason",
    [row[1:] for row in FIXTURES],
    ids=[row[0] for row in FIXTURES],
)
def test_fixture_outputs(text, head_expected, earlier_expected, reason):
    assert redact_pii_in_string(text) == head_expected, ascii(text)
    assert earlier_redact_pii_in_string(text) == earlier_expected, ascii(text)
    assert earlier_redaction(text)[0] == earlier_expected, ascii(text)
    # A reason is given exactly when the two outputs differ.
    assert bool(reason) == (head_expected != earlier_expected)


# ===========================================================================
# The prior table: input, exact output of redact_pii_in_string, exact output of
# the prior oracle, and why they differ when they do. Rows whose two outputs are
# equal pin inputs where the current scan hides at least what the prior scan
# hides.
# ===========================================================================
PRIOR_FIXTURES = (
    (
        "address-whose-top-level-domain-starts-a-cloud-key",
        "user@example." + CLOUD_KEY,
        "<EMAIL_ADDRESS>",
        "<EMAIL_ADDRESS>",
        "",
    ),
    (
        "address-whose-top-level-domain-starts-a-chat-token",
        "user@example." + CHAT_TOKEN_DIGITS,
        "<EMAIL_ADDRESS>-<PHONE_NUMBER>",
        "<EMAIL_ADDRESS>-<PHONE_NUMBER>",
        "",
    ),
    (
        "chat-token-body-running-into-an-ssn",
        CHAT_TOKEN + "-123 45 6789",
        "<API_KEY> 45 6789",
        "<API_KEY> 45 6789",
        "",
    ),
    (
        "bearer-token-running-into-a-phone",
        BEARER + "-555 123 4567",
        "Bearer <API_KEY> 123 4567",
        "Bearer <API_KEY> 123 4567",
        "",
    ),
    (
        "router-key-running-into-an-ipv4-address",
        ROUTER_KEY + "-10.0.0.1",
        "<API_KEY>.0.0.1",
        "<API_KEY>.0.0.1",
        "",
    ),
    (
        "key-body-over-the-length-bound",
        "key " + LONG_BODY_KEY,
        "key " + LONG_BODY_KEY,
        "key " + LONG_BODY_KEY,
        "",
    ),
    (
        "spaced-ssn-before-an-at-sign-and-a-key",
        "ssn 123 45 6789@" + LEGACY_KEY,
        "ssn <SSN>@<API_KEY>",
        "ssn <SSN>@<API_KEY>",
        "",
    ),
    (
        "spaced-phone-before-an-at-sign-and-a-key",
        "call 555 123 4567@" + LEGACY_KEY,
        "call <PHONE_NUMBER>@<API_KEY>",
        "call <PHONE_NUMBER>@<API_KEY>",
        "",
    ),
    (
        "address-ending-in-a-key-then-another-address",
        "a@b." + LEGACY_KEY + "@d.com",
        "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
        "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
        "",
    ),
    (
        "address-ending-in-a-chat-token-then-another-address",
        "a@b." + CHAT_TOKEN + "@d.com",
        "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
        "<EMAIL_ADDRESS><EMAIL_ADDRESS>",
        "",
    ),
    (
        "chat-token-after-an-at-sign-then-an-address",
        "a@" + CHAT_TOKEN + "@d.com",
        "a@<EMAIL_ADDRESS>",
        "a@<EMAIL_ADDRESS>",
        "",
    ),
    (
        "card-token-text-between-two-addresses",
        "a@b.com<CREDIT_CARD>x.co@d.com",
        "<EMAIL_ADDRESS><CREDIT_CARD><EMAIL_ADDRESS>",
        "<EMAIL_ADDRESS><CREDIT_CARD><EMAIL_ADDRESS>",
        "",
    ),
    (
        "phone-after-dotted-numbers-glued-to-a-word",
        "INV123.456.1800 555 0199",
        "INV123.456.<PHONE_NUMBER>",
        "INV123.456.<PHONE_NUMBER>",
        "",
    ),
    (
        "card-followed-by-more-groups",
        "pay 4111 1111 1111 1111 1111 1111 now",
        "pay <CREDIT_CARD> now",
        "pay <CREDIT_CARD> 1111 1111 now",
        "The card token covers the whole digit run that holds the card; the prior"
        " card rule replaced only the card and left the trailing groups.",
    ),
    (
        "card-after-a-short-number",
        "pay 12 4111 1111 1111 1111 now",
        "pay <CREDIT_CARD> now",
        "pay 12 4111 1111 1111 1111 now",
        "A rejected candidate is followed by its next digit-group start; the prior"
        " card rule moved past the short number and the card together.",
    ),
    (
        "card-and-phone-joined-by-a-space",
        CARD + " 212-555-0199",
        "<CREDIT_CARD>",
        "<CREDIT_CARD> <PHONE_NUMBER>",
        "The card's whole joined digit run becomes one card token, phone included.",
    ),
    (
        "tab-grouped-card",
        "card " + _card_in_groups("\t") + " today",
        "card <CREDIT_CARD> today",
        "card " + _card_in_groups("\t") + " today",
        "Card groups joined by a tab are one card; the prior card rule joins groups"
        " only by a space or a hyphen.",
    ),
)


@pytest.mark.parametrize(
    "text,now_expected,prior_expected,reason",
    [row[1:] for row in PRIOR_FIXTURES],
    ids=[row[0] for row in PRIOR_FIXTURES],
)
def test_prior_fixture_outputs(text, now_expected, prior_expected, reason):
    assert redact_pii_in_string(text) == now_expected, ascii(text)
    prior_output, prior_replaced = prior_redaction(text)
    assert prior_output == prior_expected, ascii(text)
    # A reason is given exactly when the two outputs differ.
    assert bool(reason) == (now_expected != prior_expected)
    # Nothing the prior redaction replaced is readable in the output.
    kept = [
        piece
        for piece in _replaced_pieces(text, prior_replaced)
        if _occurrences(now_expected, piece) > _occurrences(prior_expected, piece)
    ]
    assert not kept, ascii(kept)


# ===========================================================================
# The seeded corpus.
# ===========================================================================
ASCII_DIGITS = "0123456789"
ASCII_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
# The zero of each script: ASCII, Arabic-Indic, extended Arabic-Indic,
# Devanagari, full-width and mathematical bold digits.
DIGIT_ZEROS = (0x30, 0x660, 0x6F0, 0x966, 0xFF10, 0x1D7CE)
CARD_SEPARATORS = (" ", "-", "\t", NBSP, NARROW_NBSP, " - ", "  ")
JOINERS = (" ", " | ", ", ", "\n", ".", "-", "\t", NBSP, "", "_", "x", "(", ") ", ": ", " - ", "é")
CORPUS_SIZE = 3000


def _in_scripts(rng: random.Random, digits: str) -> list[str]:
    """The ASCII *digits*, with none, one, some or all written in other scripts."""
    others = DIGIT_ZEROS[1:]
    chars = list(digits)
    mode = rng.randrange(6)
    if mode == 1:
        zero = rng.choice(others)
        chars = [chr(zero + int(digit)) for digit in digits]
    elif mode == 2:
        chars[-1] = chr(rng.choice(others) + int(digits[-1]))
    elif mode == 3:
        chars[0] = chr(rng.choice(others) + int(digits[0]))
    elif mode == 4:
        index = rng.randrange(len(digits))
        chars[index] = chr(rng.choice(others) + int(digits[index]))
    elif mode == 5:
        chars = [chr(rng.choice(DIGIT_ZEROS) + int(digit)) for digit in digits]
    return chars


def _digits(rng: random.Random, count: int) -> str:
    return "".join(rng.choice(ASCII_DIGITS) for _ in range(count))


def _luhn_digits(rng: random.Random, length: int) -> str:
    body = rng.choice("3456") + _digits(rng, length - 2)
    return next(body + check for check in ASCII_DIGITS if _earlier_luhn_ok(body + check))


def _group_sizes(rng: random.Random, length: int) -> list[int]:
    shape = rng.randrange(4)
    if shape == 0:
        return [length]
    if shape == 1:
        return [4] * (length // 4) + ([length % 4] if length % 4 else [])
    if shape == 2:
        return {14: [4, 6, 4], 15: [4, 6, 5]}.get(length, [4, 4, 4, length - 12])
    sizes: list[int] = []
    while sum(sizes) < length:
        sizes.append(min(rng.randint(1, 6), length - sum(sizes)))
    return sizes


def _joined(rng: random.Random, chars: list[str], sizes: list[int], separators) -> str:
    groups = []
    at = 0
    for size in sizes:
        groups.append("".join(chars[at:at + size]))
        at += size
    separator = rng.choice(separators)
    same = rng.random() < 0.7
    text = groups[0]
    for group in groups[1:]:
        text += (separator if same else rng.choice(separators)) + group
    return text


def _card(rng: random.Random) -> str:
    digits = _luhn_digits(rng, rng.randint(13, 19))
    return _joined(rng, _in_scripts(rng, digits), _group_sizes(rng, len(digits)), CARD_SEPARATORS)


def _ssn(rng: random.Random) -> str:
    return _joined(rng, _in_scripts(rng, _digits(rng, 9)), [3, 2, 4], ("-", ".", " ", NBSP, "\t"))


def _phone(rng: random.Random) -> str:
    chars = _in_scripts(rng, _digits(rng, 10))
    area, exchange, line = "".join(chars[:3]), "".join(chars[3:6]), "".join(chars[6:])
    return rng.choice((
        area + "-" + exchange + "-" + line,
        "(" + area + ") " + exchange + "-" + line,
        "+1 " + area + " " + exchange + " " + line,
        area + "." + exchange + "." + line,
        "1" + area + exchange + line,
        area + exchange + line,
    ))


def _ip(rng: random.Random) -> str:
    return ".".join("".join(_in_scripts(rng, str(rng.randrange(256)))) for _ in range(4))


def _email(rng: random.Random) -> str:
    local = rng.choice(
        ("alice", "j.doe", "user_1", "a+tag", "x", "-a", "user" + _luhn_digits(rng, 16), _card(rng))
    )
    domain = rng.choice(
        ("example.com", "mail.example.org", "x.co", _luhn_digits(rng, 16) + ".example.com")
    )
    return local + "@" + domain


def _api_key(rng: random.Random) -> str:
    # Assembled from parts at runtime, so the source holds no literal in a key format.
    body = "".join(rng.choice(ASCII_LETTERS + ASCII_DIGITS) for _ in range(rng.randint(20, 28)))
    if rng.random() < 0.4:
        body = body[:-6] + _digits(rng, 6)
    separator = rng.choice("-_")
    return separator.join((rng.choice(("sk", "pk")), rng.choice(("live", "test", "prod")), body))


def _short(rng: random.Random) -> str:
    return rng.choice(("2", "12", "7.5", "2026-11-30", "10:15", "pay", "card:", "ref", "id_", "note", "é"))


ITEM_MAKERS = (_card, _card, _card, _ssn, _phone, _ip, _email, _api_key, _short)


def _corpus_text(rng: random.Random) -> str:
    text = ""
    for index in range(rng.randint(1, 4)):
        item = rng.choice(ITEM_MAKERS)(rng)
        if rng.random() < 0.15:
            # A JSON escape in serialized text: a backslash and n, t or r.
            item = BACKSLASH + rng.choice("ntr") + item
        text += (rng.choice(JOINERS) if index else "") + item
    if rng.random() < 0.5:
        text = rng.choice(("pay ", "see ", "ref ", "")) + text + rng.choice((" now", ".", "", " x"))
    if rng.random() < 0.2:
        text = json.dumps({"c": text}, ensure_ascii=False)
    return text


@lru_cache(maxsize=None)
def corpus() -> tuple[str, ...]:
    rng = random.Random(20261211)
    return tuple(_corpus_text(rng) for _ in range(CORPUS_SIZE))


def _replaced_pieces(text: str, replaced: set[int]) -> list[str]:
    """Each maximal run of consecutive positions of *text* in *replaced*, as text."""
    pieces = []
    start = None
    for index in range(len(text) + 1):
        if index < len(text) and index in replaced:
            if start is None:
                start = index
        elif start is not None:
            pieces.append(text[start:index])
            start = None
    return pieces


def _long_numeric(piece: str) -> bool:
    """At least six characters long, with at least four decimal digits of any script."""
    return len(piece) >= 6 and sum(1 for char in piece if char.isdecimal()) >= 4


def _occurrences(text: str, piece: str) -> int:
    """Non-overlapping occurrences of *piece* in *text*, scanning left to right."""
    return text.count(piece)


def test_redaction_keeps_no_long_numeric_piece_that_the_oracles_redact():
    # A piece can also stand elsewhere in the input where neither scan replaces
    # it, so only a count above an oracle's own output count is a kept piece. A
    # piece the earlier release replaced may stay only where the prior redaction
    # keeps it too.
    failures = []
    for text in corpus():
        earlier_output, earlier_replaced = earlier_redaction(text)
        prior_output, prior_replaced = prior_redaction(text)
        output = redact_pii_in_string(text)
        kept = [
            piece
            for piece in _replaced_pieces(text, prior_replaced)
            if _long_numeric(piece)
            and _occurrences(output, piece) > _occurrences(prior_output, piece)
        ] + [
            piece
            for piece in _replaced_pieces(text, earlier_replaced)
            if _long_numeric(piece)
            and _occurrences(output, piece)
            > max(_occurrences(earlier_output, piece), _occurrences(prior_output, piece))
        ]
        if kept:
            failures.append((text, kept, output))
    report = "\n".join(
        f"input    {ascii(text)}\n  kept     {ascii(kept)}\n  redacted {ascii(output)}"
        for text, kept, output in failures[:10]
    )
    assert not failures, f"{len(failures)} inputs keep a piece an oracle redacts:\n{report}"


# ===========================================================================
# More exact cases.
# ===========================================================================
@pytest.mark.parametrize("zero", DIGIT_ZEROS[1:], ids=hex)
@pytest.mark.parametrize(
    "separator", ("", " ", "-", "\t", NBSP), ids=("none", "space", "hyphen", "tab", "no-break-space")
)
def test_a_card_run_is_never_split_between_digit_scripts(zero, separator):
    # One digit of the card, at each position in turn, in another script.
    for position in range(len(CARD)):
        digits = list(CARD)
        digits[position] = chr(zero + int(CARD[position]))
        if separator:
            groups = ["".join(digits[at:at + 4]) for at in range(0, len(CARD), 4)]
        else:
            groups = ["".join(digits)]
        text = "card " + separator.join(groups) + " today"
        assert redact_pii_in_string(text) == "card <CREDIT_CARD> today", (position, ascii(text))


def test_baseline_card_rule_redacts_cards_and_skips_card_tokens():
    redact = pii_redaction._redact_baseline_card_candidates
    assert redact("<CREDIT_CARD>") == "<CREDIT_CARD>"
    assert redact("<CREDIT_CARD> 4111111111111111") == "<CREDIT_CARD> <CREDIT_CARD>"
    assert redact("card 411111111111111" + FULL_WIDTH_ONE + " today") == "card <CREDIT_CARD> today"
    # A 16-digit card followed by a separate short number keeps the number.
    assert redact("4111 1111 1111 1111 1") == "<CREDIT_CARD> 1"
    assert redact("request 4111111111111112 failed") == "request 4111111111111112 failed"
    # A card after a JSON escape, as the prior card rule redacts it.
    assert redact("note" + BACKSLASH + "n" + CARD) == "note" + BACKSLASH + "n<CREDIT_CARD>"


def test_baseline_card_rule_runs_in_the_string_scan(monkeypatch):
    # With the run pass left out, the baseline card rule alone still redacts.
    monkeypatch.setattr(pii_redaction, "_redact_credit_cards", lambda text: text)
    assert redact_pii_in_string("card 4111111111111111 today") == "card <CREDIT_CARD> today"
    assert redact_pii_in_string("pay 5555-5555-5555-4444 now") == "pay <CREDIT_CARD> now"


def test_card_checks_on_a_long_run_of_one_digit_groups_stay_bounded(monkeypatch):
    """Half a million one-digit groups joined by spaces: count the card checks.

    A candidate whose first group is shorter than 4 digits cannot pass
    _is_card_like's grouping rule (all 4-6 digit groups, or 4-digit groups with
    a 1-4 digit final group), so _card_length skips it without calling
    _is_card_like at all. The count is of calls only; no time is measured.
    """
    groups = 500_000
    text = "1 " * groups
    calls = 0
    card_like = pii_redaction._is_card_like

    def counting(candidate: str) -> bool:
        nonlocal calls
        calls += 1
        return card_like(candidate)

    monkeypatch.setattr(pii_redaction, "_is_card_like", counting)
    redacted = redact_pii_in_string(text)

    assert calls == 0
    # No group run holds a card, a phone, an SSN or an IPv4 address.
    assert redacted == text


def test_card_checks_on_a_long_run_of_four_digit_groups_stay_bounded(monkeypatch):
    """Four-digit non-card groups only check valid 13-19 digit prefixes (at most 1 per start)."""
    groups = 10_000
    text = "1234 " * groups
    calls = 0
    card_like = pii_redaction._is_card_like

    def counting(candidate: str) -> bool:
        nonlocal calls
        calls += 1
        return card_like(candidate)

    monkeypatch.setattr(pii_redaction, "_is_card_like", counting)
    redacted = redact_pii_in_string(text)

    assert calls <= groups
    assert redacted == text
