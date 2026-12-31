"""An object in a set is recorded with its repr, a plain value as it is."""

import json
from collections import namedtuple
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, IntEnum
from pathlib import PurePosixPath
from typing import Any, NamedTuple
from uuid import UUID

import pytest
from fi_instrumentation import FITracer, TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, ConfigDict, Field

WORD = "synthetic-word"


class Address(tuple):
    """As the address of SQLAlchemy: str() and the repr are different texts."""

    def __str__(self):
        return ":".join(self)

    def __repr__(self):
        return f"{self[0]}:***"


ADDRESS = Address(("u", WORD))


class NamedAddress(NamedTuple):
    user: str
    word: str

    def __repr__(self):
        return f"{self.user}:***"


class Word(str):
    def __repr__(self):
        return "Word(***)"


class InheritedWord(Word):
    pass


class Pin(int):
    def __repr__(self):
        return "Pin(***)"


class Share(float):
    def __repr__(self):
        return "Share(***)"


class Words(frozenset):
    def __repr__(self):
        return "Words(***)"


class Url:
    """As the URL of httpx: an object with two texts that is no tuple."""

    def __str__(self):
        return f"http://u:{WORD}@host"

    def __repr__(self):
        return "Url('http://u:[secure]@host')"


@dataclass(frozen=True)
class Login:
    user: str
    word: str = field(repr=False)


@dataclass(frozen=True)
class Holder:
    address: Any


class Account(BaseModel):
    model_config = ConfigDict(frozen=True)
    user: str
    word: str = Field(repr=False)


Pair = namedtuple("Pair", "name value")


class PlainTuple(tuple):
    pass


class PlainText(str):
    pass


class Color(str, Enum):
    RED = "red"


class Level(IntEnum):
    ONE = 1


class Kind(Enum):
    A = "a"


OBJECTS = [
    (ADDRESS, "u:***"),
    (NamedAddress("u", WORD), "u:***"),
    (Word(WORD), "Word(***)"),
    (InheritedWord(WORD), "Word(***)"),
    (Pin(777), "Pin(***)"),
    (Share(7.75), "Share(***)"),
    (Words({WORD}), "Words(***)"),
    (Url(), "Url('http://u:[secure]@host')"),
    (Login("u", WORD), "Login(user='u')"),
    (Holder(ADDRESS), "Holder(address=u:***)"),
    (Account(user="u", word=WORD), "Account(user='u')"),
    (("main", ADDRESS), ["main", "u:***"]),
    (Pair("main", ADDRESS), ["main", "u:***"]),
    (frozenset({ADDRESS}), ["u:***"]),
    ((1, (ADDRESS, 2)), [1, ["u:***", 2]]),
]
PLAIN = [
    ("text", "text"), (1, 1), (1.5, 1.5), (True, True), (None, None),
    (("a", 1), ["a", 1]), (Pair("a", 1), ["a", 1]), (PlainTuple(("a", 1)), ["a", 1]), (frozenset({1}), [1]),
    (PlainText("text"), "text"), (Color.RED, "red"), (Level.ONE, 1), (Kind.A, "Kind.A"),
    (datetime(2026, 1, 2), "2026-01-02T00:00:00"), (date(2026, 1, 2), "2026-01-02"),
    (UUID(int=5), "00000000-0000-0000-0000-000000000005"), (Decimal("1.5"), "1.5"), (PurePosixPath("/a"), "/a"),
]


def names(rows):
    return [type(item).__name__ + str(number) for number, (item, _) in enumerate(rows)]


@pytest.fixture
def record():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test"), config=TraceConfig())

    @tracer.chain
    def step(value):
        return value

    def run(value):
        exporter.clear()
        assert step(value) is value
        (span,) = exporter.get_finished_spans()
        return span.attributes

    return run


@dataclass
class Settings:
    urls: Any


FORMS = {
    "set": (lambda item: {item}, lambda text: [text]),
    "frozenset": (lambda item: frozenset({item}), lambda text: [text]),
    "in a dictionary": (lambda item: {"urls": {item}}, lambda text: {"urls": [text]}),
    "in a list": (lambda item: [{item}], lambda text: [[text]]),
    "in a dataclass": (lambda item: Settings({item}), lambda text: {"urls": [text]}),
    "next to a date as key": (
        lambda item: {"urls": {item}, date(2026, 1, 2): 3},
        lambda text: {"urls": [text], "2026-01-02": 3},
    ),
}


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("item, text", OBJECTS, ids=names(OBJECTS))
def test_an_object_in_a_set_is_recorded_with_its_repr(record, form, item, text):
    make, expected = FORMS[form]
    attributes = record(make(item))
    assert WORD not in str(dict(attributes))
    for name in ("input.value", "output.value"):
        assert json.loads(attributes[name]) == expected(text)


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("item, value", PLAIN, ids=names(PLAIN))
def test_a_plain_value_in_a_set_is_recorded_as_it_is(record, form, item, value):
    make, expected = FORMS[form]
    attributes = record(make(item))
    for name in ("input.value", "output.value"):
        assert json.loads(attributes[name]) == expected(value)


@pytest.mark.parametrize("own", ["__repr__", "__str__"])
def test_a_set_class_with_its_own_text_is_recorded_with_it(record, own):
    cls = type("Secrets", (set,), {own: lambda self: "Secrets(***)"})
    attributes = record({"words": cls({WORD})})
    assert json.loads(attributes["input.value"]) == {"words": "Secrets(***)"}


def test_a_repr_that_fails_does_not_reach_the_call_or_show_the_fields(record):
    class Broken(tuple):
        def __repr__(self):
            raise RuntimeError("no repr")

    attributes = record({"values": {Broken((WORD,))}})
    assert json.loads(attributes["input.value"]) == {"values": ["<unprintable Broken>"]}


def test_the_address_of_sqlalchemy_in_a_set(record):
    make_url = pytest.importorskip("sqlalchemy.engine").make_url
    attributes = record({make_url(f"postgresql://u:{WORD}@host/db")})
    assert json.loads(attributes["input.value"]) == ["postgresql://u:***@host/db"]
