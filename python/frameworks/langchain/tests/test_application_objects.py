"""An object of the application is recorded with its text; types of LangChain, LangGraph and pydantic as JSON."""

import dataclasses
import json
from collections.abc import Mapping
from datetime import datetime
from enum import Enum
from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import tool
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

from traceai_langchain import LangChainInstrumentor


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


@pytest.fixture
def exported():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = LangChainInstrumentor()
    instrumentor.instrument(tracer_provider=provider)

    def read(name):
        (span,) = [span for span in exporter.get_finished_spans() if span.name == name]
        return span.attributes

    yield read
    instrumentor.uninstrument()
    provider.shutdown()


def step(function=lambda value: "ok"):
    return RunnableLambda(function).with_config(run_name="step")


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
