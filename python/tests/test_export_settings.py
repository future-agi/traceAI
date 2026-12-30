"""The hide settings hold for spans that a library writes with the OpenTelemetry API itself.

The spans go through the real Future AGI exporters to collectors on 127.0.0.1; the assertions
read what arrived there.
"""

import gzip
import json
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
from opentelemetry.sdk.resources import Resource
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


def automatic(config, *scopes):
    """A provider whose spans take the route of init(config=...)."""
    from fi_instrumentation.auto._manager import _ResourceOverlayProcessor

    provider = SdkTracerProvider()
    route = _ResourceOverlayProcessor(SimpleSpanProcessor(HTTPSpanExporter()), config=config)
    route.scopes += scopes
    provider.add_span_processor(route)
    return provider


def route_through_automatic(provider, *scopes):
    """What auto_instrument() does with a provider from register()."""
    from fi_instrumentation.auto import _manager

    processors = provider._active_span_processor
    (delegate,) = processors._span_processors
    route = _manager._ResourceOverlayProcessor(delegate, resource=Resource({"added": "yes"}), config=TraceConfig())
    route.borrowed = True
    route.scopes += scopes
    processors._span_processors = (route,)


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


URL = "https://img.example.com/picture"
# (scope, attribute, value) as the libraries write a message with a text and an image address.
IMAGE_FORMS = {
    "traceloop openai": ("opentelemetry.instrumentation.openai.v1", "gen_ai.input.messages", [
        {"role": "user", "parts": [{"type": "text", "content": "look"},
                                   {"type": "uri", "modality": "image", "uri": URL}]}]),
    "pydantic ai 2": ("pydantic-ai", "gen_ai.input.messages", [
        {"role": "user", "parts": [{"type": "text", "content": "look"},
                                   {"type": "uri", "modality": "image", "uri": URL}]}]),
    "pydantic ai 2, all messages": ("pydantic-ai", "pydantic_ai.all_messages", [
        {"role": "user", "parts": [{"type": "image-url", "url": URL}]}]),
    "pydantic ai 0.2": ("pydantic-ai", "events", [
        {"event.name": "gen_ai.user.message", "content": ["look", {"kind": "image-url", "url": URL}]}]),
    "pydantic ai 0.2, all messages": ("pydantic-ai", "all_messages_events", [
        {"event.name": "gen_ai.user.message", "content": ["look", {"kind": "image-url", "url": URL}]}]),
    "livekit": ("livekit-agents", "gen_ai.input.messages", [
        {"role": "user", "parts": [{"type": "uri", "modality": "image", "uri": URL}]}]),
    "livekit chat": ("livekit-agents", "lk.pii.chat_ctx", {
        "items": [{"content": ["look", {"type": "image_content", "image": URL}]}]}),
    "openai form": ("some.library", "gen_ai.input.messages", [
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": URL}}]}]),
    "bedrock form": ("some.library", "gen_ai.input.messages", [
        {"role": "user", "content": [{"image": {"format": "png", "source": {"s3Location": {"uri": URL}}}}]}]),
}


@pytest.mark.parametrize("escaped", [0, 1, 2])
@pytest.mark.parametrize("form", IMAGE_FORMS)
def test_the_image_setting_knows_each_form_of_an_image_address(collector, form, escaped):
    scope, key, value = IMAGE_FORMS[form]
    text = json.dumps(value)
    for _ in range(escaped):
        text = json.dumps([text])
    provider = started(TraceConfig(hide_input_images=True))
    provider.get_tracer(scope).start_span("chat", attributes={key: text, "metadata": json.dumps({key: text})}).end()
    provider.shutdown()
    assert URL not in str(arrived(collector.bodies))


OI_IMAGE = "llm.input_messages.0.message.contents.1.message_content.image.image.url"
OWN_IMAGE = "gen_ai.input.messages.0.message.contents.1.message_content.image"
HIDE_SETTINGS = [
    "hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images", "hide_outputs",
    "hide_output_messages", "hide_output_text", "hide_embedding_vectors",
    "hide_llm_invocation_parameters", "hide_error_details",
]


@pytest.mark.parametrize("limit", [0, 32000])
@pytest.mark.parametrize("setting", HIDE_SETTINGS)
def test_an_image_address_goes_with_the_settings_that_cover_it_only(collector, setting, limit):
    provider = started(TraceConfig(**{setting: True}, base64_image_max_length=limit))
    provider.get_tracer("openinference.instrumentation.openai").start_span("chat", attributes={OI_IMAGE: URL}).end()
    FITracer(provider.get_tracer("traceai_openai"), TraceConfig()).start_span(
        "chat", attributes={OWN_IMAGE: URL}).end()
    provider.shutdown()
    foreign, own = arrived(collector.bodies)
    assert (URL in str(foreign)) is (setting not in [*INPUT_SETTINGS, "hide_input_images"])
    # The text setting leaves the image of a message of traceAI, as FITracer does.
    assert (URL in str(own)) is (setting not in ("hide_inputs", "hide_input_messages", "hide_input_images"))


# A model call as traceAI's OpenAI package writes it, with the parts a setting can take.
OWN_CALL = {
    "gen_ai.span.kind": "LLM", "gen_ai.request.model": "m", "gen_ai.usage.input_tokens": 3,
    "input.value": INPUT, "output.value": OUTPUT,
    "gen_ai.input.messages.0.message.role": "user",
    "gen_ai.input.messages.0.message.contents.0.message_content.text": INPUT,
    OWN_IMAGE: URL,
    "gen_ai.input.messages.1.message.role": "assistant",
    "gen_ai.input.messages.1.message.content": INPUT,
    "gen_ai.input.messages.1.message.tool_calls.0.tool_call.function.name": "lookup",
    "gen_ai.output.messages.0.message.role": "assistant",
    "gen_ai.output.messages.0.message.content": OUTPUT,
    "gen_ai.output.messages.0.message.tool_calls.0.tool_call.function.name": "lookup",
    "gen_ai.output.messages.0.message.tool_calls.0.tool_call.function.arguments": "{}",
    "gen_ai.tool.definitions": "[]",
}


def by_name(span):
    return {a.key: getattr(a.value, a.value.WhichOneof("value")) for a in span.attributes}


@pytest.mark.parametrize("way", ["register", "automatic"])
@pytest.mark.parametrize("setting", HIDE_SETTINGS)
def test_spans_of_traceai_have_what_fitracer_writes(collector, setting, way):
    """The settings take from such a span exactly what they take when the instrumentor has them."""
    config = TraceConfig(**{setting: True})
    masked = {key: value for key, value in ((k, config.mask(k, v)) for k, v in OWN_CALL.items()) if value is not None}
    if way == "register":
        provider = started(config)
    else:
        provider = automatic(config)
    for own in (config, TraceConfig()):
        FITracer(provider.get_tracer("traceai_openai"), own).start_span("chat", attributes=OWN_CALL).end()
    provider.shutdown()
    strict, weaker = map(by_name, arrived(collector.bodies))
    assert strict == masked
    assert weaker == masked


@pytest.mark.parametrize("setting, key", [
    ("hide_input_text", "gen_ai.input.messages"), ("hide_output_text", "gen_ai.output.messages")])
def test_a_whole_message_list_of_traceai_goes_when_its_text_is_not_hidden_yet(collector, setting, key):
    provider = started(TraceConfig(**{setting: True}))
    FITracer(provider.get_tracer("traceai_openai"), TraceConfig()).start_span(
        "chat", attributes={key: MESSAGES % INPUT}).end()
    provider.shutdown()
    assert INPUT not in str(arrived(collector.bodies))


def test_a_whole_embedding_answer_goes_with_the_vectors(collector):
    provider = started(TraceConfig(hide_embedding_vectors=True))
    for tracer in (FITracer(provider.get_tracer("traceai_openai"), TraceConfig()), provider.get_tracer("other")):
        tracer.start_span("embed", attributes={
            "embedding.embeddings": '{"data": [{"embedding": [0.125, 0.25]}]}', "embedding.model_name": "m"}).end()
    provider.shutdown()
    for span in map(by_name, arrived(collector.bodies)):
        assert span == {"embedding.embeddings": "__REDACTED__", "embedding.model_name": "m"}


PHONE = "+1 415-555-0132"
VOICE = {
    "lk.job_id": "job-1", "lk.pii.room_name": "room-1", "lk.pii.user_transcript": INPUT,
    "lk.pii.sip.phoneNumber": PHONE, "fi.conversation.transcript": MESSAGES % INPUT,
    "metadata": json.dumps({"lk.job_id": "job-1", "lk.pii.user_transcript": INPUT, "tier": "gold",
                            "lk.pii.sip.phoneNumber": PHONE, "lk.llm_metrics": '{"ttft": 0.1}'}),
}


@pytest.mark.parametrize("way", ["register", "environment", "automatic", "register and automatic"])
def test_no_copy_of_hidden_content_stays_in_the_metadata(collector, monkeypatch, way):
    config = TraceConfig(hide_inputs=True, hide_outputs=True)
    if way == "environment":
        monkeypatch.setenv("FI_HIDE_INPUTS", "true")
        monkeypatch.setenv("FI_HIDE_OUTPUTS", "true")
        provider = started()
    elif way == "automatic":
        provider = automatic(config, "livekit-agents")
    else:
        provider = started(config)
        if way == "register and automatic":
            route_through_automatic(provider, "livekit-agents")
    provider.get_tracer("livekit-agents").start_span("user_turn", attributes=VOICE).end()
    provider.shutdown()
    (span,) = arrived(collector.bodies)
    assert INPUT not in str(span) and PHONE not in str(span)
    assert "fi.conversation.transcript" not in names(span)
    assert json.loads(by_name(span)["metadata"]) == {
        "lk.job_id": "job-1", "tier": "gold", "lk.llm_metrics": '{"ttft": 0.1}'}


def test_metadata_that_a_limit_has_cut_goes_as_a_whole_when_it_has_content(collector):
    provider = started(TraceConfig(hide_inputs=True))
    tracer = provider.get_tracer("livekit-agents")
    tracer.start_span("cut", attributes={"metadata": VOICE["metadata"][:-20]}).end()
    tracer.start_span("cut", attributes={"metadata": '{"tier": "gold", "pla'}).end()
    tracer.start_span("text", attributes={"metadata": "free text"}).end()
    provider.shutdown()
    content, other, text = map(by_name, arrived(collector.bodies))
    assert content["metadata"] == "__REDACTED__"
    assert other["metadata"] == '{"tier": "gold", "pla' and text["metadata"] == "free text"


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

    def broken(self, *args):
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
