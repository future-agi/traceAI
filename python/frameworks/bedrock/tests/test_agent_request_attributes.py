"""The arguments of invoke_agent are on the span, and what the user wrote follows the hide settings."""

import json

import boto3
import pytest
from botocore.client import BaseClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from traceai_bedrock import BedrockInstrumentor

NAMES = {"agentId": "AGENT", "agentAliasId": "ALIAS", "sessionId": "session-1"}
SETTINGS = {"enableTrace": False, "endSession": True, "memoryId": "memory-1"}
CONTENT = {"inputText": "text-canary", "sessionState": {"sessionAttributes": {"plan": "state-canary"}}}


class Stream:
    def __iter__(self):
        return iter([{"chunk": {"bytes": b"answer"}}])

    def close(self):
        pass


@pytest.fixture
def invoke(monkeypatch):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    sent = []

    def run(request, error=None, **settings):
        BedrockInstrumentor().instrument(tracer_provider=provider, config=TraceConfig(**settings))
        client = boto3.session.Session().client(
            "bedrock-agent-runtime", region_name="us-east-1", endpoint_url="https://offline.invalid",
            aws_access_key_id="synthetic", aws_secret_access_key="synthetic",
        )

        def api_call(self, operation_name, parameters):
            sent.append(parameters)
            if error is not None:
                raise error
            return {"completion": Stream()}

        monkeypatch.setattr(BaseClient, "_make_api_call", api_call)
        if error is None:
            list(client.invoke_agent(**request)["completion"])
        else:
            with pytest.raises(type(error)):
                client.invoke_agent(**request)
        assert sent == [request]
        (span,) = exporter.get_finished_spans()
        return span

    yield run
    BedrockInstrumentor().uninstrument()
    provider.shutdown()


def test_every_argument_is_recorded_under_its_name(invoke):
    attributes = invoke({**NAMES, **SETTINGS, **CONTENT}).attributes
    for name, value in {**NAMES, **SETTINGS, "inputText": CONTENT["inputText"]}.items():
        assert attributes[name] == value
    assert json.loads(attributes["sessionState"]) == CONTENT["sessionState"]


def test_session_attributes_keep_their_names_without_credentials(invoke):
    state = {"sessionAttributes": {"plan": "pro", "authToken": "canary", "X-Api-Key": "canary"}}
    attributes = invoke({**NAMES, "inputText": "x", "sessionState": state}).attributes
    assert json.loads(attributes["sessionState"]) == {
        "sessionAttributes": {"plan": "pro", "authToken": "__REDACTED__", "X-Api-Key": "__REDACTED__"}
    }


def test_session_attributes_that_only_look_like_credentials(invoke):
    session = {"secretary": "Ann", "pageToken": "p", "next_token": "n", "maxTokens": "5", "tokenCount": "9"}
    attributes = invoke({**NAMES, "inputText": "x", "sessionState": {"sessionAttributes": session}}).attributes
    assert json.loads(attributes["sessionState"]) == {"sessionAttributes": session}


@pytest.mark.parametrize("name", [
    "token", "GITHUB_TOKEN", "backendToken", "legendToken", "secret_page_token", "clientSecret", "PassWord",
    "SecretAccessKey", "cookies",
])
def test_session_attributes_with_the_name_of_a_credential(invoke, name):
    state = {"sessionAttributes": {name: "canary"}}
    attributes = invoke({**NAMES, "inputText": "x", "sessionState": state}).attributes
    assert json.loads(attributes["sessionState"]) == {"sessionAttributes": {name: "__REDACTED__"}}


def test_a_refused_request_can_be_found_by_agent_and_session(invoke):
    span = invoke({**NAMES, "inputText": "x"}, error=RuntimeError("refused"))
    assert span.status.status_code is StatusCode.ERROR
    assert {name: span.attributes[name] for name in NAMES} == NAMES


@pytest.mark.parametrize("setting", ["hide_inputs", "hide_input_messages", "hide_input_text"])
def test_settings_that_hide_input_keep_the_names(invoke, setting):
    attributes = dict(invoke({**NAMES, **SETTINGS, **CONTENT}, **{setting: True}).attributes)
    # The installed core decides about input.value: the oldest supported one knows hide_inputs only.
    masked = TraceConfig(**{setting: True}).mask(SpanAttributes.INPUT_VALUE, CONTENT["inputText"])
    assert attributes.pop(SpanAttributes.INPUT_VALUE) == masked
    assert "canary" not in str(attributes)
    assert {name: attributes[name] for name in CONTENT} == dict.fromkeys(CONTENT, "__REDACTED__")
    assert {name: attributes[name] for name in (*NAMES, *SETTINGS)} == {**NAMES, **SETTINGS}


def test_an_argument_the_client_does_not_know_follows_the_hide_settings(invoke):
    attributes = invoke({**NAMES, "inputText": "x", "note": "canary"}, hide_inputs=True).attributes
    assert attributes["note"] == "__REDACTED__"
