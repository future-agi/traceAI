"""Requests without text parts have their whole request as input, redacted and never when hidden."""

import base64
import json

import pytest
from fi_instrumentation import TraceConfig
from google.api import httpbody_pb2
from google.api_core import gapic_v1
from google.cloud import aiplatform_v1 as v1
from google.cloud import aiplatform_v1beta1 as beta
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_vertexai import VertexAIInstrumentor, _wrapper

ENDPOINT = "projects/p/locations/l/endpoints/1"
INPUT_SETTINGS = ["hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images"]


@pytest.fixture
def traced():
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = VertexAIInstrumentor()

    def run(request, **settings):
        instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**settings))
        answer = object()
        # Every method of the SDK's prediction clients is wrapped here.
        method = gapic_v1.method.wrap_method(lambda request, **_: answer)
        assert method(request) is answer
        (span,) = exporter.get_finished_spans()
        return span.attributes

    yield run
    instrumentor.uninstrument()
    provider.shutdown()


def body(data, content_type="application/json"):
    return httpbody_pb2.HttpBody(data=data, content_type=content_type)


def instances(sdk, *values, **fields):
    return json.dumps({"endpoint": ENDPOINT, "instances": list(values), **fields})


def requests(sdk):
    function = {"function_response": {"name": "f", "response": {"answer": "canary"}}}
    file = {"file_data": {"mime_type": "application/pdf", "file_uri": "gs://canary/x.pdf"}}
    return {
        "raw_predict": sdk.RawPredictRequest(endpoint=ENDPOINT, http_body=body(b'{"a": "canary"}')),
        "raw_predict bytes": sdk.RawPredictRequest(endpoint=ENDPOINT, http_body=body(b"\xff\x00", "image/x")),
        "direct_raw_predict": sdk.DirectRawPredictRequest(endpoint=ENDPOINT, method_name="/x", input=b"canary"),
        "explain": sdk.ExplainRequest.from_json(instances(sdk, {"prompt": "canary"}, deployedModelId="d")),
        "predict": sdk.PredictRequest.from_json(instances(sdk, {"features": [1, 2], "name": "canary"})),
        "count_tokens": sdk.CountTokensRequest.from_json(instances(sdk, {"prompt": "canary"})),
        "function result": sdk.GenerateContentRequest(model="m", contents=[{"role": "user", "parts": [function]}]),
        "file": sdk.GenerateContentRequest(model="m", contents=[{"role": "user", "parts": [file]}]),
    }


NAMES = sorted(requests(v1))


@pytest.mark.parametrize("sdk", [v1, beta], ids=["v1", "v1beta1"])
@pytest.mark.parametrize("name", NAMES)
def test_the_whole_request_is_the_input(traced, sdk, name):
    request = requests(sdk)[name]
    attributes = traced(request)
    assert json.loads(attributes[_wrapper.INPUT_VALUE]) == type(request).to_dict(request)


@pytest.mark.parametrize("sdk", [v1, beta], ids=["v1", "v1beta1"])
@pytest.mark.parametrize("text", ["prompt", "content"])
def test_the_input_of_a_prediction_with_a_prompt(traced, sdk, text):
    instance = {text: "canary", "context": "other-field", "image": {"bytesBase64Encoded": "image-data"}}
    request = sdk.PredictRequest.from_json(instances(sdk, instance, parameters={"temperature": 0.4}))
    attributes = traced(request)
    assert json.loads(attributes[_wrapper.INPUT_VALUE]) == type(request).to_dict(request)
    assert json.loads(attributes[f"{_wrapper.GEN_AI_INPUT_MESSAGES}.0.message.content"]) == "canary"


@pytest.mark.parametrize("setting", INPUT_SETTINGS)
def test_settings_that_hide_the_input_of_a_prediction_with_a_prompt(traced, setting):
    instance = {"prompt": "canary", "context": "other-field", "image": {"bytesBase64Encoded": "image-data"}}
    attributes = str(dict(traced(v1.PredictRequest.from_json(instances(v1, instance)), **{setting: True})))
    assert "other-field" not in attributes and "image-data" not in attributes
    # Hidden images leave the text of the prompt.
    assert "canary" not in attributes or setting == "hide_input_images"


@pytest.mark.parametrize("kind", ["PredictRequest", "ExplainRequest"])
@pytest.mark.parametrize("fields", [
    {"instances": [0]},
    {"instances": [0.0, 0.0]},
    {"instances": [False]},
    {"instances": [[0]]},
    {"instances": [{}, 0]},
    {"parameters": {"temperature": 0}},
], ids=str)
def test_zero_and_false_are_input(traced, kind, fields):
    request = getattr(v1, kind).from_json(json.dumps({"endpoint": ENDPOINT, **fields}))
    recorded = json.loads(traced(request)[_wrapper.INPUT_VALUE])
    assert recorded == type(request).to_dict(request)
    assert {name: recorded[name] for name in fields} == fields


@pytest.mark.parametrize("setting", INPUT_SETTINGS)
@pytest.mark.parametrize("name", NAMES)
def test_settings_that_hide_input(traced, name, setting):
    attributes = traced(requests(v1)[name], **{setting: True})
    assert attributes.get(_wrapper.INPUT_VALUE) in (None, "__REDACTED__")


@pytest.mark.parametrize("request_", [
    v1.ExplainRequest(endpoint=ENDPOINT),
    v1.CountTokensRequest(endpoint=ENDPOINT),
    v1.PredictRequest(endpoint=ENDPOINT),
    v1.PredictRequest.from_json(instances(v1, "", {}, [], None)),
], ids=["explain", "count_tokens", "predict", "empty instances"])
def test_a_request_without_content_has_no_input(traced, request_):
    assert _wrapper.INPUT_VALUE not in traced(request_)


def test_the_redaction_reaches_the_text_of_a_raw_body(traced):
    text = '{"mail": "someone@example.com", "city": "Zürich"}'
    request = v1.RawPredictRequest(endpoint=ENDPOINT, http_body=body(text.encode()))
    data = json.loads(traced(request, pii_redaction=True)[_wrapper.INPUT_VALUE])["http_body"]["data"]
    assert base64.b64decode(data).decode() == text.replace("someone@example.com", "<EMAIL_ADDRESS>")
    # The request that goes to the SDK is unchanged.
    assert request.http_body.data == text.encode()
