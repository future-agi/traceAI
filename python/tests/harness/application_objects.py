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
from collections.abc import Mapping
from enum import Enum
from typing import Any

import pytest
from pydantic import BaseModel, Field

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


class NoText:
    def __init__(self):
        self.detail = NOT_IN_TEXT

    def __repr__(self):
        raise RuntimeError("synthetic")


class City(BaseModel):
    """A model that is recorded as JSON, without the fields it leaves out itself."""

    name: str = "Rome"
    size: str = Field(default=NOT_IN_TEXT, repr=False)
    owner: str = Field(default=NOT_IN_TEXT, exclude=True)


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
    pytest.param(NoText(), "<NoText>", "<NoText>", id="without-text"),
]


def assert_not_opened(attributes):
    """No attribute of the span holds what the object does not write itself."""
    opened = {name: value for name, value in attributes.items() if NOT_IN_TEXT in str(value)}
    assert not opened, f"an object of the application was opened in {sorted(opened)}"
