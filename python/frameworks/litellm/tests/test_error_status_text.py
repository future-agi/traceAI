"""A failed LiteLLM call has its error message in the span status, once redacted, never when hidden."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import litellm
import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_litellm import LiteLLMInstrumentor

REASON = "synthetic quota reached"
CALL_KEY = "synthetic-gateway-key"


class Refusal(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        message = f"{REASON} for {CALL_KEY}" if "echo" in self.path else REASON
        body = json.dumps({"error": {"message": message, "type": "invalid_request_error"}}).encode()
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Refusal)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def instrument(monkeypatch):  # patches of a test are undone after uninstrument() put them back
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = LiteLLMInstrumentor()

    def start(**settings):
        instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**settings))
        return exporter

    yield start
    instrumentor.uninstrument()
    provider.shutdown()


async def fail(base, name, **options):
    params = dict(model="openai/gpt-4o-mini", api_base=base + "/v1", api_key=CALL_KEY, **options)
    params.update({"input": "hello"} if "embedding" in name else
                  {"messages": [{"role": "user", "content": "hello"}], "num_retries": 0})
    with pytest.raises(Exception) as caught:
        result = getattr(litellm, name)(**params)
        if name.startswith("a"):
            result = await result
        if options.get("stream"):
            if name.startswith("a"):
                async for _ in result:
                    pass
            else:
                list(result)
    return caught.value


def only(exporter):
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    (event,) = span.events
    assert event.name == "exception"
    return span, event


@pytest.mark.parametrize("name,options", [
    ("completion", {}), ("completion", {"stream": True}), ("acompletion", {}),
    ("acompletion", {"stream": True}), ("embedding", {}), ("aembedding", {}),
])
@pytest.mark.asyncio
async def test_status_has_the_message_of_the_error(base, instrument, name, options):
    exporter = instrument()
    error = await fail(base, name, **options)
    span, event = only(exporter)
    assert REASON in str(error)
    assert span.status.description == str(error)
    assert event.attributes["exception.message"] == str(error)


@pytest.mark.parametrize("name,options", [
    ("completion", {}), ("acompletion", {}), ("completion", {"stream": True}),
])
@pytest.mark.asyncio
async def test_a_repeated_api_key_is_replaced_in_status_and_event(base, instrument, name, options):
    exporter = instrument()
    error = await fail(base + "/echo", name, **options)
    span, _ = only(exporter)
    # The application gets the text as the provider sent it.
    assert CALL_KEY in str(error)
    assert span.status.description == str(error).replace(CALL_KEY, "__REDACTED__")
    assert CALL_KEY not in span.to_json()


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.asyncio
async def test_an_error_while_reading_a_stream(instrument, monkeypatch, asynchronous):
    def broken():
        yield {"choices": [{"index": 0, "delta": {"content": "part"}}]}
        raise ValueError(f"{REASON} for {CALL_KEY}")

    async def abroken():
        for chunk in broken():
            yield chunk

    async def acompletion(**kwargs):
        return abroken()

    monkeypatch.setattr(litellm, "completion", lambda **kwargs: broken())
    monkeypatch.setattr(litellm, "acompletion", acompletion)
    exporter = instrument()
    await fail("http://127.0.0.1:9", "acompletion" if asynchronous else "completion", stream=True)
    span, _ = only(exporter)
    assert span.status.description == f"{REASON} for __REDACTED__"
    assert CALL_KEY not in span.to_json()


@pytest.mark.parametrize("setting", ["hide_error_details", "hide_inputs", "hide_outputs"])
@pytest.mark.asyncio
async def test_hide_settings_leave_the_text_out(base, instrument, setting):
    exporter = instrument(**{setting: True})
    await fail(base + "/echo", "completion")
    span, _ = only(exporter)
    assert span.status.description is None
    assert REASON not in span.to_json() and CALL_KEY not in span.to_json()


def test_an_error_without_text(instrument, monkeypatch):
    def completion(**kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(litellm, "completion", completion)
    exporter = instrument()
    with pytest.raises(KeyboardInterrupt):
        litellm.completion(model="gpt-4o-mini", messages=[])
    span, _ = only(exporter)
    assert not span.status.description
