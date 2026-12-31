"""An object of the application is recorded with its text; types of the SDK and of pydantic as JSON."""

import dataclasses
import json
import sys
from contextlib import suppress
from pathlib import Path

import cohere
import httpx
import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, Field, field_serializer

from traceai_cohere import CohereInstrumentor

from .test_sdk_coverage import client_class, payload

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from harness.application_objects import (  # noqa: E402
    CONTAINERS, NOT_IN_TEXT, OBJECTS, City, Holder, Turn, assert_not_opened,
)

TOOL = "gen_ai.tool.definitions.0.tool.json_schema"
DOCUMENT = "reranker.input_documents.0.document.content"
MESSAGE = "gen_ai.input.messages.0.message."


@pytest.fixture
def call():
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = CohereInstrumentor()

    def run(version, operation, **request):
        privacy = request.pop("privacy", {})
        instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**privacy))
        body = payload(version, operation)
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=body))
        with httpx.Client(transport=transport) as http:
            client = client_class(version, False)(api_key="k", httpx_client=http)
            # The SDK itself cannot send some of the objects; the span is recorded in both cases.
            with suppress(Exception):
                getattr(client, operation)(model="m", **request)
        (span,) = exporter.get_finished_spans()
        assert_not_opened(span.attributes)
        return span.attributes

    yield run
    instrumentor.uninstrument()
    provider.shutdown()


def chat(version, **request):
    return {**({"message": "hello"} if version == 1 else {"messages": [{"role": "user", "content": "hello"}]}), **request}


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_as_a_tool(call, version, item, text, inside):
    attributes = call(version, "chat", **chat(version, tools=[item]))
    assert json.loads(attributes[TOOL]) == text


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_as_a_document(call, version, item, text, inside):
    attributes = call(version, "rerank", query="q", documents=[item, "a text"])
    assert attributes[DOCUMENT] == text
    assert attributes[DOCUMENT.replace(".0.", ".1.")] == "a text"


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_inside_a_model(call, version, item, text, inside):
    attributes = call(version, "rerank", query="q", documents=[Holder(item={"list": [item]})])
    assert json.loads(attributes[DOCUMENT]) == {"item": {"list": [inside]}}


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_as_a_message_and_as_a_part_of_one(call, item, text, inside):
    content = [{"type": "text", "text": "hello"}, item]
    attributes = call(2, "chat", messages=[{"role": "user", "content": content}, item])
    recorded = [{"type": "text", "text": "hello"}, text]
    assert json.loads(attributes["input.value"]) == [{"role": "user", "content": recorded}, text]
    assert json.loads(attributes[MESSAGE + "content"]) == recorded


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_in_a_part_stays_out_when_images_are_hidden(call, item, text, inside):
    attributes = call(2, "chat", messages=[{"role": "user", "content": [item]}], privacy={"hide_input_images": True})
    assert json.loads(attributes[MESSAGE + "content"]) == ["__REDACTED__"]


@pytest.mark.parametrize("item,inside", CONTAINERS)
def test_a_container_with_its_own_text_in_a_request(call, item, inside):
    parameters = {"type": "object", "default": [item]}
    message = {"role": "user", "content": [{"type": "text", "text": "hello", "source": item}]}
    attributes = call(2, "chat", messages=[message], tools=[{"type": "function", "function": {"name": "f", "parameters": parameters}}])
    assert json.loads(attributes["input.value"])[0]["content"][0]["source"] == inside
    assert json.loads(attributes[TOOL])["function"]["parameters"] == {"type": "object", "default": [inside]}


@pytest.mark.parametrize("item,inside", CONTAINERS)
def test_a_container_with_its_own_text_in_a_document(call, item, inside):
    attributes = call(1, "rerank", query="q", documents=[{"text": "a", "source": item}, Holder(item=item)])
    assert json.loads(attributes[DOCUMENT]) == {"text": "a", "source": inside}
    assert json.loads(attributes[DOCUMENT.replace(".0.", ".1.")]) == {"item": inside}


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_inside_a_dict(call, item, text, inside):
    attributes = call(1, "rerank", query="q", documents=[{"text": "a", "source": item}])
    assert json.loads(attributes[DOCUMENT]) == {"text": "a", "source": text}


@dataclasses.dataclass
class Message:
    role: str
    content: object
    note: str = "not a field of a message"


@dataclasses.dataclass
class Part:
    type: str
    text: str = None
    image_url: object = None


def test_a_message_of_the_application_keeps_the_fields_of_a_message(call):
    image = Part("image_url", image_url={"url": "https://example.com/a.png"})
    attributes = call(2, "chat", messages=[Message("user", [Part("text", "hello"), image])])
    content = [{"type": "text", "text": "hello"}, {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]
    assert json.loads(attributes["input.value"]) == [{"role": "user", "content": content}]
    assert attributes[MESSAGE + "role"] == "user"
    assert json.loads(attributes[MESSAGE + "content"]) == content


def test_a_message_with_its_own_text_is_read_as_a_message(call):
    attributes = call(2, "chat", messages=[Turn(), Turn(role="assistant", content=[{"type": "text", "text": "hi"}])])
    assert json.loads(attributes["input.value"]) == [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
    ]
    assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("user", "hello")


def test_a_model_with_a_serializer_is_recorded_as_it_is_sent(call):
    class Account(BaseModel):
        name: str = "Rome"
        number: str = NOT_IN_TEXT

        @field_serializer("number")
        def mask(self, value):
            return "***"

    attributes = call(1, "rerank", query="q", documents=[Account(), {"text": "a"}])
    assert json.loads(attributes[DOCUMENT]) == {"name": "Rome", "number": "***"}


def test_a_class_of_the_sdk_that_the_application_extends(call):
    if not hasattr(cohere, "ToolV2"):
        pytest.skip("this SDK has no types for v2")

    class CustomTool(cohere.ToolV2):
        detail: str = Field(default=NOT_IN_TEXT, repr=False)

        def __str__(self):
            return "a tool"

        def __repr__(self):
            return "CustomTool(...)"

    tool = CustomTool()
    attributes = call(2, "chat", messages=[{"role": "user", "content": "hello", "extra": Holder(item=tool)}], tools=[tool])
    assert json.loads(attributes[TOOL]) == "a tool"


def test_types_of_the_sdk_and_of_pydantic_stay_json(call):
    attributes = call(1, "rerank", query="q", documents=[{"text": "a dict"}, City()])
    assert json.loads(attributes[DOCUMENT]) == {"text": "a dict"}
    assert json.loads(attributes[DOCUMENT.replace(".0.", ".1.")]) == {"name": "Rome"}


def test_a_message_and_a_tool_of_the_sdk_stay_json(call):
    if not hasattr(cohere, "ToolV2"):
        pytest.skip("this SDK has no types for v2")
    function = cohere.ToolV2Function(name="f", description="d", parameters={"type": "object"})
    message = cohere.UserChatMessageV2(content=[cohere.TextContent(text="hello")])
    attributes = call(2, "chat", messages=[message], tools=[cohere.ToolV2(function=function)])
    assert json.loads(attributes[TOOL]) == {
        "type": "function", "function": {"name": "f", "description": "d", "parameters": {"type": "object"}},
    }
    assert json.loads(attributes["input.value"]) == [{"role": "user", "content": [{"type": "text", "text": "hello"}]}]
