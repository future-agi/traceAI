"""
PII Redaction — lightweight scanning for common PII patterns.

Replaces detected PII with <ENTITY_TYPE> tokens (e.g., <EMAIL_ADDRESS>).
Zero external dependencies — uses only stdlib `re`.
"""

import re
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Card digit groups are joined by a hyphen or a space: the ASCII space or one of
# the Unicode space separators (category Zs: no-break, figure, narrow no-break,
# ideographic and the other typographic spaces). A tab or a line break ends a
# digit run. TypeScript keeps the same code points in piiRedaction.ts.
# ---------------------------------------------------------------------------
_CARD_SPACE_CODE_POINTS = (
    0x0020, 0x00A0, 0x1680, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000
)
_CARD_SEPARATOR = "[" + "".join(map(chr, _CARD_SPACE_CODE_POINTS)) + r"\-]"
_CARD_SEPARATOR_RUN_RE = re.compile(_CARD_SEPARATOR + "+")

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
                previous_is_word = index > 0 and _is_word_character(text[index - 1])
                if previous_is_word != _is_word_character(char):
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
_SSN_RE = re.compile(
    r"\b\d{3}[\-\.\s]\d{2}[\-\.\s]\d{4}\b"
)

# This regex identifies candidates, not confirmed cards. Card validation runs
# in its own pass, before every other pass (see redact_pii_in_string).
# A candidate starts and ends at the edge of a digit group: only another digit
# extends a group. Letters, underscores and JSON escapes (a backslash and n, t
# or r in serialized text) beside the digits do not stop a card from being found.
_CREDIT_CARD_RE = re.compile(
    # Prefer a complete 17-19 digit card over its first four groups.
    r"(?<!\d)\d{4}(?:" + _CARD_SEPARATOR + r"\d{4}){3}"
    + _CARD_SEPARATOR + r"\d{1,3}(?!\d)"
    r"|(?<!\d)(?:\d" + _CARD_SEPARATOR + r"*?){13,19}(?!\d)"
)

# Do not match the last ten/eleven digits of a longer identifier. A negative
# word lookbehind also keeps the full leading '+'/'(' in a telephone match.
# A JSON escape also starts a match in serialized metadata or messages.
_PHONE_RE = re.compile(
    r"(?:(?<!\w)|(?<=\\[ntr]))"
    r"(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\w)"
)

# A plus-prefixed phone can overlap a dotted IP candidate. Match the whole
# phone before that pass, but don't change the order for bare numbers. The card
# pass runs before this one, so a card run next to a phone is one card token.
# Single separators are internal; punctuation or repeated spaces delimit it.
_INTERNATIONAL_PHONE_RE = re.compile(
    r"(?:(?<!\w)|(?<=\\[ntr]))\+[1-9](?:[ .-]?\d){6,14}(?!\w|[ .-]\d)"
)

_IP_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"
)

_API_KEY_RE = re.compile(
    r"\b(?:sk|pk)[-_](?:live|test|prod)[-_][A-Za-z0-9]{20,}\b"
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

# A maximal run of decimal digit groups joined by card group separators.
_DIGIT_RUN_RE = re.compile(r"\d+(?:" + _CARD_SEPARATOR + r"+\d+)*")


def _redact_credit_cards(text: str) -> str:
    """Replace the whole joined digit run around each card number.

    A card is a run of whole digit groups that passes ``_is_card_like``; the
    candidate is retried at each digit-group start when it is rejected. An
    unbroken group is checked whole: digits glued to a card with no separator
    make one longer number. The maximal run of digits joined by spaces or
    hyphens (``_CARD_SEPARATOR``) that holds the card is replaced by one
    ``<CREDIT_CARD>`` token, so no digit of the card and no neighbouring group
    of its run stays readable. Letters or escapes beside the run are kept.
    Runs are visited forward only, once each, so the pass stays linear in the
    text.
    """
    parts = []
    copied_until = search_from = 0
    runs = _DIGIT_RUN_RE.finditer(text)
    run_start = run_end = 0
    while (match := _CREDIT_CARD_RE.search(text, search_from)) is not None:
        candidate = match.group(0)
        search_from = match.end()
        length = len(candidate) if _is_card_like(candidate) else 0
        if not length:
            # Try shorter whole-group prefixes before moving to the next start.
            separators = list(_CARD_GROUP_SEPARATOR_RE.finditer(candidate))
            for separator in reversed(separators):
                if _is_card_like(candidate[:separator.start()]):
                    length = separator.start()
                    break
            if not length and separators:
                search_from = match.start() + separators[0].end()
        if length:
            # Every card lies inside exactly one run; find it.
            while run_end <= match.start():
                run = next(runs, None)
                if run is None:  # Unreachable: keep at least the card itself.
                    run_start, run_end = match.start(), match.start() + length
                else:
                    run_start, run_end = run.span()
            parts.extend((text[copied_until:run_start], "<CREDIT_CARD>"))
            copied_until = search_from = run_end
    if not parts:
        return text
    parts.append(text[copied_until:])
    return "".join(parts)


# The one list of correlation identifier keys exempt from the PII pass, by key
# name (each key and its dot-delimited descendants). Exempting keys, not
# weakening the matchers, keeps every other attribute fully scanned: event,
# link and sampler attributes, raw payloads, error text, prompt variables and
# newer semantic conventions. An allowlist of content fields would silently
# drop that protection. The free-form ``metadata`` value and its other fields
# (``metadata.request_id``, ...) are where opted-in users put emails and phone
# numbers, so they stay scanned; only the flattened session and user id
# fields are exempt. TypeScript keeps the same list in maskingRules.ts.
_PII_STRUCTURED_PREFIXES = (
    "session.id",
    "user.id",
    "gen_ai.conversation.id",
    "conversation.id",
    "metadata.session_id",
    "metadata.user_id",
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
    # before any email, phone, SSN or IP pass can take part of that run.
    text = _redact_credit_cards(text)
    if "@" in text:
        text = _redact_email_addresses(text)
    if "+" in text:
        text = _INTERNATIONAL_PHONE_RE.sub("<PHONE_NUMBER>", text)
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
