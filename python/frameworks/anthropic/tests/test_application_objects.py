"""An object of the application is recorded with its text; types of the SDK and of pydantic as JSON."""

import json
import sys
from contextlib import suppress
from pathlib import Path

import anthropic
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import Field

from traceai_anthropic import AnthropicInstrumentor

try:
    import httpx2 as httpx
except ImportError:
    import httpx


sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from harness.application_objects import (  # noqa: E402
    CONTAINERS, NOT_IN_TEXT, OBJECTS, City, Holder, Turn, assert_not_opened, dead_reference,
)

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


@pytest.mark.parametrize("item,inside", CONTAINERS)
def test_a_container_with_its_own_text_inside_a_model(call, item, inside):
    attributes = call(metadata={"holder": Holder(item=[item])})
    assert json.loads(attributes["gen_ai.request.parameters"])["metadata"] == {"holder": {"item": [inside]}}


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
    assert metadata == {"item": "a block", "holder": {"item": "CustomBlock(...)"}}


def test_a_message_with_its_own_text_is_read_as_a_message(call):
    attributes = call(messages=[Turn(), Turn(role="assistant", content=[{"type": "text", "text": "hi"}])])
    assert attributes["gen_ai.input.messages.0.message.role"] == "user"
    assert attributes["gen_ai.input.messages.0.message.content"] == "hello"
    assert attributes["gen_ai.input.messages.1.message.role"] == "assistant"
    assert "hi" in str({key: value for key, value in attributes.items() if key.startswith("gen_ai.input.messages.1.")})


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


class Changing(dict):
    """A dict that another thread changes while it is read."""

    def items(self):
        raise RuntimeError("dictionary changed size during iteration")


def test_a_value_that_cannot_be_read_costs_no_other_value(call):
    attributes = call(metadata={"first": 1, "gone": dead_reference(), "changing": Changing(a=1), "last": 2})
    metadata = json.loads(attributes["gen_ai.request.parameters"])["metadata"]
    assert (metadata["first"], metadata["changing"], metadata["last"]) == (1, "<Changing>", 2)
    assert metadata["gone"].startswith("<")


def test_ordinary_values_stay_json(call):
    value = {"numbers": [1, 2.5, None, True], "tuple": (1, "a"), "nested": {"a": {"b": []}}, "bytes": b"abcd"}
    attributes = call(metadata=value)
    assert json.loads(attributes["gen_ai.request.parameters"])["metadata"] == {
        "numbers": [1, 2.5, None, True], "tuple": [1, "a"], "nested": {"a": {"b": []}}, "bytes": "<bytes len=4>",
    }
