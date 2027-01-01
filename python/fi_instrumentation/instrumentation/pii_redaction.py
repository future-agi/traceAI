"""
PII Redaction — lightweight scanning for common PII patterns.

Replaces detected PII with <ENTITY_TYPE> tokens (e.g., <EMAIL_ADDRESS>).
Zero external dependencies — uses only stdlib `re`.
"""

import json
import re
from typing import Any, Callable, Optional, Tuple

from fi_instrumentation.instrumentation._configured_keys import replace_configured_keys

# ---------------------------------------------------------------------------
# Quick-check: a single regex that matches if the string *might* contain PII.
# If it doesn't match and there is no @, skip all PII passes entirely.
# ---------------------------------------------------------------------------
_SECRET_QUICK_CHECK = re.compile(
    r"(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]"  # Stripe / OpenAI / Anthropic key prefix
    r"|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}"  # Prefixed sk-* keys (OpenRouter sk-or-v1-*, etc.)
    r"|sk-[A-Za-z0-9]{20}"  # OpenAI legacy key
    r"|gh[pousr]_[A-Za-z0-9]{20}"  # GitHub classic token
    r"|github_pat_[A-Za-z0-9_]{20}"  # GitHub fine-grained PAT
    r"|xox[abprs]-[A-Za-z0-9-]{10}"  # Slack token
    r"|AIza[0-9A-Za-z_-]{35}"  # Google API key
    r"|(?:gsk_|xai-|r8_|tgp_v1_|pa-|hf_|fw_|csk-|pplx-)[A-Za-z0-9_-]{22}"  # Model provider keys
    r"|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}"  # Opaque Bearer token
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"  # AWS access key
    r"|eyJ[A-Za-z0-9_-]{10,4096}\."  # JWT (bounded to prevent ReDoS)
    r"|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----"  # PEM private key (bounded)
)

_QUICK_CHECK = re.compile(
    # Without the edges of the rules below, so no text is skipped that one of them would change.
    r"\d{3}[\-\.\s]?\d{2}[\-\.\s]?\d{4}"  # SSN-like (including after JSON \n/\t/\r)
    r"|(?:\d[ \-]*?){13}"  # credit-card-like
    r"|\d{1,3}\.\d{1,3}\.\d{1,3}\.\d"  # IPv4
    r"|(?:sk|pk)[-_](?:live|test|prod|proj|ant|svcacct)[-_]"  # Stripe / OpenAI / Anthropic key prefix
    r"|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{16}"  # Prefixed sk-* keys (OpenRouter sk-or-v1-*, etc.)
    r"|sk-[A-Za-z0-9]{20}"  # OpenAI legacy key
    r"|gh[pousr]_[A-Za-z0-9]{20}"  # GitHub classic token
    r"|github_pat_[A-Za-z0-9_]{20}"  # GitHub fine-grained PAT
    r"|xox[abprs]-[A-Za-z0-9-]{10}"  # Slack token
    r"|AIza[0-9A-Za-z_-]{35}"  # Google API key
    r"|(?:gsk_|xai-|r8_|tgp_v1_|pa-|hf_|fw_|csk-|pplx-)[A-Za-z0-9_-]{22}"  # Model provider keys
    r"|[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16}"  # Opaque Bearer token
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"  # AWS access key
    r"|eyJ[A-Za-z0-9_-]{10,4096}\."  # JWT (bounded to prevent ReDoS)
    r"|-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----"  # PEM private key (bounded)
    r"|\(?\+?\d{1,4}\)?[\s\-\.]?\(?\d"  # phone-like
)

# ---------------------------------------------------------------------------
# Email uses a forward scan instead of unbounded local-part regex retries.
# These are the exact ASCII classes of the former email expression.
# ---------------------------------------------------------------------------
_EMAIL_LETTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_EMAIL_DOMAIN_CHARS = _EMAIL_LETTERS | frozenset("0123456789.-")
_EMAIL_LOCAL_CHARS = _EMAIL_DOMAIN_CHARS | frozenset("_%+")


def _is_word_character(char: str) -> bool:
    # An address is ASCII, so a letter of another script beside it is not a part of it, as in TypeScript.
    return char == "_" or (char.isascii() and char.isalnum())


def _email_match_end(text: str, domain_start: int) -> Optional[int]:
    """Find the greedy domain/TLD end in one contiguous domain-character run."""
    match_end = None
    after_dot = False
    tld_length = 0
    index = domain_start
    while index < len(text):
        char = text[index]
        if char not in _EMAIL_DOMAIN_CHARS:
            break
        if char == ".":
            # The domain prefix before the separating dot must be nonempty.
            after_dot = index > domain_start
            tld_length = 0
        elif after_dot and char in _EMAIL_LETTERS:
            tld_length += 1
            end = index + 1
            if tld_length >= 2 and (
                end == len(text) or not _is_word_character(text[end])
            ):
                # A later valid dot wins, just as the greedy domain prefix did.
                match_end = end
        else:
            after_dot = False
            tld_length = 0
        index += 1
    return match_end


def _redact_email_addresses(text: str) -> str:
    """Preserve the old email expression's matches with O(len(text)) work.

    The outer cursor never retreats. Each local run retains only its earliest
    word-boundary start. Domain lookaheads for different @ characters cannot
    overlap: @ itself is not a domain character. Thus even failed matches and
    multiple @ characters cause only a constant number of reads per character.
    Unmatched output slices are disjoint; no candidate or input is truncated.
    """
    parts: list[str] = []
    local_start: Optional[int] = None
    copied_until = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char in _EMAIL_LOCAL_CHARS:
            if local_start is None:
                previous = text[index - 1] if index else " "
                is_word = _is_word_character(char)
                # A letter of another script is an edge on both sides: é.ann@ and éann@.
                if _is_word_character(previous) != is_word or (not is_word and previous.isalnum()):
                    local_start = index
            index += 1
            continue
        if char == "@" and local_start is not None:
            end = _email_match_end(text, index + 1)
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


# ---------------------------------------------------------------------------
# Remaining PII patterns — order matters (more specific first).
# ---------------------------------------------------------------------------
_JSON_ESCAPE_BOUNDARY = r"(?:(?<!\w)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))"

# The edges of a number: no ASCII letter, digit or underscore beside it. A letter of another script is an edge. Behind a
# number it may also be written as an escape of JSON (\u00e9); such an escape directly before a number is still read as a
# part of it. \d also reads the digits of other scripts; a run of those is never split.
_NUMBER_START = (
    r"(?:(?<![A-Za-z0-9_])(?:(?![^\x00-\x7f])|(?<!\d))(?!(?<=%)(?:20|09|0[AaDd]))"
    r"|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))"
)
_NUMBER_END = r"(?![A-Za-z0-9_])(?:(?<=[0-9])|(?!\d))"

_SSN_RE = re.compile(
    _NUMBER_START + r"\d{3}[\-\.\s]\d{2}[\-\.\s]\d{4}" + _NUMBER_END
)

# This regex identifies candidates, not confirmed cards: the candidates of the
# baseline card rule (see _redact_baseline_card_candidates). The card step runs
# in its ordered place, after SSN and before IP/phone redaction.
_CREDIT_CARD_RE = re.compile(
    # Prefer a complete 17-19 digit card over its first four groups. The
    # generic candidate otherwise stops at the edge after digit 16.
    _NUMBER_START + r"\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}" + _NUMBER_END
    + r"|" + _NUMBER_START + r"(?:\d[ \-]*?){13,19}" + _NUMBER_END
)

# Do not match the last ten/eleven digits of a longer identifier. A negative
# word lookbehind also keeps the full leading '+'/'(' in a telephone match;
# placing a word boundary before those non-word characters would leave them.
# A JSON escape before the number (backslash followed by n, t or r) also starts a
# match, so a phone after a newline in serialized metadata or messages is found.
_PHONE_RE = re.compile(
    _NUMBER_START
    + r"(?:\+[1-9](?:(?:[ \t\-.]\(?|\)[ \t\-.]?|\()?\d){7,14}"
    + r"|(?:\+?1[\s\-\.]?)?\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4})" + _NUMBER_END
)

_IP_RE = re.compile(
    _NUMBER_START + r"(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)" + _NUMBER_END
)

# Model provider keys: Groq, xAI, Replicate, Together, Voyage, Hugging Face, Fireworks,
# Cerebras and Perplexity. The prefixes are short and also start ordinary names, links and
# file paths, so each key needs its full length, no further key character after it, and a
# mix of characters that words do not have. TypeScript keeps the same rules in piiRedaction.ts.
_KEY_CHAR = r"[A-Za-z0-9_-]"
_MIXED_KEY = (
    r"(?=" + _KEY_CHAR + r"{0,79}[A-Z])(?=" + _KEY_CHAR + r"{0,79}[a-z])"
    r"(?=" + _KEY_CHAR + r"{0,77}[A-Za-z][0-9][A-Za-z])"
)
_MODEL_PROVIDER_KEY = (
    r"(?:gsk_" + _MIXED_KEY + r"[A-Za-z0-9]{52}"
    r"|xai-" + _MIXED_KEY + _KEY_CHAR + r"{80}"
    r"|r8_" + _MIXED_KEY + _KEY_CHAR + r"{37}"
    r"|tgp_v1_" + _MIXED_KEY + _KEY_CHAR + r"{43}"
    # The "pa" of a link such as lancaster-pa-... is never the start of a key.
    r"|(?<![/.\-])pa-" + _MIXED_KEY + _KEY_CHAR + r"{43}"
    # AutoModelForSequenceClassification also has 34 letters; a key has neighbouring capitals.
    r"|hf_(?=[A-Za-z0-9]{0,32}[A-Z]{2})(?=[A-Za-z0-9]{0,33}[a-z])[A-Za-z0-9]{34}"
    r"|fw_(?=[A-Za-z]{0,23}[0-9])(?=[A-Z0-9]{0,23}[a-z])"
    r"(?=[A-Za-z0-9]{0,22}(?:[A-Z]{2}|[0-9][a-z]))(?=[a-z0-9]{0,23}[A-Z])(?:[A-Za-z0-9]{24}|[A-Za-z0-9]{22})"
    r"|(?:csk-|pplx-)(?=[A-Z0-9]{0,59}[a-z])(?=[A-Za-z]{0,59}[0-9])[A-Za-z0-9]{48,60}"
    r")(?!" + _KEY_CHAR + r")"
)

_API_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----[\s\S]{0,4096}?-----END [A-Z ]{0,32}PRIVATE KEY-----"
    r"|" + _JSON_ESCAPE_BOUNDARY + r"(?:"
    r"(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,256}"
    r"|sk-or-v\d+-[A-Za-z0-9_-]{16,256}"
    r"|sk-(?:proj|svcacct|ant)-[A-Za-z0-9_-]{20,256}"
    r"|sk-[A-Za-z0-9_-]{2,16}-[A-Za-z0-9_-]{20,256}"
    r"|sk-[A-Za-z0-9]{20,256}"
    r"|gh[pousr]_[A-Za-z0-9]{36,256}"
    r"|github_pat_[A-Za-z0-9_]{20,256}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,256}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|" + _MODEL_PROVIDER_KEY +
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|eyJ[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048}\.[A-Za-z0-9_-]{10,2048}"
    # A key is ASCII, so it also ends before a letter of any other script, where there is no \b.
    r")(?:\b|$|(?=[^\x00-\x7f])|(?=[\\\"\'\s,}\].)]))",
)

_BEARER_TOKEN_RE = re.compile(
    _JSON_ESCAPE_BOUNDARY
    + r"[Bb][Ee][Aa][Rr][Ee][Rr][ \t]+[A-Za-z0-9._~+/=-]{16,2048}"
    + r"(?:\b|$|(?=[^\x00-\x7f])|(?=[\\\"\'\s,}\].)]))"
)

# After email: credentials/API keys run BEFORE SSN/credit-card/IP/phone so
# multi-segment tokens with long numeric runs (e.g. Slack xoxb-...) are
# redacted cleanly as <API_KEY> rather than partially matched as cards/phones.
_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_API_KEY_RE, "<API_KEY>"),
    (_SSN_RE, "<SSN>"),
    (_CREDIT_CARD_RE, "<CREDIT_CARD>"),
    (_IP_RE, "<IP_ADDRESS>"),
    (_PHONE_RE, "<PHONE_NUMBER>"),
]


def _luhn_ok(digits: str) -> bool:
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


# ---------------------------------------------------------------------------
# The card step: the run pass (_redact_credit_cards), then the baseline card
# rule (_redact_baseline_card_candidates) over the text the run pass leaves.
#
# Card digit groups are joined by a hyphen, a tab or a space: the ASCII space or
# one of the Unicode space separators (category Zs: no-break, figure, narrow
# no-break, ideographic and the other typographic spaces). A line break ends a
# digit run. TypeScript keeps the same code points in piiRedaction.ts.
# ---------------------------------------------------------------------------
_CARD_SPACE_CODE_POINTS = (
    0x0009, 0x0020, 0x00A0, 0x1680, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000
)
_CARD_SEPARATOR = "[" + "".join(map(chr, _CARD_SPACE_CODE_POINTS)) + r"\-]"
_CARD_SEPARATOR_RUN_RE = re.compile(_CARD_SEPARATOR + "+")

# The run pass replaces each card run with this token.
_CARD_TOKEN = "<CREDIT_CARD>"

# A card number starts and ends at the edge of a digit group that is not part
# of a longer ASCII identifier: never right after or right before an ASCII
# letter or underscore, and never right after or right before another decimal
# digit, ASCII or not. A run of decimal digits is therefore never split between
# an ASCII and a non-ASCII digit: the card check always reads the whole run. A
# JSON escape (a backslash and n, t or r in serialized text) before the digits
# also starts a card. TypeScript keeps the same edges in piiRedaction.ts.
_CARD_START = r"(?:(?<![A-Za-z0-9_])(?<!\d)(?!(?<=%)(?:20|09|0[AaDd]))|(?<=\\[ntr])|(?<=%20)|(?<=%09)|(?<=%0[AaDd]))"
_CARD_END = r"(?![A-Za-z0-9_])(?!\d)"

# Card candidates of the run pass, not confirmed cards.
_CARD_CANDIDATE_RE = re.compile(
    _CARD_START + r"(?:"
    # Prefer a complete 17-19 digit card over its first four groups.
    r"\d{4}(?:" + _CARD_SEPARATOR + r"\d{4}){3}" + _CARD_SEPARATOR + r"\d{1,3}" + _CARD_END
    + r"|(?:\d" + _CARD_SEPARATOR + r"*?){13,19}" + _CARD_END
    + r")"
)

# A telephone number, from its optional '+1' and '(' to its last digit, with no
# left edge: the run pass uses it to tell whether a '(' or '+' right before a
# card token starts a telephone number (see _card_token_start). TypeScript keeps
# the same rule.
_PHONE_SHAPE_RE = re.compile(
    r"(?:\+?1[\s\-\.]?)?\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4}" + _NUMBER_END
)


def _is_card_like(candidate: str) -> bool:
    """Require 13-19 digits, plausible grouping and a valid Luhn checksum.

    Contiguous numbers, groups of 4-6 digits (Amex 4-6-5, Diners 4-6-4),
    and four-digit groups with a short final group are supported. UUID
    components and incidental numeric runs are not cards solely by length.
    Groups are joined by any card group separator.
    """
    digits = "".join(char for char in candidate if char.isdecimal())
    if not 13 <= len(digits) <= 19:
        return False
    groups = [group for group in _CARD_SEPARATOR_RUN_RE.split(candidate) if group]
    if len(groups) > 1:
        if not all(group.isdecimal() for group in groups):
            return False
        full_groups = all(4 <= len(group) <= 6 for group in groups)
        short_final_group = (
            all(len(group) == 4 for group in groups[:-1])
            and 1 <= len(groups[-1]) <= 4
        )
        if not (full_groups or short_final_group):
            return False
    return _luhn_ok(digits)


_CARD_GROUP_SEPARATOR_RE = re.compile(_CARD_SEPARATOR + r"+(?=\d)")

# A maximal run of decimal digit groups joined by card group separators, with
# the same edges as a card.
_DIGIT_RUN_RE = re.compile(
    _CARD_START + r"\d+(?:" + _CARD_SEPARATOR + r"+\d+)*" + _CARD_END
)

# The characters the IPv4 and phone passes after the card step can read between
# the digits of one number: whitespace (every character that either Python's or
# JavaScript's \s matches), a dot, a hyphen and brackets. A plus sign can only
# start a number. TypeScript keeps the same code points in piiRedaction.ts.
_NUMBER_SPACE_CODE_POINTS = (
    *range(0x0009, 0x000E), *range(0x001C, 0x0021), 0x0085, 0x00A0, 0x1680,
    *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF,
)
_NUMBER_JOINERS = frozenset(map(chr, _NUMBER_SPACE_CODE_POINTS)) | frozenset(".-()")
_NUMBER_PUNCTUATION = _NUMBER_JOINERS | frozenset("+")


def _number_char(char: str) -> bool:
    """Whether a later pass can read *char* as part of a number."""
    return char.isdecimal() or char in _NUMBER_PUNCTUATION


def _joined_before(text: str, floor: int, index: int) -> bool:
    """Whether a digit before *index* can share a number with the digit at it.

    That is a digit one or two characters back, from *floor* on, with only
    number joiners between. The run's own groups never qualify, so such a digit
    is outside the run: it sits across a dot, bracket or line break, or it is
    in a group the run's edge rule left out (one glued to an ASCII letter or
    underscore).
    """
    for _ in range(2):
        if index - 1 < floor or text[index - 1] not in _NUMBER_JOINERS:
            return False
        index -= 1
        if index - 1 >= floor and text[index - 1].isdecimal():
            return True
    return False


def _joined_after(text: str, index: int) -> bool:
    """Whether a digit at or after *index* can share a number with the digit before it."""
    for _ in range(2):
        if index >= len(text) or text[index] not in _NUMBER_JOINERS:
            return False
        index += 1
        if index < len(text) and text[index].isdecimal():
            return True
    return False


def _card_token_start(text: str, floor: int, run_start: int) -> int:
    """Where the card token of a run starts; *floor* is where the previous token ends.

    When a number joined to the run's first group by a dot, a bracket, a line
    break or a group separator may come before it (an IPv4 address or phone
    such as 212.555.0199 next to the card), a later pass could read that
    number across the run's edge. The token then also covers every number
    character before the run, from its first digit on, so no digit of either
    stays readable. Credentials and SSNs are replaced before the card step, so
    their tokens are never number characters.

    Last, a '(' or '+' right before the token's first digit is covered too when
    a telephone number starts at it, so the bracket or plus sign the phone pass
    would have replaced with the number is not left beside the token.
    """
    start = run_start
    if _joined_before(text, floor, run_start):
        while start > floor and _number_char(text[start - 1]):
            start -= 1
        while not text[start].isdecimal():
            start += 1
    if (
        start - 1 >= floor
        and text[start - 1] in "(+"
        and _PHONE_SHAPE_RE.match(text, start - 1) is not None
    ):
        start -= 1
    return start


def _card_token_end(text: str, run_end: int) -> int:
    """Where the card token of a run ends; mirrors ``_card_token_start``."""
    if not _joined_after(text, run_end):
        return run_end
    end = run_end
    while end < len(text) and _number_char(text[end]):
        end += 1
    while not text[end - 1].isdecimal():
        end -= 1
    return end


def _card_length(candidate: str) -> int:
    """Length of the card that starts *candidate*, or 0 when there is none.

    That is the whole candidate when it passes ``_is_card_like``, else its
    longest whole-group prefix that does.
    """
    # Collect whole-group prefix ends whose digit count (13-19) and grouping
    # shape can pass ``_is_card_like``: either a single group, all 4-6 digit
    # groups, or 4-digit groups with a 1-4 digit final group.
    qualifying_ends: list[int] = []
    start = 0
    total_digits = 0
    all_4_to_6 = True
    all_4 = True
    is_first_group = True
    cand_len = len(candidate)

    for separator in _CARD_GROUP_SEPARATOR_RE.finditer(candidate):
        end = separator.start()
        group = candidate[start:end]
        is_dec = group.isdecimal()
        g_len = len(group) if is_dec else sum(1 for char in group if char.isdecimal())
        total_digits += g_len
        if total_digits > 19:
            break
        if is_first_group:
            if 13 <= total_digits <= 19:
                qualifying_ends.append(end)
            if not is_dec:
                break
            all_4_to_6 = 4 <= g_len <= 6
            all_4 = g_len == 4
            is_first_group = False
            if not all_4_to_6:
                break
        else:
            if not is_dec:
                break
            prev_all_4 = all_4
            all_4_to_6 = all_4_to_6 and (4 <= g_len <= 6)
            all_4 = all_4 and (g_len == 4)
            if 13 <= total_digits <= 19 and (
                all_4_to_6 or (prev_all_4 and 1 <= g_len <= 4)
            ):
                qualifying_ends.append(end)
            if not all_4_to_6:
                break
        start = separator.end()
    else:
        group = candidate[start:cand_len]
        is_dec = group.isdecimal()
        g_len = len(group) if is_dec else sum(1 for char in group if char.isdecimal())
        total_digits += g_len
        if 13 <= total_digits <= 19 and (
            is_first_group
            or (
                is_dec
                and ((all_4_to_6 and 4 <= g_len <= 6) or (all_4 and 1 <= g_len <= 4))
            )
        ):
            qualifying_ends.append(cand_len)

    for end in reversed(qualifying_ends):
        if _is_card_like(candidate[:end]):
            return end
    return 0

def _redact_credit_cards(text: str) -> str:
    """Replace the whole joined digit run around each card number.

    A card is a run of whole digit groups that passes ``_is_card_like``. A
    rejected candidate is followed by its shorter whole-group prefixes, then by
    the candidate at its next digit-group start. An unbroken group is checked
    whole: digits glued to a card with no separator make one longer number, and
    digits glued to an ASCII identifier are not a card. The maximal run of
    digits joined by spaces, tabs or hyphens (``_CARD_SEPARATOR``) that holds
    the card is replaced by one ``<CREDIT_CARD>`` token, so no digit of the card
    and no neighbouring group of its run stays readable. When another number
    touches either end of the run (across a dot, bracket or line break, or a
    group glued to a word), the token also covers that number's digits, and the
    '(' or '+' that starts a telephone number right before the token (see
    ``_card_token_start``). Letters, escapes and the tokens of earlier passes
    beside the token are kept. The search moves forward only, runs are visited
    once each, and every character next to a token is read a bounded number of
    times, so the pass stays linear in the text.
    """
    parts: list[str] = []
    copied_until = search_from = 0
    runs = _DIGIT_RUN_RE.finditer(text)
    run_start = run_end = 0
    while (match := _CARD_CANDIDATE_RE.search(text, search_from)) is not None:
        candidate = match.group(0)
        search_from = match.end()
        # The candidate, then its shorter whole-group prefixes.
        length = _card_length(candidate)
        if not length:
            # Move to the next group start, not past the whole candidate.
            separator = _CARD_GROUP_SEPARATOR_RE.search(candidate)
            if separator is not None:
                search_from = match.start() + separator.end()
        if length:
            # Every card lies inside exactly one run; find it.
            while run_end <= match.start():
                run = next(runs, None)
                if run is None:  # Unreachable: keep at least the card itself.
                    run_start, run_end = match.start(), match.start() + length
                else:
                    run_start, run_end = run.span()
            token_start = _card_token_start(text, copied_until, run_start)
            token_end = _card_token_end(text, run_end)
            parts.extend((text[copied_until:token_start], _CARD_TOKEN))
            copied_until = search_from = token_end
    if not parts:
        return text
    parts.append(text[copied_until:])
    return "".join(parts)


# ---------------------------------------------------------------------------
# The baseline card rule: the card candidates (_CREDIT_CARD_RE) and card check
# of the card step before the run pass, kept exactly as they are and run over
# the text the run pass leaves. Every candidate it confirms is replaced too, so
# the card step never leaves a card this rule would replace. Its candidates
# hold only decimal digits, spaces and hyphens, so none reaches into a token.
# ---------------------------------------------------------------------------
def _baseline_is_card_like(candidate: str) -> bool:
    """Require 13-19 digits, plausible grouping and a valid Luhn checksum.

    Contiguous numbers, groups of 4-6 digits (Amex 4-6-5, Diners 4-6-4),
    and four-digit groups with a short final group are supported. UUID
    components and incidental numeric runs are not cards solely by length.
    """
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
    return _luhn_ok(digits)


def _redact_baseline_card_candidates(text: str) -> str:
    """Replace card-shaped, Luhn-valid candidates, leaving other numbers intact."""
    def replace(match: re.Match[str]) -> str:
        candidate = match.group(0)
        if _baseline_is_card_like(candidate):
            return "<CREDIT_CARD>"
        # A valid 16-digit card may be followed by a separate short number
        # (or the area code of a phone). Trying the longer candidate must not
        # remove the existing protection for that complete 16-digit card.
        if re.fullmatch(r"\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}", candidate):
            prefix = candidate[:19]
            if _baseline_is_card_like(prefix):
                return "<CREDIT_CARD>" + candidate[19:]
        return candidate

    return _CREDIT_CARD_RE.sub(replace, text)


# Exempt the correlation identifier fields from issue #195, not an allowlist
# of content fields. Dev also protects arbitrary event/link/sampler attributes,
# raw payloads, error text, prompt variables and newer semantic conventions.
# An allowlist would silently remove that existing PII protection. Metadata is
# free-form and is where opted-in users put emails and phone numbers, so it
# stays redacted (the scope agreed in #244).
_PII_STRUCTURED_PREFIXES = (
    "session.id",
    "user.id",
    "gen_ai.conversation.id",
    "conversation.id",
)


def key_carries_free_text(key: str) -> bool:
    """Scan every key except the correlation identifier fields and their descendants.

    This is a PII-only exemption, not a privacy bypass: image capping and
    explicit hide flags still apply. Custom free-text keys and metadata
    remain protected.
    """
    return not any(
        key == prefix or key.startswith(prefix + ".")
        for prefix in _PII_STRUCTURED_PREFIXES
    )


def _redact_api_keys(text: str) -> str:
    """Replace API keys, private keys, tokens, and opaque Bearer credentials."""
    text = _API_KEY_RE.sub("<API_KEY>", text)
    return _BEARER_TOKEN_RE.sub("Bearer <API_KEY>", text)


# While the zero-code agent sends spans on, its check of a whole text (``fi_instrumentation.auto._manager``). It reads a
# text that holds a key before the key is replaced: a marker in an address or in a known secret would hide where that
# address or secret ends.
_check_first: Optional[Callable[[str], str]] = None


def check_texts_with_keys_first(check: Callable[[str], str]) -> None:
    """Have ``check`` read every text that holds a key before the key is replaced."""
    global _check_first
    _check_first = check


def _checked(text: str) -> str:
    check = _check_first
    # A configured provider key can have no known shape: then only its value tells that the text holds a key.
    if check is None or not (_SECRET_QUICK_CHECK.search(text) or replace_configured_keys(text) != text):
        return text
    return check(text)


def redact_secrets_in_string(text: str) -> str:
    """Replace the configured provider keys and every credential/token pattern in *text*."""
    return replace_keys_in_string(_checked(text)) if text else text


def replace_keys_in_string(text: str) -> str:
    """The keys of a text that the agent has checked already."""
    text = replace_configured_keys(text)
    if not text or not _SECRET_QUICK_CHECK.search(text):
        return text
    return _redact_api_keys(text)


def redact_secrets_in_value(value: Any, _seen: Optional[set] = None,
                            _string: Callable[[str], str] = redact_secrets_in_string) -> Any:
    """Apply credential/token redaction to *value* recursively, with ``_string`` for each text."""
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, (bytes, bytearray)):
        decoded = bytes(value).decode("utf-8", errors="replace")
        redacted = _string(decoded)
        return redacted.encode("utf-8") if redacted != decoded else value
    if isinstance(value, (list, tuple)):
        if _seen is None:
            _seen = set()
        obj_id = id(value)
        if obj_id in _seen:
            return value
        _seen.add(obj_id)
        try:
            items = [redact_secrets_in_value(item, _seen, _string) for item in value]
        finally:
            _seen.discard(obj_id)
        if all(a is b for a, b in zip(items, value)):
            return value
        return tuple(items) if isinstance(value, tuple) else items
    if isinstance(value, dict):
        if _seen is None:
            _seen = set()
        obj_id = id(value)
        if obj_id in _seen:
            return value
        _seen.add(obj_id)
        try:
            changed = False
            out = {}
            for k, v in value.items():
                nk = _string(k) if isinstance(k, str) else k
                nv = redact_secrets_in_value(v, _seen, _string)
                if nk is not k or nv is not v:
                    changed = True
                out[nk] = nv
        finally:
            _seen.discard(obj_id)
        return out if changed else value
    return value


_JSON_TOKEN_RE = re.compile(r'"|\\(?:u[0-9a-fA-F]{0,4}|[^u])|<[A-Z_]+>')
_JSON_ESCAPE_RE = re.compile(r'\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})')
# JSON writes an emoji as two escapes. Group 1 is what stays: such a pair, or any other escape. The rest is one half.
_JSON_HALF_RE = re.compile(
    r"(\\[^u]|\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2})|\\u[dD][89a-fA-F][0-9a-fA-F]{2}"
)
_NUMBER_CHARS = frozenset("0123456789.eE+-")
_REST_OF_A_NUMBER_RE = re.compile(r"[-+.0-9eE]*(?:<[A-Z_]+>[-+.0-9eE]*)*")


def _is_json(text: str) -> bool:
    try:
        # The numbers stay text: a long one is not converted.
        json.loads(text, parse_int=str, parse_float=str)
    except (ValueError, RecursionError):
        return False
    return True


def redact_pii_in_string(text: str) -> str:
    """Replace each match of the PII rules in *text* with its entity token. JSON stays JSON.

    The rules read JSON like any other text: they put a bare token in place of a number, and take the ``n`` of a line
    break ``\\n`` for the first letter of an email address. The number then becomes a string, ``"<PHONE_NUMBER>"``, and
    the rest of the escape a space. Half of an emoji whose other half is gone goes too: UTF-8 cannot write it. What the
    rules replaced stays replaced. TypeScript writes the same in piiRedaction.ts.
    """
    result = _apply_pii_rules(text)
    if result == text or text.lstrip()[:1] not in ("{", "[") or _is_json(result) or not _is_json(text):
        return result
    parts: list[str] = []
    copied_until = 0
    in_string = False
    for match in _JSON_TOKEN_RE.finditer(result):
        token, start, end = match[0], match.start(), match.end()
        if token == '"':
            in_string = not in_string
            continue
        if start < copied_until:
            continue
        if token[0] == "\\":
            if _JSON_ESCAPE_RE.fullmatch(token):
                continue
            parts += (result[copied_until:start], " <" if token[-1] == "<" else " ")
        else:
            if in_string:
                continue
            while start > copied_until and result[start - 1] in _NUMBER_CHARS:
                start -= 1
            end = _REST_OF_A_NUMBER_RE.match(result, end).end()
            parts += (result[copied_until:start], f'"{result[start:end]}"')
        copied_until = end
    parts.append(result[copied_until:])
    clean = _JSON_HALF_RE.sub(lambda match: match[1] or "", "".join(parts))
    return clean if _is_json(clean) else result


def _apply_pii_rules(text: str) -> str:
    """Scan *text* for PII patterns and replace each match with its entity token."""
    if not text:
        return text
    text = replace_configured_keys(_checked(text))
    if "@" not in text and not _QUICK_CHECK.search(text):
        return text
    if "@" in text:
        text = _redact_email_addresses(text)
    for pattern, replacement in _PII_PATTERNS:
        if pattern is _CREDIT_CARD_RE:
            # The card step: the whole joined digit run around each card, then
            # every card the baseline card rule confirms in the text left over.
            text = _redact_baseline_card_candidates(_redact_credit_cards(text))
        elif pattern is _API_KEY_RE:
            text = _redact_api_keys(text)
        else:
            text = pattern.sub(replacement, text)
    return text


def redact_pii_in_value(value: Any, _seen: Optional[set] = None) -> Any:
    """Apply PII redaction to *value* recursively.

    Handles:
    - ``str`` — scanned directly.
    - ``bytes`` / ``bytearray`` — decoded with ``errors="replace"`` and scanned.
    - ``list`` / ``tuple`` — each element recursively scanned, container preserved.
    - ``dict`` / ``Mapping`` — each value (and string key if needed) recursively scanned.
    - Anything else — returned as-is.
    """
    if isinstance(value, str):
        return redact_pii_in_string(value)
    if isinstance(value, (bytes, bytearray)):
        decoded = bytes(value).decode("utf-8", errors="replace")
        redacted = redact_pii_in_string(decoded)
        return redacted.encode("utf-8") if redacted != decoded else value
    if isinstance(value, (list, tuple)):
        if _seen is None:
            _seen = set()
        obj_id = id(value)
        if obj_id in _seen:
            return value
        _seen.add(obj_id)
        try:
            items = [redact_pii_in_value(item, _seen) for item in value]
        finally:
            _seen.discard(obj_id)
        if all(a is b for a, b in zip(items, value)):
            return value
        return tuple(items) if isinstance(value, tuple) else items
    if isinstance(value, dict):
        if _seen is None:
            _seen = set()
        obj_id = id(value)
        if obj_id in _seen:
            return value
        _seen.add(obj_id)
        try:
            changed = False
            out = {}
            for k, v in value.items():
                nk = redact_pii_in_string(k) if isinstance(k, str) else k
                nv = redact_pii_in_value(v, _seen)
                if nk is not k or nv is not v:
                    changed = True
                out[nk] = nv
        finally:
            _seen.discard(obj_id)
        return out if changed else value
    return value
