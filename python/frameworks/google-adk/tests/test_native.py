"""Real ADK agents and OTLP export, using only a scripted in-process model."""

import asyncio
import inspect
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import ModuleType

import pytest
from google.adk import telemetry
from google.adk.agents import BaseAgent, LlmAgent, SequentialAgent, base_agent
from google.adk.events import Event
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner, Runner
from google.adk.version import __version__ as adk_version
from google.genai import types
from opentelemetry import context
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from fi_instrumentation import TraceConfig, using_session, using_user
from traceai_google_adk import GoogleADKInstrumentor, _bindings

SECRET = "synthetic-private-content-6842"
CAPTURE_ENV = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
ADK_CAPTURE_ENV = "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"
CONTENT_ATTRIBUTES = (
    "input.value",
    "output.value",
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.system_instructions",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
)
HIDE_ENV_VARS = (
    "FI_HIDE_INPUTS",
    "FI_HIDE_OUTPUTS",
    "FI_HIDE_INPUT_MESSAGES",
    "FI_HIDE_OUTPUT_MESSAGES",
    "FI_HIDE_INPUT_TEXT",
    "FI_HIDE_OUTPUT_TEXT",
    "FI_HIDE_INPUT_IMAGES",
)


def _serialized_spans(spans) -> str:
    return str(
        [(s.name, dict(s.attributes), s.events, s.status.description) for s in spans]
    )


@pytest.fixture
def tracing(monkeypatch):
    for env_var in HIDE_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.delenv("FI_HIDE_ERROR_DETAILS", raising=False)
    # Test explicit native content opt-in, so adapter privacy cannot pass merely
    # because upstream happened not to emit any content.
    monkeypatch.setenv(
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY"
    )
    monkeypatch.setenv("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "true")
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleADKInstrumentor()
    yield instrumentor, provider, exporter
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
    provider.shutdown()


async def run_agent(
    parallel=False,
    error=None,
    workflow=False,
    user_id="test-user",
    session_id="test-session",
    run_config=None,
):
    requests, calls = [], []

    class Model(BaseLlm):
        turn: int = 0

        async def generate_content_async(self, llm_request, stream=False):
            requests.append(llm_request)
            self.turn += 1
            if self.turn == 1:
                yield LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                function_call=types.FunctionCall(
                                    id=f"call-{n}",
                                    name="compute",
                                    args={"value": n, "text": SECRET},
                                )
                            )
                            for n in ([1, 2] if parallel else [1])
                        ],
                    )
                )
            elif self.turn == 2:
                if error == "model":
                    raise RuntimeError(SECRET)
                yield LlmResponse(
                    content=types.Content(
                        role="model", parts=[types.Part(text=SECRET)]
                    ),
                    usage_metadata=types.GenerateContentResponseUsageMetadata(
                        prompt_token_count=3,
                        candidates_token_count=2,
                        total_token_count=5,
                    ),
                )
            else:
                raise AssertionError("unexpected model retry")

    def compute(value: int, text: str) -> dict:
        """Return an offline result."""
        calls.append(value)
        if error == "tool":
            raise ValueError(SECRET)
        return {"value": value + 1, "text": text}

    child = LlmAgent(name="child", model=Model(model="offline-model"), tools=[compute])
    agent = SequentialAgent(name="workflow", sub_agents=[child]) if workflow else child
    runner = InMemoryRunner(app_name="native_test", agent=agent)
    try:
        await runner.session_service.create_session(
            app_name="native_test", user_id=user_id, session_id=session_id
        )
        run_kwargs = {}
        if run_config is not None:
            run_kwargs["run_config"] = run_config
        stream = runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=types.Content(role="user", parts=[types.Part(text=SECRET)]),
            **run_kwargs,
        )
        if error:
            with pytest.raises((RuntimeError, ValueError), match=SECRET):
                events = [event async for event in stream]
        else:
            events = [event async for event in stream]
            assert events[-1].content.parts[0].text == SECRET
            assert len(requests) == 2
            assert sorted(calls) == ([1, 2] if parallel else [1])
        # ADK 1.2.1 schedules nested generator finalization asynchronously.
        for _ in range(10):
            await asyncio.sleep(0)
    finally:
        if hasattr(runner, "close"):
            await runner.close()
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("error", [None, "model", "tool"])
@pytest.mark.parametrize("capture", [False, True])
async def test_real_model_tools_workflow(tracing, parallel, error, capture):
    instrumentor, provider, exporter = tracing
    methods = Runner.run_async, BaseAgent.run_async
    config = None if capture else TraceConfig(hide_inputs=True, hide_outputs=True)
    instrumentor.instrument(tracer_provider=provider, config=config)
    assert (Runner.run_async, BaseAgent.run_async) == methods
    calls = await run_agent(parallel, error, workflow=True)
    spans = exporter.get_finished_spans()
    assert spans
    assert all(s.attributes.get("gen_ai.span.kind") for s in spans)
    assert all(s.attributes.get("session.id") == "test-session" for s in spans)
    assert all(
        s.attributes.get("gen_ai.conversation.id") == "test-session" for s in spans
    )
    assert all(s.attributes.get("user.id") == "test-user" for s in spans)
    assert len({s.context.trace_id for s in spans}) == 1
    ids = {s.context.span_id for s in spans}
    assert all(not s.parent or s.parent.span_id in ids for s in spans)
    assert sum(s.attributes.get("gen_ai.span.kind") == "AGENT" for s in spans) == 2
    tools = [s for s in spans if s.attributes.get("gen_ai.span.kind") == "TOOL"]
    # ADK 1.2.1 stops before a second tool on failure; current ADK schedules both.
    assert len(tools) == len(calls)
    assert all(s.attributes.get("gen_ai.tool.name") == "compute" for s in tools)
    llms = [s for s in spans if s.attributes.get("gen_ai.span.kind") == "LLM"]
    assert len(llms) == (1 if error == "tool" else 2)
    if not error:
        assert sum(s.attributes.get("gen_ai.usage.input_tokens", 0) for s in spans) == 3
        assert (
            sum(s.attributes.get("gen_ai.usage.output_tokens", 0) for s in spans) == 2
        )
        assert any(
            s.attributes.get("gen_ai.request.model") == "offline-model" for s in llms
        )
    else:
        assert any(s.status.status_code == StatusCode.ERROR for s in spans)
    serialized = str(
        [(s.name, dict(s.attributes), s.events, s.status.description) for s in spans]
    )
    assert (SECRET in serialized) is capture
    assert "gcp.vertex.agent.llm_request" not in serialized
    assert "gcp.vertex.agent.tool_call_args" not in serialized


@pytest.mark.asyncio
async def test_native_span_tree_is_not_duplicated(tracing, monkeypatch):
    instrumentor, provider, exporter = tracing
    original = telemetry.tracer
    bindings = _bindings(original)
    raw = provider.get_tracer("native-control")
    for module, name in bindings:
        monkeypatch.setattr(module, name, raw)
    agent_original = vars(base_agent).get("tracer")
    if agent_original is not None:
        monkeypatch.setattr(base_agent, "tracer", raw)
    await run_agent(parallel=True, workflow=True)
    baseline = exporter.get_finished_spans()
    baseline_tree = sorted(
        (
            s.name,
            next(
                (
                    p.name
                    for p in baseline
                    if s.parent and p.context.span_id == s.parent.span_id
                ),
                None,
            ),
        )
        for s in baseline
    )
    for module, name in _bindings(raw):
        monkeypatch.setattr(module, name, original)
    if agent_original is not None:
        monkeypatch.setattr(base_agent, "tracer", agent_original)
    exporter.clear()
    instrumentor.instrument(tracer_provider=provider)
    await run_agent(parallel=True, workflow=True)
    adapted = exporter.get_finished_spans()
    adapted_tree = sorted(
        (
            s.name,
            next(
                (
                    p.name
                    for p in adapted
                    if s.parent and p.context.span_id == s.parent.span_id
                ),
                None,
            ),
        )
        for s in adapted
    )
    assert adapted_tree == baseline_tree


def test_setup_restoration_idempotence_and_late_import(tracing, monkeypatch):
    instrumentor, provider, _ = tracing
    original = telemetry.tracer
    bindings = _bindings(original)
    tracing_module = sys.modules.get("google.adk.telemetry.tracing")
    experimental_module = sys.modules.get("google.adk.telemetry._experimental_semconv")
    original_tool_tracer = (
        getattr(tracing_module, "trace_tool_call", None)
        if tracing_module is not None
        else None
    )
    original_completion_logger = (
        getattr(experimental_module, "maybe_log_completion_details", None)
        if experimental_module is not None
        else None
    )
    methods = Runner.run_async, BaseAgent.run_async
    instrumentor.instrument(tracer_provider=provider)
    adapted = telemetry.tracer
    instrumentor.instrument(tracer_provider=provider)
    assert telemetry.tracer is adapted
    late_module = ModuleType("google.adk._test_late_import")
    late_module.tracer = adapted
    if tracing_module is not None and original_tool_tracer is not None:
        late_module.trace_tool_call = tracing_module.trace_tool_call
    if experimental_module is not None and original_completion_logger is not None:
        late_module.maybe_log_completion_details = (
            experimental_module.maybe_log_completion_details
        )
    monkeypatch.setitem(sys.modules, late_module.__name__, late_module)
    instrumentor.uninstrument()
    assert (Runner.run_async, BaseAgent.run_async) == methods
    assert all(vars(module)[name] is original for module, name in bindings)
    assert late_module.tracer is original
    if tracing_module is not None and original_tool_tracer is not None:
        assert tracing_module.trace_tool_call is original_tool_tracer
        assert late_module.trace_tool_call is original_tool_tracer
    if experimental_module is not None and original_completion_logger is not None:
        assert (
            experimental_module.maybe_log_completion_details
            is original_completion_logger
        )
        assert late_module.maybe_log_completion_details is original_completion_logger
    with provider.get_tracer("still-owned-by-caller").start_as_current_span(
        "alive"
    ) as span:
        assert span.is_recording()


def test_setup_rolls_back_every_binding(tracing, monkeypatch):
    instrumentor, provider, _ = tracing
    monkeypatch.delenv(CAPTURE_ENV, raising=False)
    original = telemetry.tracer
    bindings = _bindings(original)
    tracing_module = sys.modules.get("google.adk.telemetry.tracing")
    experimental_module = sys.modules.get("google.adk.telemetry._experimental_semconv")
    original_tool_tracer = (
        getattr(tracing_module, "trace_tool_call", None)
        if tracing_module is not None
        else None
    )
    original_completion_logger = (
        getattr(experimental_module, "maybe_log_completion_details", None)
        if experimental_module is not None
        else None
    )

    class FailingModule(ModuleType):
        def __setattr__(self, name, value):
            if name == "tracer" and value is not original:
                raise RuntimeError("synthetic assignment failure")
            super().__setattr__(name, value)

    target = FailingModule("google.adk._test_failure")
    target.tracer = original
    monkeypatch.setitem(sys.modules, target.__name__, target)
    with pytest.raises(RuntimeError, match="synthetic assignment failure"):
        instrumentor.instrument(tracer_provider=provider)
    assert not instrumentor.is_instrumented_by_opentelemetry
    assert all(vars(module)[name] is original for module, name in bindings)
    assert target.tracer is original
    if tracing_module is not None and original_tool_tracer is not None:
        assert tracing_module.trace_tool_call is original_tool_tracer
    if experimental_module is not None and original_completion_logger is not None:
        assert (
            experimental_module.maybe_log_completion_details
            is original_completion_logger
        )
    assert CAPTURE_ENV not in os.environ


def test_rejects_competing_instrumentor_before_mutation(tracing, monkeypatch):
    instrumentor, provider, _ = tracing
    original = telemetry.tracer
    monkeypatch.setattr(
        Runner.run_async, "__wrapped__", Runner.run_async, raising=False
    )
    with pytest.raises(RuntimeError, match="other Google ADK instrumentors"):
        instrumentor.instrument(tracer_provider=provider)
    assert telemetry.tracer is original
    assert not instrumentor.is_instrumented_by_opentelemetry


@pytest.mark.asyncio
async def test_suppressed_invocation(tracing):
    instrumentor, provider, exporter = tracing
    instrumentor.instrument(tracer_provider=provider)
    token = context.attach(context.set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
    try:
        await run_agent()
    finally:
        context.detach(token)
    assert not exporter.get_finished_spans()


@pytest.mark.asyncio
async def test_direct_iteration_and_close_keep_native_methods(tracing):
    instrumentor, provider, exporter = tracing
    methods = Runner.run_async, BaseAgent.run_async
    instrumentor.instrument(tracer_provider=provider)

    class StreamingAgent(BaseAgent):
        async def _run_async_impl(self, ctx):
            for index in range(3):
                yield Event(
                    author=self.name,
                    content=types.Content(
                        role="model", parts=[types.Part(text=str(index))]
                    ),
                )

    runner = InMemoryRunner(app_name="stream_test", agent=StreamingAgent(name="stream"))
    await runner.session_service.create_session(
        app_name="stream_test", user_id="u", session_id="s"
    )
    stream = runner.run_async(
        user_id="u",
        session_id="s",
        new_message=types.Content(role="user", parts=[types.Part(text="offline")]),
    )
    try:
        first = await stream.__anext__()
        assert first.content.parts[0].text == "0"
        await stream.aclose()
        for _ in range(5):
            await asyncio.sleep(0)
        assert exporter.get_finished_spans()
        assert (Runner.run_async, BaseAgent.run_async) == methods
    finally:
        if hasattr(runner, "close"):
            await runner.close()


@pytest.mark.parametrize(
    ("config", "env"),
    [
        (None, {"FI_HIDE_INPUTS": "true", "FI_HIDE_OUTPUTS": "true"}),
        (TraceConfig(hide_inputs=True, hide_outputs=True), {}),
        (TraceConfig(hide_input_text=True, hide_output_text=True), {}),
        (TraceConfig(hide_input_messages=True, hide_output_messages=True), {}),
    ],
)
def test_otlp_wire_privacy(tracing, monkeypatch, config, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    instrumentor, provider, _ = tracing
    payloads = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            payloads.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Collector)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    exporter = OTLPSpanExporter(
        endpoint=f"http://127.0.0.1:{server.server_port}/v1/traces"
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        instrumentor.instrument(tracer_provider=provider, config=config)
        with telemetry.tracer.start_as_current_span(
            "call_llm",
            attributes={
                "gcp.vertex.agent.llm_request": json.dumps(
                    {
                        "contents": [SECRET],
                        "config": {
                            "http_options": {"headers": {"Authorization": SECRET}}
                        },
                    }
                ),
                "gen_ai.tool.call.arguments": SECRET,
            },
        ) as span:
            span.set_attribute(
                "gcp.vertex.agent.llm_response",
                json.dumps(
                    {
                        "content": {"text": SECRET},
                        "usage_metadata": {"prompt_token_count": 0},
                    }
                ),
            )
            span.set_attributes(
                {
                    "gen_ai.tool.call.result": SECRET,
                    "gen_ai.input.messages": SECRET,
                    "gen_ai.output.messages": SECRET,
                    "adk.experimental.future_payload": SECRET,
                }
            )
            span.add_event(SECRET, {"payload": SECRET})
            span.add_event(
                "exception", {"exception.message": SECRET, "payload": SECRET}
            )
            span.record_exception(ValueError(SECRET), attributes={"payload": SECRET})
            span.set_status(StatusCode.ERROR, SECRET)
        asyncio.run(run_agent(parallel=True, error="model", workflow=True))
        provider.force_flush()
        assert payloads
        assert SECRET.encode() not in b"".join(payloads)
        request = ExportTraceServiceRequest.FromString(payloads[0])
        span = request.resource_spans[0].scope_spans[0].spans[0]
        attrs = {a.key: a.value for a in span.attributes}
        assert attrs["gen_ai.span.kind"].string_value == "LLM"
        assert attrs["gen_ai.usage.input_tokens"].int_value == 0
        assert span.status.code == 2
        assert not span.status.message
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.asyncio
async def test_default_captures_payloads_without_mutating_env(monkeypatch):
    monkeypatch.delenv(CAPTURE_ENV, raising=False)
    monkeypatch.delenv(ADK_CAPTURE_ENV, raising=False)
    for env_var in HIDE_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)

    env_before = dict(os.environ)
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleADKInstrumentor()
    try:
        instrumentor.instrument(tracer_provider=provider)
        assert dict(os.environ) == env_before
        assert CAPTURE_ENV not in os.environ
        await run_agent(parallel=True, workflow=True)
        assert dict(os.environ) == env_before
        spans = exporter.get_finished_spans()
        assert spans
        assert any(
            SECRET in str(s.attributes.get("input.value", ""))
            and SECRET in str(s.attributes.get("gen_ai.input.messages", ""))
            for s in spans
        )
        assert any(
            SECRET in str(s.attributes.get("output.value", ""))
            and SECRET in str(s.attributes.get("gen_ai.output.messages", ""))
            for s in spans
        )
        tools = [s for s in spans if s.attributes.get("gen_ai.span.kind") == "TOOL"]
        assert len(tools) == 2
        assert all(SECRET in str(s.attributes.get("input.value", "")) for s in tools)
        assert all(SECRET in str(s.attributes.get("output.value", "")) for s in tools)
        assert all(s.attributes.get("session.id") == "test-session" for s in spans)
        assert all(
            s.attributes.get("gen_ai.conversation.id") == "test-session" for s in spans
        )
        assert all(s.attributes.get("user.id") == "test-user" for s in spans)
        instrumentor.uninstrument()
        assert dict(os.environ) == env_before
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.asyncio
async def test_hide_config_honored_without_mutating_env(monkeypatch):
    monkeypatch.delenv(CAPTURE_ENV, raising=False)
    monkeypatch.delenv(ADK_CAPTURE_ENV, raising=False)
    for env_var in HIDE_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)

    env_before = dict(os.environ)
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleADKInstrumentor()
    try:
        instrumentor.instrument(
            tracer_provider=provider,
            config=TraceConfig(hide_inputs=True, hide_outputs=True),
        )
        assert dict(os.environ) == env_before
        await run_agent(parallel=True, workflow=True)
        spans = exporter.get_finished_spans()
        assert spans
        assert SECRET not in _serialized_spans(spans)
        instrumentor.uninstrument()
        exporter.clear()

        instrumentor.instrument(
            tracer_provider=provider,
            config=TraceConfig(hide_inputs=True),
        )
        assert dict(os.environ) == env_before
        await run_agent()
        spans = exporter.get_finished_spans()
        assert spans
        assert all(
            "input.value" not in s.attributes
            and "gen_ai.input.messages" not in s.attributes
            for s in spans
        )
        assert any(SECRET in str(s.attributes.get("output.value", "")) for s in spans)
        tools = [s for s in spans if s.attributes.get("gen_ai.span.kind") == "TOOL"]
        assert tools
        assert all(SECRET in str(s.attributes.get("output.value", "")) for s in tools)
        instrumentor.uninstrument()
        exporter.clear()

        instrumentor.instrument(
            tracer_provider=provider,
            config=TraceConfig(hide_outputs=True),
        )
        assert dict(os.environ) == env_before
        await run_agent()
        spans = exporter.get_finished_spans()
        assert spans
        assert all(
            "output.value" not in s.attributes
            and "gen_ai.output.messages" not in s.attributes
            for s in spans
        )
        assert any(SECRET in str(s.attributes.get("input.value", "")) for s in spans)
        tools = [s for s in spans if s.attributes.get("gen_ai.span.kind") == "TOOL"]
        assert tools
        assert all(SECRET in str(s.attributes.get("input.value", "")) for s in tools)
        instrumentor.uninstrument()
        assert dict(os.environ) == env_before
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


def test_adapter_payload_capture_does_not_leak_to_external_spans(monkeypatch):
    tracing_module = pytest.importorskip("google.adk.telemetry.tracing")
    experimental_module = pytest.importorskip(
        "google.adk.telemetry._experimental_semconv"
    )
    monkeypatch.delenv(CAPTURE_ENV, raising=False)
    monkeypatch.delenv(ADK_CAPTURE_ENV, raising=False)
    for env_var in HIDE_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)

    env_before = dict(os.environ)
    fi_provider = TracerProvider()
    external_provider = TracerProvider()
    external_exporter = InMemorySpanExporter()
    external_provider.add_span_processor(SimpleSpanProcessor(external_exporter))
    instrumentor = GoogleADKInstrumentor()
    try:
        instrumentor.instrument(tracer_provider=fi_provider)
        assert dict(os.environ) == env_before

        class FakeTool:
            name = "external_tool"
            description = "external tool"
            custom_metadata = None

        response_event = Event(
            author="agent",
            content=types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id="call-ext",
                            name="external_tool",
                            response={"text": SECRET},
                        )
                    )
                ],
            ),
        )
        external_tracer = external_provider.get_tracer("external-library")
        with external_tracer.start_as_current_span("execute_tool external_tool"):
            tracing_module.trace_tool_call(
                FakeTool(),
                {"text": SECRET},
                response_event,
            )

        with external_tracer.start_as_current_span(
            "generate_content external-model"
        ) as external_llm_span:
            details = {
                "gen_ai.input.messages": [
                    {"role": "user", "parts": [{"type": "text", "content": SECRET}]}
                ],
                "gen_ai.output.messages": [
                    {
                        "role": "assistant",
                        "parts": [{"type": "text", "content": SECRET}],
                        "finish_reason": "stop",
                    }
                ],
            }
            completion_logger = experimental_module.maybe_log_completion_details
            params = inspect.signature(completion_logger).parameters
            if "telemetry_config" in params:
                from google.adk.telemetry.context import TelemetryConfig

                completion_logger(
                    external_llm_span,
                    tracing_module.otel_logger,
                    details,
                    {},
                    TelemetryConfig(),
                )
            else:
                completion_logger(
                    external_llm_span,
                    tracing_module.otel_logger,
                    details,
                    {},
                )

        external_spans = external_exporter.get_finished_spans()
        assert len(external_spans) == 2
        for external_span in external_spans:
            for content_key in CONTENT_ATTRIBUTES:
                assert content_key not in external_span.attributes
        assert dict(os.environ) == env_before
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        fi_provider.shutdown()
        external_provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env_overrides",
    [
        {ADK_CAPTURE_ENV: "false"},
        {ADK_CAPTURE_ENV: "0"},
        {CAPTURE_ENV: ""},
        {CAPTURE_ENV: "   "},
        {CAPTURE_ENV: "NO_CONTENT"},
        {CAPTURE_ENV: "false"},
        {CAPTURE_ENV: "EVENT_ONLY", ADK_CAPTURE_ENV: "false"},
    ],
)
async def test_explicit_opt_outs_keep_content_off(monkeypatch, env_overrides):
    monkeypatch.delenv(CAPTURE_ENV, raising=False)
    monkeypatch.delenv(ADK_CAPTURE_ENV, raising=False)
    for env_var in HIDE_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)
    for env_key, env_value in env_overrides.items():
        monkeypatch.setenv(env_key, env_value)

    env_before = dict(os.environ)
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleADKInstrumentor()
    try:
        instrumentor.instrument(tracer_provider=provider)
        assert dict(os.environ) == env_before
        await run_agent(parallel=True, workflow=True)
        spans = exporter.get_finished_spans()
        assert spans
        assert all(s.attributes.get("gen_ai.span.kind") for s in spans)
        assert all(s.attributes.get("session.id") == "test-session" for s in spans)
        assert all(s.attributes.get("user.id") == "test-user" for s in spans)
        assert sum(s.attributes.get("gen_ai.usage.input_tokens", 0) for s in spans) == 3
        assert (
            sum(s.attributes.get("gen_ai.usage.output_tokens", 0) for s in spans) == 2
        )
        llms = [s for s in spans if s.attributes.get("gen_ai.span.kind") == "LLM"]
        assert any(
            s.attributes.get("gen_ai.request.model") == "offline-model" for s in llms
        )
        tools = [s for s in spans if s.attributes.get("gen_ai.span.kind") == "TOOL"]
        assert len(tools) == 2
        assert all(s.attributes.get("gen_ai.tool.name") == "compute" for s in tools)
        for span in spans:
            for content_key in CONTENT_ATTRIBUTES:
                assert content_key not in span.attributes
        assert SECRET not in _serialized_spans(spans)
        instrumentor.uninstrument()
        assert dict(os.environ) == env_before
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


def _aligned_schema() -> bool:
    if tuple(map(int, adk_version.split(".")[:2])) < (2, 13):
        return False  # the content is there whatever schema is selected
    return sys.modules["google.adk.telemetry._schema_version"].resolve_schema_version() >= 2


async def _spans_with(monkeypatch, env, *, expect_errors=False, config=None, **run):
    """The spans of one run with only ``env`` of the capture and hide settings set."""
    for env_var in (CAPTURE_ENV, ADK_CAPTURE_ENV, *HIDE_ENV_VARS):
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.delenv("FI_HIDE_ERROR_DETAILS", raising=False)
    for env_key, env_value in env.items():
        monkeypatch.setenv(env_key, env_value)
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleADKInstrumentor()
    try:
        instrumentor.instrument(tracer_provider=provider, config=config)
        await run_agent(workflow=True, **run)
        spans = exporter.get_finished_spans()
        assert spans
        failed = [s for s in spans if s.status.status_code == StatusCode.ERROR]
        assert bool(failed) is expect_errors
        assert all(s.attributes.get("error.type") for s in failed)
        return spans
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


def _content_places(spans) -> list:
    """Which attributes of which spans hold content, once for each span."""
    return sorted(
        (span.name, key)
        for span in spans
        for key, value in span.attributes.items()
        if SECRET in str(value)
    )


def _error_texts(spans) -> str:
    return str([(s.status.description, [dict(e.attributes) for e in s.events]) for s in spans])


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["true", "1", " TRUE ", "EVENT_ONLY", "event_only"])
@pytest.mark.parametrize("config", [None, TraceConfig()])
async def test_content_for_events_leaves_what_adk_puts_into_spans(
    monkeypatch, value, config
):
    env = {CAPTURE_ENV: value}
    spans = await _spans_with(monkeypatch, env, config=config, parallel=True)
    if _aligned_schema():
        # ADK's current schema has the content on its log events only.
        assert SECRET not in _serialized_spans(spans)
        return
    unset = await _spans_with(monkeypatch, {}, config=config, parallel=True)
    recorded = _content_places(spans)
    assert recorded == _content_places(unset)
    for name, key in (
        ("call_llm", "input.value"),
        ("call_llm", "output.value"),
        ("execute_tool compute", "input.value"),
        ("execute_tool compute", "output.value"),
    ):
        assert (name, key) in recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["model", "tool"])
@pytest.mark.parametrize(
    "env",
    [
        {ADK_CAPTURE_ENV: "false"},
        {CAPTURE_ENV: ""},
        {CAPTURE_ENV: "false"},
        {CAPTURE_ENV: "NO_CONTENT"},
        {CAPTURE_ENV: "true", ADK_CAPTURE_ENV: "false"},
    ],
)
async def test_opt_outs_keep_error_texts_off(monkeypatch, env, error):
    spans = await _spans_with(monkeypatch, env, error=error, expect_errors=True)
    assert SECRET not in _serialized_spans(spans)
    events = [e for s in spans for e in s.events if e.name == "exception"]
    assert events
    assert all(e.attributes.get("exception.type") for e in events)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["model", "tool"])
@pytest.mark.parametrize(
    "config,recorded",
    [
        (TraceConfig(), True),
        (TraceConfig(hide_error_details=True), False),
        (TraceConfig(hide_outputs=True), False),
    ],
)
async def test_a_given_config_decides_about_error_texts(
    monkeypatch, config, recorded, error
):
    env = {CAPTURE_ENV: "NO_CONTENT"}
    spans = await _spans_with(
        monkeypatch, env, config=config, error=error, expect_errors=True
    )
    assert _content_places(spans) == []
    assert (SECRET in _error_texts(spans)) is recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["model", "tool"])
@pytest.mark.parametrize("mode", ["NO_CONTENT", "EVENT_ONLY"])
async def test_run_config_opt_out_keeps_error_texts_off(monkeypatch, error, mode):
    context_module = pytest.importorskip("google.adk.telemetry.context")
    run_config_module = pytest.importorskip("google.adk.agents.run_config")
    run_config = run_config_module.RunConfig(
        telemetry=context_module.TelemetryConfig(
            capture_message_content=context_module.ContentCapturingMode[mode]
        )
    )
    spans = await _spans_with(
        monkeypatch, {}, error=error, expect_errors=True, run_config=run_config
    )
    assert SECRET not in _serialized_spans(spans)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["model", "tool"])
@pytest.mark.parametrize(
    "env,recorded",
    [
        ({}, True),
        ({CAPTURE_ENV: "SPAN_ONLY"}, True),
        ({CAPTURE_ENV: "NO_CONTENT", "FI_HIDE_ERROR_DETAILS": "false"}, True),
        ({"FI_HIDE_ERROR_DETAILS": "true"}, False),
    ],
)
async def test_error_texts_follow_the_settings(monkeypatch, env, recorded, error):
    spans = await _spans_with(monkeypatch, env, error=error, expect_errors=True)
    assert (SECRET in _error_texts(spans)) is recorded


@pytest.mark.asyncio
async def test_per_invocation_run_config_opt_out_keeps_content_off(monkeypatch):
    context_module = pytest.importorskip("google.adk.telemetry.context")
    run_config_module = pytest.importorskip("google.adk.agents.run_config")
    monkeypatch.delenv(CAPTURE_ENV, raising=False)
    monkeypatch.delenv(ADK_CAPTURE_ENV, raising=False)
    for env_var in HIDE_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)

    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleADKInstrumentor()
    try:
        instrumentor.instrument(tracer_provider=provider)
        run_config = run_config_module.RunConfig(
            telemetry=context_module.TelemetryConfig(
                capture_message_content=context_module.ContentCapturingMode.NO_CONTENT
            )
        )
        await run_agent(parallel=True, workflow=True, run_config=run_config)
        spans = exporter.get_finished_spans()
        assert spans
        for span in spans:
            for content_key in CONTENT_ATTRIBUTES:
                assert content_key not in span.attributes
        assert SECRET not in _serialized_spans(spans)
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.asyncio
async def test_default_config_honors_fi_hide_env_vars(monkeypatch):
    monkeypatch.delenv(CAPTURE_ENV, raising=False)
    monkeypatch.delenv(ADK_CAPTURE_ENV, raising=False)
    for env_var in HIDE_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    monkeypatch.setenv("FI_HIDE_OUTPUTS", "false")

    env_before = dict(os.environ)
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleADKInstrumentor()
    try:
        instrumentor.instrument(tracer_provider=provider)
        assert dict(os.environ) == env_before
        await run_agent()
        spans = exporter.get_finished_spans()
        assert spans
        assert all(
            "input.value" not in s.attributes
            and "gen_ai.input.messages" not in s.attributes
            for s in spans
        )
        assert any(SECRET in str(s.attributes.get("output.value", "")) for s in spans)
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.asyncio
async def test_session_and_user_mapping_propagation_override_and_concurrency(tracing):
    instrumentor, provider, exporter = tracing
    instrumentor.instrument(tracer_provider=provider)

    with telemetry.tracer.start_as_current_span("invoke_agent helper") as parent_span:
        parent_span.set_attribute("gen_ai.conversation.id", "conv-manual")
        parent_span.set_attribute("user.id", "user-manual")
        with telemetry.tracer.start_as_current_span("execute_tool lookup"):
            pass

    manual_spans = exporter.get_finished_spans()
    assert len(manual_spans) == 2
    assert all(s.attributes.get("session.id") == "conv-manual" for s in manual_spans)
    assert all(
        s.attributes.get("gen_ai.conversation.id") == "conv-manual"
        for s in manual_spans
    )
    assert all(s.attributes.get("user.id") == "user-manual" for s in manual_spans)

    exporter.clear()
    with using_session("override-session"), using_user("override-user"):
        await run_agent(
            parallel=True,
            workflow=True,
            user_id="native-user",
            session_id="native-session",
        )
    override_spans = exporter.get_finished_spans()
    assert override_spans
    assert all(
        s.attributes.get("session.id") == "override-session" for s in override_spans
    )
    assert all(
        s.attributes.get("gen_ai.conversation.id") == "override-session"
        for s in override_spans
    )
    assert all(s.attributes.get("user.id") == "override-user" for s in override_spans)

    exporter.clear()
    with using_session("session-only-override"):
        await run_agent(
            parallel=True,
            workflow=True,
            user_id="native-user",
            session_id="native-session",
        )
    session_only_spans = exporter.get_finished_spans()
    assert session_only_spans
    assert any(
        s.attributes.get("gen_ai.span.kind") == "TOOL" for s in session_only_spans
    )
    assert all(
        s.attributes.get("session.id") == "session-only-override"
        for s in session_only_spans
    )
    assert all(
        s.attributes.get("gen_ai.conversation.id") == "session-only-override"
        for s in session_only_spans
    )
    assert all(s.attributes.get("user.id") == "native-user" for s in session_only_spans)

    exporter.clear()
    with using_user("user-only-override"):
        await run_agent(
            parallel=True,
            workflow=True,
            user_id="native-user",
            session_id="native-session",
        )
    user_only_spans = exporter.get_finished_spans()
    assert user_only_spans
    assert all(
        s.attributes.get("session.id") == "native-session" for s in user_only_spans
    )
    assert all(
        s.attributes.get("gen_ai.conversation.id") == "native-session"
        for s in user_only_spans
    )
    assert all(
        s.attributes.get("user.id") == "user-only-override" for s in user_only_spans
    )

    exporter.clear()
    await asyncio.gather(
        run_agent(user_id="alice", session_id="sess-alice"),
        run_agent(user_id="bob", session_id="sess-bob"),
    )
    concurrent_spans = exporter.get_finished_spans()
    by_trace: dict[int, list] = {}
    for span in concurrent_spans:
        by_trace.setdefault(span.context.trace_id, []).append(span)
    assert len(by_trace) == 2
    identities = set()
    for trace_spans in by_trace.values():
        trace_identities = {
            (
                s.attributes.get("session.id"),
                s.attributes.get("gen_ai.conversation.id"),
                s.attributes.get("user.id"),
            )
            for s in trace_spans
        }
        assert len(trace_identities) == 1
        identities.update(trace_identities)
    assert identities == {
        ("sess-alice", "sess-alice", "alice"),
        ("sess-bob", "sess-bob", "bob"),
    }
