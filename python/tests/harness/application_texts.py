"""More objects of an application: their class says only in one place how they are written.

``assert_not_opened`` of ``application_objects`` holds for all of them when the object is a value of its own, in a
dict or in a list: an integration records their ``str()`` or leaves them out.
"""

import dataclasses

import pytest
from pydantic import BaseModel

from .application_objects import NOT_IN_TEXT


class Spoken(BaseModel):
    """Only ``str()`` leaves the field out."""

    region: str = "eu"
    detail: str = NOT_IN_TEXT

    def __str__(self):
        return "spoken"


class Speaks:
    def __str__(self):
        return "spoken"


class SpokenByParent(Speaks, BaseModel):
    detail: str = NOT_IN_TEXT


@dataclasses.dataclass
class SpokenRow:
    detail: str = NOT_IN_TEXT

    def __str__(self):
        return "spoken"


@dataclasses.dataclass(repr=False)
class Silent:
    """Its text is its class and an address."""

    detail: str = NOT_IN_TEXT


@dataclasses.dataclass
class Parent:
    region: str = "eu"


@dataclasses.dataclass(repr=False)
class SilentChild(Parent):
    """Its text has the fields of the parent only."""

    detail: str = NOT_IN_TEXT


SPOKEN = [
    pytest.param(Spoken(), id="model-with-str"),
    pytest.param(SpokenByParent(), id="model-with-str-of-a-parent"),
    pytest.param(SpokenRow(), id="dataclass-with-str"),
]
SILENT = [
    pytest.param(Silent(), id="dataclass-without-repr"),
    pytest.param(SilentChild(), id="child-without-repr"),
]
