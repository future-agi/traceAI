"""Real OpenRouter SDK calls with synthetic responses and no external traffic."""
import asyncio
import json

import httpx
import pytest
from openrouter import OpenRouter
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from traceai_openrouter import OpenRouterInstrumentor


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = OpenRouterInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    yield exporter
    instrumentor.uninstrument()
    provider.shutdown()


def sdk(handler):
    transport = httpx.MockTransport(handler)
    return OpenRouter(api_key="synthetic-key", client=httpx.Client(transport=transport),
                      async_client=httpx.AsyncClient(transport=transport))


def chat_body():
    return {"id": "chat-1", "object": "chat.completion", "created": 1,
            "model": "vendor/served", "system_fingerprint": None, "choices": [{"index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "Tokyo"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


def attributes(spans):
    finished = spans.get_finished_spans()
    assert len(finished) == 1
    return dict(finished[0].attributes)


def test_chat_sync_records_model_usage_content_without_secret(spans):
    seen = []
    def handle(req):
        seen.append(req)
        return httpx.Response(200, json=chat_body())
    client = sdk(handle)
    result = client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}])
    assert result.choices[0].message.content == "Tokyo"
    a = attributes(spans)
    assert len(seen) == 1 and seen[0].url.host == "openrouter.ai"
    assert a["gen_ai.provider.name"] == "openrouter"
    assert a["gen_ai.request.model"] == "vendor/request"
    assert a["gen_ai.response.model"] == "vendor/served"
    assert a["gen_ai.usage.input_tokens"] == 3
    assert a["gen_ai.usage.output_tokens"] == 2
    assert a["output.value"] == "Tokyo"
    assert "synthetic-key" not in str(a)


def test_chat_async(spans):
    client = sdk(lambda req: httpx.Response(200, json=chat_body()))
    result = asyncio.run(client.chat.send_async(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}]))
    assert result.choices[0].message.content == "Tokyo"
    assert attributes(spans)["gen_ai.usage.input_tokens"] == 3


def test_error_does_not_export_response_or_key(spans):
    client = sdk(lambda req: httpx.Response(401, json={"error": {"message": "synthetic-key is invalid"}}))
    with pytest.raises(Exception):
        client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}])
    a = attributes(spans)
    assert a["error.type"]
    assert "synthetic-key" not in str(a)


def test_chat_stream_finishes_after_consumption_with_final_usage(spans):
    chunks = [{"id": "chat-1", "object": "chat.completion.chunk", "created": 1,
               "model": "vendor/served", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
              for text in ("Tok", "yo")]
    chunks.append({"id": "chat-1", "object": "chat.completion.chunk", "created": 1,
                   "model": "vendor/served", "choices": [],
                   "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}})
    body = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    client = sdk(lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode()))
    stream = client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}], stream=True)
    assert not spans.get_finished_spans()
    assert list(stream)
    a = attributes(spans)
    assert a["output.value"] == "Tokyo"
    assert a["gen_ai.usage.input_tokens"] == 3


def test_embedding_has_usage_and_no_vector_content(spans):
    client = sdk(lambda req: httpx.Response(200, json={
        "object": "list", "model": "vendor/embed", "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
        "usage": {"prompt_tokens": 4, "total_tokens": 4}}))
    answer = client.embeddings.generate(model="vendor/embed", input="secret input")
    assert len(answer.data[0].embedding) == 2
    a = attributes(spans)
    assert a["gen_ai.operation.name"] == "embeddings"
    assert a["gen_ai.usage.input_tokens"] == 4
    assert "input.value" not in a and "output.value" not in a


def test_responses_and_beta_alias(spans):
    body = {"id": "resp_1", "object": "response", "created_at": 1, "completed_at": 2,
            "error": None, "frequency_penalty": None, "incomplete_details": None,
            "instructions": None, "metadata": None, "model": "vendor/served",
            "output": [], "output_text": "Tokyo", "parallel_tool_calls": False,
            "presence_penalty": None, "status": "completed", "temperature": None,
            "tool_choice": "auto", "tools": [], "top_p": None,
            "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5,
                      "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 0}}}
    client = sdk(lambda req: httpx.Response(200, json=body))
    assert client.responses.send(model="vendor/request", input="Japan?").output_text == "Tokyo"
    assert client.beta.responses.send(model="vendor/request", input="Japan?").output_text == "Tokyo"
    finished = spans.get_finished_spans()
    assert len(finished) == 2
    assert all(s.attributes["gen_ai.provider.name"] == "openrouter" for s in finished)
    assert all(s.attributes.get("gen_ai.usage.output_tokens") == 2 for s in finished), [dict(s.attributes) for s in finished]


def test_responses_stream_final_event_usage(spans):
    response = {"id": "resp_1", "object": "response", "created_at": 1, "completed_at": 2,
                "error": None, "frequency_penalty": None, "incomplete_details": None,
                "instructions": None, "metadata": None, "model": "vendor/served",
                "output": [], "output_text": "Tokyo", "parallel_tool_calls": False,
                "presence_penalty": None, "status": "completed", "temperature": None,
                "tool_choice": "auto", "tools": [], "top_p": None,
                "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5,
                          "input_tokens_details": {"cached_tokens": 0},
                          "output_tokens_details": {"reasoning_tokens": 0}}}
    event = {"type": "response.completed", "sequence_number": 1, "response": response}
    payload = "data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n"
    client = sdk(lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=payload.encode()))
    stream = client.responses.send(model="vendor/request", input="Japan?", stream=True)
    assert list(stream)
    a = attributes(spans)
    assert a["gen_ai.response.model"] == "vendor/served"
    assert a["gen_ai.usage.output_tokens"] == 2
    assert a["output.value"] == "Tokyo"


def test_stream_early_close_marks_incomplete_without_claiming_final_text(spans):
    chunks = [{"id": "chat-1", "object": "chat.completion.chunk", "created": 1,
               "model": "vendor/served", "choices": [{"index": 0, "delta": {"content": "Tok"}, "finish_reason": None}]}]
    body = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    client = sdk(lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode()))
    with client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}], stream=True) as stream:
        next(stream)
    a = attributes(spans)
    assert a["openrouter.stream.incomplete"] is True
    assert "output.value" not in a


def test_chat_async_stream_usage(spans):
    chunks = [{"id": "chat-1", "object": "chat.completion.chunk", "created": 1,
               "model": "vendor/served", "choices": [{"index": 0, "delta": {"content": "Tokyo"}, "finish_reason": None}]},
              {"id": "chat-1", "object": "chat.completion.chunk", "created": 1,
               "model": "vendor/served", "choices": [],
               "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}]
    body = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    client = sdk(lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode()))
    async def run():
        stream = await client.chat.send_async(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}], stream=True)
        return [chunk async for chunk in stream]
    assert len(asyncio.run(run())) == 2
    a = attributes(spans)
    assert a["output.value"] == "Tokyo"
    assert a["gen_ai.usage.input_tokens"] == 3


def test_chat_async_close_ends_incomplete_span(spans):
    chunk = {"id": "chat-1", "object": "chat.completion.chunk", "created": 1,
             "model": "vendor/served", "choices": [{"index": 0, "delta": {"content": "Tok"}, "finish_reason": None}]}
    body = "data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n"
    client = sdk(lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode()))
    async def run():
        stream = await client.chat.send_async(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}], stream=True)
        await stream.__anext__()
        await stream.close()
    asyncio.run(run())
    assert attributes(spans)["openrouter.stream.incomplete"] is True


CALL = "gen_ai.output.messages.0.message.tool_calls.0.tool_call"
ARGUMENTS = '{"city": "Oslo"}'
WEATHER = {"id": "call-1", "type": "function", "function": {"name": "get_weather", "arguments": ARGUMENTS}}


def tool_chat(content=None):
    body = chat_body()
    body["choices"][0].update(finish_reason="tool_calls",
                              message={"role": "assistant", "content": content, "tool_calls": [WEATHER]})
    return httpx.Response(200, json=body)


def tool_chat_stream(content=None):
    first = {**WEATHER, "index": 0, "function": {"name": "get_weather", "arguments": '{"city"'}}
    return delta_stream([{"role": "assistant", "content": content, "tool_calls": [first]},
                         {"tool_calls": [{"index": 0, "function": {"arguments": ': "Oslo"}'}}]}])


def delta_stream(deltas):
    chunks = [{"id": "chat-1", "object": "chat.completion.chunk", "created": 1, "model": "vendor/served",
               "choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in deltas]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=("".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n").encode())


@pytest.mark.parametrize("stream", [False, True])
def test_chat_tool_calls_are_recorded(spans, stream):
    client = sdk(lambda req: tool_chat_stream() if stream else tool_chat())
    result = client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Weather?"}], stream=stream)
    if stream:
        assert len(list(result)) == 2
    a = attributes(spans)
    assert (a[f"{CALL}.id"], a[f"{CALL}.function.name"]) == ("call-1", "get_weather")
    assert a[f"{CALL}.function.arguments"] == ARGUMENTS
    # A message without a role does not appear in the chat view of a trace.
    assert a["gen_ai.output.messages.0.message.role"] == "assistant"
    assert "gen_ai.output.messages.0.message.content" not in a


@pytest.mark.parametrize("stream", [False, True])
def test_the_text_next_to_a_tool_call_is_part_of_the_message(spans, stream):
    client = sdk(lambda req: tool_chat_stream("Let me look.") if stream else tool_chat("Let me look."))
    result = client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Weather?"}], stream=stream)
    if stream:
        assert len(list(result)) == 2
    a = attributes(spans)
    assert a["gen_ai.output.messages.0.message.content"] == a["output.value"] == "Let me look."


def test_streamed_calls_that_share_an_index_stay_apart(spans):
    def call(call_id, name, arguments):
        return {"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                "function": {"name": name, "arguments": arguments}}]}

    deltas = [call("call-1", "get_weather", '{"city":'), call("other-id", None, ' "Oslo"}'),
              call("call-2", "get_weather", '{"city": "Paris"}')]
    client = sdk(lambda req: delta_stream(deltas))
    result = client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Weather?"}], stream=True)
    assert len(list(result)) == 3
    a = attributes(spans)
    calls = "gen_ai.output.messages.0.message.tool_calls.{}.tool_call.function.arguments"
    assert [a[calls.format(n)] for n in (0, 1)] == ['{"city": "Oslo"}', '{"city": "Paris"}']


@pytest.mark.parametrize("stream", [False, True])
def test_an_answer_that_tracing_cannot_read_reaches_the_application(spans, monkeypatch, stream):
    def unreadable(self, value):
        raise ValueError("synthetic")

    monkeypatch.setattr("traceai_openrouter._ToolCalls.observe", unreadable)
    client = sdk(lambda req: tool_chat_stream() if stream else tool_chat())
    result = client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Weather?"}], stream=stream)
    if stream:
        assert len(list(result)) == 2
    else:
        assert result.choices[0].message.tool_calls[0].id == "call-1"
    assert attributes(spans)["gen_ai.response.model"] == "vendor/served"
    assert spans.get_finished_spans()[0].status.status_code is not StatusCode.ERROR


def test_responses_function_call_is_recorded(spans):
    item = {"type": "function_call", "id": "fc-1", "call_id": "call-1", "name": "get_weather",
            "arguments": ARGUMENTS, "status": "completed"}
    body = {"completed_at": None, "created_at": 1, "error": None, "frequency_penalty": None, "id": "r-1",
            "incomplete_details": None, "instructions": None, "metadata": None, "model": "vendor/served",
            "object": "response", "output": [item], "parallel_tool_calls": False, "presence_penalty": None,
            "status": "completed", "temperature": None, "tool_choice": "auto", "tools": [], "top_p": None}
    sdk(lambda req: httpx.Response(200, json=body)).responses.send(model="vendor/request", input="Weather?")
    a = attributes(spans)
    assert (a[f"{CALL}.id"], a[f"{CALL}.function.name"]) == ("call-1", "get_weather")
    assert a[f"{CALL}.function.arguments"] == ARGUMENTS


@pytest.mark.parametrize("flag", ["hide_outputs", "hide_output_messages", "hide_output_text"])
@pytest.mark.parametrize("stream", [False, True])
def test_tool_arguments_follow_the_output_settings(flag, stream):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = OpenRouterInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**{flag: True}))
    try:
        client = sdk(lambda req: tool_chat_stream() if stream else tool_chat())
        result = client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Weather?"}], stream=stream)
        if stream:
            list(result)
        assert "Oslo" not in str(attributes(exporter))
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def test_hide_inputs_outputs(spans):
    OpenRouterInstrumentor().uninstrument()
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = OpenRouterInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=TraceConfig(hide_inputs=True, hide_outputs=True))
    try:
        client = sdk(lambda req: httpx.Response(200, json=chat_body()))
        client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "secret prompt"}])
        a = attributes(exporter)
        assert "input.value" not in a and "output.value" not in a
        assert a["gen_ai.usage.input_tokens"] == 3
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


def test_uninstrument_restores_methods(spans):
    instrumentor = OpenRouterInstrumentor()
    instrumentor.uninstrument()
    client = sdk(lambda req: httpx.Response(200, json=chat_body()))
    client.chat.send(model="vendor/request", messages=[{"role": "user", "content": "Japan?"}])
    assert spans.get_finished_spans() == ()
