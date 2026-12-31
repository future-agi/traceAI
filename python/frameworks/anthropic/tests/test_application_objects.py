"""An object of the application is recorded with its text; types of the SDK and of pydantic as JSON."""

import dataclasses
import json
from collections.abc import Mapping
from contextlib import suppress
from typing import Any

import anthropic
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, Field

from traceai_anthropic import AnthropicInstrumentor

try:
    import httpx2 as httpx
except ImportError:
    import httpx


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
    size: int = Field(default=3, repr=False)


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


# The object, its str() and its repr(), which Python uses inside a model.
OBJECTS = [
    pytest.param(Store(), "Store(region='eu')", "Store(region='eu')", id="dataclass"),
    pytest.param(Client(), "client", "Client(...)", id="client"),
    pytest.param(Settings(), "Settings(...)", "Settings(...)", id="mapping"),
    pytest.param(Report(size=3), "a report", "Report(...)", id="model-with-own-text"),
    pytest.param(NoText(), "<NoText>", "<NoText>", id="without-text"),
]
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
        return span.attributes

    yield create
    instrumentor.uninstrument()
    provider.shutdown()


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_in_the_parameters(call, item, text, inside):
    attributes = call(metadata={"user_id": "u", "item": item, "list": [item, (item,)], "holder": Holder(item=item)})
    assert json.loads(attributes["gen_ai.request.parameters"])["metadata"] == {
        "user_id": "u", "item": text, "list": [text, [text]], "holder": {"item": inside},
    }


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_in_the_definition_of_a_tool(call, item, text, inside):
    tool = {"name": "f", "input_schema": {"type": "object", "default": item}}
    attributes = call(tools=[tool])
    recorded = {"name": "f", "input_schema": {"type": "object", "default": text}}
    assert json.loads(attributes["gen_ai.tool.definitions"]) == [recorded]
    assert json.loads(attributes["gen_ai.request.parameters"])["tools"] == [recorded]


def test_types_of_the_sdk_and_of_pydantic_stay_json(call):
    block = anthropic.types.ToolUseBlock(type="tool_use", id="1", name="f", input={"question": "hello"})
    attributes = call(
        messages=[{"role": "user", "content": "hello"}, {"role": "assistant", "content": [block]}],
        metadata={"user_id": "u", "city": City(name="Rome"), "block": block},
    )
    tool_call = "gen_ai.input.messages.1.message.tool_calls.0.tool_call."
    assert json.loads(attributes[tool_call + "function.arguments"]) == {"question": "hello"}
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert metadata["city"] == {"name": "Rome"}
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


def test_ordinary_values_stay_json(call):
    value = {"numbers": [1, 2.5, None, True], "tuple": (1, "a"), "nested": {"a": {"b": []}}, "bytes": b"abcd"}
    attributes = call(metadata=value)
    assert json.loads(attributes["gen_ai.request.parameters"])["metadata"] == {
        "numbers": [1, 2.5, None, True], "tuple": [1, "a"], "nested": {"a": {"b": []}}, "bytes": "<bytes len=4>",
    }
