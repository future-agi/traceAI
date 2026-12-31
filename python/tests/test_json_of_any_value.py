"""``safe_json_dumps()`` writes any value and does not raise; an ordinary value is what ``json.dumps()`` writes."""

import json
import random
import sys
import time
from collections import OrderedDict, namedtuple
from datetime import date
from decimal import Decimal
from enum import Enum

import pytest
from fi_instrumentation import safe_json_dumps
from pydantic import BaseModel


class Color(Enum):
    RED = "red"


class Key:
    def __init__(self, text="a key"):
        self.text, self.asked = text, 0

    def __str__(self):
        self.asked += 1
        if self.text is None:
            raise RuntimeError("synthetic")
        return self.text


class CardNumber(str):
    def __repr__(self):
        return "CardNumber('***')"


class Unreadable(dict):
    def items(self):
        raise RuntimeError("synthetic")


class Encoder(json.JSONEncoder):
    def iterencode(self, *args, **kwargs):
        raise RuntimeError("synthetic")


class Settings(BaseModel):
    region: str = "eu"
    api_key: str = "synthetic-value"


Point = namedtuple("Point", "x y")


def read(value, **options):
    return json.loads(safe_json_dumps(value, **options))


@pytest.mark.parametrize("key,name", [
    (("a", 1), "('a', 1)"), (b"ab", "b'ab'"), (date(2026, 1, 2), "2026-01-02"), (Color.RED, "Color.RED"), (Decimal("1.5"), "1.5"),
    (frozenset({1}), "frozenset({1})"), (Key(), "a key"), (Key(None), "<Key>"), ((CardNumber("4242"), 1), "(CardNumber('***'), 1)"),
])
def test_a_key_that_is_not_text(key, name):
    assert read({key: 1, "b": [2]}) == {name: 1, "b": [2]}
    nested = {"first": 1, "list": [{key: {key: (1, 2)}}], 3: None, None: True, "last": "x"}
    assert read(nested) == {"first": 1, "list": [{name: {name: [1, 2]}}], "3": None, "null": True, "last": "x"}
    assert list(read(nested)) == ["first", "list", "3", "null", "last"]


def test_keys_with_the_same_text_keep_their_entries():
    assert read({Key("k"): 1, "k": 2, Key("k"): 3}) == {"k": 1, "k (2)": 2, "k (3)": 3}
    assert len(read({Key(None): number for number in range(5_000)})) == 5_000


def test_an_object_is_asked_for_its_text_once():
    key, item = Key(), Key("an item")
    assert read({"item": item, key: 1}) == {"item": "an item", "a key": 1}
    assert (key.asked, item.asked) == (1, 1)


def test_an_object_that_has_no_text():
    assert read({"a": 1, "item": Key(None), "b": 2}) == {"a": 1, "item": "<Key>", "b": 2}
    assert read({"a": 1, "item": Unreadable(b=1), "c": 2}) == {"a": 1, "item": "<Unreadable>", "c": 2}


def test_a_value_that_contains_itself():
    value = {"a": 1, "list": [1]}
    value["self"] = value
    value["list"].append(value["list"])
    shared = {"n": 1}
    value["shared"] = [shared, shared]
    assert read(value) == {"a": 1, "list": [1, "<circular>"], "self": "<circular>", "shared": [{"n": 1}, {"n": 1}]}


def test_objects_that_all_refer_to_each_other():
    nodes = [{"name": number} for number in range(60)]
    for node in nodes:
        node["others"] = nodes
    started = time.process_time()
    assert read({"nodes": nodes})["nodes"][0]["name"] == 0
    assert time.process_time() - started < 20


@pytest.mark.parametrize("kind", ["list", "dict"])
def test_a_value_that_is_nested_deeply(kind):
    value = "end"
    for _ in range(100_000):
        value = [value] if kind == "list" else {"a": value}
    assert read({"first": 1, "deep": value, "last": 2})["last"] == 2
    value = 7
    for _ in range(300):
        value = {("a", 1): value}
    for _ in range(300):
        value = json.loads(safe_json_dumps(value))["('a', 1)"]
    assert value == 7


def test_with_little_room_on_the_stack():
    def at(depth):
        return at(depth - 1) if depth else safe_json_dumps({("a", 1): {"b": [1]}})

    frame, used = sys._getframe(), 0
    while frame:
        frame, used = frame.f_back, used + 1
    for room in (60, 90, 150):
        assert at(sys.getrecursionlimit() - used - room).startswith(("{", '"<'))


def test_numbers():
    long = 10 ** 5_000
    recorded = read({"long": long, long: 1, "short": 10 ** 30, ("a", 1): 2})
    assert (recorded["short"], recorded["('a', 1)"]) == (10 ** 30, 2) and int(recorded["long"], 0) == long
    assert safe_json_dumps([float("nan"), float("inf")]) == "[NaN, Infinity]"
    assert read([float("nan"), 1.5], allow_nan=False) == [None, 1.5]


def test_options_of_the_caller():
    value = {("b", 1): 1, "a": 2, None: 3, 4: 5, True: 6}
    assert list(read(value, sort_keys=True)) == ["('b', 1)", "4", "a", "null", "true"]
    assert "\n" in safe_json_dumps(value, indent=2)
    assert read({"a": 1}, cls=Encoder) == {"a": 1}


def test_a_model_next_to_such_a_key():
    recorded = read({"lm": {("a", 1): 1, "options": Settings()}, "city": Settings()})
    assert recorded["lm"].pop("('a', 1)") == 1
    assert recorded == read({"lm": {"options": Settings()}, "city": Settings()})
    assert "<redacted>" in recorded["lm"]["options"] and "synthetic-value" not in recorded["lm"]["options"]


def test_a_large_value():
    value = {("row", number): {"n": number, "tags": ["a", "b"]} for number in range(50_000)}
    started = time.process_time()
    assert len(read(value)) == 50_000
    assert time.process_time() - started < 10


def ordinary(pick, depth=0):
    kind = pick.randrange(14 if depth < 4 else 9)
    if kind >= 12:
        return tuple(ordinary(pick, depth + 1) for _ in range(pick.randrange(4)))
    if kind >= 9:
        keys = [pick.choice(["a", "é\n", "\"q\"", 1, 2.5, None, True, "", "名"]) for _ in range(pick.randrange(5))]
        return pick.choice([dict, OrderedDict])((key, ordinary(pick, depth + 1)) for key in keys)
    return [
        None, True, pick.randrange(-(10 ** 20), 10 ** 20), pick.random() * 10 ** pick.randrange(-9, 20), float("nan"),
        "text \u2028 \U0001f600 \\ / \x00" * pick.randrange(3), date(2026, 1, pick.randrange(1, 28)), Point(1, "y"), Color.RED,
    ][kind]


def test_ordinary_values_stay_the_same():
    pick = random.Random(7)
    for _ in range(5_000):
        value = [ordinary(pick), {"a": ordinary(pick)}]
        assert safe_json_dumps(value) == json.dumps(value, default=str, ensure_ascii=False)
