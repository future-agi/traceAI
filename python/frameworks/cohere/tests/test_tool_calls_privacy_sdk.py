"""Provider-prefixed response attributes follow the output hide settings.

Covers tool call attributes on every chat path (sync, async, sync stream,
async stream) and rerank result indexes and scores on sync and async rerank.
Real Cohere SDK clients are used with only the HTTP transport replaced, and the
exported spans are read from an in-memory exporter.
"""

import json
from contextlib import contextmanager

import cohere
import httpx
import pytest
from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_cohere import CohereInstrumentor
from traceai_cohere._response_attributes_extractor import (
    _ChatResponseAttributesExtractor,
    _RerankResponseAttributesExtractor,
)

PROMPT = "synthetic tool prompt"
REPLY = "synthetic tool reply"
KEY = "synthetic-not-a-credential"
TOOL_NAME = "synthetic_lookup_tool"
TOOL_ARGUMENT = "SYNTHETIC_TOOL_ARGUMENT_4410"
SECOND_TOOL_NAME = "synthetic_second_tool"
TOOL_CALLS = [
    {"name": TOOL_NAME, "parameters": {"query": TOOL_ARGUMENT}},
    {"name": SECOND_TOOL_NAME, "parameters": {"limit": 3}},
]
FINAL = {
    "text": REPLY,
    "generation_id": "synthetic-generation",
    "finish_reason": "COMPLETE",
    "meta": {"billed_units": {"input_tokens": 2, "output_tokens": 3}},
    "tool_calls": TOOL_CALLS,
}
EVENTS = [
    {"event_type": "text-generation", "text": REPLY, "is_finished": False},
    {"event_type": "stream-end", "is_finished": True,
     "finish_reason": "COMPLETE", "response": FINAL},
]

PATHS = ["sync", "async", "sync_stream", "async_stream"]
# setting name -> whether the tool call names and parameters must be absent
SETTINGS = {
    "none": False,
    "hide_inputs": False,
    "hide_outputs": True,
    "hide_output_messages": True,
    "hide_output_text": True,
}
_ENV_VARS = (
    "FI_HIDE_INPUTS", "FI_HIDE_OUTPUTS", "FI_HIDE_INPUT_MESSAGES",
    "FI_HIDE_OUTPUT_MESSAGES", "FI_HIDE_INPUT_TEXT", "FI_HIDE_OUTPUT_TEXT",
    "FI_HIDE_INPUT_IMAGES", "FI_HIDE_EMBEDDING_VECTORS",
    "FI_HIDE_LLM_INVOCATION_PARAMETERS", "FI_HIDE_ERROR_DETAILS",
)


@pytest.fixture(autouse=True)
def clean_privacy_environment(monkeypatch):
    """Only the explicit TraceConfig under test decides what is hidden."""
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def make_config(setting):
    flags = {
        "hide_inputs": False,
        "hide_outputs": False,
        "hide_output_messages": False,
        "hide_output_text": False,
    }
    if setting != "none":
        flags[setting] = True
    return TraceConfig(**flags)


def encode(event):
    return (json.dumps(event) + "\n").encode()


def respond(request):
    body = json.loads(request.content)
    assert body["message"] == PROMPT
    if body.get("stream"):
        return httpx.Response(
            200, headers={"content-type": "application/x-ndjson"},
            content=b"".join(encode(event) for event in EVENTS),
        )
    return httpx.Response(200, json=FINAL)


@contextmanager
def capture(config):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = CohereInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    try:
        yield exporter, provider
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


async def call(path):
    kwargs = dict(model="command-r", message=PROMPT)
    if path == "sync":
        with httpx.Client(transport=httpx.MockTransport(respond)) as http:
            response = cohere.Client(api_key=KEY, httpx_client=http).chat(**kwargs)
        assert [tc.name for tc in response.tool_calls] == [TOOL_NAME, SECOND_TOOL_NAME]
        return "cohere.chat"
    if path == "async":
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            response = await cohere.AsyncClient(api_key=KEY, httpx_client=http).chat(**kwargs)
        assert [tc.name for tc in response.tool_calls] == [TOOL_NAME, SECOND_TOOL_NAME]
        return "cohere.chat"
    if path == "sync_stream":
        with httpx.Client(transport=httpx.MockTransport(respond)) as http:
            client = cohere.Client(api_key=KEY, httpx_client=http)
            events = list(client.chat_stream(**kwargs))
    else:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = cohere.AsyncClient(api_key=KEY, httpx_client=http)
            events = [event async for event in client.chat_stream(**kwargs)]
    # The application still receives the unmodified tool calls.
    assert [event.event_type for event in events] == ["text-generation", "stream-end"]
    assert [tc.name for tc in events[-1].response.tool_calls] == [TOOL_NAME, SECOND_TOOL_NAME]
    return "cohere.chat_stream"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("setting", list(SETTINGS))
async def test_tool_call_attributes_follow_output_hide_settings(path, setting):
    hidden = SETTINGS[setting]
    with capture(make_config(setting)) as (exporter, provider):
        span_name = await call(path)
        provider.force_flush()
        spans = exporter.get_finished_spans()
    assert [span.name for span in spans] == [span_name]
    attributes = dict(spans[0].attributes)
    serialized = json.dumps(attributes)

    # Accounting fields are kept under every setting.
    assert attributes[SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS] == 2
    assert attributes[SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS] == 3
    assert attributes["cohere.tool_calls_count"] == 2

    if hidden:
        assert not [k for k in attributes if k.startswith("cohere.tool_calls.")]
        for value in (TOOL_NAME, SECOND_TOOL_NAME, TOOL_ARGUMENT):
            assert value not in serialized
        assert attributes[SpanAttributes.OUTPUT_VALUE] == REDACTED_VALUE
    else:
        assert attributes["cohere.tool_calls.0.name"] == TOOL_NAME
        assert json.loads(attributes["cohere.tool_calls.0.parameters"]) == {"query": TOOL_ARGUMENT}
        assert attributes["cohere.tool_calls.1.name"] == SECOND_TOOL_NAME
        assert json.loads(attributes["cohere.tool_calls.1.parameters"]) == {"limit": 3}
    assert KEY not in serialized


@pytest.mark.parametrize("setting", list(SETTINGS))
def test_chat_response_extractor_tool_calls(setting):
    """The shared extractor applies the same rule when used directly."""
    hidden = SETTINGS[setting]
    extractor = _ChatResponseAttributesExtractor(config=make_config(setting))
    attributes = dict(extractor.get_extra_attributes(dict(FINAL), {}))
    assert attributes["cohere.tool_calls_count"] == 2
    keys = [k for k in attributes if k.startswith("cohere.tool_calls.")]
    if hidden:
        assert keys == []
    else:
        assert sorted(keys) == [
            "cohere.tool_calls.0.name", "cohere.tool_calls.0.parameters",
            "cohere.tool_calls.1.name", "cohere.tool_calls.1.parameters",
        ]


RERANK_QUERY = "synthetic rerank query"
RERANK_DOCUMENTS = ["synthetic document zero", "synthetic document one"]
FIRST_SCORE = 0.8125
SECOND_SCORE = 0.4375
RERANK_RESPONSE = {
    "id": "synthetic-rerank",
    "results": [
        {"index": 1, "relevance_score": FIRST_SCORE},
        {"index": 0, "relevance_score": SECOND_SCORE},
    ],
    "meta": {"api_version": {"version": "1"}, "billed_units": {"search_units": 1}},
}
RERANK_PATHS = ["sync", "async"]
_RERANK_KEYS = [
    "cohere.rerank.0.index", "cohere.rerank.0.relevance_score",
    "cohere.rerank.1.index", "cohere.rerank.1.relevance_score",
    "cohere.rerank.scores",
]


def respond_rerank(request):
    body = json.loads(request.content)
    assert body["query"] == RERANK_QUERY
    return httpx.Response(200, json=RERANK_RESPONSE)


async def call_rerank(path):
    kwargs = dict(model="rerank-v3.5", query=RERANK_QUERY, documents=RERANK_DOCUMENTS)
    if path == "sync":
        with httpx.Client(transport=httpx.MockTransport(respond_rerank)) as http:
            response = cohere.Client(api_key=KEY, httpx_client=http).rerank(**kwargs)
    else:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond_rerank)) as http:
            response = await cohere.AsyncClient(api_key=KEY, httpx_client=http).rerank(**kwargs)
    # The application still receives the unmodified results.
    assert [r.index for r in response.results] == [1, 0]
    assert [r.relevance_score for r in response.results] == [FIRST_SCORE, SECOND_SCORE]
    return "cohere.rerank"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", RERANK_PATHS)
@pytest.mark.parametrize("setting", list(SETTINGS))
async def test_rerank_result_attributes_follow_output_hide_settings(path, setting):
    hidden = SETTINGS[setting]
    with capture(make_config(setting)) as (exporter, provider):
        span_name = await call_rerank(path)
        provider.force_flush()
        spans = exporter.get_finished_spans()
    assert [span.name for span in spans] == [span_name]
    attributes = dict(spans[0].attributes)
    serialized = json.dumps(attributes)

    # Accounting fields are kept under every setting.
    assert attributes["cohere.results_count"] == 2
    assert attributes["cohere.documents_count"] == 2

    if hidden:
        assert not [k for k in attributes if k.startswith("cohere.rerank.")]
        for value in (str(FIRST_SCORE), str(SECOND_SCORE)):
            assert value not in serialized
        assert attributes[SpanAttributes.OUTPUT_VALUE] == REDACTED_VALUE
    else:
        assert attributes["cohere.rerank.0.index"] == 1
        assert attributes["cohere.rerank.0.relevance_score"] == FIRST_SCORE
        assert attributes["cohere.rerank.1.index"] == 0
        assert attributes["cohere.rerank.1.relevance_score"] == SECOND_SCORE
        assert json.loads(attributes["cohere.rerank.scores"]) == [FIRST_SCORE, SECOND_SCORE]
    assert KEY not in serialized


@pytest.mark.parametrize("setting", list(SETTINGS))
def test_rerank_response_extractor_results(setting):
    """The rerank extractor applies the same rule when used directly."""
    hidden = SETTINGS[setting]
    extractor = _RerankResponseAttributesExtractor(config=make_config(setting))
    attributes = dict(extractor.get_extra_attributes(json.loads(json.dumps(RERANK_RESPONSE)), {}))
    assert attributes["cohere.results_count"] == 2
    keys = sorted(k for k in attributes if k.startswith("cohere.rerank."))
    assert keys == ([] if hidden else sorted(_RERANK_KEYS))


def test_rerank_response_extractor_default_config_records_results():
    """Without a config the extractor uses the default TraceConfig and records results."""
    extractor = _RerankResponseAttributesExtractor()
    attributes = dict(extractor.get_extra_attributes(json.loads(json.dumps(RERANK_RESPONSE)), {}))
    assert sorted(k for k in attributes if k.startswith("cohere.rerank.")) == sorted(_RERANK_KEYS)
