"""An object of the application is recorded with its text; types of the SDK and of pydantic as JSON."""

import dataclasses
import json
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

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
    CONTAINERS, NOT_IN_TEXT, OBJECTS, City, Holder, Store, Turn, assert_not_opened, dead_reference,
)

TOOL = "gen_ai.tool.definitions.0.tool.json_schema"
DOCUMENT = "reranker.input_documents.0.document.content"
MESSAGE = "gen_ai.input.messages.0.message."


class Reply(BaseModel):
    """A message of the application."""

    role: str = "assistant"
    content: Any = None
    tool_calls: Any = None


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
        exporter.clear()
        run.sent = []

        def respond(sent):
            run.sent.append(json.loads(sent.content))
            return httpx.Response(200, json=body)

        transport = httpx.MockTransport(respond)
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
    attributes = call(2, "chat", messages=[message], tools=[cohere.ToolV2(type="function", function=function)])
    assert json.loads(attributes[TOOL]) == {
        "type": "function", "function": {"name": "f", "description": "d", "parameters": {"type": "object"}},
    }
    (recorded,) = json.loads(attributes["input.value"])
    assert recorded["role"] == "user"
    assert recorded["content"][0]["text"] == "hello"


def test_a_tool_of_the_v1_client_stays_json(call):
    city = cohere.ToolParameterDefinitionsValue(description="c", type="str", required=True)
    tool = cohere.Tool(name="f", description="d", parameter_definitions={"city": city})
    recorded = json.loads(call(1, "chat", message="hello", tools=[tool])[TOOL])
    assert (recorded["name"], recorded["description"]) == ("f", "d")
    assert recorded["parameter_definitions"]["city"].items() >= {"type": "str", "required": True}.items()


def test_a_model_of_the_old_pydantic(call):
    old = pytest.importorskip("pydantic.v1")

    class OldCity(old.BaseModel):
        name: str = "Rome"
        size: str = old.Field(NOT_IN_TEXT, repr=False)
        owner: str = old.Field(NOT_IN_TEXT, exclude=True)
        store: Any = None

    class OldReport(old.BaseModel):
        detail: str = NOT_IN_TEXT

        def __repr__(self):
            return "OldReport(...)"

        __str__ = __repr__

    attributes = call(1, "rerank", query="q", documents=[OldCity(store=Store()), OldReport()])
    assert json.loads(attributes[DOCUMENT]) == {"name": "Rome", "store": "Store(region='eu')"}
    assert attributes[DOCUMENT.replace(".0.", ".1.")] == "OldReport(...)"


class Loader:
    """A field that is loaded into the object when it is read, as a field of a database row."""

    reads = []

    def __init__(self, name):
        self.name = name

    def __get__(self, row, kind=None):
        if row is not None:
            Loader.reads.append(self.name)
            return vars(row).setdefault(self.name, NOT_IN_TEXT)
        return self


class LoadedLater:
    role, content, tool_calls, id = (Loader(name) for name in ("role", "content", "tool_calls", "id"))

    def __repr__(self):
        return "LoadedLater(...)"


@pytest.mark.parametrize("version,name", [(1, "chat_history"), (2, "messages")])
def test_tracing_loads_nothing_and_the_request_stays_the_same(call, version, name):
    row = LoadedLater()
    Loader.reads.clear()
    message = {"role": "USER", "message": "x"} if version == 1 else {"role": "user", "content": "x"}
    call(version, "chat", **chat(version, **{name: [row, message]}))
    assert Loader.reads == [] and vars(row) == {}
    assert call.sent[0][name][0] == {}


def test_a_database_row_is_not_loaded(call):
    sqlalchemy = pytest.importorskip("sqlalchemy")
    orm = pytest.importorskip("sqlalchemy.orm")

    class Base(orm.DeclarativeBase):
        pass

    class Entry(Base):
        __tablename__ = "entry"
        id: orm.Mapped[int] = orm.mapped_column(primary_key=True)
        role: orm.Mapped[str] = orm.mapped_column()
        content: orm.Mapped[str] = orm.mapped_column()

        def __repr__(self):
            return f"Entry({self.role!r})"

    engine, queries = sqlalchemy.create_engine("sqlite://"), []
    Base.metadata.create_all(engine)
    sqlalchemy.event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    with orm.Session(engine) as session:
        entry = Entry(id=1, role="user", content="hello")
        session.add(entry)
        session.commit()  # the fields are loaded again when they are read
        queries.clear()
        attributes = call(2, "chat", messages=[entry, {"role": "user", "content": "x"}], tools=[entry])
        assert queries == [] and json.loads(attributes[TOOL]) == "<Entry>"
        session.refresh(entry)
        queries.clear()
        attributes = call(2, "chat", messages=[entry], tools=[entry])
        assert queries == [] and json.loads(attributes[TOOL]) == "Entry('user')"
        assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("user", "hello")


def test_a_database_row_that_is_a_dataclass(call):
    sqlalchemy = pytest.importorskip("sqlalchemy")
    orm = pytest.importorskip("sqlalchemy.orm")
    from traceai_cohere._objects import request_value

    class Base(orm.MappedAsDataclass, orm.DeclarativeBase):
        pass

    class Entry(Base):
        __tablename__ = "entry"
        id: orm.Mapped[int] = orm.mapped_column(primary_key=True)
        role: orm.Mapped[str] = orm.mapped_column()

    engine, queries = sqlalchemy.create_engine("sqlite://"), []
    Base.metadata.create_all(engine)
    sqlalchemy.event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    with orm.Session(engine) as session:
        entry = Entry(id=1, role="user")
        assert request_value(entry).endswith("Entry(id=1, role='user')")
        session.add(entry)
        session.commit()
        queries.clear()
        assert request_value(entry).endswith("Entry()") and queries == []


@pytest.mark.parametrize("version,name", [(1, "chat_history"), (2, "messages")])
def test_a_database_row_is_sent_as_without_tracing(call, version, name):
    sqlmodel = pytest.importorskip("sqlmodel")

    class Turn(sqlmodel.SQLModel, table=True):
        __tablename__ = f"turn_{version}"
        id: int = sqlmodel.Field(primary_key=True)
        role: str
        content: str

    engine, queries = sqlmodel.create_engine("sqlite://"), []
    sqlmodel.SQLModel.metadata.create_all(engine)
    with sqlmodel.Session(engine) as session:
        row = Turn(id=1, role="user", content="hello")
        session.add(row)
        session.commit()
        pytest.importorskip("sqlalchemy").event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
        message = {"role": "USER", "message": "x"} if version == 1 else {"role": "user", "content": "x"}
        call(version, "chat", **chat(version, **{name: [row, message]}))
        assert queries == [] and call.sent[0][name][0] == {}


def test_a_reference_to_an_object_that_is_gone(call):
    attributes = call(1, "rerank", query="q", documents=[{"a": 1, "gone": dead_reference(), "b": 2}, "a text"])
    recorded = json.loads(attributes[DOCUMENT])
    assert (recorded["a"], recorded["b"]) == (1, 2) and recorded["gone"].startswith("<")
    assert attributes[DOCUMENT.replace(".0.", ".1.")] == "a text"


@dataclasses.dataclass
class Function:
    name: str = "lookup"
    arguments: str = '{"q": 1}'


@dataclasses.dataclass
class ToolCall:
    id: str = "call-1"
    type: str = "function"
    function: Function = dataclasses.field(default_factory=Function)


def sdk_call():
    if not hasattr(cohere, "ToolCallV2"):
        pytest.skip("this SDK has no types for v2")
    function = cohere.ToolCallV2Function(name="lookup", arguments='{"q": 1}')
    return cohere.ToolCallV2(id="call-1", type="function", function=function)


@pytest.mark.parametrize("tool", [ToolCall, sdk_call], ids=["dataclass", "sdk"])
@pytest.mark.parametrize("message", [lambda calls: {"role": "assistant", "tool_calls": calls}, lambda calls: Reply(tool_calls=calls)], ids=["dict", "model"])
def test_tool_calls_that_are_objects_keep_their_name_and_id(call, message, tool):
    attributes = call(2, "chat", messages=[message([tool()])])
    (recorded,) = json.loads(attributes["input.value"])[0]["tool_calls"]
    assert recorded == {"id": "call-1", "type": "function", "function": {"name": "lookup", "arguments": '{"q": 1}'}}
    tool_call = MESSAGE + "tool_calls.0.tool_call."
    assert attributes[tool_call + "id"] == "call-1"
    assert attributes[tool_call + "function.name"] == "lookup"
    assert json.loads(attributes[tool_call + "function.arguments"]) == {"q": 1}


@pytest.mark.parametrize("item,text,inside", OBJECTS)
@pytest.mark.parametrize("message", [lambda item: {"role": "user", "content": item}, lambda item: Reply(role="user", content=item)])
def test_an_object_as_the_whole_content_stays_out_when_images_are_hidden(call, item, text, inside, message):
    attributes = call(2, "chat", messages=[message(item)], privacy={"hide_input_images": True})
    assert attributes[MESSAGE + "content"] == "__REDACTED__"
