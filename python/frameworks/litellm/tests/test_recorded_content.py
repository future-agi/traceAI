"""The fields of a LiteLLM span that filters and evaluations read."""

import contextlib
import json
from enum import Enum

import litellm
import pytest
from litellm.types.utils import Message
from openai.types.chat import ChatCompletionMessage
from pydantic import BaseModel
from test_lifecycle import MESSAGES
from test_privacy_and_choices import attrs, capture

import traceai_litellm
from fi_instrumentation import TraceConfig

CALL = {"model": "gpt-4o-mini", "mock_response": "hello", "api_key": "synthetic-key"}
ADDRESS = "https://example.invalid/image.png"
TOOL_CALL = {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": '{"x": 1}'}}


def recorded(messages, **settings):
    with capture(TraceConfig(**settings)) as exporter:
        litellm.completion(messages=messages, **CALL)
    return attrs(exporter)


def test_the_input_is_the_list_of_messages():
    actual = recorded(MESSAGES)
    assert json.loads(actual["input.value"]) == MESSAGES
    assert actual["gen_ai.request.model"] == CALL["model"]


def test_the_input_follows_the_redaction():
    messages = [{"role": "user", "content": "mail jane@example.com"}]
    actual = recorded(messages, pii_redaction=True)
    assert "jane@example.com" not in json.dumps(actual)
    assert json.loads(actual["input.value"])[0]["role"] == "user"


@pytest.mark.parametrize("image_url", [ADDRESS, {"url": ADDRESS}], ids=["text", "object"])
@pytest.mark.parametrize("hide", [False, True])
def test_both_forms_of_an_image_address(image_url, hide):
    text = {"type": "text", "text": "what is this"}
    messages = [{"role": "user", "content": [text, {"type": "image_url", "image_url": image_url}]}]
    actual = recorded(messages, hide_input_images=hide)
    prefix = "gen_ai.input.messages.0.message.contents"
    assert actual[f"{prefix}.0.message_content.text"] == "what is this"
    assert actual[f"{prefix}.1.message_content.type"] == "image"
    if hide:
        assert ADDRESS not in json.dumps(actual)
        return
    assert actual[f"{prefix}.1.message_content.image"] == ADDRESS
    assert json.loads(actual["gen_ai.input.images"]) == [ADDRESS]
    assert json.loads(actual["input.value"])[0]["content"][0] == text


class Role(Enum):
    USER = "user"


class Place:
    def __str__(self):
        return "a place"

    def model_dump(self):
        raise AssertionError("an object of the application was opened")


class ApplicationMessage(BaseModel):
    role: Role
    content: str
    name: str = "app"
    private_note: str = "synthetic-note"


@pytest.mark.parametrize("form", ["object", "dictionary with objects", "OpenAI SDK objects"])
def test_the_answer_of_a_tool_loop_stays_in_the_conversation(form):
    question = {"role": "user", "content": "where"}
    answer = Message(role="assistant", content="let me look", tool_calls=[TOOL_CALL])
    if form == "dictionary with objects":
        answer = {"role": "assistant", "content": answer.content, "tool_calls": answer.tool_calls}
    elif form == "OpenAI SDK objects":
        fields = {"role": "assistant", "content": answer.content, "tool_calls": [TOOL_CALL]}
        answer = {**fields, "tool_calls": ChatCompletionMessage.model_validate(fields).tool_calls}
    result = {"role": "tool", "tool_call_id": "call_1", "content": "found"}
    messages = [question, answer, result]
    with capture() as exporter:
        # Older LiteLLM versions refuse some of these forms themselves. The step has the conversation anyway.
        with contextlib.suppress(Exception):
            litellm.completion(messages=messages, **CALL)
    actual = dict(exporter.get_finished_spans()[0].attributes)
    prefix = "gen_ai.input.messages.1.message.tool_calls.0.tool_call"
    assert actual[f"{prefix}.function.name"] == "lookup"
    first, second, third = json.loads(actual["input.value"])
    assert first == question
    assert (second["role"], second["content"]) == ("assistant", "let me look")
    assert second["tool_calls"][0]["id"] == "call_1"
    assert second["tool_calls"][0]["function"] == TOOL_CALL["function"]
    assert third == result


def test_a_role_and_a_text_of_other_types_are_recorded_as_text():
    class Text(str):
        def __str__(self):
            return "another text"

    role = Enum("Role", {"USER": "user"}, type=str).USER
    actual = traceai_litellm._process_messages([{"role": role, "content": Text("where")}])
    (message,) = actual["filtered_messages"]
    assert message == {"role": "user", "content": "where"}
    assert {type(value) for value in message.values()} == {str}


def test_only_the_message_of_an_application_object_is_recorded():
    fields = traceai_litellm._chat_fields(ApplicationMessage(role=Role.USER, content="where"))
    assert fields == {"role": "user", "content": "where", "name": "app"}


def test_an_object_inside_a_message_is_written_with_its_text():
    message = Message(role="assistant", content="hi")
    message.function_call = {"name": "go", "arguments": Place()}
    fields = traceai_litellm._chat_fields(message)
    assert fields["function_call"] == {"name": "go", "arguments": "a place"}


def embed(monkeypatch, inputs=2, **settings):
    data = [{"object": "embedding", "index": i, "embedding": [i + 0.125, 0.5]} for i in range(inputs)]
    reply = litellm.EmbeddingResponse(
        object="list", model="embed", data=data, usage={"prompt_tokens": 2, "total_tokens": 2}
    )
    monkeypatch.setattr(litellm, "embedding", lambda **kwargs: reply)
    with capture(TraceConfig(**settings)) as exporter:
        assert litellm.embedding(model="embed", input=[f"text {i}" for i in range(inputs)]) is reply
    return attrs(exporter)


def test_the_reply_of_an_embedding_call(monkeypatch):
    actual = embed(monkeypatch)
    vectors = [[0.125, 0.5], [1.125, 0.5]]
    assert [item["embedding"] for item in json.loads(actual["embedding.embeddings"])] == vectors
    output = json.loads(actual["output.value"])
    assert output["model"] == "embed"
    assert [item["embedding"] for item in output["data"]] == vectors
    assert json.loads(actual["embedding.embeddings.1.embedding.vector"]) == vectors[1]


@pytest.mark.parametrize("setting", [
    "hide_outputs", "hide_output_text", "hide_output_messages", "hide_embedding_vectors",
])
def test_the_settings_that_hide_output_or_vectors(monkeypatch, setting):
    actual = embed(monkeypatch, **{setting: True})
    assert "embedding.embeddings" not in actual
    assert "0.125" not in actual.get("output.value", "")


def test_the_reply_of_a_large_batch(monkeypatch):
    actual = embed(monkeypatch, inputs=300)
    assert actual["embedding.model_name"] == "embed"
    assert "text 299" in actual["input.value"]
    assert json.loads(actual["embedding.embeddings.47.embedding.vector"]) == [47.125, 0.5]
    assert len(json.loads(actual["embedding.embeddings"])) == 300
    assert len(json.loads(actual["output.value"])["data"]) == 300
