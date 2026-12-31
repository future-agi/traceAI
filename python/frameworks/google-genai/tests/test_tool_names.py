"""A Python function among the tools of a request is recorded by its name."""

import json

import httpx
import pytest
from google import genai
from google.genai import types
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_google_genai import GoogleGenAIInstrumentor

ANSWER = {"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP", "index": 0}]}


class Store:
    def search(self, query: str) -> str:
        """Search the store."""
        return "found"

    def __call__(self, query: str) -> str:
        return "found"


def weather(city: str) -> str:
    """The weather of a city."""
    return "sunny"


DECLARED = types.Tool(function_declarations=[types.FunctionDeclaration(name="lookup", description="Look it up")])


@pytest.fixture
def call():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=ANSWER)

    instrumentor = GoogleGenAIInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    http = httpx.Client(transport=httpx.MockTransport(answer))
    client = genai.Client(api_key="synthetic", http_options=types.HttpOptions(httpx_client=http))

    def generate(config):
        client.models.generate_content(model="gemini-test", contents="hello", config=config)
        (span,) = exporter.get_finished_spans()
        return span.attributes, sent[0]

    yield generate
    instrumentor.uninstrument()
    provider.shutdown()


def test_a_configuration_object(call):
    config = types.GenerateContentConfig(temperature=0.5, tools=[weather, Store().search])
    attributes, sent = call(config)
    named = "tools=[weather, Store.search]"
    assert named in json.loads(attributes["input.value"])["config"]
    assert "temperature=0.5" in json.loads(attributes["input.value"])["config"]
    # The definition of each tool and the request are the same as before, and so is the object of the application.
    assert json.loads(attributes["gen_ai.tool.definitions.0.tool.json_schema"])["name"] == "weather"
    assert json.loads(attributes["gen_ai.tool.definitions.1.tool.json_schema"])["name"] == "search"
    assert [tool["name"] for tool in sent["tools"][0]["functionDeclarations"]] == ["weather", "search"]
    assert config.tools[0] is weather and callable(config.tools[1])


def test_a_configuration_dict(call):
    config = {"temperature": 0.5, "tools": [weather, Store().search]}
    attributes, sent = call(config)
    recorded = {"temperature": 0.5, "tools": ["weather", "Store.search"]}
    assert json.loads(attributes["input.value"])["config"] == json.loads(attributes["gen_ai.request.parameters"]) == recorded
    assert [tool["name"] for tool in sent["tools"][0]["functionDeclarations"]] == ["weather", "search"]
    assert config["tools"][0] is weather


@pytest.mark.parametrize(
    "config",
    [
        types.GenerateContentConfig(temperature=0.5),
        types.GenerateContentConfig(tools=[DECLARED, types.Tool(google_search=types.GoogleSearch())]),
    ],
)
def test_a_configuration_without_a_function_is_recorded_as_it_is(call, config):
    attributes, _ = call(config)
    assert json.loads(attributes["input.value"])["config"] == str(config)


def test_a_function_next_to_a_declared_tool(call):
    config = types.GenerateContentConfig(tools=[DECLARED, weather])
    attributes, _ = call(config)
    assert f"tools=[{DECLARED!r}, weather]" in json.loads(attributes["input.value"])["config"]
