"""A refused key that a provider repeats in its answer is replaced in the recorded error."""

import base64
import json
import os
import signal
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from fi_instrumentation import TraceConfig, suppress_tracing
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
        request = self.rfile.read(int(self.headers["Content-Length"]))
        key = self.headers["Authorization"].rpartition(" ")[2]
        text = f"No such key: {key}"
        if b"with a traceback" in request:
            text += f"\nTraceback (most recent call last):\n  File \"gateway.py\", line 3\nPermissionError: {key}"
        body = json.dumps({"error": {"message": text, "type": "invalid"}}).encode()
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


@pytest.mark.parametrize("question", ["q", "with a traceback"])
def test_key_of_the_model_in_every_step(refusing, traced, question):
    spans = traced()
    with dspy.context(lm=make_lm(refusing)):
        with pytest.raises(Exception):
            dspy.Predict("question -> answer")(question=question)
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


def test_retrieve_forward_called_directly(refusing, traced):
    spans = traced()
    embed = dspy.Embedder("openai/model", api_base=refusing, api_key=MODEL_KEY, caching=False)
    with dspy.context(rm=lambda query, k=None, **kwargs: embed([query])):
        with pytest.raises(Exception):
            dspy.Retrieve(k=1).forward("where")
    assert MODEL_KEY not in " ".join(span.to_json() for span in spans())
    (span,) = [span for span in failed(spans) if span.name == "Retrieve.forward"]
    assert "No such key: <API_KEY>" in span.status.description


def test_key_of_a_call_that_is_not_traced(refusing, traced):
    spans = traced()

    class Quiet(dspy.Module):
        def forward(self, question):
            with suppress_tracing():
                return make_lm(refusing)(question, api_key="Wd5Rk2QuietKeyLp8Ty3")

    with pytest.raises(Exception):
        Quiet()(question="q")
    (span,) = failed(spans)
    assert "No such key: <API_KEY>" in span.status.description
    assert "Wd5Rk2QuietKeyLp8Ty3" not in span.to_json()


def test_picture_in_the_error_text(traced):
    # Not a data URL, so only the whole JSON document says that it is a picture.
    picture = base64.b64encode(bytes(range(256)) * 4).decode()
    _call_keys.remember_keys({"api_key": MODEL_KEY})
    message = json.dumps([{"k": MODEL_KEY}, {"data": picture, "media_type": "image/png", "type": "base64"}])
    try:
        raise ValueError(message)
    except ValueError as exception:
        text, trace = _call_keys.error_texts(exception, TraceConfig())
    assert picture not in trace and MODEL_KEY not in trace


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


def test_ordinary_headers_are_not_keys():
    headers = {"anthropic-beta": "prompt-caching-2024-07-31", "X-Model": "gpt-4o-mini-2024-07-18", "User-Agent": "acme-app/1.2.3"}
    _call_keys.remember_keys({"extra_headers": headers, "vertex_credentials": {"project_id": "acme-project-123456"}})
    text = " ".join([*headers.values(), "acme-project-123456"])
    assert _call_keys.replace_keys(text) == text


@pytest.mark.parametrize(
    "headers",
    [{"X-Gateway-Key": "gAte-Key-1234567+/="}, {"Helicone-Auth": "Bearer gAte-Key-1234567+/="},
     [("x-api-key", "gAte-Key-1234567+/=")], {b"Authorization": b"Bearer gAte-Key-1234567+/="}],
)
def test_keys_in_headers(headers):
    _call_keys.remember_keys({"extra_headers": headers})
    text = "no gAte-Key-1234567+/= at /check?key=gAte-Key-1234567%2B%2F%3D"
    assert _call_keys.replace_keys(text) == "no <API_KEY> at /check?key=<API_KEY>"


@pytest.mark.parametrize(
    "name", ["X-Api-Keys", "X-Auth-Tokens", "X-Passwd", "X-JWT", "X-JWT-Assertion", "X-Gateway-Key", "Cookie"]
)
def test_names_of_headers_with_keys(name):
    _call_keys.remember_keys({"extra_headers": {name: "hEader-Name-1234567"}})
    assert _call_keys.replace_keys("no hEader-Name-1234567") == "no <API_KEY>"


def test_key_with_a_byte_that_is_no_text():
    key = b"bYte-Key-1234567-\xff".decode("utf-8", "surrogateescape")  # as os.environ gives it
    _call_keys.remember_keys({"api_key": key, "token": "nExt-Key-1234567"})
    assert _call_keys.replace_keys(f"no {key}, no nExt-Key-1234567") == "no <API_KEY>, no <API_KEY>"


def test_settings_that_cannot_be_read():
    class Changing(dict):
        def items(self):
            raise RuntimeError("dictionary changed size during iteration")

    _call_keys.remember_keys(Changing(api_key=MODEL_KEY))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_child_process_of_a_fork_while_another_thread_replaces():
    with _call_keys._lock:
        child = os.fork()
        if child == 0:
            signal.alarm(20)
            try:
                _call_keys.remember_keys({"api_key": "cHild-Key-1234567"})
                os._exit(0 if _call_keys.replace_keys("cHild-Key-1234567") == "<API_KEY>" else 1)
            finally:
                os._exit(2)
    assert os.waitpid(child, 0)[1] == 0


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_child_process_of_a_fork_while_another_thread_starts_a_step(traced):
    class Echo(dspy.Module):
        def forward(self, question):
            return dspy.Prediction(answer=question)

    traced()
    callback = DSPyInstrumentor()._callback
    held, done = Event(), Event()

    def start_a_step():
        with callback._lock:
            held.set()
            done.wait(30)

    thread = Thread(target=start_a_step)
    thread.start()
    assert held.wait(10)
    child = os.fork()
    if child == 0:
        signal.alarm(20)
        try:
            os._exit(0 if Echo()(question="q").answer == "q" else 1)
        finally:
            os._exit(2)
    status = os.waitpid(child, 0)[1]
    done.set()
    thread.join()
    assert status == 0


def test_the_number_of_keys_is_limited(monkeypatch):
    monkeypatch.setattr(_call_keys, "MAX_KEYS", 2)
    monkeypatch.setattr(_call_keys, "_keys", OrderedDict())
    for number in (1, 2, 1, 3):
        _call_keys.remember_keys({"api_key": f"customer-key-{number}"})
    text = "customer-key-1 customer-key-2 customer-key-3"
    assert _call_keys.replace_keys(text) == "<API_KEY> customer-key-2 <API_KEY>"
