"""Text and number classes of an application that write themselves shortened, and models that hold them.

Python calls ``repr()`` for a value inside a list, a dict or a model, so there these classes decide what is written.
A plain list or dict of the application is JSON and has the value, as the request that is sent.
"""

from typing import Any

import pytest
from pydantic import BaseModel

CARD = "4242-value-of-the-card"
PIN = 99887766


class CardNumber(str):
    def __repr__(self):
        return "CardNumber('***')"


class Pin(int):
    def __repr__(self):
        return "Pin(***)"


class Payment(BaseModel):
    amount: int = 5
    item: Any


# The value, what is written for it inside another object, and what no attribute has then.
SHORTENED = [
    pytest.param(CardNumber(CARD), "CardNumber('***')", CARD, id="text"),
    pytest.param(Pin(PIN), "Pin(***)", str(PIN), id="number"),
]


def assert_not_recorded(attributes, value):
    recorded = sorted(name for name, recorded in attributes.items() if value in str(recorded))
    assert not recorded, f"the full value is in {recorded}"
