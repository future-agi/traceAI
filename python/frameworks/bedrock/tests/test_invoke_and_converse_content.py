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
        ("us.deepseek.r1-v1:0", {"choices": [{"text": ANSWER}]}),
        (
            "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abc",
            {"role": "assistant", "content": [{"type": "text", "text": ANSWER}]},
        ),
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


@pytest.mark.parametrize(
    "model_id,request_body",
    [
        ("amazon.titan-text-express-v1", {"inputText": PROMPT, "textGenerationConfig": {"topP": 0.5}}),
        (
            "amazon.nova-lite-v1:0",
            {"messages": [{"role": "user", "content": [{"text": PROMPT}]}], "inferenceConfig": {"topP": 0.5}},
        ),
        (
            "anthropic.claude-3-haiku-20240307-v1:0",
            {"system": PROMPT, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5},
        ),
        ("amazon.nova-canvas-v1:0", {"taskType": "TEXT_IMAGE", "textToImageParams": {"text": PROMPT}}),
        (
            "amazon.nova-2-multimodal-embeddings-v1:0",
            {"taskType": "SINGLE_EMBEDDING", "singleEmbeddingParams": {"text": {"value": PROMPT}}},
        ),
    ],
)
def test_hidden_inputs_leave_no_content_on_the_span(traced, model_id, request_body):
    client, exporter = traced(TraceConfig(hide_inputs=True))
    invoke(client, model_id, request_body, {"results": []})
    attributes = dict(only_span(exporter).attributes)
    # The core package applies the setting to the request parameters; its own tests cover that.
    attributes.pop(SpanAttributes.GEN_AI_REQUEST_PARAMETERS, None)
    assert PROMPT not in str(attributes)


def test_content_that_is_not_a_plain_prompt_is_recorded_as_json(traced):
    client, exporter = traced()
    body = {"taskType": "TEXT_IMAGE", "textToImageParams": {"text": PROMPT}}
    invoke(client, "amazon.nova-canvas-v1:0", body, {"images": []})
    attributes = only_span(exporter).attributes
    assert json.loads(attributes[SpanAttributes.INPUT_VALUE]) == {"textToImageParams": {"text": PROMPT}}
    assert attributes[SpanAttributes.INPUT_MIME_TYPE] == "application/json"


def test_a_prompt_stays_the_input_next_to_other_content(traced):
    client, exporter = traced()
    invoke(client, "meta.llama3-2-11b-instruct-v1:0", {"prompt": PROMPT, "images": ["aGk="]}, {"generation": ANSWER})
    assert only_span(exporter).attributes[SpanAttributes.INPUT_VALUE] == PROMPT


CONVERSE_ANSWER = {
    "output": {"message": {"role": "assistant", "content": [{"text": ANSWER}]}},
    "stopReason": "end_turn",
    "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
    "metrics": {"latencyMs": 1},
}


def long_conversation(tool_use, tool_result, turns=15, calls_per_turn=3):
    """A question, then turns of text, parallel tool calls and their results."""
    messages = [{"role": "user", "content": [{"text": PROMPT, "type": "text"}]}]
    for turn in range(turns):
        calls = [f"t{turn}-{index}" for index in range(calls_per_turn)]
        text = {"text": "checking", "type": "text"}
        messages.append({"role": "assistant", "content": [text, *(tool_use(call) for call in calls)]})
        messages.append({"role": "user", "content": [tool_result(call) for call in calls]})
    return messages


def assert_request_is_identified(exporter, model, provider="aws"):
    attributes = only_span(exporter).attributes
    assert attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] == model
    assert attributes[SpanAttributes.GEN_AI_PROVIDER_NAME] == provider
    assert attributes[SpanAttributes.GEN_AI_SPAN_KIND] == "LLM"
    assert "7" in attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS]


def input_message(exporter, index):
    prefix = f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{index}."
    return {key[len(prefix):]: value for key, value in only_span(exporter).attributes.items() if key.startswith(prefix)}


def assert_answer_and_start_are_there(exporter, first_messages):
    attributes = only_span(exporter).attributes
    assert ANSWER in attributes[SpanAttributes.OUTPUT_VALUE]
    assert ANSWER in str({k: v for k, v in attributes.items() if k.startswith(SpanAttributes.GEN_AI_OUTPUT_MESSAGES)})
    assert attributes[SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS] == 11
    assert attributes[SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS] == 22
    for index, text in enumerate(first_messages):
        assert text in str(input_message(exporter, index))


# The number of attributes a span holds is the same in every OpenTelemetry version. What happens beyond it is not:
# before 1.46 the oldest attribute goes, from 1.46 on the new one is refused.
LENGTHS = [(15, 3), (15, 1), (40, 1), (60, 5)]


@pytest.mark.parametrize("turns,calls", LENGTHS)
@pytest.mark.parametrize("streamed", [False, True])
def test_a_long_converse_conversation_keeps_its_start_model_tokens_and_answer(traced, monkeypatch, streamed, turns, calls):
    client, exporter = traced()
    messages = long_conversation(
        lambda call: {"toolUse": {"toolUseId": call, "name": "lookup", "input": {"city": "Oslo"}}},
        lambda call: {"toolResult": {"toolUseId": call, "content": [{"text": "sunny"}]}},
        turns, calls,
    )
    for message in messages:
        for block in message["content"]:
            block.pop("type", None)
    usage = {"inputTokens": 11, "outputTokens": 22, "totalTokens": 33}
    request = dict(modelId="amazon.nova-lite-v1:0", messages=messages, system=[{"text": "synthetic system"}],
                   inferenceConfig={"maxTokens": 7})
    if streamed:
        events = [
            {"messageStart": {"role": "assistant"}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": ANSWER}}},
            {"messageStop": {"stopReason": "end_turn"}},
            {"metadata": {"usage": usage}},
        ]
        monkeypatch.setattr(client, "_make_api_call", lambda operation, parameters: {"stream": iter(events)})
        assert list(client.converse_stream(**request)["stream"]) == events
    else:
        with Stubber(client) as stub:
            stub.add_response("converse", {**CONVERSE_ANSWER, "usage": usage}, request)
            client.converse(**request)
    assert_request_is_identified(exporter, "amazon.nova-lite-v1:0")
    assert_answer_and_start_are_there(exporter, ["synthetic system", PROMPT])
    assert only_span(exporter).dropped_attributes == 0
    # Of the history, the tool calls go first and the latest messages last.
    assert input_message(exporter, len(messages))["message.role"] == "user"
    assert "checking" in str(input_message(exporter, len(messages) - 1))


@pytest.mark.parametrize("turns,calls", LENGTHS)
def test_a_long_claude_conversation_keeps_its_start_model_tokens_and_answer(traced, turns, calls):
    client, exporter = traced()
    messages = long_conversation(
        lambda call: {"type": "tool_use", "id": call, "name": "lookup", "input": {"city": "Oslo"}},
        lambda call: {"type": "tool_result", "tool_use_id": call, "content": "sunny"},
        turns, calls,
    )
    answer = {
        "role": "assistant", "content": [{"type": "text", "text": ANSWER}], "usage": {"input_tokens": 11, "output_tokens": 22},
    }
    invoke(client, "anthropic.claude-3-haiku-20240307-v1:0", {"messages": messages, "max_tokens": 7}, answer)
    assert_request_is_identified(exporter, "claude-3-haiku-20240307-v1:0", provider="anthropic")
    assert_answer_and_start_are_there(exporter, [PROMPT, "checking"])
    assert only_span(exporter).dropped_attributes == 0


@pytest.mark.parametrize("answer_calls", [7, 8, 10])
@pytest.mark.parametrize("history_calls", [1, 3, 8])
@pytest.mark.parametrize("api", ["converse", "converse_stream", "claude"])
def test_an_answer_with_many_tool_calls_pushes_nothing_out(traced, monkeypatch, api, history_calls, answer_calls):
    client, exporter = traced()
    usage = {"inputTokens": 11, "outputTokens": 22, "totalTokens": 33}
    names = [f"a{index}" for index in range(answer_calls)]
    if api == "claude":
        use = lambda call: {"type": "tool_use", "id": call, "name": "lookup", "input": {"city": "Oslo"}}  # noqa: E731
        result = lambda call: {"type": "tool_result", "tool_use_id": call, "content": "sunny"}  # noqa: E731
        body = json.dumps({
            "role": "assistant", "content": [{"type": "text", "text": ANSWER}, *map(use, names)],
            "usage": {"input_tokens": 11, "output_tokens": 22},
        }).encode()
    else:
        use = lambda call: {"toolUse": {"toolUseId": call, "name": "lookup", "input": {"city": "Oslo"}}}  # noqa: E731
        result = lambda call: {"toolResult": {"toolUseId": call, "content": [{"text": "sunny"}]}}  # noqa: E731
        content = [{"text": ANSWER}, *map(use, names)]
        response = {"output": {"message": {"role": "assistant", "content": content}}, "usage": usage}
        events = [{"messageStart": {"role": "assistant"}}, {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": ANSWER}}}]
        for index, call in enumerate(names, 1):
            start = {"toolUse": {"toolUseId": call, "name": "lookup"}}
            events.append({"contentBlockStart": {"contentBlockIndex": index, "start": start}})
            events.append({"contentBlockDelta": {"contentBlockIndex": index, "delta": {"toolUse": {"input": "{}"}}}})
        events += [{"messageStop": {"stopReason": "tool_use"}}, {"metadata": {"usage": usage}}]

    def answer(operation, parameters):
        if api == "claude":
            return {"body": StreamingBody(io.BytesIO(body), len(body)), "ResponseMetadata": {}}
        return {"stream": iter(events)} if api == "converse_stream" else response

    monkeypatch.setattr(client, "_make_api_call", answer)
    recorded_calls = set()
    for turns in range(answer_calls % 3, 41, 3):
        exporter.clear()
        messages = long_conversation(use, result, turns, history_calls)
        if api == "claude":
            request = json.dumps({"messages": messages, "max_tokens": 7})
            client.invoke_model(modelId="anthropic.claude-3-haiku-20240307-v1:0", body=request)
            assert_request_is_identified(exporter, "claude-3-haiku-20240307-v1:0", provider="anthropic")
            assert_answer_and_start_are_there(exporter, [PROMPT, "checking"])
        else:
            request = dict(modelId="m", messages=messages, system=[{"text": "synthetic system"}], inferenceConfig={"maxTokens": 7})
            list((client.converse(**request) if api == "converse" else client.converse_stream(**request)["stream"]))
            assert_request_is_identified(exporter, "m")
            assert_answer_and_start_are_there(exporter, ["synthetic system", PROMPT])
        span = only_span(exporter)
        assert span.dropped_attributes == 0
        calls = [key.rsplit(".tool_call.", 1) for key in span.attributes
                 if key.startswith(SpanAttributes.GEN_AI_OUTPUT_MESSAGES) and ".tool_call." in key]
        # A tool call is there whole or not at all.
        assert all([name for name, _ in calls].count(name) == 3 for name, _ in calls)
        recorded_calls.add(len(calls) // 3)
    # A short conversation leaves room for all of them, a long one for the first few.
    # The output value of a Claude answer is the whole response, with every call.
    assert max(recorded_calls) == answer_calls or history_calls == 8
    assert min(recorded_calls) >= (4 if api == "claude" else 5)


def test_a_short_conversation_keeps_every_tool_call(traced):
    client, exporter = traced()
    messages = long_conversation(
        lambda call: {"type": "tool_use", "id": call, "name": "lookup", "input": {"city": "Oslo"}},
        lambda call: {"type": "tool_result", "tool_use_id": call, "content": "sunny"},
        turns=3,
    )
    invoke(client, "anthropic.claude-3-haiku-20240307-v1:0", {"messages": messages, "max_tokens": 7}, {"content": []})
    assert str(dict(only_span(exporter).attributes)).count("tool_call.function.name") == 9


@pytest.mark.parametrize(
    "body,answer",
    [
        ([{"generated_text": ANSWER}], ANSWER),
        ({"generated_text": ANSWER}, ANSWER),
        ({"output": ANSWER}, ANSWER),
        ({"results": ANSWER}, None),
        ({"choices": [ANSWER]}, None),
        ({"output": {"message": ANSWER}}, None),
        ([1, 2], None),
        (ANSWER, None),
    ],
)
def test_the_tokens_are_recorded_whatever_the_shape_of_the_body(traced, monkeypatch, body, answer):
    client, exporter = traced()
    raw = json.dumps(body).encode()
    headers = {"x-amzn-bedrock-input-token-count": "21", "x-amzn-bedrock-output-token-count": "22"}
    monkeypatch.setattr(
        client, "_unwrapped_invoke_model",
        lambda **kwargs: {"body": StreamingBody(io.BytesIO(raw), len(raw)), "ResponseMetadata": {"HTTPHeaders": headers}},
    )
    assert client.invoke_model(modelId="custom.model", body=json.dumps({"prompt": PROMPT}))["body"].read() == raw
    attributes = only_span(exporter).attributes
    assert attributes[SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS] == 43
    assert attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] == "custom.model"
    assert attributes.get(SpanAttributes.OUTPUT_VALUE) == answer


def test_a_converse_answer_that_tracing_cannot_read_reaches_the_application(traced, monkeypatch):
    client, exporter = traced()
    odd = {"output": {"message": {"role": "assistant", "content": ["not a block"]}}, "usage": {"inputTokens": 3}}
    monkeypatch.setattr(client, "_unwrapped_converse", lambda **kwargs: odd)
    assert client.converse(modelId="amazon.nova-lite-v1:0", messages=[]) is odd
    span = only_span(exporter)
    assert span.status.status_code is StatusCode.OK
    assert span.attributes[SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS] == 3


def test_request_parameters_keep_the_model_settings(traced):
    client, exporter = traced()
    invoke(client, "amazon.titan-text-express-v1", {"inputText": PROMPT, "topP": 0.5}, {"results": []})
    attributes = only_span(exporter).attributes
    assert json.loads(attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS]) == {"inputText": PROMPT, "topP": 0.5}
    assert attributes[SpanAttributes.INPUT_VALUE] == PROMPT


def test_refused_call_records_the_error_once(traced):
    client, exporter = traced()
    with Stubber(client) as stub:
        stub.add_client_error("invoke_model", "ThrottlingException", "synthetic limit")
        with pytest.raises(client.exceptions.ThrottlingException):
            client.invoke_model(modelId="meta.llama3-8b-instruct-v1:0", body=json.dumps({"prompt": PROMPT}))
    span = only_span(exporter)
    assert span.status.status_code is StatusCode.ERROR
    assert [event.name for event in span.events] == ["exception"]
    assert span.attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] == "meta.llama3-8b-instruct-v1:0"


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
