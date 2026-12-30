"""Tokens of the requests DSPy sends itself are on the LM span, and each counts once.

The model is a local HTTP server, so the real engines of the installed release run.
"""

import asyncio
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from inspect import getattr_static
from threading import Thread

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_dspy import DSPyInstrumentor

try:
    from dspy.clients.engines import lm15_engine
except ImportError:
    lm15_engine = None

native = pytest.mark.skipif(
    lm15_engine is None, reason="this DSPy release sends every request through LiteLLM"
)
USAGE = {
    "prompt_tokens": 100,
    "completion_tokens": 10,
    "total_tokens": 110,
    "prompt_tokens_details": {"cached_tokens": 40},
}


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        if "FAIL" in json.dumps(body):
            return self.reply(400, "application/json", b'{"error": {"message": "refused"}}')
        text = "[[ ## answer ## ]]\nParis\n\n[[ ## completed ## ]]"
        if "generateContent" in self.path:
            # The thinking tokens are billed as output and listed on their own.
            answer = {
                "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10,
                                  "thoughtsTokenCount": 50, "totalTokenCount": 160},
            }
            return self.reply(200, "application/json", json.dumps(answer).encode())
        if "/messages" in self.path:
            # The cached part of the input is listed on its own.
            answer = {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "local",
                "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 100, "output_tokens": 10,
                          "cache_read_input_tokens": 6, "cache_creation_input_tokens": 3},
            }
            return self.reply(200, "application/json", json.dumps(answer).encode())
        head = {"id": "chatcmpl-1", "created": 1, "model": "local"}
        if not body.get("stream"):
            choices = [
                {
                    "index": i,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
                for i in range(body.get("n") or 1)
            ]
            answer = {**head, "object": "chat.completion", "choices": choices, "usage": USAGE}
            return self.reply(200, "application/json", json.dumps(answer).encode())
        delta = {"role": "assistant", "content": text}
        chunks = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": USAGE},
        ]
        lines = [
            json.dumps({**head, "object": "chat.completion.chunk", **chunk})
            for chunk in chunks
        ]
        stream = "".join(f"data: {line}\n\n" for line in [*lines, "[DONE]"])
        self.reply(200, "text/event-stream", stream.encode())

    def reply(self, status, content_type, content):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    server.requests = []
    Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    yield exporter.get_finished_spans
    instrumentor.uninstrument()


def make_lm(server, **kwargs):
    base = f"http://127.0.0.1:{server.server_port}/v1"
    options = {"cache": False, "num_retries": 0, "model_type": "chat", **kwargs}
    return dspy.LM("openai/local", api_base=base, api_key="offline", **options)


def counts(finished, name="input_tokens"):
    """The count on every span that has one."""
    found = [span.attributes.get(f"gen_ai.usage.{name}") for span in finished]
    return [count for count in found if count is not None]


@native
@pytest.mark.parametrize("is_async", [False, True])
def test_a_native_request_counts_once(server, spans, is_async):
    lm = make_lm(server, engine="lm15")
    if is_async:
        asyncio.run(lm.acall("hello"))
    else:
        lm("hello")
    assert len(server.requests) == 1
    assert counts(spans()) == [100]
    assert counts(spans(), "output_tokens") == [10]
    assert counts(spans(), "total_tokens") == [110]
    assert counts(spans(), "cache_read_tokens") == [40]


@native
@pytest.mark.parametrize("model, expected", [
    ("gemini/gemini-2.5-flash", {"input_tokens": 100, "output_tokens": 60, "total_tokens": 160}),
    ("anthropic/claude-sonnet-4-5",
     {"input_tokens": 109, "output_tokens": 10, "total_tokens": 119,
      "cache_read_tokens": 6, "cache_write_tokens": 3}),
])
def test_the_counts_are_what_the_provider_bills(server, spans, model, expected):
    base = f"http://127.0.0.1:{server.server_port}"
    lm = dspy.LM(model, api_base=base, api_key="offline", cache=False, num_retries=0, engine="lm15")
    lm("hello")
    assert len(server.requests) == 1
    assert {name: counts(spans(), name) for name in expected} == {
        name: [count] for name, count in expected.items()}
    # The same numbers DSPy shows for the call.
    usage = lm.history[-1]["usage"]
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (
        expected["input_tokens"], expected["output_tokens"])


@native
def test_several_requests_of_one_call_are_added_up(server, spans):
    make_lm(server, engine="lm15")("hello", n=2, temperature=0.9)
    assert counts(spans()) == [100 * len(server.requests)]


@native
def test_parallel_calls_keep_their_own_tokens(server, spans):
    lm = make_lm(server, engine="lm15")

    async def several():
        await asyncio.gather(*[lm.acall(f"question {i}") for i in range(5)])

    asyncio.run(several())
    assert counts(spans()) == [100] * 5


@native
def test_an_answer_from_the_cache_has_no_tokens(server, spans, tmp_path):
    lm = make_lm(server, engine="lm15", cache=True)
    prompt = f"only in this run: {tmp_path}"
    lm(prompt)
    lm(prompt)
    assert len(server.requests) == 1
    assert counts(spans()) == [100]


@native
def test_a_failed_request_has_no_tokens(server, spans):
    with pytest.raises(Exception, match="refused"):
        make_lm(server, engine="lm15")("FAIL")
    assert spans() and not counts(spans())


@native
def test_a_streamed_answer_counts_once(server, spans):
    lm = make_lm(server, engine="lm15")
    program = dspy.streamify(dspy.Predict("question -> answer"))

    async def collect():
        with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
            return [item async for item in program(question="capital?")]

    assert asyncio.run(collect())[-1].answer == "Paris"
    assert [body["stream"] for body in server.requests] == [True]
    assert counts(spans()) == [100]


def test_a_request_through_litellm_is_left_to_its_instrumentor(server, spans):
    pytest.importorskip("litellm")
    lm = make_lm(server, **({"engine": "litellm"} if lm15_engine else {}))
    lm("hello")
    assert len(server.requests) == 1
    assert spans() and not counts(spans())


@native
def test_uninstrument_restores_the_engine(server):
    engines = [lm15_engine.LM15Engine, lm15_engine.AsyncLM15Engine]

    def methods():
        return [getattr_static(cls, name) for cls in engines for name in ("complete", "stream")]

    before = methods()
    instrumentor = DSPyInstrumentor()
    instrumentor.instrument(tracer_provider=TracerProvider())
    assert all(new is not old for new, old in zip(methods(), before))
    instrumentor.uninstrument()
    assert all(new is old for new, old in zip(methods(), before))
