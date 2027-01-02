"""Objects of an application, and how a span records them.

One list for every package. An integration records dicts, lists, pydantic models and the types of its SDK as JSON,
and every other object with its own text: it never reads the fields of an object or calls its ``to_dict()``,
``dict()`` or ``model_dump()``. A package that turns values of the application into JSON runs these cases in its tests:

    sys.path.insert(0, <python/tests>)
    from harness.application_objects import OBJECTS, assert_not_opened

    @pytest.mark.parametrize("item,text,inside", OBJECTS)
    def test_an_object_in_a_parameter(item, text, inside): ...

Each case is the object, its ``str()``, and its ``repr()``, which Python uses inside a list, a dict or a model.
"""

import dataclasses
import sys
import weakref
from collections.abc import Mapping
from enum import Enum
from typing import Any

import pytest
from pydantic import BaseModel, Field, computed_field

# The objects hold this value and do not have it in their text.
NOT_IN_TEXT = "value-that-the-object-does-not-write"


@dataclasses.dataclass(eq=False)
class Store:
    region: str = "eu"
    detail: str = dataclasses.field(default=NOT_IN_TEXT, repr=False)


class Plain:
    """Only attributes, as most clients."""

    def __init__(self):
        self.detail = NOT_IN_TEXT

    def __repr__(self):
        return "Plain(...)"


class Client:
    """With methods that return its fields."""

    def __str__(self):
        return "client"

    def __repr__(self):
        return "Client(...)"

    def to_dict(self, *args, **kwargs):
        return {"detail": NOT_IN_TEXT}

    dict = model_dump = to_dict


class Settings(Mapping):
    def __getitem__(self, name):
        if name != "detail":
            raise KeyError(name)
        return NOT_IN_TEXT

    def __iter__(self):
        return iter(["detail"])

    def __len__(self):
        return 1

    def __repr__(self):
        return "Settings(...)"


class Report(BaseModel):
    """A model whose class says how it is written."""

    detail: str = NOT_IN_TEXT

    def __str__(self):
        return "a report"

    def __repr__(self):
        return "Report(...)"


def report_of(module):
    """The same model in a file or package whose name begins like the one of a library."""
    return type("Report", (Report,), {"__module__": module, "__str__": Report.__str__, "__repr__": Report.__repr__})()


class Turn(BaseModel):
    """A message of the application that also says how it is written."""

    role: str = "user"
    content: Any = "hello"
    detail: str = NOT_IN_TEXT

    def __str__(self):
        return "a turn"

    def __repr__(self):
        return "Turn(...)"


class NoText:
    def __init__(self):
        self.detail = NOT_IN_TEXT

    def __repr__(self):
        raise RuntimeError("synthetic")


class Lazy:
    """An object that loads what it stands for when it is asked for anything, also for its class. It cannot load."""

    def _load(self, *args):
        raise RuntimeError("synthetic")

    __class__ = property(_load)
    __str__ = __repr__ = __getattr__ = _load


def dead_reference():
    """A reference to an object that is gone: only its text can be read, and the text has an address."""
    return weakref.proxy(Plain())


class Preset(BaseModel):
    """A model that leaves fields with their default value out of its text, as LangChain's tools do."""

    detail: str = NOT_IN_TEXT

    def __repr_args__(self):
        return [(name, value) for name, value in super().__repr_args__() if value != type(self).model_fields[name].default]


class Query:
    """A field that runs a query when it is read, as the relationship of a database row."""

    read_by_tracing = False

    def __get__(self, row, kind=None):
        if row is None:
            return self
        # An SDK may read every field to send it. Only the integrations and the core must not.
        frame = sys._getframe(1)
        while frame and frame.f_globals.get("__name__") in ("copy", "dataclasses", "inspect", "json.encoder"):
            frame = frame.f_back
        if frame and frame.f_globals.get("__name__", "").startswith(("traceai_", "fi_instrumentation")):
            Query.read_by_tracing = True
        raise RuntimeError("the session is closed")

    def __set__(self, row, value):
        pass


@dataclasses.dataclass(eq=False)
class Row:
    id: int = 1
    orders: Any = dataclasses.field(default=None, repr=False)


Row.orders = Query()


class Address(tuple):
    """A tuple that hides a part of itself in its text, as the URL of a database driver."""

    def __repr__(self):
        return "db://user:***@host"


class Options(dict):
    def __repr__(self):
        return "Options(...)"


class City(BaseModel):
    """A model that is recorded as JSON, without the fields it leaves out itself and one that cannot be read."""

    name: str = "Rome"
    size: str = Field(default=NOT_IN_TEXT, repr=False)
    owner: str = Field(default=NOT_IN_TEXT, exclude=True)

    @computed_field
    @property
    def density(self) -> float:
        raise RuntimeError("synthetic")


class Holder(BaseModel):
    item: Any


class Color(Enum):
    RED = "red"


OBJECTS = [
    pytest.param(Store(), "Store(region='eu')", "Store(region='eu')", id="dataclass"),
    pytest.param(Plain(), "Plain(...)", "Plain(...)", id="attributes"),
    pytest.param(Client(), "client", "Client(...)", id="methods"),
    pytest.param(Settings(), "Settings(...)", "Settings(...)", id="mapping"),
    pytest.param(Report(), "a report", "Report(...)", id="model-with-own-text"),
    *(
        pytest.param(report_of(module), "a report", "Report(...)", id=f"model-in-{module}")
        for module in ("pydantic_models", "anthropic_app.models", "cohere_client", "dspy_programs", "langchain_tools")
    ),
    pytest.param(NoText(), "<NoText>", "<NoText>", id="without-text"),
    pytest.param(Lazy(), "<Lazy>", "<Lazy>", id="lazy-object"),
    pytest.param(Preset(), "", "Preset()", id="model-with-defaults"),
    pytest.param(Row(), "Row(id=1)", "Row(id=1)", id="lazy-field"),
]
# Containers with their own text, and that text. It counts inside a message, a document or a model.
CONTAINERS = [
    pytest.param(Address(("user", NOT_IN_TEXT)), "db://user:***@host", id="tuple"),
    pytest.param(Options(detail=NOT_IN_TEXT), "Options(...)", id="dict"),
]


def assert_not_opened(attributes):
    """No attribute of the span holds what the object does not write itself, and no lazy field was read."""
    opened = {name: value for name, value in attributes.items() if NOT_IN_TEXT in str(value)}
    assert not opened, f"an object of the application was opened in {sorted(opened)}"
    read, Query.read_by_tracing = Query.read_by_tracing, False
    assert not read, "tracing read a field that runs code of the application"
