"""An object of the application is recorded with its text; types of the SDK and of pydantic as JSON."""

import dataclasses
import json
import sys
import time
from collections import deque
from contextlib import suppress
from ipaddress import IPv4Address
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, Dict, List, Literal, Optional, Set, Union

import cohere
import httpx
import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import (
    BaseModel, ConfigDict, Field, HttpUrl, PlainSerializer, RootModel, SecretStr, computed_field, field_serializer,
    model_serializer,
)
from pydantic.dataclasses import dataclass as pydantic_dataclass
from pydantic.v1 import BaseModel as OldBaseModel
from pydantic.v1 import Field as OldField

from traceai_cohere import CohereInstrumentor
from traceai_cohere._objects import is_a

from .test_sdk_coverage import client_class, payload

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from harness.application_objects import (  # noqa: E402
    CONTAINERS, NOT_IN_TEXT, OBJECTS, City, Holder, Row, Store, Turn, assert_not_opened, dead_reference,
)
from harness.application_values import SHORTENED, Payment, assert_not_recorded  # noqa: E402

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
    if is_a(item, Row):  # its JSON would load the field, so the model is not asked for it
        assert attributes[DOCUMENT] == "<Holder>"
        return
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


@pytest.mark.parametrize("item,inside,value", SHORTENED)
def test_a_text_or_number_class_that_shortens_itself_in_a_model(call, item, inside, value):
    nested = Payment(item=[Payment(item=item), {"number": item}])
    recorded = {"amount": 5, "item": [{"amount": 5, "item": inside}, {"number": inside}]}
    attributes = call(1, "rerank", query="q", documents=[Payment(item=item), nested])
    assert json.loads(attributes[DOCUMENT]) == {"amount": 5, "item": inside}
    assert json.loads(attributes[DOCUMENT.replace(".0.", ".1.")]) == recorded
    assert_not_recorded(attributes, value)


@pytest.mark.parametrize("item,inside,value", SHORTENED)
def test_a_text_or_number_class_that_shortens_itself_in_a_message(call, item, inside, value):
    message = Reply(role="user", content=[{"type": "text", "text": "hello", "source": item}])
    tool = {"type": "function", "function": {"name": "f", "parameters": Payment(item=item)}}
    assert_not_recorded(call(2, "chat", messages=[message], tools=[tool]), value)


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


class Headers(BaseModel):
    text: str = "Rome"
    headers: Dict[str, str] = {"key": NOT_IN_TEXT}

    @field_serializer("headers")
    def mask(self, value):
        return dict.fromkeys(value, "***")


class Codes(BaseModel):
    text: str = "Rome"
    codes: List[Annotated[str, PlainSerializer(lambda value: "***")]] = [NOT_IN_TEXT]


class Inner(BaseModel):
    text: str = "Rome"
    code: str = NOT_IN_TEXT


class Outer(BaseModel):
    inner: Inner = Inner()

    @field_serializer("inner")
    def shorten(self, value):
        return {"text": value.text}


class Page(BaseModel):
    text: str = "Rome"
    address: str = NOT_IN_TEXT

    @model_serializer
    def only_text(self):
        return {"text": self.text}


class AsText(BaseModel):
    address: str = NOT_IN_TEXT

    @model_serializer
    def only_text(self):
        return "Rome"


class Note(BaseModel):
    text: str = "Rome"
    owner: str = NOT_IN_TEXT

    def model_dump(self, **options):
        return super().model_dump(**{**options, "exclude": {"owner"}})


class OldNote(OldBaseModel):
    text: str = "Rome"
    owner: str = NOT_IN_TEXT

    def dict(self, **options):
        return super().dict(**{**options, "exclude": {"owner"}})


SENT = [
    pytest.param(Headers(), {"text": "Rome", "headers": {"key": "***"}}, id="field-serializer"),
    pytest.param(Codes(), {"text": "Rome", "codes": ["***"]}, id="plain-serializer"),
    pytest.param(Outer(), {"inner": {"text": "Rome"}}, id="field-serializer-of-a-model"),
    pytest.param(Page(), {"text": "Rome"}, id="model-serializer"),
    pytest.param(AsText(), "Rome", id="model-serializer-text"),
    pytest.param(Note(), {"text": "Rome"}, id="model_dump"),
    pytest.param(OldNote(), {"text": "Rome"}, id="dict"),
]


@pytest.mark.parametrize("item,sent", SENT)
def test_a_model_that_decides_what_is_sent_is_recorded_as_sent(call, item, sent):
    attributes = call(1, "rerank", query="q", documents=[item, {"text": "a"}])
    first = attributes[DOCUMENT]
    assert (first if isinstance(sent, str) else json.loads(first)) == sent
    call(2, "chat", messages=[{"role": "user", "content": "x"}, item], tools=[item])
    if isinstance(item, Note):  # pydantic does not ask a model inside another one for its own model_dump()
        return
    attributes = call(1, "rerank", query="q", documents=[Holder(item=[item]), {"text": "a"}])
    assert json.loads(attributes[DOCUMENT]) == {"item": [sent]}
    call(2, "chat", messages=[Reply(role="user", content=[item])])


class Person(BaseModel):
    name: str = "Ann"


class Account(Person):
    """More than the type of the field that holds it. Only the fields of that type are sent."""

    code: str = NOT_IN_TEXT
    page: HttpUrl = "https://example.com/a"
    roles: Set[str] = {"admin"}
    secret: SecretStr = SecretStr("synthetic")


class Ticket(BaseModel):
    text: str = "Rome"
    author: Person = Account()


class Link(BaseModel):
    path: str = "a"

    @computed_field
    @property
    def link(self) -> str:
        return f"https://example.com/{self.path}?code={NOT_IN_TEXT}"

    @field_serializer("link")
    def without_code(self, value):
        return value.partition("?")[0]


class Shortened(BaseModel):
    codes: Optional[List[Annotated[str, PlainSerializer(lambda value: "***")]]] = [NOT_IN_TEXT]
    page: HttpUrl = "https://example.com/a"


@pydantic_dataclass
class Server:
    """A dataclass of pydantic. Its text has the values that its JSON masks or leaves out."""

    host: str = "db"
    key: Annotated[str, PlainSerializer(lambda value: "***")] = NOT_IN_TEXT
    code: str = Field(default=NOT_IN_TEXT, exclude=True)


@dataclasses.dataclass
class Place:
    server: Any = None
    note: str = dataclasses.field(default="not shown", repr=False)


SERVER = {"host": "db", "key": "***"}


@pytest.mark.parametrize("item,sent", [
    pytest.param(Holder(item=Server()), {"item": SERVER}, id="pydantic-dataclass"),
    pytest.param(Holder(item=Place([Server()])), {"item": {"server": [SERVER]}}, id="in-a-dataclass"),
    pytest.param(Holder(item=deque([Server()])), {"item": f"deque([{SERVER}])"}, id="in-a-deque"),
    pytest.param(Holder(item=Place(Shortened())), {"item": {"server": {"codes": ["***"], "page": "https://example.com/a"}}}, id="model-in-a-dataclass"),
    pytest.param(Ticket(), {"text": "Rome", "author": {"name": "Ann"}}, id="declared-type"),
    pytest.param(Link(), {"path": "a", "link": "https://example.com/a"}, id="computed-field"),
    pytest.param(Shortened(), {"codes": ["***"], "page": "https://example.com/a"}, id="nested-type"),
])
def test_a_value_that_a_model_does_not_send_is_not_recorded(call, item, sent):
    attributes = call(1, "rerank", query="q", documents=[item, Holder(item=[item])])
    assert json.loads(attributes[DOCUMENT]) == sent
    assert json.loads(attributes[DOCUMENT.replace(".0.", ".1.")]) == {"item": [sent]}
    call(2, "chat", messages=[Reply(role="user", content=[item])], tools=[item])


class Open(BaseModel):
    model_config = ConfigDict(extra="allow")


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_an_object_that_a_model_holds_besides_its_fields(call, item, text, inside):
    attributes = call(1, "rerank", query="q", documents=[Open(item=[item])])
    if is_a(item, Row):
        assert attributes[DOCUMENT] == "<Open>"
        return
    assert json.loads(attributes[DOCUMENT]) == {"item": [inside]}


@pydantic_dataclass
class Turned:
    role: str = "user"
    content: str = "hello"


def test_a_root_model_of_a_dataclass_is_read_as_a_message(call):
    attributes = call(2, "chat", messages=[RootModel[Turned](Turned())])
    assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("user", "hello")


def test_a_model_is_written_once(call):
    asked = []

    class Node(BaseModel):
        name: str
        parts: List[Any] = []

        @field_serializer("name")
        def ask(self, value):
            asked.append(value)
            return value

    def tree(depth):
        return Node(name=str(depth), parts=[tree(depth - 1) for _ in range(3)] if depth else [])

    from traceai_cohere._objects import request_value

    assert request_value(tree(4))["parts"][2]["parts"][0]["name"] == "2"
    assert len(asked) == 1 + 3 + 9 + 27 + 81


def test_a_field_that_is_left_out_by_its_value(call):
    if not hasattr(Field(), "exclude_if"):
        pytest.skip("this pydantic has no exclude_if")

    class Document(BaseModel):
        text: str = "Rome"
        code: str = Field(default=NOT_IN_TEXT, exclude_if=lambda value: True)

    attributes = call(1, "rerank", query="q", documents=[Document(), {"text": "a"}])
    assert json.loads(attributes[DOCUMENT]) == {"text": "Rome"}


class UserTurn(BaseModel):
    role: Literal["user"] = "user"
    content: str


class BotTurn(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str


class AnyTurn(RootModel[Annotated[Union[UserTurn, BotTurn], Field(discriminator="role")]]):
    pass


def test_the_value_of_a_root_model_is_recorded(call):
    messages = [AnyTurn.model_validate({"role": "user", "content": "hello"}), AnyTurn(BotTurn(content="hi"))]
    attributes = call(2, "chat", messages=messages, tools=[RootModel[Dict[str, Any]]({"type": "function"})])
    assert json.loads(attributes["input.value"]) == [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"},
    ]
    assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("user", "hello")
    second = MESSAGE.replace(".0.", ".1.")
    assert (attributes[second + "role"], attributes[second + "content"]) == ("assistant", "hi")
    assert json.loads(attributes[TOOL]) == {"type": "function"}


def test_fields_keep_the_order_in_which_they_are_sent(call):
    class Document(BaseModel):
        model_config = ConfigDict(extra="allow")
        text: str = "Rome"
        address: Any = IPv4Address("10.0.0.1")

        @computed_field
        @property
        def size(self) -> int:
            return 4

    attributes = call(1, "rerank", query="q", documents=[Document(title="t"), {"text": "a"}])
    recorded = json.loads(attributes[DOCUMENT])
    assert list(recorded.items()) == [("text", "Rome"), ("address", "10.0.0.1"), ("title", "t"), ("size", 4)]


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


@dataclasses.dataclass
class Hit:
    text: str
    row: Any


class Hits(dict):
    def __repr__(self):
        return f"Hits({dict(self)})"


def test_a_database_row_inside_another_object_is_not_loaded(call):
    sqlmodel = pytest.importorskip("sqlmodel")
    sqlalchemy = pytest.importorskip("sqlalchemy")

    class Found(sqlmodel.SQLModel, table=True):
        id: int = sqlmodel.Field(primary_key=True)
        title: str

        def __repr__(self):
            return f"Found({self.title!r})"

    engine, queries = sqlmodel.create_engine("sqlite://"), []
    sqlmodel.SQLModel.metadata.create_all(engine)
    sqlalchemy.event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    with sqlmodel.Session(engine) as session:
        row = Found(id=1, title="Rome")
        session.add(row)
        session.commit()
        objects = [Hit("Rome", [row]), SimpleNamespace(row=row), {"a": Hits(row=row)}, Reply(content=Hit("x", row))]
        queries.clear()
        attributes = call(1, "rerank", query="q", documents=objects)
        documents = [attributes[DOCUMENT.replace(".0.", f".{index}.")] for index in range(4)]
        assert queries == []
        assert documents[0] == "Hit(text='Rome', row=[<Found>])" and documents[1] == "<SimpleNamespace>"
        assert json.loads(documents[2]) == {"a": "<Hits>"}
        assert json.loads(documents[3])["content"] == "Hit(text='x', row=<Found>)"
        session.refresh(row)
        queries.clear()
        attributes = call(1, "rerank", query="q", documents=[Hit("Rome", row), "a"])
        assert "Found('Rome')" in attributes[DOCUMENT] and queries == []


def test_a_large_object_is_recorded_at_once():
    from traceai_cohere._objects import request_value

    modules = [SimpleNamespace(**vars(module)) for module in list(sys.modules.values()) if hasattr(module, "__dict__")]
    many = SimpleNamespace(modules=modules, rows=[[{"n": n}] for n in range(200_000)])
    many.itself = many

    class Large:
        def __init__(self):
            self.many = many

        def __repr__(self):
            return "Large(...)"

    started = time.process_time()
    assert request_value(Large()) == "Large(...)"
    assert time.process_time() - started < 0.5


def test_a_loaded_database_row_does_not_load_its_relation(call):
    sqlalchemy = pytest.importorskip("sqlalchemy")
    orm = pytest.importorskip("sqlalchemy.orm")

    class Base(orm.DeclarativeBase):
        pass

    class Author(Base):
        __tablename__ = "author"
        id: orm.Mapped[int] = orm.mapped_column(primary_key=True)
        name: orm.Mapped[str] = orm.mapped_column()

    class Book(Base):
        __tablename__ = "book"
        id: orm.Mapped[int] = orm.mapped_column(primary_key=True)
        author_id: orm.Mapped[int] = orm.mapped_column(sqlalchemy.ForeignKey("author.id"))
        author: orm.Mapped[Author] = orm.relationship()

        def __repr__(self):
            return f"Book({self.author.name!r})"

    engine, queries = sqlalchemy.create_engine("sqlite://"), []
    Base.metadata.create_all(engine)
    with orm.Session(engine) as session:
        session.add(Book(id=1, author=Author(id=1, name="Ann")))
        session.commit()
    with orm.Session(engine) as session:
        book = session.scalars(sqlalchemy.select(Book)).one()
        sqlalchemy.event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
        with suppress(Exception):  # the SDK itself reads the relation, or cannot send the row
            call(1, "rerank", query="q", documents=["a"])
        from traceai_cohere._objects import request_value

        assert request_value(Hit("Rome", book)).endswith("Hit(text='Rome', row=<Book>)")
        assert request_value({"book": book, "hits": [Hit("x", book)]})["book"] == "<Book>"
        assert queries == []
        assert book.author.name == "Ann"
        queries.clear()
        assert request_value(Hit("Rome", book)).endswith("Hit(text='Rome', row=Book('Ann'))") and queries == []


def proxies(value):
    """A lazy proxy for ``value`` of each installed library, and how often it was loaded."""
    kinds = []
    with suppress(ImportError):
        from django.utils.functional import SimpleLazyObject

        kinds.append(SimpleLazyObject)
    with suppress(ImportError):
        import lazy_object_proxy

        kinds.append(lazy_object_proxy.Proxy)
    for kind in kinds:
        loads = []
        yield kind(lambda loads=loads: loads.append(1) or value), loads


@pytest.mark.parametrize("make", [dict, lambda **fields: Reply(**fields)], ids=["dict", "model"])
def test_a_lazy_message_is_read_and_loaded_once(call, make):
    for proxy, loads in proxies(make(role="user", content="hello")):
        attributes = call(2, "chat", messages=[proxy])
        assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("user", "hello") and len(loads) == 1
        assert json.loads(attributes["input.value"])[0]["content"] == "hello"
    for proxy, loads in proxies(make(role="USER", content="hello")):
        attributes = call(1, "chat", message="x", chat_history=[proxy])
        assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("USER", "hello") and len(loads) == 1


def test_a_lazy_message_that_cannot_load_costs_no_other_message(call):
    def fail():
        raise RuntimeError("synthetic")

    lazy = pytest.importorskip("lazy_object_proxy").Proxy(fail)
    attributes = call(2, "chat", messages=[lazy, {"role": "user", "content": "hello"}])
    second = MESSAGE.replace(".0.", ".1.")
    assert (attributes[second + "role"], attributes[second + "content"]) == ("user", "hello")


def test_a_wrapped_message_is_read(call):
    wrapt = pytest.importorskip("wrapt")
    attributes = call(2, "chat", messages=[wrapt.ObjectProxy({"role": "user", "content": "hello"})])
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


class LibraryModel(BaseModel):
    """As the base class of SQLModel, which has its own ``__repr_args__``. The application wrote no text."""

    def __repr_args__(self):
        return [(name, value) for name, value in self.__dict__.items() if not name.startswith("_sa_")]


LibraryModel.__module__ = "sqlmodel.main"


@pytest.fixture(params=["library-model", "sqlmodel"])
def library_model(request):
    return LibraryModel if request.param == "library-model" else pytest.importorskip("sqlmodel").SQLModel


def test_a_sqlmodel_object_is_recorded_as_it_is_sent(call, library_model):
    class Hero(library_model):
        name: str = "Ann"

    class PrivateHero(Hero):
        code: str = NOT_IN_TEXT

    class Excluded(Hero):
        code: str = Field(default=NOT_IN_TEXT, exclude=True)

    class Masked(Hero):
        code: str = NOT_IN_TEXT

        @field_serializer("code")
        def mask(self, value):
            return "***"

    class Team(library_model):
        owner: Hero
        members: List[Hero]

    hero, masked = {"name": "Ann"}, {"name": "Ann", "code": "***"}
    items = [
        (Excluded(), hero), (Masked(), masked),
        (Team(owner=PrivateHero(), members=[PrivateHero()]), {"owner": hero, "members": [hero]}),
        (Holder(item=[Excluded(), Masked()]), {"item": [hero, masked]}),
    ]
    for item, sent in items:
        assert json.loads(call(1, "rerank", query="q", documents=[item, "a"])[DOCUMENT]) == sent
        assert json.loads(call(1, "chat", message="x", tools=[item])[TOOL]) == sent
        assert json.loads(call(2, "chat", messages=[{"role": "user", "content": "x"}], tools=[item])[TOOL]) == sent


def test_a_sqlmodel_row_is_not_loaded(call):
    sqlmodel = pytest.importorskip("sqlmodel")

    class Hero(sqlmodel.SQLModel, table=True):
        __tablename__ = "hero_document"
        id: int = sqlmodel.Field(primary_key=True)
        name: str
        code: str = sqlmodel.Field(default=NOT_IN_TEXT, exclude=True)

    engine, queries = sqlmodel.create_engine("sqlite://"), []
    sqlmodel.SQLModel.metadata.create_all(engine)
    with sqlmodel.Session(engine) as session:
        row = Hero(id=1, name="Ann")
        session.add(row)
        session.commit()
        pytest.importorskip("sqlalchemy").event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
        attributes = call(1, "rerank", query="q", documents=[row, "a"])
        assert (attributes[DOCUMENT], queries) == ("{}", [])
        session.refresh(row)
        queries.clear()
        attributes = call(1, "rerank", query="q", documents=[row, "a"])
        assert (json.loads(attributes[DOCUMENT]), queries) == ({"id": 1, "name": "Ann"}, [])


@pytest.mark.parametrize("base", [BaseModel, OldBaseModel])
def test_the_text_of_a_message_in_the_history_is_recorded_without_a_repr(call, base):
    field = Field if base is BaseModel else OldField

    class Question(base):
        role: str = field("USER", repr=False)
        message: str = field("hello", repr=False)
        code: str = field(NOT_IN_TEXT, repr=False)

    attributes = call(1, "chat", message="x", chat_history=[Question()])
    assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("USER", "hello")
    if base is BaseModel:
        attributes = call(1, "chat", message="x", chat_history=[RootModel[Question](Question())])
        assert (attributes[MESSAGE + "role"], attributes[MESSAGE + "content"]) == ("USER", "hello")
    # New attributes leave out every field with repr=False.
    assert call(1, "rerank", query="q", documents=[Question(), "a"])[DOCUMENT] == "{}"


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
    if is_a(item, Row) and is_a(message(item), Reply):  # recorded as "<Reply>", without its content
        assert MESSAGE + "content" not in attributes
        return
    assert attributes[MESSAGE + "content"] == "__REDACTED__"
