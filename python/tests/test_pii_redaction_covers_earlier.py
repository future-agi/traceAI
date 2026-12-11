"""PII redaction keeps no character that the earlier release's redaction replaces.

``earlier_redact_pii_in_string`` below is the earlier release's Python redaction,
kept unchanged as a test oracle: its patterns, card check, email scan and pass order.
For every input of a seeded corpus, each character the oracle replaces must lie
inside a placeholder token of ``redact_pii_in_string``'s output.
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
# known by its position in the input. A test checks that both give one output.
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


def earlier_redaction(text: str) -> tuple[str, set[int]]:
    """The oracle's output for *text* and the positions of *text* it replaced."""
    replaced: set[int] = set()
    if not text or ("@" not in text and not _EARLIER_QUICK_CHECK.search(text)):
        return text, replaced
    passes = _EARLIER_SPAN_PASSES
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


# ===========================================================================
# Whether an output keeps any character at given input positions.
# ===========================================================================
_TOKEN_RE = re.compile(r"<(?:EMAIL_ADDRESS|SSN|CREDIT_CARD|API_KEY|IP_ADDRESS|PHONE_NUMBER)>")


def keeps_none_of(original: str, output: str, hidden: set[int]) -> bool:
    """Whether *output* is *original* with nonempty slices replaced by tokens,
    with no character at a position in *hidden* kept as literal text.

    The literal pieces between tokens are placed leftmost first: each must occur
    in *original*, at least one character after the piece before it (the token
    between them replaced something), and cover no hidden position. The first
    piece starts the input and the last one ends it. When such a placement
    exists, *output* shows no more of *original* than an output that kept every
    hidden character inside a token. *original* holds no '<'.
    """
    pieces = _TOKEN_RE.split(output)
    if len(pieces) == 1:
        return output == original and not hidden

    def kept(start: int, piece: str) -> bool:
        return original.startswith(piece, start) and hidden.isdisjoint(
            range(start, start + len(piece))
        )

    first, *middle, last = pieces
    if not kept(0, first):
        return False
    bound = len(first)
    for piece in middle:
        start = bound + 1
        while True:
            start = original.find(piece, start)
            if start == -1:
                return False
            if hidden.isdisjoint(range(start, start + len(piece))):
                break
            start += 1
        bound = start + len(piece)
    start = len(original) - len(last)
    return start > bound and kept(start, last)


# ===========================================================================
# The seeded corpus.
# ===========================================================================
NBSP = chr(0xA0)
NARROW_NBSP = chr(0x202F)
FULL_WIDTH_ONE = chr(0xFF11)
ASCII_DIGITS = "0123456789"
ASCII_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
# The zero of each script: ASCII, Arabic-Indic, extended Arabic-Indic,
# Devanagari, full-width and mathematical bold digits.
DIGIT_ZEROS = (0x30, 0x660, 0x6F0, 0x966, 0xFF10, 0x1D7CE)
CARD_SEPARATORS = (" ", "-", "\t", NBSP, NARROW_NBSP, " - ", "  ")
JOINERS = (" ", " | ", ", ", "\n", ".", "-", "\t", NBSP, "", "_", "x", "(", ") ", ": ", " - ", "é")
CORPUS_SIZE = 3000
CARD = "4111111111111111"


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
            item = rng.choice(("\\n", "\\t", "\\r")) + item
        text += (rng.choice(JOINERS) if index else "") + item
    if rng.random() < 0.5:
        text = rng.choice(("pay ", "see ", "ref ", "")) + text + rng.choice((" now", ".", "", " x"))
    if rng.random() < 0.2:
        text = json.dumps({"c": text}, ensure_ascii=False)
    return text


def _fixed_inputs() -> list[str]:
    texts = [
        "card 411111111111111" + FULL_WIDTH_ONE + " today",
        "card 4111 1111 1111 111" + FULL_WIDTH_ONE + " today",
    ]
    for zero in DIGIT_ZEROS[1:]:
        last = chr(zero + 1)
        texts.append("card " + CARD[:-1] + last + " today")
        texts.append("card " + " ".join((CARD[:4], CARD[4:8], CARD[8:12], CARD[12:15] + last)) + " today")
        texts.append("card " + "-".join((CARD[:4], CARD[4:8], CARD[8:12], CARD[12:15] + last)) + " today")
    return texts


@lru_cache(maxsize=None)
def corpus() -> tuple[str, ...]:
    rng = random.Random(20261211)
    return tuple(_fixed_inputs() + [_corpus_text(rng) for _ in range(CORPUS_SIZE)])


def _has_digits_of_two_scripts_side_by_side(text: str) -> bool:
    return any(
        a.isdecimal() and b.isdecimal() and a.isascii() != b.isascii()
        for a, b in zip(text, text[1:])
    )


# ===========================================================================
# Tests.
# ===========================================================================
def test_frozen_earlier_spans_give_the_frozen_earlier_output():
    for text in corpus():
        assert "<" not in text and ">" not in text, ascii(text)
        output, replaced = earlier_redaction(text)
        assert output == earlier_redact_pii_in_string(text), ascii(text)
        assert (output != text) == bool(replaced), ascii(text)


def test_corpus_reaches_earlier_cards_beside_digits_of_another_script():
    reached = sum(
        1
        for text in corpus()
        if "<CREDIT_CARD>" in earlier_redact_pii_in_string(text)
        and _has_digits_of_two_scripts_side_by_side(text)
    )
    assert reached >= 20, reached


def test_redaction_keeps_no_character_that_earlier_redacts():
    failures = []
    for text in corpus():
        earlier_output, replaced = earlier_redaction(text)
        output = redact_pii_in_string(text)
        if not keeps_none_of(text, output, replaced):
            failures.append((text, earlier_output, output))
    report = "\n".join(
        f"input    {ascii(text)}\n  earlier  {ascii(earlier_output)}\n  redacted {ascii(output)}"
        for text, earlier_output, output in failures[:10]
    )
    assert not failures, f"{len(failures)} inputs keep text the earlier release redacts:\n{report}"


@pytest.mark.parametrize(
    "text",
    (
        "card 411111111111111" + FULL_WIDTH_ONE + " today",
        "card 4111 1111 1111 111" + FULL_WIDTH_ONE + " today",
    ),
    ids=("ungrouped", "grouped"),
)
def test_card_ending_in_a_full_width_digit_is_redacted(text):
    assert earlier_redact_pii_in_string(text) == "card <CREDIT_CARD> today"
    assert redact_pii_in_string(text) == "card <CREDIT_CARD> today"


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


def test_baseline_card_rule_runs_in_the_string_scan(monkeypatch):
    # With the card pass left out, the baseline card rule alone still redacts.
    monkeypatch.setattr(pii_redaction, "_redact_credit_cards", lambda text: text)
    assert redact_pii_in_string("card 4111111111111111 today") == "card <CREDIT_CARD> today"
    assert redact_pii_in_string("pay 5555-5555-5555-4444 now") == "pay <CREDIT_CARD> now"
