"""Every input hide setting uses one predicate on the stream and non-stream paths."""

import json
from types import SimpleNamespace

import pytest
from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans

from traceai_huggingface._wrappers import _ChatCompletionWrapper, _TextGenerationWrapper

MARKER = "synthetic-input-predicate-marker"
INPUT_SETTINGS = ["hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images"]


def exported(exporter):
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    return spans[0].attributes, encode_spans(spans).SerializeToString()


def _text_response():
    return {
        "generated_text": " answer",
        "details": {
            "prefill": [{"text": MARKER}, {"text": MARKER}],
            "generated_tokens": 1,
            "finish_reason": "eos_token",
        },
    }


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("flag", INPUT_SETTINGS)
def test_text_prefill_dropped_and_counted(telemetry, flag, stream):
    provider, exporter = telemetry
    tracer = FITracer(provider.get_tracer("predicate"), config=TraceConfig(**{flag: True}))
    request = {"prompt": "p", "stream": stream}
    if stream:
        result = _TextGenerationWrapper(tracer=tracer)(
            lambda **kwargs: iter([_text_response()]), SimpleNamespace(model="m"), (), request
        )
        list(result)
    else:
        _TextGenerationWrapper(tracer=tracer)(
            lambda **kwargs: _text_response(), SimpleNamespace(model="m"), (), request
        )
    attributes, wire = exported(exporter)
    assert MARKER.encode() not in wire
    assert attributes[SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS] == 2
    assert attributes[SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS] == 1


@pytest.mark.parametrize("flag", INPUT_SETTINGS)
def test_chat_stream_keeps_response_fields_only(telemetry, flag):
    provider, exporter = telemetry
    tracer = FITracer(provider.get_tracer("predicate"), config=TraceConfig(**{flag: True}))
    chunks = [
        {"id": "r1", "model": "m", "echo": MARKER, "choices": [{"index": 0, "delta": {
            "role": "assistant",
            "tool_calls": [{"index": 0, "id": "c1", "function": {"name": "lookup", "arguments": "{\"a\""}}],
        }}]},
        {"choices": [{"index": 0, "finish_reason": "tool_calls", "delta": {
            "tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}],
        }}]},
    ]
    result = _ChatCompletionWrapper(tracer=tracer)(
        lambda **kwargs: iter(chunks), SimpleNamespace(model="m"), (),
        {"messages": [{"role": "user", "content": "hi"}], "stream": True},
    )
    list(result)
    attributes, wire = exported(exporter)
    assert MARKER.encode() not in wire
    # Tool calls are output: kept under input settings, with fragments joined.
    assert json.loads(attributes["huggingface.tool_calls"])[0]["function"] == {
        "name": "lookup", "arguments": "{\"a\": 1}",
    }
    assert attributes["huggingface.choices.0.tool_calls.0.arguments"] == "{\"a\": 1}"
