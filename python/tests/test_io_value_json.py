"""The JSON of an input or output does not depend on the kind of its keys."""

import json
from datetime import date

import pytest
from pydantic import BaseModel, Field

from fi_instrumentation.instrumentation._attributes import get_input_attributes, get_output_attributes


class City(BaseModel):
    name: str = "Rome"
    note: str = Field(default="internal", exclude=True)


@pytest.mark.parametrize("attributes,name", [(get_input_attributes, "input.value"), (get_output_attributes, "output.value")])
def test_an_excluded_field_of_a_model_stays_out(attributes, name):
    cyclic = {"city": City()}
    cyclic["self"] = cyclic
    assert json.loads(attributes({"a": City()})[name]) == {"a": {"name": "Rome"}}
    assert json.loads(attributes({date(2026, 1, 2): City()})[name]) == {"2026-01-02": {"name": "Rome"}}
    assert json.loads(attributes({date(2026, 1, 2): [{"b": City()}]})[name]) == {"2026-01-02": [{"b": {"name": "Rome"}}]}
    assert json.loads(attributes(cyclic)[name]) == {"city": {"name": "Rome"}, "self": "<circular reference>"}
