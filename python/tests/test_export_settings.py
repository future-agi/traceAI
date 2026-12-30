"""The hide settings hold for spans that a library writes with the OpenTelemetry API itself.

The spans go through the real Future AGI exporters to collectors on 127.0.0.1; the assertions
read what arrived there.
"""

import gzip
from concurrent import futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.fi_types import ProjectType
from fi_instrumentation.otel import HTTPSpanExporter, Transport, register
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.sdk.trace import SpanLimits
from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Link, SpanContext, Status, StatusCode

INPUT, OUTPUT = "what the user said", "what the model said"
MESSAGES = '[{"role": "user", "parts": [{"type": "text", "content": "%s"}]}]'
IMAGE = '[{"type": "image_url", "image_url": {"url": "https://example.com/cat.png"}}]'
NONE_HIDDEN = {"gen_ai.request.model": "m", "gen_ai.usage.input_tokens": 3, "gen_ai.tool.name": "t"}

# (scope, input names, output names) as AutoGen, Pydantic AI and the others write them.
LIBRARIES = {
    "semantic conventions": (
        "some.library",
        ["gen_ai.input.messages", "gen_ai.system_instructions", "gen_ai.tool.call.arguments",
         "gen_ai.prompt", "gen_ai.prompt.0.content"],
        ["gen_ai.output.messages", "gen_ai.tool.call.result", "gen_ai.completion", "gen_ai.completion.0.content"],
    ),
    "openinference": (
        "openinference.instrumentation.openai",
        ["input.value", "llm.input_messages.0.message.content", "llm.prompts"],
        ["output.value", "llm.output_messages.0.message.content"],
    ),
    "traceloop": ("opentelemetry.instrumentation.openai", ["traceloop.entity.input"], ["traceloop.entity.output"]),
    "google adk": (
        "gcp.vertex.agent",
        ["gcp.vertex.agent.llm_request", "gcp.vertex.agent.tool_call_args", "gcp.vertex.agent.data"],
        ["gcp.vertex.agent.llm_response", "gcp.vertex.agent.tool_response"],
    ),
    "pydantic ai": ("pydantic-ai", ["tool_arguments"], ["final_result", "tool_response"]),
    "livekit": ("livekit-agents", ["lk.pii.chat_ctx", "lk.user_input"], ["lk.pii.response.text"]),
    "haystack": ("haystack", ["haystack.component.input"], ["haystack.component.output"]),
}
INPUT_SETTINGS = ["hide_inputs", "hide_input_messages", "hide_input_text"]
OUTPUT_SETTINGS = ["hide_outputs", "hide_output_messages", "hide_output_text"]


@pytest.fixture
def collector(monkeypatch):
    """An OTLP/HTTP collector that keeps the bodies it receives."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            server.bodies.append(body)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.bodies = []
    Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setenv("FI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    yield server
    server.shutdown()
    server.server_close()


def arrived(bodies):
    """The spans in the requests, in the order they were sent."""
    spans = []
    for body in bodies:
        request = ExportTraceServiceRequest()
        request.ParseFromString(body)
        spans += [s for r in request.resource_spans for scope in r.scope_spans for s in scope.spans]
    return spans


def names(span):
    return {attribute.key for attribute in span.attributes}


def started(config=None, **options):
    return register(
        project_name="p", project_type=ProjectType.OBSERVE, verbose=False,
        **({"trace_config": config} if config else {}), **options,
    )


@pytest.mark.parametrize("library", LIBRARIES)
@pytest.mark.parametrize("setting", INPUT_SETTINGS + OUTPUT_SETTINGS)
def test_each_setting_hides_its_side(collector, library, setting):
    scope, inputs, outputs = LIBRARIES[library]
    provider = started(TraceConfig(**{setting: True}))
    attributes = {**NONE_HIDDEN, **dict.fromkeys(inputs, INPUT), **dict.fromkeys(outputs, OUTPUT)}
    with provider.get_tracer(scope).start_as_current_span("call", attributes=attributes):
        pass
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert set(NONE_HIDDEN) <= names(span)
    text = str(span)
    assert (INPUT in text) is (setting in OUTPUT_SETTINGS)
    assert (OUTPUT in text) is (setting in INPUT_SETTINGS)


@pytest.mark.parametrize("batch", [True, False])
def test_the_environment_and_both_processors(collector, monkeypatch, batch):
    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    provider = started(batch=batch)
    provider.get_tracer("some.library").start_span("call", attributes={"gen_ai.input.messages": INPUT}).end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert span.name == "call" and INPUT not in str(span)


@pytest.mark.parametrize("scope, key", [
    ("autogen SingleThreadedAgentRuntime", "message"),
    ("pydantic-ai", "events"),
    ("pydantic-ai", "all_messages_events"),
    ("pydantic-ai", "pydantic_ai.all_messages"),
])
@pytest.mark.parametrize("setting", ["hide_inputs", "hide_outputs"])
def test_a_conversation_is_hidden_with_either_side(collector, scope, key, setting):
    provider = started(TraceConfig(**{setting: True}))
    provider.get_tracer(scope).start_span("run", attributes={key: MESSAGES % INPUT}).end()
    provider.get_tracer("my.service").start_span("job", attributes={"message": "job done"}).end()
    provider.shutdown()
    run, job = arrived(collector.bodies)
    assert INPUT not in str(run)
    # The same word on a span of the application says nothing about a conversation.
    assert "job done" in str(job)


@pytest.mark.parametrize("name, side", [
    ("gen_ai.system.message", INPUT), ("gen_ai.user.message", INPUT), ("gen_ai.tool.message", INPUT),
    ("gen_ai.choice", OUTPUT), ("gen_ai.content.completion", OUTPUT),
])
def test_message_events_keep_only_what_they_are_about(collector, name, side):
    provider = started(TraceConfig(**{"hide_inputs" if side is INPUT else "hide_outputs": True}))
    span = provider.get_tracer("strands").start_span("chat")
    span.add_event(name, {"gen_ai.system": "openai", "index": 0, "content": side, "message": side})
    span.add_event("gen_ai.client.inference.operation.details",
                   {"gen_ai.input.messages": INPUT, "gen_ai.output.messages": OUTPUT})
    span.end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    message, details = span.events
    assert {a.key for a in message.attributes} == {"gen_ai.system", "index"}
    assert side not in str(details)


@pytest.mark.parametrize("settings, shown", [
    ({"hide_inputs": True}, False), ({"hide_error_details": True}, False),
    ({"hide_outputs": True, "hide_error_details": False}, True),
])
def test_error_text_follows_its_setting(collector, settings, shown):
    provider = started(TraceConfig(**settings))
    with pytest.raises(ValueError):
        with provider.get_tracer("google.adk").start_as_current_span("tool"):
            raise ValueError(INPUT)
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert span.status.code == 2
    assert "exception.type" in {a.key for a in span.events[0].attributes}
    assert (INPUT in str(span)) is shown


@pytest.mark.parametrize("description, shown", [("ToolError", True), ("my.ToolError", True), (INPUT, False)])
def test_a_status_that_only_names_the_error_stays(collector, description, shown):
    provider = started(TraceConfig(hide_inputs=True))
    span = provider.get_tracer("agent_framework").start_span("tool", attributes={"error.type": "my.ToolError"})
    span.set_status(Status(StatusCode.ERROR, description))
    span.end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert span.status.message == (description if shown else "")


def test_the_image_setting_hides_messages_with_images_only(collector):
    provider = started(TraceConfig(hide_input_images=True))
    tracer = provider.get_tracer("some.library")
    tracer.start_span("text", attributes={"gen_ai.input.messages": MESSAGES % INPUT}).end()
    tracer.start_span("image", attributes={"gen_ai.input.messages": IMAGE}).end()
    provider.shutdown()
    text, image = arrived(collector.bodies)
    assert INPUT in str(text)
    assert "cat.png" not in str(image)


@pytest.mark.parametrize("scope", ["livekit-agents", "pipecat.turn"])
def test_the_image_setting_keeps_the_text_of_a_voice_agent(collector, scope):
    provider = started(TraceConfig(hide_input_images=True))
    tracer = provider.get_tracer(scope)
    tracer.start_span("text", attributes={"input.value": MESSAGES % INPUT}).end()
    tracer.start_span("image", attributes={"input.value": IMAGE}).end()
    provider.get_tracer("some.library").start_span("other", attributes={"input.value": INPUT}).end()
    provider.shutdown()
    text, image, other = arrived(collector.bodies)
    assert INPUT in str(text)
    assert "cat.png" not in str(image)
    # What another library puts here is not known.
    assert INPUT not in str(other)


def test_the_input_settings_hide_the_text_of_a_voice_agent(collector):
    provider = started(TraceConfig(hide_input_images=True, hide_inputs=True))
    provider.get_tracer("livekit-agents").start_span("text", attributes={"input.value": INPUT}).end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert INPUT not in str(span)


def native_spans(provider, exporter):
    """Spans with everything a span can have, written without FITracer."""
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("pydantic-ai", "1.0")
    link = Link(SpanContext(1, 2, is_remote=False), {"input.value": INPUT})
    key = "sk-proj-" + "Ab3dEf6hIj9k" * 4
    attributes = {**NONE_HIDDEN, "final_result": OUTPUT, "input.value": f"{INPUT} {key}", "list": ["a", "b"]}
    span = tracer.start_span("run", links=[link], attributes=attributes)
    span.add_event("gen_ai.user.message", {"content": INPUT})
    span.set_status(Status(StatusCode.ERROR, INPUT))
    span.end()
    return exporter.get_finished_spans()


@pytest.mark.parametrize("config", [None, TraceConfig()])
def test_without_a_setting_the_request_is_the_same_byte_for_byte(collector, config):
    provider = started(config, batch=False)
    spans = native_spans(provider, InMemorySpanExporter())
    provider.shutdown()
    assert collector.bodies == [encode_spans([span]).SerializeToString() for span in spans]


def test_other_exporters_keep_the_original(collector):
    provider = started(TraceConfig(hide_inputs=True, hide_outputs=True))
    (original,) = native_spans(provider, InMemorySpanExporter())
    provider.shutdown()
    assert INPUT not in str(arrived(collector.bodies)) and OUTPUT not in str(arrived(collector.bodies))
    assert original.attributes["final_result"] == OUTPUT
    assert original.events[0].attributes["content"] == INPUT
    assert original.links[0].attributes["input.value"] == INPUT
    assert original.status.description == INPUT


def test_what_the_span_limits_dropped_is_still_reported(collector):
    limits = SpanLimits(max_span_attributes=2, max_events=1)
    provider = started(TraceConfig(hide_inputs=True), span_limits=limits)
    span = provider.get_tracer("some.library").start_span("call")
    for index in range(4):
        span.set_attribute(f"a{index}", index)
        span.add_event(f"e{index}")
    span.end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert (len(span.attributes), span.dropped_attributes_count) == (2, 2)
    assert (len(span.events), span.dropped_events_count) == (1, 3)


def test_settings_given_to_an_instrumentor_in_code_win_over_the_environment(collector, monkeypatch):
    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    provider = started()
    shows = FITracer(provider.get_tracer("traceai_openai"), TraceConfig(hide_inputs=False))
    shows.start_span("shown", attributes={"input.value": INPUT}).end()
    provider.get_tracer("some.library").start_span("hidden", attributes={"input.value": INPUT}).end()
    provider.shutdown()
    shown, hidden = arrived(collector.bodies)
    assert INPUT in str(shown) and INPUT not in str(hidden)


def test_settings_given_to_register_hold_for_every_span(collector):
    provider = started(TraceConfig(hide_inputs=True))
    FITracer(provider.get_tracer("traceai_openai"), TraceConfig()).start_span(
        "call", attributes={"input.value": INPUT}
    ).end()
    provider.shutdown()
    assert INPUT not in str(arrived(collector.bodies))


def test_an_exporter_on_another_provider_reads_the_environment(collector, monkeypatch):
    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    provider = SdkTracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(HTTPSpanExporter()))
    provider.get_tracer("some.library").start_span("call", attributes={"gen_ai.input.messages": INPUT}).end()
    provider.shutdown()
    assert INPUT not in str(arrived(collector.bodies))


def test_a_span_that_cannot_be_checked_arrives_without_its_content(collector, monkeypatch):
    from fi_instrumentation.instrumentation._export_settings import ContentSettings

    def broken(self, scope, attributes):
        raise RuntimeError("cannot check")

    monkeypatch.setattr(ContentSettings, "attributes", broken)
    provider = started(TraceConfig(hide_inputs=True))
    provider.get_tracer("some.library").start_span("call", attributes={"gen_ai.input.messages": INPUT}).end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert span.name == "call" and not span.attributes


def test_the_automatic_route_hides_the_names_a_library_uses(collector):
    from fi_instrumentation.auto._manager import _ResourceOverlayProcessor

    provider = SdkTracerProvider()
    route = _ResourceOverlayProcessor(SimpleSpanProcessor(HTTPSpanExporter()), config=TraceConfig(hide_inputs=True))
    provider.add_span_processor(route)
    attributes = {"gen_ai.span.kind": "AGENT", "pydantic_ai.all_messages": MESSAGES % INPUT}
    span = provider.get_tracer("pydantic-ai").start_span("run", attributes=attributes)
    span.add_event("gen_ai.user.message", {"content": INPUT})
    span.end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert "gen_ai.span.kind" in names(span) and INPUT not in str(span)


def test_kept_values_are_not_changed(collector):
    key = "sk-proj-" + "Ab3dEf6hIj9k" * 4
    provider = started(TraceConfig(hide_inputs=True))
    provider.get_tracer("some.library").start_span("call", attributes={"gen_ai.output.messages": key}).end()
    provider.shutdown()
    assert key in str(arrived(collector.bodies))


def test_grpc(monkeypatch):
    grpc = pytest.importorskip("grpc")
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as pb
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2_grpc as service

    bodies = []

    class Collector(service.TraceServiceServicer):
        def Export(self, request, context):
            bodies.append(request.SerializeToString())
            return pb.ExportTraceServiceResponse()

    server = grpc.server(futures.ThreadPoolExecutor(2))
    service.add_TraceServiceServicer_to_server(Collector(), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    monkeypatch.setenv("FI_GRPC_URL", f"http://127.0.0.1:{port}")
    try:
        provider = started(TraceConfig(hide_inputs=True), transport=Transport.GRPC)
        attributes = {**NONE_HIDDEN, "gen_ai.input.messages": INPUT}
        provider.get_tracer("some.library").start_span("call", attributes=attributes).end()
        provider.shutdown()
    finally:
        server.stop(None)
    (span,) = arrived(bodies)
    assert set(NONE_HIDDEN) <= names(span) and INPUT not in str(span)
