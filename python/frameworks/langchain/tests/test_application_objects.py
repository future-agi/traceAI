"""An object of the application is recorded with its text; types of LangChain, LangGraph and pydantic as JSON."""

import dataclasses
import json
import sys
import weakref
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, time
from enum import Enum
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import BaseTool, tool
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, Field, HttpUrl, SecretStr

from fi_instrumentation import TraceConfig
from traceai_langchain import LangChainInstrumentor

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from harness.application_values import SHORTENED, Payment, assert_not_recorded  # noqa: E402


@dataclasses.dataclass(eq=False)
class Store:
    region: str = "eu"
    size: int = dataclasses.field(default=3, repr=False)


class Client:
    def __str__(self):
        return "client"

    def __repr__(self):
        return "Client(...)"

    def to_dict(self):
        return {"size": 3}

    dict = model_dump = to_dict


class Settings(Mapping):
    def __getitem__(self, name):
        return 3

    def __iter__(self):
        return iter(["size"])

    def __len__(self):
        return 1

    def __repr__(self):
        return "Settings(...)"


class City(BaseModel):
    name: str


class Report(BaseModel):
    size: int

    def __str__(self):
        return "a report"

    def __repr__(self):
        return "Report(...)"


class Holder(BaseModel):
    item: Any


class NoText:
    def __repr__(self):
        raise RuntimeError("synthetic")


class Color(Enum):
    RED = "red"


# The object, its str() and its repr(), which Python uses inside a message or a model.
OBJECTS = [
    (Store(), "Store(region='eu')", "Store(region='eu')"),
    (Client(), "client", "Client(...)"),
    (Settings(), "Settings(...)", "Settings(...)"),
    (Report(size=3), "a report", "Report(...)"),
    (NoText(), "<NoText>", "<NoText>"),
]
NAMES = ["dataclass", "client", "mapping", "model-with-own-text", "without-text"]


@contextmanager
def recording(**settings):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider, **settings)

    def find(name):
        (span,) = [span for span in exporter.get_finished_spans() if span.name == name]
        return span

    def read(name):
        return find(name).attributes

    read.status = lambda name: find(name).status
    try:
        yield read
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


@pytest.fixture
def exported():
    with recording() as read:
        yield read


def step(function=lambda value: "ok"):
    return RunnableLambda(function).with_config(run_name="step")


def output_after_a_failed_tool(value):
    """The recorded output of a step whose tool returned ``value``, which holds a failed tool message.

    The error is on the span of the tool. The step went on after it, so it is OK, but its output
    repeats the error: ``hide_error_details`` leaves it out.
    """

    @tool
    def lookup(question: str):
        """Look it up."""
        return value

    if hasattr(TraceConfig(), "hide_error_details"):
        with recording(config=TraceConfig(hide_error_details=True)) as hidden:
            step(lambda given: lookup.invoke(given)).invoke({"question": "hello"})
            assert hidden.status("step").is_ok and not hidden.status("lookup").is_ok
            assert "output.value" not in hidden("step") and "output.value" not in hidden("lookup")
    with recording() as exported:
        step(lambda given: lookup.invoke(given)).invoke({"question": "hello"})
        assert exported.status("lookup").description == "it failed"
        assert exported.status("step").is_ok
        return json.loads(exported("step")["output.value"])


@pytest.mark.parametrize("item,text,inside", OBJECTS, ids=NAMES)
def test_an_object_in_the_input_and_the_output_of_a_step(exported, item, text, inside):
    value = {"question": "hello", "item": item, "list": [item, (item, {"item": item})]}
    step(lambda value: value).invoke(value)
    recorded = {"question": "hello", "item": text, "list": [text, [text, {"item": text}]]}
    assert json.loads(exported("step")["input.value"]) == json.loads(exported("step")["output.value"]) == recorded


@pytest.mark.parametrize("item,text,inside", OBJECTS, ids=NAMES)
def test_an_object_inside_a_message_a_document_and_a_model(exported, item, text, inside):
    step().invoke({
        "messages": [HumanMessage("hello", additional_kwargs={"item": item}), ToolMessage("ok", tool_call_id="1", artifact=[item])],
        "document": Document(page_content="text", metadata={"item": item}),
        "holder": Holder(item=item),
    })
    recorded = json.loads(exported("step")["input.value"])
    assert recorded["messages"][0]["content"] == "hello"
    assert recorded["messages"][0]["additional_kwargs"] == {"item": inside}
    assert recorded["messages"][1]["artifact"] == [inside]
    assert recorded["document"] == {"page_content": "text", "metadata": {"item": inside}}
    assert recorded["holder"] == {"item": inside}


@pytest.mark.parametrize("item,text,inside", OBJECTS, ids=NAMES)
def test_an_object_in_the_metadata(exported, item, text, inside):
    step().invoke({"question": "hello"}, config={"metadata": {"item": item, "tenant": "acme"}})
    attributes = exported("step")
    assert json.loads(attributes["metadata"]) == {"item": text, "tenant": "acme"}
    assert (attributes["item"], attributes["tenant"]) == (text, "acme")


@pytest.mark.parametrize("item,text,inside", OBJECTS, ids=NAMES)
def test_an_object_of_a_tool(exported, item, text, inside):
    @tool
    def lookup(question: str):
        """Look it up."""
        return {"item": item}

    assert lookup.invoke({"question": "hello"}) == {"item": item}
    assert json.loads(exported("lookup")["output.value"]) == {"output": {"item": text}}


@pytest.mark.parametrize("item,text,inside", OBJECTS, ids=NAMES)
def test_an_object_that_is_the_whole_input(exported, item, text, inside):
    step().invoke(item)
    attributes = exported("step")
    assert json.loads(attributes["input.value"]) == {"input": text}


@pytest.mark.parametrize("item,text,inside", OBJECTS, ids=NAMES)
def test_an_object_in_the_state_of_a_graph(exported, item, text, inside):
    pytest.importorskip("langgraph")
    from langgraph.graph import START, StateGraph
    from typing_extensions import TypedDict

    class State(TypedDict, total=False):
        messages: list
        item: Any

    graph = StateGraph(State)
    graph.add_node("node", lambda state: {"messages": [HumanMessage("bye", id="2")]})
    graph.add_edge(START, "node")
    graph.compile().invoke({"messages": [HumanMessage("hello", id="1")], "item": item})
    recorded = {"messages": [{"role": "user", "content": "hello", "id": "1"}], "item": text}
    assert json.loads(exported("node")["input.value"]) == json.loads(exported("LangGraph")["input.value"]) == recorded


def test_the_types_of_a_graph_are_json(exported):
    types = pytest.importorskip("langgraph.types")
    command = types.Command(update={"messages": [HumanMessage("hello", id="1")], "item": Client()}, goto="next")
    step(lambda value: command).invoke({"interrupt": types.Interrupt(value={"city": City(name="Rome")})})
    attributes = exported("step")
    assert json.loads(attributes["input.value"])["interrupt"]["value"] == {"city": {"name": "Rome"}}
    output = json.loads(attributes["output.value"])["output"]
    assert output["update"] == {"messages": [{"role": "user", "content": "hello", "id": "1"}], "item": "Client(...)"}
    assert output["goto"] == "next"


class Lookup(BaseTool):
    name: str = "lookup"
    description: str = "Look it up."
    region: str = "the default region"

    def _run(self, question: str) -> str:
        return self.region


@pytest.mark.parametrize("module", ["app.tools", "langchain_tools"])
def test_a_tool_of_the_application_is_recorded_with_its_text(exported, monkeypatch, module):
    monkeypatch.setattr(Lookup, "__module__", module)
    lookup = Lookup()
    message = HumanMessage("hello", additional_kwargs={"tool": lookup})
    step().invoke({"tool": lookup, "tools": [lookup], "message": message, "holder": Holder(item=lookup)})
    attributes = exported("step")
    recorded = json.loads(attributes["input.value"])
    assert recorded["tool"] == str(lookup)
    assert recorded["tools"] == [str(lookup)]
    assert recorded["message"]["additional_kwargs"] == {"tool": repr(lookup)}
    assert recorded["holder"] == {"item": repr(lookup)}
    assert "the default region" not in attributes["input.value"]


@dataclasses.dataclass
class Row:
    """A row of a database: reading ``orders`` runs a query."""

    id: int
    orders: Any = dataclasses.field(default=None, repr=False)


class Query:
    def __init__(self):
        self.runs = 0

    def __get__(self, row, kind):
        self.runs += 1
        raise RuntimeError("the session is closed")

    def __set__(self, row, value):
        pass


class Closed(Mapping):
    """A mapping whose values can no longer be read."""

    def __getitem__(self, name):
        raise RuntimeError("closed")

    def __iter__(self):
        raise RuntimeError("closed")

    def __len__(self):
        return 1

    def __repr__(self):
        return "Closed(...)"


def test_the_fields_of_an_object_are_not_read(exported, monkeypatch):
    query = Query()
    monkeypatch.setattr(Row, "orders", query, raising=False)
    value = {"row": Row(1), "rows": [Row(2)], "closed": Closed(), "holder": Holder(item=Row(3))}
    assert step(lambda given: value).invoke(value) is value
    attributes = exported("step")
    recorded = {"row": "Row(id=1)", "rows": ["Row(id=2)"], "closed": "Closed(...)", "holder": {"item": "Row(id=3)"}}
    assert json.loads(attributes["input.value"]) == json.loads(attributes["output.value"]) == recorded
    assert query.runs == 0


@dataclasses.dataclass
class Slots:
    __slots__ = ("message",)
    message: Any


@pytest.mark.parametrize("container", [Slots, lambda message: Holder(item=message), lambda message: {"row": Closed(), "m": [message]}])
def test_a_tool_error_is_found_in_the_output(container):
    failed = ToolMessage("it failed", tool_call_id="1", status="error")
    assert output_after_a_failed_tool(container(failed))


class Lazy:
    """An object that loads what it stands for when it is asked for anything, also for its class. It cannot load."""

    def _load(self, *args):
        raise RuntimeError("synthetic")

    __class__ = property(_load)
    __str__ = __repr__ = __getattr__ = _load


class Changing(dict):
    """A dict that another thread changes while it is read."""

    def items(self):
        raise RuntimeError("dictionary changed size during iteration")

    values = items


@pytest.mark.parametrize("item,text", [
    pytest.param(Lazy(), "<Lazy>", id="lazy"),
    pytest.param(Changing(a=1), "<Changing>", id="changing"),
])
def test_an_object_that_cannot_be_read_costs_no_other_value(exported, item, text):
    value = {"question": "hello", "item": item, "list": [item, 1], "last": {"n": 2}}
    step(lambda given: value).invoke(value)
    attributes = exported("step")
    recorded = {"question": "hello", "item": text, "list": [text, 1], "last": {"n": 2}}
    assert json.loads(attributes["input.value"]) == json.loads(attributes["output.value"]) == recorded


@pytest.mark.parametrize("item", [
    pytest.param(Lazy(), id="lazy"),
    pytest.param(weakref.proxy(Store()), id="dead-reference"),
    pytest.param(Changing(a=1), id="changing"),
])
def test_a_tool_error_is_found_next_to_an_object_that_cannot_be_read(item):
    failed = ToolMessage("it failed", tool_call_id="1", status="error")
    assert output_after_a_failed_tool({"item": item, "messages": [item, failed], "after": 1})["after"] == 1


@pytest.mark.parametrize("message_id", [["a", 1], {"a": 1}, {1}], ids=["list", "dict", "set"])
def test_a_failed_tool_call_with_an_id_of_any_kind(message_id):
    failed = {"type": "tool", "status": "error", "content": "it failed", "name": "f", "id": message_id, "tool_call_id": message_id}
    assert output_after_a_failed_tool({"messages": [failed]})


def test_an_earlier_failed_tool_call_with_an_id_of_any_kind(exported):
    failed = {"type": "tool", "status": "error", "content": "it failed", "id": ["a", 1], "tool_call_id": ["a", 1]}
    step(lambda value: {**value, "answer": "ok"}).invoke({"messages": [failed]})
    assert exported.status("step").is_ok


class Address(tuple):
    def __repr__(self):
        return "db://user:***@host"


class Options(dict):
    def __repr__(self):
        return "Options(...)"


class Point(NamedTuple):
    x: int


def test_a_tuple_or_dict_class_with_its_own_text(exported):
    values = [Address(("user", "x")), Options(size=3), Point(1), OrderedDict(a=1)]
    recorded = ["db://user:***@host", "Options(...)", [1], {"a": 1}]
    step().invoke({"holder": Holder(item=values), "message": HumanMessage("hello", additional_kwargs={"values": values})})
    attributes = json.loads(exported("step")["input.value"])
    assert attributes["holder"] == {"item": recorded}
    assert attributes["message"]["additional_kwargs"] == {"values": recorded}


@pytest.mark.parametrize("item,inside,value", SHORTENED)
def test_a_text_or_number_class_that_shortens_itself(exported, item, inside, value):
    given = {
        "payment": Payment(item=item), "nested": Payment(item=[{"number": item}]), "keys": Payment(item={item: 1}),
        "message": HumanMessage("hello", additional_kwargs={"item": item}),
        "document": Document(page_content="text", metadata={"item": item}),
    }
    step(lambda value: value).invoke(given, config={"metadata": {"payment": Payment(item=item)}})
    attributes = exported("step")
    assert_not_recorded(attributes, value)
    recorded = json.loads(attributes["input.value"])
    assert recorded == json.loads(attributes["output.value"])
    assert recorded["payment"] == {"amount": 5, "item": inside}
    assert recorded["nested"]["item"] == [{"number": inside}]
    assert recorded["keys"]["item"] == {inside: 1}
    assert recorded["message"]["additional_kwargs"] == recorded["document"]["metadata"] == {"item": inside}


class Score(float):
    """A number that is written with its class, as the ones of numpy."""

    def __repr__(self):
        return f"Score({super().__repr__()})"


class Markup(str):
    def __repr__(self):
        return f"Markup({super().__repr__()})"


def test_a_text_or_number_class_that_shows_its_value_stays_a_value(exported):
    text = Markup("it's\na \"text\"")
    values = {"score": Score(0.87), "text": text, "empty": Markup("")}
    step().invoke({"document": Document(page_content="text", metadata=values), "holder": Holder(item=values)})
    recorded = json.loads(exported("step")["input.value"])
    assert recorded["document"]["metadata"] == recorded["holder"]["item"] == {"score": 0.87, "text": str(text), "empty": ""}


@dataclasses.dataclass(frozen=True)
class Pair:
    code: str = "synthetic-value"


KEYS = [
    ((None, ("api_key", "synthetic-value")), "<tuple>"), (frozenset({"synthetic-value"}), "<frozenset>"), (Pair(), "<Pair>"),
    (datetime(2026, 1, 2, 3), "2026-01-02 03:00:00"), (Color.RED, "Color.RED"), (b"ab", "b'ab'"),
]


@pytest.mark.parametrize("key,name", KEYS)
def test_a_key_that_is_not_text(exported, key, name):
    value = {"store": {key: {"n": 1}, "last": 2}}
    step(lambda value: value).invoke({**value, "document": Document(page_content="text", metadata=value), "model": Holder(item=value)})
    recorded = {"store": {name: {"n": 1}, "last": 2}}
    attributes = exported("step")
    for attribute in ("input.value", "output.value"):
        found = json.loads(attributes[attribute])
        assert found["store"] == recorded["store"]
        assert found["document"]["metadata"] == found["model"]["item"] == recorded
    assert "synthetic-value" not in str(dict(attributes))


def test_keys_with_the_same_name_keep_their_entries(exported):
    step().invoke({"store": {("a", 1): 1, ("b",): 2, "b": 3}})
    assert json.loads(exported("step")["input.value"]) == {"store": {"<tuple>": 1, "<tuple> 2": 2, "b": 3}}


class LibraryModel(BaseModel):
    """As the base class of SQLModel, which has its own ``__repr_args__``. The application wrote no text."""

    def __repr_args__(self):
        return [(name, value) for name, value in self.__dict__.items() if not name.startswith("_sa_")]


LibraryModel.__module__ = "sqlmodel.main"


@pytest.mark.parametrize("base", ["library-model", "sqlmodel"])
def test_a_sqlmodel_object_is_json(exported, base):
    base = LibraryModel if base == "library-model" else pytest.importorskip("sqlmodel").SQLModel

    class Hero(base):
        name: str = "Ann"
        code: str = Field(default="synthetic-value", exclude=True)

    step().invoke({"hero": Hero(), "holder": Holder(item=[Hero()])})
    assert json.loads(exported("step")["input.value"]) == {"hero": {"name": "Ann"}, "holder": {"item": [{"name": "Ann"}]}}


def test_the_types_of_pydantic_fields_in_a_model(exported):
    class Page(BaseModel):
        url: HttpUrl
        opens: time
        code: SecretStr

    step().invoke({"page": Page(url="https://example.com/a", opens=time(3, 4), code="synthetic")})
    assert json.loads(exported("step")["input.value"]) == {
        "page": {"url": "https://example.com/a", "opens": "03:04:00", "code": "**********"},
    }


def test_ordinary_values_stay_json(exported):
    value = {
        "city": City(name="Rome"), "numbers": [1, 2.5, None, True], "tuple": (1, "a"), "nested": {"a": {"b": []}}, "none": None,
        1: "one", None: "nothing", "date": datetime(2026, 1, 2, 3, 4), "color": Color.RED, "set": {"a"}, "bytes": b"abcd",
    }
    step().invoke(value)
    assert json.loads(exported("step")["input.value"]) == {
        "city": {"name": "Rome"}, "numbers": [1, 2.5, None, True], "tuple": [1, "a"], "nested": {"a": {"b": []}}, "none": None,
        "1": "one", "null": "nothing", "date": "2026-01-02 03:04:00", "color": "Color.RED", "set": "{'a'}", "bytes": "<bytes len=4>",
    }
