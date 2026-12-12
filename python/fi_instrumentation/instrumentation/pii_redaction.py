"""
PII Redaction — lightweight scanning for common PII patterns.

Replaces detected PII with <ENTITY_TYPE> tokens (e.g., <EMAIL_ADDRESS>).
Zero external dependencies — uses only stdlib `re`.
"""

import re
from typing import Any, Optional

# ---------------------------------------------------------------------------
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

# The card pass replaces each card run with this token, before the email pass.
_CARD_TOKEN = "<CREDIT_CARD>"

# ---------------------------------------------------------------------------
# Quick-check: a single regex that matches if the string *might* contain PII.
# If it doesn't match and there is no @, skip all PII passes entirely.
# ---------------------------------------------------------------------------
_QUICK_CHECK = re.compile(
    r"\b\d{3}[\-\.\s]?\d{2}[\-\.\s]?\d{4}\b"  # SSN-like
    r"|(?<!\d)(?:\d" + _CARD_SEPARATOR + r"*?){13,19}(?!\d)"  # credit-card-like
    r"|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"  # IPv4
    r"|(?:sk|pk)[-_](?:live|test|prod)[-_]"  # API key prefix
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
    # Python's Unicode regex word class is alphanumeric characters plus _.
    return char == "_" or char.isalnum()


def _card_token_at(text: str, index: int) -> bool:
    """Whether the card token starts at *index*; reads at most its length."""
    if index + len(_CARD_TOKEN) > len(text):
        return False
    for offset, expected in enumerate(_CARD_TOKEN):
        if text[index + offset] != expected:
            return False
    return True


def _email_match_end(text: str, domain_start: int) -> Optional[int]:
    """Find the greedy domain/TLD end in one contiguous domain-character run.

    The card pass runs first, so card digits in a domain label are already the
    card token. The token is read as the digits it replaced: it continues the
    domain run and is never part of a top-level domain.
    """
    match_end = None
    after_dot = False
    tld_length = 0
    index = domain_start
    while index < len(text):
        char = text[index]
        if char == "<" and _card_token_at(text, index):
            after_dot = False
            tld_length = 0
            index += len(_CARD_TOKEN)
            continue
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

    The card pass runs first, so a card in a local part is already the card
    token. The token is local-part text: it starts or continues a local run,
    and the whole address around it is redacted. It is read once, with a
    bounded comparison, so the scan stays linear.
    """
    parts: list[str] = []
    local_start: Optional[int] = None
    copied_until = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char in _EMAIL_LOCAL_CHARS:
            if local_start is None:
                previous_is_word = index > 0 and _is_word_character(text[index - 1])
                if previous_is_word != _is_word_character(char):
                    local_start = index
            index += 1
            continue
        if char == "<" and _card_token_at(text, index):
            if local_start is None:
                local_start = index
            index += len(_CARD_TOKEN)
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
_SSN_RE = re.compile(
    r"\b\d{3}[\-\.\s]\d{2}[\-\.\s]\d{4}\b"
)

# A card number starts and ends at the edge of a digit group that is not part
# of a longer ASCII identifier: never right after or right before an ASCII
# letter or underscore, and never right after or right before another decimal
# digit, ASCII or not. A run of decimal digits is therefore never split between
# an ASCII and a non-ASCII digit: the card check always reads the whole run. A
# JSON escape (a backslash and n, t or r in serialized text) before the digits
# also starts a card. TypeScript keeps the letter, underscore and escape edges
# in piiRedaction.ts; its card check takes any 13 to 19 digits.
_CARD_START = r"(?:(?<![A-Za-z0-9_])(?<!\d)|(?<=\\[ntr]))"
_CARD_END = r"(?![A-Za-z0-9_])(?!\d)"

# This regex identifies candidates, not confirmed cards. Card validation runs
# in its own pass, before every other pass (see redact_pii_in_string).
_CREDIT_CARD_RE = re.compile(
    _CARD_START + r"(?:"
    # Prefer a complete 17-19 digit card over its first four groups.
    r"\d{4}(?:" + _CARD_SEPARATOR + r"\d{4}){3}" + _CARD_SEPARATOR + r"\d{1,3}" + _CARD_END
    + r"|(?:\d" + _CARD_SEPARATOR + r"*?){13,19}" + _CARD_END
    + r")"
)

# A telephone number, from its optional '+1' and '(' to its last digit.
_PHONE_SHAPE = r"(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\w)"

# Do not match the last ten/eleven digits of a longer identifier. A negative
# word lookbehind also keeps the full leading '+'/'(' in a telephone match.
# A JSON escape also starts a match in serialized metadata or messages.
_PHONE_RE = re.compile(r"(?:(?<!\w)|(?<=\\[ntr]))" + _PHONE_SHAPE)

# The same shape with no left edge, for the card pass to tell whether a '(' or
# '+' right before a card token starts a telephone number (see
# _card_token_start). TypeScript keeps the same rule with its own phone pattern.
_PHONE_SHAPE_RE = re.compile(_PHONE_SHAPE)

_IP_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"
)

_API_KEY_RE = re.compile(
    r"\b(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}\b"
)

# The parts of _API_KEY_RE, for the card pass to recognise a key body that
# ends in digits (see _card_token_start). TypeScript keeps the same rule.
_API_KEY_PREFIX_RE = re.compile(r"(?:sk|pk)[-_](?:live|test|prod)[-_]")
_API_KEY_PREFIX_LENGTH = 8
_API_KEY_MIN_BODY = 20
_ASCII_DIGITS = frozenset("0123456789")
_ASCII_ALNUM = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
)

# After cards and email: most specific → least specific to avoid partial overlaps.
_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_SSN_RE, "<SSN>"),
    (_API_KEY_RE, "<API_KEY>"),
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


def _is_card_like(candidate: str) -> bool:
    """Require 13-19 digits, plausible grouping and a valid Luhn checksum.

    Contiguous numbers, groups of 4-6 digits (Amex 4-6-5, Diners 4-6-4),
    and four-digit groups with a short final group are supported. UUID
    components and incidental numeric runs are not cards solely by length.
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

# The characters the SSN, IPv4 and phone passes can read between the digits of
# one number: whitespace (every character that either Python's or JavaScript's
# \s matches), a dot, a hyphen and brackets. A plus sign can only start a
# number. TypeScript keeps the same code points in piiRedaction.ts.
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


def _api_key_ends_at(text: str, floor: int, end: int) -> bool:
    """Whether the API-key pass matches a key whose body ends at *end*.

    The key body is ASCII letters and digits, and the word boundary after it is
    Python's (a Unicode digit after the body is a word character, so no key
    ends there). Reads go back no further than *floor*, where the previous card
    token ends.
    """
    body_start = end
    while body_start > floor and text[body_start - 1] in _ASCII_ALNUM:
        body_start -= 1
    prefix_start = body_start - _API_KEY_PREFIX_LENGTH
    return (
        end - body_start >= _API_KEY_MIN_BODY
        and prefix_start >= floor
        and _API_KEY_PREFIX_RE.fullmatch(text, prefix_start, body_start) is not None
        and (prefix_start == 0 or not _is_word_character(text[prefix_start - 1]))
        and (end == len(text) or not _is_word_character(text[end]))
    )


def _card_token_start(text: str, floor: int, run_start: int) -> int:
    """Where the card token of a run starts; *floor* is where the previous token ends.

    When a number joined to the run's first group by a dot, a bracket, a line
    break or a group separator may come before it (an SSN, IPv4 address or
    phone such as 123.45.6789 next to the card), a later pass could read that
    number across the run's edge. The token then also covers every number
    character before the run, from its first digit on, so no digit of either
    stays readable.

    The one exception is an API key whose body ends in the ASCII digits that
    start the token: the API-key pass ends a key where its word boundary holds,
    so the key end is checked right after those ASCII digits, and the token
    then starts at the next decimal digit after the key. The API-key pass still
    matches the whole key. A key body never holds the card itself (a key body
    that is one digit group has 20 or more digits, more than a card), so the
    card stays covered.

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
    ascii_end = start
    while ascii_end < len(text) and text[ascii_end] in _ASCII_DIGITS:
        ascii_end += 1
    if _api_key_ends_at(text, floor, ascii_end):
        # The card comes after the key, so a digit follows within the text.
        start = ascii_end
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
    if _is_card_like(candidate):
        return len(candidate)
    # Walk the whole-group prefixes from longest to shortest, counting their
    # digits as they shrink. Only a prefix with 13-19 digits can be a card, so
    # longer ones are skipped and the walk stops at the first shorter one.
    digits = sum(1 for char in candidate if char.isdecimal())
    end = len(candidate)
    for separator in reversed(list(_CARD_GROUP_SEPARATOR_RE.finditer(candidate))):
        digits -= sum(1 for char in candidate[separator.start():end] if char.isdecimal())
        end = separator.start()
        if digits < 13:
            break
        if digits <= 19 and _is_card_like(candidate[:end]):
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
    ``_card_token_start``). Letters or escapes beside the token are kept. The
    search moves forward only, runs are visited once each, and every character
    next to a token is read a bounded number of times, so the pass stays linear
    in the text.
    """
    parts: list[str] = []
    copied_until = search_from = 0
    runs = _DIGIT_RUN_RE.finditer(text)
    run_start = run_end = 0
    while (match := _CREDIT_CARD_RE.search(text, search_from)) is not None:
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
# The baseline card rule: a candidate expression and card check kept exactly
# as they are, run over the text the card pass leaves. Every candidate it
# confirms is replaced with the card token too, so the card pass above never
# leaves a card this rule would replace. Its candidates hold only decimal
# digits, spaces and hyphens, so none reaches into a card token.
# ---------------------------------------------------------------------------
_BASELINE_CARD_RE = re.compile(
    # Prefer a complete 17-19 digit card over its first four groups. The
    # generic candidate otherwise stops at the word boundary after digit 16.
    r"\b\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}\b"
    r"|\b(?:\d[ \-]*?){13,19}\b"
)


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
            return _CARD_TOKEN
        # A valid 16-digit card may be followed by a separate short number
        # (or the area code of a phone). Trying the longer candidate must not
        # remove the existing protection for that complete 16-digit card.
        if re.fullmatch(r"\d{4}(?:[ \-]\d{4}){3}[ \-]\d{1,3}", candidate):
            prefix = candidate[:19]
            if _baseline_is_card_like(prefix):
                return _CARD_TOKEN + candidate[19:]
        return candidate

    return _BASELINE_CARD_RE.sub(replace, text)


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


def redact_pii_in_string(text: str) -> str:
    """Scan *text* for PII patterns and replace each match with its entity token."""
    if not text or ("@" not in text and not _QUICK_CHECK.search(text)):
        return text
    # Cards first: the whole joined digit run around a card becomes one token
    # before any email, phone, SSN or IP pass can take part of that run. The
    # email pass reads that token as the text it replaced.
    text = _redact_credit_cards(text)
    # Then every card the baseline card rule confirms in the text left over.
    text = _redact_baseline_card_candidates(text)
    if "@" in text:
        text = _redact_email_addresses(text)
    for pattern, replacement in _PII_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_pii_in_value(value: Any) -> Any:
    """Apply PII redaction to *value*.

    Handles:
    - ``str`` — scanned directly.
    - ``list`` / ``tuple`` of ``str`` — each element scanned, container preserved.
    - Anything else — returned as-is.
    """
    if isinstance(value, str):
        return redact_pii_in_string(value)
    if isinstance(value, (list, tuple)):
        items = [redact_pii_in_string(item) if isinstance(item, str) else item for item in value]
        if all(a is b for a, b in zip(items, value)):
            return value
        return tuple(items) if isinstance(value, tuple) else items
    return value
