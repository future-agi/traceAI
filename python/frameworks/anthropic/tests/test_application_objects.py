"""An object of the application, also a pydantic model, is recorded with its text; types of the SDK as JSON."""

import json
import sys
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any, Dict, NamedTuple

import anthropic
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, Field, RootModel

from traceai_anthropic import AnthropicInstrumentor

try:
    import httpx2 as httpx
except ImportError:
    import httpx


sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from harness.application_objects import (  # noqa: E402
    CONTAINERS, NOT_IN_TEXT, OBJECTS, Holder, Turn, assert_not_opened, dead_reference,
)
from harness.application_values import SHORTENED, Payment, assert_not_recorded  # noqa: E402

MESSAGE = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "content": [{"type": "text", "text": "hi"}],
    "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
}


@pytest.fixture(params=["messages", "beta"])
def call(request):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = AnthropicInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=MESSAGE))
    client = anthropic.Anthropic(api_key="k", max_retries=0, http_client=httpx.Client(transport=transport))
    messages = client.messages if request.param == "messages" else client.beta.messages

    def create(**values):
        # The SDK itself cannot send some of the objects; the span is recorded in both cases.
        with suppress(Exception):
            messages.create(**{"model": "m", "max_tokens": 5, "messages": [{"role": "user", "content": "hello"}], **values})
        (span,) = exporter.get_finished_spans()
        assert_not_opened(span.attributes)
        return span.attributes

    yield create
    instrumentor.uninstrument()
    provider.shutdown()


def block_with(**values):
    """A model of the SDK that holds values of the application."""
    return anthropic.types.ToolUseBlock(type="tool_use", id="1", name="f", input=values)


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_in_the_parameters(call, item, text, inside):
    attributes = call(metadata={"user_id": "u", "item": item, "list": [item, (item,)], "block": block_with(item=item)})
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert metadata.pop("block")["input"] == {"item": inside}
    assert metadata == {"user_id": "u", "item": text, "list": [text, [text]]}


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_inside_a_model_of_the_application(call, item, text, inside):
    holder = "<Holder>" if inside in ("<NoText>", "<Lazy>") else f"item={inside}"
    attributes = call(metadata={"holder": Holder(item=item), "list": [Holder(item=item)]})
    assert json.loads(attributes["gen_ai.request.parameters"])["metadata"] == {"holder": holder, "list": [holder]}


@pytest.mark.parametrize("item,inside,value", SHORTENED)
def test_a_text_or_number_class_inside_a_model(call, item, inside, value):
    payment = Payment(item=item)
    nested = Payment(item=[{"number": item}])
    attributes = call(
        metadata={"payment": payment, "nested": nested, "block": block_with(item=item, list=[item], dict={"a": item})},
        tools=[{"name": "f", "input_schema": {"type": "object", "default": payment}}],
        messages=[
            {"role": "user", "content": "Pay"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "f", "input": payment}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": [payment]}]},
        ],
    )
    assert_not_recorded(attributes, value)
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert metadata.pop("block")["input"] == {"item": inside, "list": [inside], "dict": {"a": inside}}
    assert metadata == {"payment": f"amount=5 item={inside}", "nested": f"amount=5 item=[{{'number': {inside}}}]"}


def test_a_generic_model_of_pydantic_is_a_model_of_the_application(call):
    attributes = call(metadata={"root": RootModel[Dict[str, int]]({"a": 1})})
    assert json.loads(attributes["gen_ai.request.parameters"])["metadata"] == {"root": "root={'a': 1}"}


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_in_the_definition_of_a_tool(call, item, text, inside):
    tool = {"name": "f", "input_schema": {"type": "object", "default": item}}
    attributes = call(tools=[tool])
    recorded = {"name": "f", "input_schema": {"type": "object", "default": text}}
    assert json.loads(attributes["gen_ai.tool.definitions"]) == [recorded]
    assert json.loads(attributes["gen_ai.request.parameters"])["tools"] == [recorded]


@pytest.mark.parametrize("item,inside", CONTAINERS)
def test_a_container_with_its_own_text_inside_a_model(call, item, inside):
    attributes = call(metadata={"holder": Holder(item=[item]), "block": block_with(items=[item])})
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert metadata["holder"] == f"item=[{inside}]"
    assert metadata["block"]["input"] == {"items": [inside]}


class CustomBlock(anthropic.types.TextBlock):
    """A block of the SDK, extended by the application."""

    detail: str = Field(default=NOT_IN_TEXT, repr=False)

    def __str__(self):
        return "a block"

    def __repr__(self):
        return "CustomBlock(...)"


def test_a_class_of_the_sdk_that_the_application_extends(call):
    block = CustomBlock(type="text", text="hello")
    content = [{"type": "text", "text": "question"}, {"type": "tool_result", "tool_use_id": "1", "content": [block]}]
    attributes = call(metadata={"item": block, "holder": Holder(item=block)}, messages=[{"role": "user", "content": content}])
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert metadata == {"item": "a block", "holder": "item=CustomBlock(...)"}


class Paragraph(BaseModel):
    """A content block of the application."""

    type: str = "text"
    text: str = "hi"
    detail: str = Field(default=NOT_IN_TEXT, repr=False)


class Note(BaseModel):
    """A message of the application that does not say how it is written."""

    role: str = "user"
    content: Any = "hello"
    detail: str = Field(default=NOT_IN_TEXT, repr=False)


@pytest.mark.parametrize("kind", [Turn, Note])
@pytest.mark.parametrize("block", [{"type": "text", "text": "hi"}, Paragraph()], ids=["dict", "model"])
def test_a_model_of_the_application_is_read_as_a_message(call, kind, block):
    attributes = call(messages=[kind(), kind(role="assistant", content=[block])])
    assert attributes["gen_ai.input.messages.0.message.role"] == "user"
    assert attributes["gen_ai.input.messages.0.message.content"] == "hello"
    assert attributes["gen_ai.input.messages.1.message.role"] == "assistant"
    assert "hi" in str({key: value for key, value in attributes.items() if key.startswith("gen_ai.input.messages.1.")})


def test_types_of_the_sdk_stay_json(call):
    block = block_with(question="hello")
    attributes = call(
        messages=[{"role": "user", "content": "hello"}, {"role": "assistant", "content": [block]}],
        metadata={"user_id": "u", "block": block},
    )
    tool_call = "gen_ai.input.messages.1.message.tool_calls.0.tool_call."
    assert json.loads(attributes[tool_call + "function.arguments"]) == {"question": "hello"}
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert {"type": "tool_use", "id": "1", "name": "f", "input": {"question": "hello"}}.items() <= metadata["block"].items()


def test_a_function_tool_of_the_sdk_stays_json(call):
    beta_tool = getattr(anthropic, "beta_tool", None)
    if beta_tool is None:
        pytest.skip("this SDK has no function tools")

    @beta_tool
    def lookup(question: str) -> str:
        """Look it up."""
        return "ok"

    (recorded,) = json.loads(call(tools=[lookup])["gen_ai.tool.definitions"])
    assert (recorded["name"], recorded["description"]) == ("lookup", "Look it up.")
    assert recorded["input_schema"]["required"] == ["question"]


class Changing(dict):
    """A dict that another thread changes while it is read."""

    def items(self):
        raise RuntimeError("dictionary changed size during iteration")


def test_a_value_that_cannot_be_read_costs_no_other_value(call):
    attributes = call(metadata={"first": 1, "gone": dead_reference(), "changing": Changing(a=1), "last": 2})
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert (metadata["first"], metadata["changing"], metadata["last"]) == (1, "<Changing>", 2)
    assert metadata["gone"].startswith("<")


class Color(Enum):
    RED = "red"


@dataclass(frozen=True)
class Pair:
    code: str = "synthetic-value"


class Point(NamedTuple):
    code: str = "synthetic-value"

    def __repr__(self):
        return f"at {self.code}"


@pytest.mark.parametrize("key,name", [
    ((None, ("api_key", "synthetic-value")), "<tuple>"), (frozenset({"synthetic-value"}), "<frozenset>"),
    (Pair(), "<Pair>"), (Point(), "<Point>"), (date(2026, 1, 2), "2026-01-02"), (Color.RED, "Color.RED"), (b"ab", "b'ab'"),
])
def test_a_key_that_is_not_text(call, key, name):
    value = {key: {"n": 1}, "last": 2}
    attributes = call(
        metadata={"store": value, "block": block_with(store=value)},
        tools=[{"name": "f", "input_schema": {"type": "object", "default": value}}],
        messages=[
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "f", "input": value}]},
        ],
    )
    recorded = {name: {"n": 1}, "last": 2}
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert metadata["store"] == metadata["block"]["input"]["store"] == recorded
    assert json.loads(attributes["gen_ai.tool.definitions"])[0]["input_schema"]["default"] == recorded
    assert "synthetic-value" not in str(dict(attributes))


def test_keys_with_the_same_name_keep_their_entries(call):
    attributes = call(metadata={"store": {("a", 1): 1, ("b",): 2, "b": 3}})
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert metadata == {"store": {"<tuple>": 1, "<tuple> 2": 2, "b": 3}}


def test_ordinary_values_stay_json(call):
    value = {"numbers": [1, 2.5, None, True], "tuple": (1, "a"), "nested": {"a": {"b": []}}, "bytes": b"abcd"}
    attributes = call(metadata=value)
    assert json.loads(attributes["gen_ai.request.parameters"])["metadata"] == {
        "numbers": [1, 2.5, None, True], "tuple": [1, "a"], "nested": {"a": {"b": []}}, "bytes": "<bytes len=4>",
    }
