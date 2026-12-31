"""The look-up of the process-wide known values: the same result and nearly the same work for two values and for the most kept."""

import json
import random
import sys
from urllib.parse import quote

import pytest
from opentelemetry.sdk.trace import ReadableSpan

from fi_instrumentation.auto import _privacy

LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
AIMED = (
    "kept-value-0001", "value-0001-and-more", "a kept-value-0001 b", 'quo"te\\back/slash', "sp%41ce%2F7",
    "gr\u00fc\u00dfe-\u4e2d\u6587-\U0001f600", "aaaaaaaa", "eight888", "line\nbreak&amp;", "x<redacted>y", "9-letters",
)
PARTS = (
    "", " ", "the parcel ", "https://shop.test/a?page=", "&next=", "\\n", "\\q", '"', "{", "}", ": ", "<redacted>", "\\u00e9", "\n",
)


def _absent(count):
    """Values that no text here holds: every one has a '~' in each run of three characters."""
    generator = random.Random(11)
    return ["~".join(generator.choice(LETTERS) + generator.choice(LETTERS) for _ in range(12)) for _ in range(count)]


def _spellings(value):
    escaped = json.dumps(value)[1:-1]
    return (value, escaped, json.dumps(escaped)[1:-1], "".join("\\u%04x" % ord(c) if ord(c) < 0x10000 else c for c in value),
            quote(value, safe=""), value[:-1], value[1:], value + value[3:])


def _texts(count):
    generator = random.Random(7)
    for number in range(count):
        pieces = []
        for _ in range(generator.randrange(1, 7)):
            pieces += [generator.choice(PARTS), generator.choice(_spellings(generator.choice(AIMED)))]
        text = "".join(pieces)
        yield (text, json.dumps({"text": text}), json.dumps({"text": text})[:-9])[number % 3]


def _sent(text):
    return dict(_privacy.sanitize_span(ReadableSpan(name="call", attributes={"input.value": text, "note": [text]})).attributes)


@pytest.fixture
def known(monkeypatch):
    monkeypatch.setattr(_privacy, "_KNOWN", _privacy._KnownSecrets())
    return _privacy.register_secret


def test_the_most_values_give_the_result_of_the_few_that_occur(known):
    texts = list(_texts(300))
    for value in AIMED:
        known(value)
    few = [_sent(text) for text in texts]
    for value in _absent(_privacy.SECRET_LIMIT - len(AIMED)):
        known(value)
    assert len(_privacy._KNOWN.snapshot()) == _privacy.SECRET_LIMIT
    assert sum("<redacted>" in str(sent) for sent in few) > 100
    for text, sent in zip(texts, few):
        assert _sent(text) == sent, text


@pytest.mark.parametrize("before", range(7))
@pytest.mark.parametrize("length", [8, 9, 10, 11])
def test_a_value_is_found_at_every_position(known, before, length):
    for value in _absent(_privacy.SECRET_LIMIT - 1):
        known(value)
    value = LETTERS[:length]
    known(value)
    for after in range(4):
        assert _sent("-" * before + value + "-" * after)["note"] == ("-" * before + "<redacted>" + "-" * after,)


def test_a_value_registered_between_two_spans_counts_for_the_second(known):
    for value in _absent(_privacy.SECRET_LIMIT):
        known(value)
    assert _sent("the late-value-0002")["note"] == ("the late-value-0002",)
    known("late-value-0002")
    assert _sent("the late-value-0002")["note"] == ("the <redacted>",)


def _calls(function):
    """How many functions, built-in ones too, a call of function calls: its work, on a fast and on a slow machine alike."""
    count = 0

    def profile(frame, event, _):
        nonlocal count
        count += event in ("call", "c_call")

    before = sys.getprofile()
    sys.setprofile(profile)
    try:
        function()
    finally:
        sys.setprofile(before)
    return count


@pytest.mark.parametrize("text", [
    "ok",
    "Where is my parcel?",
    json.dumps({"messages": [{"role": "user", "content": 'Where is "my" parcel?\n'}] * 4}),
    "https://shop.test/orders?page=2",
    "\\q" * 200,
], ids=["word", "sentence", "json", "address", "escapes"])
def test_the_work_for_a_text_hardly_grows_with_the_number_of_values(known, text):
    first, second, *others = _absent(_privacy.SECRET_LIMIT)
    known(first)
    known(second)
    _sent(text)
    few = _calls(lambda: _sent(text))
    for value in others:
        known(value)
    _sent(text)
    assert 0 < _calls(lambda: _sent(text)) < 2 * few
