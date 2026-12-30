"""What InvokeModel and Converse spans record, with a real botocore client and stubbed responses."""

import io
import json

import boto3
import pytest
from botocore.exceptions import ParamValidationError
from botocore.response import StreamingBody
from botocore.stub import Stubber
from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_bedrock import BedrockInstrumentor

PROMPT = "synthetic prompt"
ANSWER = "synthetic answer"


@pytest.fixture
def traced():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = BedrockInstrumentor()

    def start(config=None):
        instrumentor.instrument(tracer_provider=provider, config=config)
        client = boto3.client(
            "bedrock-runtime", region_name="us-east-1", aws_access_key_id="synthetic", aws_secret_access_key="synthetic"
        )
        return client, exporter

    yield start
    instrumentor.uninstrument()
    provider.shutdown()


def invoke(client, model_id, request, response_body):
    raw = response_body if isinstance(response_body, bytes) else json.dumps(response_body).encode()
    with Stubber(client) as stub:
        stub.add_response(
            "invoke_model", {"body": StreamingBody(io.BytesIO(raw), len(raw)), "contentType": "application/json"}
        )
        response = client.invoke_model(modelId=model_id, body=json.dumps(request))
    assert response["body"].read() == raw


def only_span(exporter):
    (span,) = exporter.get_finished_spans()
    return span


@pytest.mark.parametrize(
    "model_id,response",
    [
        ("meta.llama3-8b-instruct-v1:0", {"generation": ANSWER}),
        ("us.meta.llama3-3-70b-instruct-v1:0", {"generation": ANSWER}),
        ("amazon.titan-text-express-v1", {"results": [{"outputText": ANSWER}]}),
        ("mistral.mistral-7b-instruct-v0:2", {"outputs": [{"text": ANSWER}]}),
        ("us.amazon.nova-lite-v1:0", {"output": {"message": {"content": [{"text": ANSWER}]}}}),
        ("cohere.command-r-v1:0", {"text": ANSWER}),
        ("openai.gpt-oss-20b-1:0", {"choices": [{"message": {"content": ANSWER}}]}),
        ("cohere.command-text-v14", {"generations": [{"text": ANSWER}]}),
    ],
)
def test_invoke_model_records_the_answer_of_each_response_shape(traced, model_id, response):
    client, exporter = traced()
    invoke(client, model_id, {"prompt": PROMPT}, response)
    span = only_span(exporter)
    assert ANSWER in span.attributes[SpanAttributes.OUTPUT_VALUE]
    assert span.attributes[SpanAttributes.INPUT_VALUE] == PROMPT
    assert span.status.status_code is StatusCode.OK


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b'{"results": 5}'])
def test_unexpected_response_body_reaches_the_application(traced, raw):
    client, exporter = traced()
    invoke(client, "custom.model", {"prompt": PROMPT}, raw)
    assert only_span(exporter).status.status_code is StatusCode.OK


def test_embedding_model_has_the_embedding_kind(traced):
    client, exporter = traced()
    invoke(client, "amazon.titan-embed-text-v2:0", {"inputText": PROMPT}, {"embedding": [0.5]})
    assert only_span(exporter).attributes[SpanAttributes.GEN_AI_SPAN_KIND] == "EMBEDDING"


@pytest.mark.parametrize("hidden", ["hide_inputs", "hide_input_messages", "hide_input_text"])
@pytest.mark.parametrize(
    "request_body",
    [
        {"inputText": PROMPT, "textGenerationConfig": {"topP": 0.5}},
        {"messages": [{"role": "user", "content": [{"text": PROMPT}]}], "inferenceConfig": {"topP": 0.5}},
    ],
)
def test_request_parameters_hold_settings_and_no_prompt(traced, hidden, request_body):
    client, exporter = traced(TraceConfig(**{hidden: True}))
    invoke(client, "amazon.titan-text-express-v1", request_body, {"results": []})
    assert PROMPT not in only_span(exporter).attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS]


def test_request_parameters_keep_the_model_settings(traced):
    client, exporter = traced()
    invoke(client, "amazon.titan-text-express-v1", {"inputText": PROMPT, "topP": 0.5}, {"results": []})
    assert json.loads(only_span(exporter).attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS]) == {"topP": 0.5}


def test_refused_call_records_the_error_once(traced):
    client, exporter = traced()
    with Stubber(client) as stub:
        stub.add_client_error("invoke_model", "ThrottlingException", "synthetic limit")
        with pytest.raises(client.exceptions.ThrottlingException):
            client.invoke_model(modelId="meta.llama3-8b-instruct-v1:0", body=json.dumps({"prompt": PROMPT}))
    span = only_span(exporter)
    assert span.status.status_code is StatusCode.ERROR
    assert [event.name for event in span.events] == ["exception"]


def test_converse_records_the_tool_call_of_the_answer_and_of_the_history(traced):
    client, exporter = traced()
    tool_use = {"toolUseId": "t1", "name": "lookup", "input": {"city": "Oslo"}}
    assistant = {"role": "assistant", "content": [{"toolUse": tool_use}]}
    tool_result = {"role": "user", "content": [{"toolResult": {"toolUseId": "t1", "content": [{"text": "sunny"}]}}]}
    with Stubber(client) as stub:
        stub.add_response(
            "converse",
            {
                "output": {"message": assistant},
                "stopReason": "tool_use",
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                "metrics": {"latencyMs": 1},
            },
        )
        client.converse(
            modelId="amazon.nova-lite-v1:0",
            messages=[{"role": "user", "content": [{"text": PROMPT}]}, assistant, tool_result],
        )
    attributes = only_span(exporter).attributes
    for message in (f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.1", f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0"):
        assert attributes[f"{message}.message.tool_calls.0.tool_call.function.name"] == "lookup"
        assert json.loads(attributes[f"{message}.message.tool_calls.0.tool_call.function.arguments"]) == {"city": "Oslo"}


def test_invalid_converse_request_gets_the_sdk_error(traced):
    client, exporter = traced()
    with pytest.raises(ParamValidationError):
        client.converse(modelId="amazon.nova-lite-v1:0", messages="not a list")
    assert only_span(exporter).status.status_code is StatusCode.ERROR
