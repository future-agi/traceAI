"""Typed values are recorded; an object of the application is not opened."""

import dataclasses
import functools
import json
import sys
from collections import OrderedDict, deque
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath
from types import MappingProxyType, SimpleNamespace
from typing import Any, Optional
from uuid import UUID

import dspy
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, HttpUrl, PostgresDsn

from traceai_dspy import DSPyInstrumentor

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from harness.application_objects import (  # noqa: E402
    CONTAINERS, NOT_IN_TEXT, OBJECTS, City, Color, Holder, Query, Row as DatabaseRow, Store, assert_not_opened, dead_reference,
)
from harness.application_texts import SILENT, SPOKEN, SilentChild  # noqa: E402
from harness.application_values import SHORTENED, Payment  # noqa: E402

OMITTED = "[object omitted]"


def fields_in_text(item):
    """A dataclass shows its fields, as in its text. DSPy spans leave out the text of any other object."""
    return {Store: {"region": "eu"}, DatabaseRow: {"id": 1}}.get(type(item), OMITTED)


@pytest.fixture
def record():
    """Run a module with a value as input and output, and read both from its span."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()

    class Program(dspy.Module):
        def forward(self, value):
            return dspy.Prediction(value=value)

    def run(value):
        assert Program()(value=value).value is value
        (span,) = exporter.get_finished_spans()
        assert_not_opened(span.attributes)
        given = json.loads(span.attributes["input.value"])
        given = given.get("kwargs", given)["value"]
        assert json.loads(span.attributes["output.value"]) == {"value": given}
        return given

    instrumentor.instrument(tracer_provider=provider)
    yield run
    instrumentor.uninstrument()
    provider.shutdown()


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_is_not_opened(record, item, text, inside):
    shown = fields_in_text(item)
    assert record({"item": item, "list": [item, (item,)], "n": 1}) == {"item": shown, "list": [shown, [shown]], "n": 1}


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_inside_a_model(record, item, text, inside):
    class Answer(BaseModel):
        name: str = "Rome"
        item: Any = None

    assert record(Answer(item=[item])) == {"name": "Rome", "item": [fields_in_text(item)]}


@pytest.mark.parametrize("item,inside", CONTAINERS)
def test_a_container_with_its_own_text_is_not_opened(record, item, inside):
    shown = {"item": OMITTED, "list": [OMITTED], "holder": {"item": OMITTED}}
    assert record({"item": item, "list": [item], "holder": Holder(item=item)}) == shown


@pytest.mark.parametrize("item,inside,value", SHORTENED)
def test_a_text_or_number_class_that_shortens_itself(record, item, inside, value):
    @dataclasses.dataclass
    class Order:
        item: Any

    shown = record({
        "item": item, "list": [item, {"item": item}], "keys": {item: 1}, "payment": Payment(item=item),
        "nested": Payment(item=[Payment(item=item)]), "order": Order(item),
    })
    assert shown == {
        "item": inside, "list": [inside, {"item": inside}], "keys": {inside: 1}, "payment": {"amount": 5, "item": inside},
        "nested": {"amount": 5, "item": [{"amount": 5, "item": inside}]}, "order": {"item": inside},
    }


class Markup(str):
    def __repr__(self):
        return f"Markup({super().__repr__()})"


def test_a_text_class_that_shows_its_value_stays_a_value(record):
    text = Markup("it's\na \"text\"")
    assert record({"text": text, "holder": Holder(item=text)}) == {"text": str(text), "holder": {"item": str(text)}}


def test_a_lazy_field_of_a_dataclass_is_not_read(record):
    # The field is in the text of the class, so only the value that the row holds can be recorded.
    @dataclasses.dataclass
    class User:
        id: int
        orders: list = None

    User.orders = Query()
    assert record([User(1), Holder(item=User(2))]) == [{"id": 1}, {"item": {"id": 2}}]


class Changing(dict):
    """A dict that another thread changes while it is read."""

    def items(self):
        raise RuntimeError("dictionary changed size during iteration")


def test_a_value_that_cannot_be_read_costs_no_other_value(record):
    value = {"first": 1, "gone": dead_reference(), "changing": Changing(a=1), "last": 2}
    assert record(value) == {"first": 1, "gone": OMITTED, "changing": OMITTED, "last": 2}


def test_a_model_of_the_old_pydantic(record):
    old = pytest.importorskip("pydantic.v1")

    class OldCity(old.BaseModel):
        name: str = "Rome"
        size: str = old.Field(NOT_IN_TEXT, repr=False)
        owner: str = old.Field(NOT_IN_TEXT, exclude=True)

    assert record(OldCity()) == {"name": "Rome"}


@pytest.mark.parametrize("item", [*SPOKEN, *SILENT])
def test_a_class_that_says_only_in_one_place_how_it_is_written(record, item):
    shown = {"region": "eu"} if type(item) is SilentChild else OMITTED
    assert record({"item": item, "list": [item], "holder": Holder(item=item)}) == {
        "item": shown, "list": [shown], "holder": {"item": shown},
    }


def test_reasoning_is_recorded_as_text(record):
    if not hasattr(dspy, "Reasoning"):
        pytest.skip("this release has no reasoning type")
    assert record([dspy.Reasoning(content="It's in Italy.\nSo Rome.")]) == ["It's in Italy.\nSo Rome."]


def test_the_token_of_a_logprob_is_recorded(record):
    entry = {"token": "Rome", "logprob": -0.1, "top_logprobs": [{"token": "Oslo", "logprob": -2.0}]}
    assert record({"content": [entry], "token": "synthetic"}) == {"content": [entry], "token": "__REDACTED__"}


def test_data_of_python_is_recorded(record):
    value = [deque([1, Store()]), range(3), SimpleNamespace(a=1, api_key="synthetic"), ValueError("no rows", 3), ValueError(Store())]
    assert record(value) == [
        [1, {"region": "eu"}], "range(0, 3)", {"a": 1, "api_key": "__REDACTED__"}, "ValueError('no rows', 3)", OMITTED,
    ]


def test_a_dict_with_other_keys_than_text(record):
    value = {date(2026, 1, 2): 1, Color.RED: 2, (1, "a"): 3, None: 4, 5: 6, "api_key": "synthetic"}
    assert record({"by": value}) == {
        "by": {"2026-01-02": 1, "Color.RED": 2, "(1, 'a')": 3, "null": 4, "5": 6, "api_key": "__REDACTED__"},
    }


def test_a_data_frame_is_recorded_with_its_text(record):
    pandas = pytest.importorskip("pandas")
    (shown,) = record([pandas.DataFrame({"city": ["Rome"], "n": [3]})])
    assert "city" in shown and "Rome" in shown


def test_a_class_of_attrs_shows_the_fields_in_its_text(record):
    attrs = pytest.importorskip("attrs")

    @attrs.define
    class Shop:
        name: str = "Rome"
        detail: str = attrs.field(default=NOT_IN_TEXT, repr=False)
        masked: str = attrs.field(default=NOT_IN_TEXT, repr=lambda value: "***")

    @attrs.define(repr=False)
    class SilentShop:
        detail: str = NOT_IN_TEXT

    assert record([Shop(), SilentShop()]) == [{"name": "Rome"}, OMITTED]


def test_a_database_model_is_recorded_as_json(record):
    sqlmodel = pytest.importorskip("sqlmodel")

    class Member(sqlmodel.SQLModel):
        name: str = "Ann"
        api_key: str = "synthetic"

    assert record(Member()) == {"name": "Ann", "api_key": "__REDACTED__"}


def test_a_dataclass_with_slots(record):
    @dataclasses.dataclass
    class Pair:
        __slots__ = ("left", "right")
        left: int
        right: int

    assert record(Pair(1, 2)) == {"left": 1, "right": 2}


class Row(BaseModel):
    id: int
    city: City
    next: Optional["Row"] = None
    api_key: str = "synthetic"


@dataclasses.dataclass
class OwnText:
    detail: str = NOT_IN_TEXT

    def __repr__(self):
        return "OwnText(...)"


class Count(int):
    def __str__(self):
        return "a count"


class Name(str):
    def __str__(self):
        return "a name"


def test_typed_values_are_recorded(record):
    assert record(Row(id=1, city=City(), next=Row(id=2, city=City()))) == {
        "id": 1, "city": {"name": "Rome"}, "api_key": "__REDACTED__",
        "next": {"id": 2, "city": {"name": "Rome"}, "next": None, "api_key": "__REDACTED__"},
    }


@pytest.mark.parametrize(
    "value,shown",
    [
        (date(2026, 1, 2), "2026-01-02"),
        (datetime(2026, 1, 2, 3, 4), "2026-01-02 03:04:00"),
        (Decimal("1.50"), "1.50"),
        (Color.RED, "Color.RED"),
        (PurePosixPath("/a/b"), "/a/b"),
        (UUID(int=1), "00000000-0000-0000-0000-000000000001"),
        ({"a"}, ["a"]),
        (frozenset({1}), [1]),
        (b"abcd", "<bytes len=4>"),
        (Count(3), "a count"),
        (Name("Rome"), "a name"),
        (OrderedDict(a=1), {"a": 1}),
        (MappingProxyType({"a": 1}), {"a": 1}),
        (OwnText(), OMITTED),
    ],
    ids=lambda value: type(value).__name__,
)
def test_plain_values_keep_their_value(record, value, shown):
    assert record([value]) == [shown]


def test_a_url_field_is_recorded_without_a_login(record):
    class Page(BaseModel):
        url: HttpUrl

    class Database(BaseModel):
        url: PostgresDsn

    pages = [Page(url="https://example.com/a"), Page(url="https://user:synthetic@example.com/a")]
    addresses = ["postgresql://h:5432/db", "postgresql://user:synthetic@h/db", "postgresql://a:1,user:synthetic@b:2/db"]
    assert record([*pages, *(Database(url=address) for address in addresses)]) == [
        {"url": "https://example.com/a"}, {"url": OMITTED},
        {"url": "postgresql://h:5432/db"}, {"url": OMITTED}, {"url": OMITTED},
    ]


def short(kind):
    """A decorator of the application that writes a class without its fields."""
    written = kind.__repr__

    @functools.wraps(written)
    def __repr__(self):
        return f"{type(self).__name__}(...)"

    kind.__repr__ = __repr__
    return kind


@short
@dataclasses.dataclass
class Account:
    name: str = "Rome"
    detail: str = NOT_IN_TEXT


class Tags(set):
    def __str__(self):
        return "tags"


class Queue(deque):
    def __str__(self):
        return "a queue"


@pytest.mark.parametrize("item", [Account(), Tags({NOT_IN_TEXT}), Queue([NOT_IN_TEXT])], ids=["decorated", "set", "deque"])
def test_an_object_that_the_application_writes_shortened(record, item):
    assert record([item, Holder(item=item)]) == [OMITTED, {"item": OMITTED}]


def test_numpy_values_are_recorded(record):
    numpy = pytest.importorskip("numpy")
    values = [numpy.int64(3), numpy.float32(0.5), numpy.bool_(True), numpy.array([1, 2])]
    assert record(values) == ["3", "0.5", "True", "[1 2]"]


def test_a_model_that_contains_itself(record):
    row = Row(id=1, city=City())
    row.next = row
    assert record({"row": row, "n": 1}) == {
        "row": {"id": 1, "city": {"name": "Rome"}, "next": OMITTED, "api_key": "__REDACTED__"}, "n": 1,
    }


def test_an_image_is_recorded_without_its_data(record):
    if not hasattr(dspy, "Image"):
        pytest.skip("this release has no images")
    data = "iVBORw0KGgo" * 40
    (shown,) = record([dspy.Image(url=f"data:image/png;base64,{data}")])
    assert isinstance(shown, str) and shown != OMITTED and data not in shown


def test_a_class_of_dspy_that_the_application_extends(record):
    if not hasattr(dspy, "History"):
        pytest.skip("this release has no history")

    class CustomHistory(dspy.History):
        detail: str = NOT_IN_TEXT

        def __repr__(self):
            return "CustomHistory(...)"

    assert record([CustomHistory(messages=[]), dspy.History(messages=[{"q": "a"}])]) == [OMITTED, {"messages": [{"q": "a"}]}]
