"""A refused key that a provider repeats in its answer is replaced in the recorded error."""

import json
import os
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_dspy import DSPyInstrumentor, _call_keys

# Neither has the known form of a provider key.
MODEL_KEY = "Gw7Qz9LmModelKeyRt5Yx2"
CALL_KEY = "Ka3Jd8CallKeyTf6Hs1Pw9"

pytestmark = pytest.mark.skipif(
    not hasattr(dspy, "Tool"), reason="LiteLLM as it was with this DSPy release cannot send a request"
)


class Refusing(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        key = self.headers["Authorization"].rpartition(" ")[2]
        body = json.dumps({"error": {"message": f"No such key: {key}", "type": "invalid"}}).encode()
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def refusing():
    server = HTTPServer(("127.0.0.1", 0), Refusing)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def traced():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()

    def start(**config):
        instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**config))
        return exporter.get_finished_spans

    yield start
    instrumentor.uninstrument()


def make_lm(url):
    return dspy.LM("openai/model", api_base=url, api_key=MODEL_KEY, cache=False, num_retries=0)


def failed(spans):
    found = [span for span in spans() if span.status.status_code == StatusCode.ERROR]
    assert found
    return found


def test_key_of_the_model_in_every_step(refusing, traced):
    spans = traced()
    with dspy.context(lm=make_lm(refusing)):
        with pytest.raises(Exception):
            dspy.Predict("question -> answer")(question="q")
    everything = " ".join(span.to_json() for span in spans())
    assert MODEL_KEY not in everything
    lm_spans = [span for span in failed(spans) if span.name == "LM.__call__"]
    assert lm_spans and len(failed(spans)) > len(lm_spans)
    for span in lm_spans:
        (event,) = span.events
        assert "No such key: <API_KEY>" in span.status.description
        assert "No such key: <API_KEY>" in event.attributes["exception.message"]
        assert "No such key: <API_KEY>" in event.attributes["exception.stacktrace"]


def test_key_of_one_call(refusing, traced):
    spans = traced()
    with pytest.raises(Exception) as error:
        make_lm(refusing)("q", api_key=CALL_KEY)
    assert CALL_KEY in str(error.value)  # the application gets the text as it is
    assert CALL_KEY not in " ".join(span.to_json() for span in spans())
    assert "No such key: <API_KEY>" in failed(spans)[0].status.description


def test_hidden_error_details_stay_hidden(refusing, traced):
    spans = traced(hide_error_details=True)
    with pytest.raises(Exception):
        make_lm(refusing)("q")
    for span in failed(spans):
        assert not span.status.description
        assert "No such key" not in span.to_json()


@pytest.mark.parametrize("value", ["none", "lm-studio", "not-needed-here", "http://127.0.0.1:8000/v1", "a b c d e f 1 2"])
def test_ordinary_words_are_not_keys(value):
    _call_keys.remember_keys({"api_key": value})
    assert _call_keys.replace_keys(f"text with {value} in it") == f"text with {value} in it"


def test_where_keys_are_found():
    _call_keys.remember_keys(
        {"model": "model-1234567890", "extra_headers": {"X-Any": "Bearer hEader-Key-123456"},
         "kwargs": {"azure_ad_token": "aZure-Token-123456"}, "primary_key": "row-1234567890"},
        None,
    )
    text = "model-1234567890 hEader-Key-123456 aZure-Token-123456 row-1234567890"
    assert _call_keys.replace_keys(text) == "model-1234567890 <API_KEY> <API_KEY> row-1234567890"


def test_the_number_of_keys_is_limited(monkeypatch):
    monkeypatch.setattr(_call_keys, "MAX_KEYS", 2)
    monkeypatch.setattr(_call_keys, "_keys", OrderedDict())
    for number in (1, 2, 1, 3):
        _call_keys.remember_keys({"api_key": f"customer-key-{number}"})
    text = "customer-key-1 customer-key-2 customer-key-3"
    assert _call_keys.replace_keys(text) == "<API_KEY> customer-key-2 <API_KEY>"
