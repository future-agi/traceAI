"""Hide settings apply to the provider-specific tool attributes of chat_completion.

The core mask has no rules for ``huggingface.*`` keys, so the instrumentor guards them itself:

* ``huggingface.tools`` and ``huggingface.tool_choice`` (request) follow ``hide_inputs``; they are
  request parameters, not input messages, so ``hide_input_messages`` and ``hide_input_text`` keep them;
* ``huggingface.choices.N.tool_calls.M.name`` / ``.arguments`` (non-stream response) and
  ``huggingface.tool_calls`` (stream) follow ``hide_outputs``, ``hide_output_messages`` and
  ``hide_output_text``, the settings under which the core redacts ``output.value``.

Every case runs through the instrumentor, the real FITracer and an in-memory exporter, with the
client method replaced by an offline fake, on the sync, sync stream, async and async stream paths.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_huggingface import HuggingFaceInstrumentor

# Synthetic values only. Each sentinel appears in exactly one place, so its absence from the whole
# exported span shows the matching attribute was not recorded under any key.
TOOL_DESCRIPTION = "SENTINEL_TOOL_DEFINITION_4417"
TOOL_CHOICE_NAME = "SENTINEL_TOOL_CHOICE_4417"
CALL_NAME = "SENTINEL_CALL_NAME_4417"
CALL_ARGS_VALUE = "SENTINEL_CALL_ARGS_4417"
CALL_ARGS = json.dumps({"order_ref": CALL_ARGS_VALUE})

MESSAGES = [{"role": "user", "content": "synthetic question"}]
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_order_status",
            "description": TOOL_DESCRIPTION,
            "parameters": {"type": "object", "properties": {"order_ref": {"type": "string"}}},
        },
    }
]
TOOL_CHOICE = {"type": "function", "function": {"name": TOOL_CHOICE_NAME}}

# The floor CI job runs huggingface-hub 0.20.0, which has no chat_completion.
pytestmark = pytest.mark.skipif(
    not hasattr(__import__("huggingface_hub").InferenceClient, "chat_completion"),
    reason="chat_completion was not present in huggingface-hub 0.20.0",
)

ALL_MODES = ["sync", "sync_stream", "async", "async_stream"]
# The async chat wrapper records no response content for a stream (it ends the span when the
# stream is returned), so response tool calls can only be present on these three paths.
MODES_WITH_RESPONSE_TOOL_CALLS = ["sync", "sync_stream", "async"]
OUTPUT_SETTINGS = [{"hide_outputs": True}, {"hide_output_messages": True}, {"hide_output_text": True}]
# Input settings that leave the request tool definitions recorded (only hide_inputs omits them).
NARROW_INPUT_SETTINGS = [{"hide_input_messages": True}, {"hide_input_text": True}]
INPUT_SETTINGS = [{"hide_inputs": True}, *NARROW_INPUT_SETTINGS]


def _tool_call():
    return {
        "id": "call_synthetic_0",
        "type": "function",
        "function": {"name": CALL_NAME, "arguments": CALL_ARGS},
    }


def _response():
    return {
        "id": "synthetic-completion",
        "model": "offline-model",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {"role": "assistant", "content": "", "tool_calls": [_tool_call()]},
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
    }


def _chunks():
    return [
        SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="synthetic ", tool_calls=None))]
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content=None, tool_calls=[dict(_tool_call(), index=0)])
                )
            ]
        ),
    ]


async def _async_chunks():
    for chunk in _chunks():
        yield chunk


def _run(mode, config, monkeypatch):
    """Call chat_completion once on the given path; return the span attributes and a full dump."""
    from huggingface_hub import AsyncInferenceClient, InferenceClient

    is_async = mode.startswith("async")
    stream = mode.endswith("_stream")

    if is_async:
        async def fake_chat_completion(self, *args, **kwargs):
            return _async_chunks() if kwargs.get("stream") else _response()

        monkeypatch.setattr(AsyncInferenceClient, "chat_completion", fake_chat_completion)
    else:
        def fake_chat_completion(self, *args, **kwargs):
            return iter(_chunks()) if kwargs.get("stream") else _response()

        monkeypatch.setattr(InferenceClient, "chat_completion", fake_chat_completion)

    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = HuggingFaceInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    try:
        kwargs = {"messages": MESSAGES, "tools": TOOLS, "tool_choice": TOOL_CHOICE}
        if stream:
            kwargs["stream"] = True

        if is_async:
            async def call():
                client = AsyncInferenceClient(model="offline-model", token="offline-placeholder")
                result = await client.chat_completion(**kwargs)
                if stream:
                    async for _ in result:
                        pass

            asyncio.run(call())
        else:
            client = InferenceClient(model="offline-model", token="offline-placeholder")
            result = client.chat_completion(**kwargs)
            if stream:
                # The span is finished when the stream is fully consumed.
                for _ in result:
                    pass

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        attributes = dict(spans[0].attributes)
        dumped = json.dumps(attributes, default=str) + json.dumps(
            [(event.name, dict(event.attributes or {})) for event in spans[0].events], default=str
        )
        return attributes, dumped
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def _response_tool_call_keys(attributes):
    return [
        key
        for key in attributes
        if key == "huggingface.tool_calls"
        or (key.startswith("huggingface.choices.") and ".tool_calls." in key)
    ]


# Request side: huggingface.tools and huggingface.tool_choice


@pytest.mark.parametrize("mode", ALL_MODES)
def test_request_tool_definitions_recorded_without_settings(mode, monkeypatch):
    attributes, _ = _run(mode, TraceConfig(), monkeypatch)
    assert attributes["huggingface.tools_count"] == 1
    assert TOOL_DESCRIPTION in attributes["huggingface.tools"]
    assert TOOL_CHOICE_NAME in attributes["huggingface.tool_choice"]


@pytest.mark.parametrize("mode", ALL_MODES)
def test_request_tool_definitions_omitted_under_hide_inputs(mode, monkeypatch):
    attributes, dumped = _run(mode, TraceConfig(hide_inputs=True), monkeypatch)
    assert "huggingface.tools" not in attributes
    assert "huggingface.tool_choice" not in attributes
    assert TOOL_DESCRIPTION not in dumped
    assert TOOL_CHOICE_NAME not in dumped
    # A count is not content and is kept.
    assert attributes["huggingface.tools_count"] == 1


@pytest.mark.parametrize("trace_config", NARROW_INPUT_SETTINGS)
@pytest.mark.parametrize("mode", ALL_MODES)
def test_request_tool_definitions_kept_under_narrow_input_settings(mode, trace_config, monkeypatch):
    # Tool definitions are a request parameter, not part of the input messages or their text.
    attributes, _ = _run(mode, TraceConfig(**trace_config), monkeypatch)
    assert attributes["huggingface.tools_count"] == 1
    assert TOOL_DESCRIPTION in attributes["huggingface.tools"]
    assert TOOL_CHOICE_NAME in attributes["huggingface.tool_choice"]


@pytest.mark.parametrize("trace_config", OUTPUT_SETTINGS)
@pytest.mark.parametrize("mode", ALL_MODES)
def test_request_tool_definitions_kept_under_output_settings(mode, trace_config, monkeypatch):
    attributes, _ = _run(mode, TraceConfig(**trace_config), monkeypatch)
    assert TOOL_DESCRIPTION in attributes["huggingface.tools"]
    assert TOOL_CHOICE_NAME in attributes["huggingface.tool_choice"]


# Response side: huggingface.choices.N.tool_calls.M.* and the streamed huggingface.tool_calls


def _assert_response_tool_calls_present(mode, attributes):
    if mode.endswith("_stream"):
        streamed = json.loads(attributes["huggingface.tool_calls"])
        assert streamed[0]["function"]["name"] == CALL_NAME
        assert streamed[0]["function"]["arguments"] == CALL_ARGS
    else:
        assert attributes["huggingface.choices.0.tool_calls.0.name"] == CALL_NAME
        assert attributes["huggingface.choices.0.tool_calls.0.arguments"] == CALL_ARGS


@pytest.mark.parametrize("mode", MODES_WITH_RESPONSE_TOOL_CALLS)
def test_response_tool_calls_recorded_without_settings(mode, monkeypatch):
    attributes, _ = _run(mode, TraceConfig(), monkeypatch)
    _assert_response_tool_calls_present(mode, attributes)


@pytest.mark.parametrize("trace_config", OUTPUT_SETTINGS)
@pytest.mark.parametrize("mode", MODES_WITH_RESPONSE_TOOL_CALLS)
def test_response_tool_calls_omitted_under_output_settings(mode, trace_config, monkeypatch):
    attributes, dumped = _run(mode, TraceConfig(**trace_config), monkeypatch)
    assert _response_tool_call_keys(attributes) == []
    assert CALL_NAME not in dumped
    assert CALL_ARGS_VALUE not in dumped
    if mode in ("sync", "async"):
        # A count is not content and is kept.
        assert attributes["huggingface.choices.0.tool_calls_count"] == 1


@pytest.mark.parametrize("trace_config", INPUT_SETTINGS)
@pytest.mark.parametrize("mode", MODES_WITH_RESPONSE_TOOL_CALLS)
def test_response_tool_calls_kept_under_input_settings(mode, trace_config, monkeypatch):
    attributes, _ = _run(mode, TraceConfig(**trace_config), monkeypatch)
    _assert_response_tool_calls_present(mode, attributes)


# Extractors on their own: both response shapes (mapping and object) take the same guard.


def _object_response():
    call = SimpleNamespace(
        id="call_synthetic_0",
        type="function",
        function=SimpleNamespace(name=CALL_NAME, arguments=CALL_ARGS),
    )
    message = SimpleNamespace(role="assistant", content="", tool_calls=[call])
    return SimpleNamespace(choices=[SimpleNamespace(index=0, finish_reason="tool_calls", message=message)])


@pytest.mark.parametrize("make_response", [_response, _object_response], ids=["mapping", "object"])
@pytest.mark.parametrize(
    "trace_config",
    [{"hide_outputs": False, "hide_output_messages": False, "hide_output_text": False}, *OUTPUT_SETTINGS],
)
def test_response_extractor_guards_both_shapes(make_response, trace_config):
    from traceai_huggingface._response_attributes_extractor import _ChatCompletionResponseAttributesExtractor

    extractor = _ChatCompletionResponseAttributesExtractor(config=TraceConfig(**trace_config))
    attributes = dict(extractor.get_extra_attributes(make_response(), {}))
    assert attributes["huggingface.choices.0.tool_calls_count"] == 1
    if any(trace_config.values()):
        assert _response_tool_call_keys(attributes) == []
    else:
        assert attributes["huggingface.choices.0.tool_calls.0.name"] == CALL_NAME
        assert attributes["huggingface.choices.0.tool_calls.0.arguments"] == CALL_ARGS


@pytest.mark.parametrize(
    "trace_config", [{"hide_inputs": False}, {"hide_inputs": True}, *NARROW_INPUT_SETTINGS]
)
def test_request_extractor_guards_tool_definitions(trace_config):
    from traceai_huggingface._request_attributes_extractor import _ChatCompletionRequestAttributesExtractor

    extractor = _ChatCompletionRequestAttributesExtractor(config=TraceConfig(**trace_config))
    request = {"model": "offline-model", "messages": MESSAGES, "tools": TOOLS, "tool_choice": TOOL_CHOICE}
    attributes = dict(extractor.get_extra_attributes_from_request(request))
    assert attributes["huggingface.tools_count"] == 1
    # Only hide_inputs omits the tool definitions; the narrow input settings keep them.
    if trace_config.get("hide_inputs"):
        assert "huggingface.tools" not in attributes
        assert "huggingface.tool_choice" not in attributes
    else:
        assert TOOL_DESCRIPTION in attributes["huggingface.tools"]
        assert TOOL_CHOICE_NAME in attributes["huggingface.tool_choice"]
