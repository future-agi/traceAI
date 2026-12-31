"""Module inputs, prompts and model settings as they are recorded on the spans."""

import importlib.util
import json
import os

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_dspy import DSPyInstrumentor
from traceai_dspy._privacy import generation_parameters, sanitize

callbacks_only = pytest.mark.skipif(
    importlib.util.find_spec("dspy.utils.callback") is None,
    reason="this DSPy release has no callbacks",
)


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    yield exporter.get_finished_spans
    instrumentor.uninstrument()


class Search(dspy.Module):
    def forward(self, question, k=3, **options):
        return dspy.Prediction(answer="a")


@callbacks_only
@pytest.mark.parametrize(
    "args, kwargs, recorded",
    [
        ((), {"question": "q"}, {"question": "q"}),
        (("q", 5), {}, {"question": "q", "k": 5}),
        ((), {"question": "q", "region": "eu"}, {"question": "q", "region": "eu"}),
    ],
)
def test_module_inputs_have_the_names_of_forward(spans, args, kwargs, recorded):
    Search()(*args, **kwargs)
    (span,) = spans()
    assert json.loads(span.attributes["input.value"]) == recorded


@callbacks_only
def test_inputs_that_forward_does_not_accept(spans):
    class Strict(dspy.Module):
        def forward(self, question):
            return None

    with pytest.raises(TypeError):
        Strict()(other="q")
    (span,) = spans()
    assert json.loads(span.attributes["input.value"]) == {"args": [], "kwargs": {"other": "q"}}


@callbacks_only
def test_prompt_of_a_direct_model_call(spans):
    class Echo(dspy.LM):
        def forward(self, prompt=None, messages=None, **kwargs):
            raise ConnectionError("no model in this test")

    with pytest.raises(Exception, match="no model in this test"):
        Echo("openai/model", cache=False)("What is new?")
    assert [s.attributes.get("gen_ai.prompts") for s in spans()] == ['"What is new?"']


def test_model_settings():
    settings = {
        "temperature": 0.3,
        "reasoning_effort": "medium",
        "response_format": {"type": "text"},
        "user": "customer-7",
        "allowed_openai_params": ["reasoning_effort"],
        "cache": False,
        "extra_body": {"guided_choice": ["a"]},
    }
    connection = {
        "api_key": "KEYVALUE",
        "api_base": "https://user:pass@example.com",
        "azure_ad_token": "KEYVALUE",
        "extra_headers": {"X-Key": "KEYVALUE"},
        "client": object(),
    }
    assert generation_parameters({**settings, **connection}) == settings
    nested = generation_parameters({"extra_body": {"api_key": "KEYVALUE", "top_k": 4}})
    assert nested == {"extra_body": {"api_key": "__REDACTED__", "top_k": 4}}


@pytest.mark.parametrize(
    "name",
    ["primary_key", "foreignKey", "sort_key", "next_token", "max_token", "nextPageToken",
     "column_headers", "key", "monkey", "token_count"],
)
def test_data_fields_stay_readable(name):
    assert sanitize({name: "value"}) == {name: "value"}


@pytest.mark.parametrize(
    "name",
    ["api_key", "OPENAI_API_KEY", "openai_key", "privateKey", "AWSSecretAccessKey", "hf_token",
     "session_token", "github-token", "token", "webhook_secret", "provider.key", "headers"],
)
def test_credential_fields_are_hidden(name):
    assert sanitize({name: "value"}) == {name: "__REDACTED__"}
