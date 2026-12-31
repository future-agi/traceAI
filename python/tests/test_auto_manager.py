"""auto_instrument() and init(): lazy enabling, statuses, provider setup and fail-open behaviour."""

import importlib
import logging
import re
import signal
import sys
import weakref

import pytest
import wrapt
from opentelemetry import trace as trace_api
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import (
    ALWAYS_OFF, ALWAYS_ON, Decision, ParentBased, Sampler, SamplingResult, TraceIdRatioBased,
)
from opentelemetry.trace import Link, NonRecordingSpan, SpanContext, TraceFlags, TraceState
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.util._once import Once

from auto_mock_server import MockServer, decode_spans
from fi_instrumentation import otel
from fi_instrumentation.auto import _manager, _registry
from fi_instrumentation.auto._registry import Integration
from fi_instrumentation.otel import HTTPSpanExporter

# A stand-in AI library and its traceAI package, written to a temporary directory per test.
FAKE_LIBRARY = '''
def complete(prompt):
    return "pong"
'''

FAKE_INSTRUMENTOR = '''
import wrapt
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.instrumentation.utils import unwrap

from fi_instrumentation import FITracer, TraceConfig

CALLS = []


class FakeInstrumentor(BaseInstrumentor):
    def instrumentation_dependencies(self):
        return ()

    def _instrument(self, **kwargs):
        if FAIL:
            raise RuntimeError("cannot patch")
        CALLS.append(kwargs)
        tracer = FITracer(trace_api.get_tracer(__name__, None, kwargs.get("tracer_provider")),
                          config=kwargs.get("config") or TraceConfig())

        def traced(wrapped, instance, args, call_kwargs):
            attributes = {"gen_ai.span.kind": "LLM", "input.value": args[0]}
            with tracer.start_as_current_span("chat fake", attributes=attributes) as span:
                result = wrapped(*args, **call_kwargs)
                span.set_attribute("output.value", result)
                return result

        wrapt.wrap_function_wrapper("TARGET", "complete", traced)

    def _uninstrument(self, **kwargs):
        unwrap(__import__("TARGET"), "complete")
'''

FAKE_MAPPER = '''
class BaseMappedSpanExporter:
    def _convert_attributes(self, attributes):
        return {**attributes, "mapped": True}


def enable_fi_attribute_mapping(*args, **kwargs):
    return False
'''

# A stand-in web server library and its OpenTelemetry instrumentor: each request is a root SERVER
# span with an internal child, under the instrumentor's own scope. Only /chat calls the AI library.
# The root carries the request target with its query string, and any request headers, as the
# OpenTelemetry web instrumentations record them.
FAKE_WEB_LIBRARY = '''
def handle(path, headers=None):
    if path.partition("?")[0] == "/chat":
        import fakeailib

        return fakeailib.complete("ping")
    return "ok"
'''

FAKE_WEB_INSTRUMENTOR = '''
import wrapt
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.instrumentation.utils import unwrap


class FakeWebInstrumentor(BaseInstrumentor):
    def instrumentation_dependencies(self):
        return ()

    def _instrument(self, **kwargs):
        tracer = trace_api.get_tracer("opentelemetry.instrumentation.fakeweb", None, kwargs.get("tracer_provider"))

        def traced(wrapped, instance, args, call_kwargs):
            target = args[0]
            attributes = {"http.target": target, "url.full": "http://shop.example.com" + target}
            for name, value in (call_kwargs.get("headers") or {}).items():
                attributes["http.request.header." + name] = (value,)
            with tracer.start_as_current_span("GET " + target.partition("?")[0], kind=trace_api.SpanKind.SERVER,
                                              attributes=attributes):
                with tracer.start_as_current_span("http send"):
                    return wrapped(*args, **call_kwargs)

        wrapt.wrap_function_wrapper("fakeweblib", "handle", traced)

    def _uninstrument(self, **kwargs):
        unwrap(__import__("fakeweblib"), "handle")
'''

WEB_SCOPE = "opentelemetry.instrumentation.fakeweb"

# A stand-in for the voice package's export step: it records the policies its mapped copy sees.
FAKE_LIVEKIT = {
    "traceai_livekit": '''
SEEN = []


class BaseMappedSpanExporter:
    def _convert_attributes(self, attributes, *, recording_snapshot=False):
        return {**attributes, "mapped": True}

    def _mapped_copy(self, span):
        from traceai_livekit._recording_boundary import _copy_span

        SEEN.append(tuple(getattr(span.instrumentation_scope, "recording_policies", ())))
        return _copy_span(span, attributes=self._convert_attributes(dict(span.attributes or {})))


def enable_fi_attribute_mapping(*args, **kwargs):
    return False


def flush_on_job_shutdown(provider=None):
    return True
''',
    "traceai_livekit/_recording_attributes": '''
def _is_recording_snapshot(attributes, *, span_name=None):
    return "lk.recording.operation" in attributes or span_name == "livekit.recording.snapshot"
''',
    "traceai_livekit/_recording_boundary": '''
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.util.instrumentation import InstrumentationScope


class _RecordingScope(InstrumentationScope):
    def __init__(self, scope, policies):
        super().__init__(name=scope.name, version=scope.version, schema_url=scope.schema_url)
        self.recording_policies = tuple(policies)


def _copy_span(span, **changes):
    fields = {key: getattr(span, key) for key in (
        "name", "context", "parent", "resource", "attributes", "events", "links",
        "kind", "status", "start_time", "end_time", "instrumentation_scope")}
    fields.update(changes)
    return ReadableSpan(**fields)
''',
}

# A stand-in for a manual integration's exporter wrapper: the app passes it to register() around a
# Future AGI exporter, and it converts its library's spans before handing them on.
FAKE_WRAPPER = '''
from opentelemetry.sdk.trace.export import SpanExporter


class WrappedSpanExporter(SpanExporter):
    def __init__(self, exporter):
        self.exporter = exporter

    def export(self, spans):
        return self.exporter.export(spans)

    def shutdown(self):
        self.exporter.shutdown()
'''

# Spans under a traceAI instrumentation scope are AI spans, so the Future AGI route carries them.
AI_SCOPE = "traceai_test_app"


class FutureAGIExporter(HTTPSpanExporter):
    """A Future AGI exporter, of the type register() creates, that keeps what it gets in memory."""

    def __init__(self):
        super().__init__(endpoint="http://127.0.0.1:9/v1/traces")
        self._memory = InMemorySpanExporter()

    def export(self, spans):
        return self._memory.export(spans)

    def get_finished_spans(self):
        return self._memory.get_finished_spans()


_ENVIRONMENT = (
    "FI_API_KEY", "FI_SECRET_KEY", "FI_INSTRUMENTATIONS", "FI_DISABLED_INSTRUMENTATIONS",
    "FI_CONFIG_FILE", "OTEL_SDK_DISABLED", "FI_SAMPLE_RATE", "FI_PROJECT_NAME", "FI_PROJECT_TYPE",
    "FI_PROJECT_VERSION_NAME", "OTEL_SERVICE_NAME", "FI_AUTO_DEBUG", "FI_HIDE_INPUTS",
    "OTEL_TRACES_SAMPLER", "OTEL_TRACES_SAMPLER_ARG",
)

# Stand-ins that single tests write; removed from sys.modules around every test.
_STAND_INS = ("fakeweblib", "fakewebinstr", "traceai_livekit", "latelib", "traceai_latelib",
              "partiallib", "traceai_partiallib", "traceai_wrapped")


def _instrumentor(target, fail):
    return FAKE_INSTRUMENTOR.replace("TARGET", target).replace("FAIL", str(fail))


def _write_packages(root, packages):
    """Write ``name`` (a package) or ``name/sub`` (a module in it) sources, visible to imports at once."""
    for name, source in packages.items():
        package, _, module = name.partition("/")
        (root / package).mkdir(exist_ok=True)
        (root / package / f"{module or '__init__'}.py").write_text(source)
    importlib.invalidate_caches()


def _forget_modules(names):
    for module in list(sys.modules):
        if module.split(".")[0] in names:
            sys.modules.pop(module)


def _reset_global_provider():
    trace_api._TRACER_PROVIDER_SET_ONCE = Once()
    trace_api._TRACER_PROVIDER = None


@pytest.fixture
def fresh_state(monkeypatch, tmp_path):
    """Fake libraries and traceAI packages on sys.path, a clean manager and global provider."""
    packages = {
        "fakeailib": FAKE_LIBRARY,
        "orphanlib": "",
        "brokenlib": FAKE_LIBRARY,
        "manuallib": "",
        "traceai_fakeailib": _instrumentor("fakeailib", fail=False),
        "traceai_brokenlib": _instrumentor("brokenlib", fail=True),
        "traceai_fakemapped": FAKE_MAPPER,
    }
    _write_packages(tmp_path, packages)
    monkeypatch.syspath_prepend(str(tmp_path))
    integrations = (
        Integration("fake", ("fakeailib",), "traceAI-fake", "traceai_fakeailib", "FakeInstrumentor"),
        Integration("orphan", ("orphanlib",), "traceAI-orphan", "traceai_orphanlib", "X"),
        Integration("broken", ("brokenlib",), "traceAI-broken", "traceai_brokenlib", "FakeInstrumentor"),
        Integration("manual", ("manuallib",), "traceAI-manual", "traceai_manuallib", kind=_registry.MANUAL,
                    note="call setup()"),
        Integration("absent", ("nosuchlib_xyz",), "traceAI-absent", "traceai_absent", "X"),
        Integration("optin", ("fakeailib",), "traceAI-optin", "traceai_fakeailib", "FakeInstrumentor",
                    default=False, note="opt in"),
    )
    monkeypatch.setattr(_registry, "ALL", integrations)
    monkeypatch.setattr(_manager, "_state", _manager._State())
    monkeypatch.setattr(_manager, "_warned_credentials", False)
    monkeypatch.setattr(_manager, "_sigterm_chained", False)
    # init() looks at the settings of the providers that register() made: none of another test.
    monkeypatch.setattr(otel, "_registered_tracer_providers", weakref.WeakSet())
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    for key in _ENVIRONMENT:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    _forget_modules(set(packages) | set(_STAND_INS))
    _reset_global_provider()
    yield tmp_path
    _manager.shutdown()
    signal.signal(signal.SIGTERM, previous_sigterm)
    _reset_global_provider()
    _forget_modules(_STAND_INS)


def test_lazy_enable_on_first_import(fresh_state):
    provider = TracerProvider()
    statuses = _manager.auto_instrument(tracer_provider=provider)
    assert statuses["fake"] == _manager.PENDING
    assert statuses["orphan"] == _manager.MISSING_INSTRUMENTOR
    assert statuses["manual"] == _manager.STATUS_MANUAL
    assert statuses["absent"] == _manager.NOT_INSTALLED
    assert statuses["optin"] == _manager.DISABLED
    assert "fakeailib" not in sys.modules
    assert "traceai_fakeailib" not in sys.modules

    import fakeailib  # noqa: F401
    import traceai_fakeailib

    report = {s.name: s for s in _manager.report()}
    assert report["fake"].status == _manager.INSTRUMENTED
    assert traceai_fakeailib.CALLS[-1]["tracer_provider"] is provider
    # Without its traceAI package a library is not traced at all in this release, and the report says so.
    assert "not traced" in report["orphan"].detail
    assert "pip install traceAI-orphan" in report["orphan"].detail
    assert report["manual"].detail == "call setup()"


def test_failures_are_reported_not_raised(fresh_state, caplog):
    import brokenlib  # noqa: F401

    with caplog.at_level(logging.WARNING):
        statuses = _manager.auto_instrument(tracer_provider=TracerProvider())
    assert statuses["broken"] == _manager.FAILED
    detail = {s.name: s.detail for s in _manager.report()}["broken"]
    assert "cannot patch" in detail
    assert "could not enable broken" in caplog.text


def test_allowlist_enables_only_the_named_integrations(fresh_state):
    statuses = _manager.auto_instrument(tracer_provider=TracerProvider(), instrumentations=["optin"], lazy=False)
    assert statuses["optin"] == _manager.INSTRUMENTED
    assert statuses["fake"] == _manager.DISABLED
    assert statuses["broken"] == _manager.DISABLED


def test_denylist_from_the_environment(fresh_state, monkeypatch):
    monkeypatch.setenv("FI_DISABLED_INSTRUMENTATIONS", " Fake, broken ")
    statuses = _manager.auto_instrument(tracer_provider=TracerProvider(), lazy=False)
    assert statuses["fake"] == _manager.DISABLED
    assert statuses["broken"] == _manager.DISABLED
    assert statuses["manual"] == _manager.STATUS_MANUAL


def test_plan_is_side_effect_free(fresh_state):
    statuses = {s.name: s.status for s in _manager.plan()}
    assert statuses["fake"] == _manager.PENDING
    assert "fakeailib" not in sys.modules
    assert "traceai_fakeailib" not in sys.modules
    text = _manager.format_report(_manager.plan())
    assert "fake" in text and "absent" not in text
    assert "absent" in _manager.format_report(_manager.plan(), include_absent=True)


def test_init_without_credentials_is_a_quiet_no_op(fresh_state, caplog):
    with caplog.at_level(logging.WARNING):
        assert _manager.init() is None
        assert _manager.init() is None
    assert caplog.text.count("FI_API_KEY and FI_SECRET_KEY are not set") == 1
    assert isinstance(trace_api.get_tracer_provider(), trace_api.ProxyTracerProvider)
    import fakeailib

    assert fakeailib.complete("ping") == "pong"
    assert "traceai_fakeailib" not in sys.modules


def test_an_incomplete_key_pair_warns_once(fresh_state, monkeypatch, caplog):
    monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
    with caplog.at_level(logging.WARNING):
        assert _manager.init() is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1, warnings
    assert "missing FI_SECRET_KEY" in warnings[0]


def test_a_found_config_file_base_url_with_keys_from_elsewhere_keeps_the_agent_off(fresh_state, monkeypatch, caplog):
    monkeypatch.delenv("FI_BASE_URL", raising=False)
    (fresh_state / "futureagi.toml").write_text('base_url = "http://127.0.0.1:1"\n')
    monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
    monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-PLACEHOLDER")
    with caplog.at_level(logging.WARNING):
        assert _manager.init() is None
    # One warning, saying why; nothing is sent to the default collector instead.
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1, warnings
    assert "export to Future AGI is off" in warnings[0]
    assert isinstance(trace_api.get_tracer_provider(), trace_api.ProxyTracerProvider)


def test_init_respects_otel_sdk_disabled(fresh_state, monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    assert _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER") is None
    assert isinstance(trace_api.get_tracer_provider(), trace_api.ProxyTracerProvider)


def test_init_traces_library_calls_and_only_chains_sigterm(fresh_state):
    sigint = signal.getsignal(signal.SIGINT)
    exporter = InMemorySpanExporter()
    provider = _manager.init(project_name="zero-code", span_exporter=exporter, batch=False, sample_rate=1.0)
    assert provider is trace_api.get_tracer_provider()
    assert signal.getsignal(signal.SIGINT) == sigint
    assert signal.getsignal(signal.SIGTERM).__qualname__.endswith("_flush_on_sigterm.<locals>.handler")
    import fakeailib

    assert fakeailib.complete("ping") == "pong"
    (span,) = exporter.get_finished_spans()
    assert span.name == "chat fake"
    assert span.attributes["gen_ai.span.kind"] == "LLM"
    # Content capture is on by default.
    assert span.attributes["input.value"] == "ping"
    assert span.attributes["output.value"] == "pong"
    assert span.resource.attributes["project_name"] == "zero-code"
    assert span.resource.attributes["project_type"] == "observe"
    assert _manager.flush() is True


def test_hide_settings_apply_to_enabled_libraries(fresh_state, monkeypatch):
    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    exporter = InMemorySpanExporter()
    _manager.init(span_exporter=exporter, batch=False)
    import fakeailib
    import traceai_fakeailib

    fakeailib.complete("ping")
    assert traceai_fakeailib.CALLS[-1]["config"].hide_inputs is True
    (span,) = exporter.get_finished_spans()
    assert span.attributes.get("input.value") != "ping"
    assert span.attributes["output.value"] == "pong"


def test_a_configured_provider_key_keeps_the_marker_of_zero_code_start(fresh_state, monkeypatch):
    from fi_instrumentation.instrumentation import _configured_keys

    monkeypatch.setattr(_configured_keys, "_keys", ())
    monkeypatch.setattr(_configured_keys, "_pattern", None)
    key = "Zq7" + "mPlainKeyWithoutAShape" + "91x"
    monkeypatch.setenv("MISTRAL_API_KEY", key)
    exporter = InMemorySpanExporter()
    _manager.init(span_exporter=exporter, batch=False)
    import fakeailib

    fakeailib.complete(f"is {key} my key?")
    (span,) = exporter.get_finished_spans()
    assert span.attributes["input.value"] == "is <redacted> my key?"


@pytest.mark.parametrize("by", ["FITracer", "library"])
def test_a_known_secret_with_a_configured_key_in_it_goes_as_a_whole(fresh_state, monkeypatch, by):
    """register() remembers the provider keys, and then the agent starts."""
    from fi_instrumentation import FITracer, TraceConfig
    from fi_instrumentation.instrumentation import _configured_keys

    monkeypatch.setattr(_configured_keys, "_keys", ())
    monkeypatch.setattr(_configured_keys, "_pattern", None)
    key = "q7Wx9" + "Lm2Vb4Nc6Rt8Yz1"
    monkeypatch.setenv("MISTRAL_API_KEY", key)
    monkeypatch.setenv("SHOP_SECRET", f"{key}:wJalrXUtnFEMI")
    monkeypatch.setenv("FI_PII_REDACTION", "true")
    _configured_keys.remember_configured_keys()
    exporter = InMemorySpanExporter()
    tracer = _manager.init(span_exporter=exporter, batch=False).get_tracer(AI_SCOPE)
    if by == "FITracer":
        tracer = FITracer(tracer, config=TraceConfig())
    text = f"my login is {key}:wJalrXUtnFEMI"
    tracer.start_span("call", attributes={"gen_ai.span.kind": "LLM", "input.value": text}).end()
    (span,) = exporter.get_finished_spans()
    assert span.attributes["input.value"] == "my login is <redacted>"


def test_no_wire_layer_is_loaded(fresh_state):
    _manager.init(span_exporter=InMemorySpanExporter(), batch=False)
    import fakeailib

    fakeailib.complete("ping")
    assert not [name for name in sys.modules if name.startswith("fi_instrumentation.auto.wire")]


def test_init_coexists_with_an_existing_otel_provider(fresh_state):
    app_exporter = InMemorySpanExporter()
    app_provider = TracerProvider(resource=Resource.create({"service.name": "checkout"}))
    app_provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    trace_api.set_tracer_provider(app_provider)
    with MockServer() as server:
        provider = _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                                 base_url=server.url, project_name="coexist")
        assert provider is app_provider
        import fakeailib

        fakeailib.complete("ping")
        assert app_provider.force_flush()
        exported = decode_spans(server.collected)
        headers = [{k.lower(): v for k, v in r["headers"].items()} for r in server.trace_requests()]
    (app_span,) = app_exporter.get_finished_spans()
    assert app_span.name == "chat fake"
    # The application's own view keeps its resource.
    assert "project_name" not in app_span.resource.attributes
    assert [s["name"] for s in exported] == ["chat fake"]
    assert exported[0]["resource"]["project_name"] == "coexist"
    assert exported[0]["resource"]["service.name"] == "checkout"
    assert headers and headers[0].get("x-api-key") == "fi-api-PLACEHOLDER"
    _manager.shutdown()  # not ours: must leave the application's provider running
    with app_provider.get_tracer("app").start_as_current_span("after"):
        pass
    assert [s.name for s in app_exporter.get_finished_spans()] == ["chat fake", "after"]


def test_an_explicit_base_url_wins_over_fi_traces_url_from_the_environment(fresh_state, monkeypatch):
    # FI_TRACES_URL in the environment points at a closed port; the base_url argument is the collector.
    monkeypatch.setenv("FI_TRACES_URL", "http://127.0.0.1:9")
    with MockServer() as server:
        provider = _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                                 base_url=server.url, project_name="explicit-base", lazy=False)
        assert _manager._state.settings.collector_base_url == server.url
        import fakeailib

        fakeailib.complete("ping")
        assert provider.force_flush()
        exported = decode_spans(server.collected)
    assert [s["name"] for s in exported] == ["chat fake"]


def test_an_explicit_traces_url_wins_over_fi_base_url_from_the_environment(fresh_state, monkeypatch):
    with MockServer() as server:
        provider = _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                                 traces_url=server.url, project_name="explicit-traces", lazy=False)
        assert _manager._state.settings.collector_base_url == server.url
        import fakeailib

        fakeailib.complete("ping")
        assert provider.force_flush()
        exported = decode_spans(server.collected)
    assert [s["name"] for s in exported] == ["chat fake"]


@pytest.mark.parametrize(("keyword", "environment", "expected"), [
    (8192, "4096", 8192),
    (None, "4096", 4096),
    (None, None, 15 * 1024 * 1024),
], ids=["keyword-over-env", "env", "default"])
def test_init_builds_its_http_exporter_with_the_request_size_limit(fresh_state, monkeypatch, keyword, environment,
                                                                    expected):
    monkeypatch.delenv("FI_OTLP_HTTP_MAX_REQUEST_BYTES", raising=False)
    if environment is not None:
        monkeypatch.setenv("FI_OTLP_HTTP_MAX_REQUEST_BYTES", environment)
    options = {"max_request_bytes": keyword} if keyword is not None else {}
    # A local collector that receives nothing: no span is started, so only the built exporter is read.
    with MockServer() as server:
        provider = _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                                 base_url=server.url, batch=False, **options)
        exporter = _manager._state.overlays[provider].span_exporter
        assert isinstance(exporter, HTTPSpanExporter)
        assert exporter._fi_max_request_bytes == expected
        _manager.shutdown()
        assert server.trace_requests() == []


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "4096"])
def test_init_refuses_an_invalid_request_size_limit_as_register_does(fresh_state, value):
    with pytest.raises(ValueError, match="positive integer"):
        _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                      base_url="http://127.0.0.1:1", batch=False, max_request_bytes=value)


def test_sample_rate_applies_to_the_agent_provider(fresh_state):
    provider = _manager.init(span_exporter=InMemorySpanExporter(), batch=False, sample_rate=0.0)
    tracer = provider.get_tracer("t")
    assert not tracer.start_span("dropped").is_recording()
    # Once configured, even invalid later arguments are ignored without side effects.
    assert _manager.init(sample_rate=3) is provider


def _assert_head_sampling(provider, exporter, root, unsampled_parent, sampled_parent):
    tracer = provider.get_tracer(AI_SCOPE)
    propagator = TraceContextTextMapPropagator()
    contexts = (
        ("root", Context(), root),
        ("unsampled-parent", propagator.extract({
            "traceparent": "00-ffffffffffffffffffffffffffffffff-ffffffffffffffff-00",
        }), unsampled_parent),
        ("sampled-parent", propagator.extract({
            "traceparent": "00-ffffffffffffffffffffffffffffffff-ffffffffffffffff-01",
        }), sampled_parent),
    )
    for name, context, sampled in contexts:
        with tracer.start_span(name, context=context) as span:
            assert span.is_recording() is sampled
            assert span.get_span_context().trace_flags.sampled is sampled
            parent = trace_api.get_current_span(context).get_span_context()
            if parent.is_valid:
                assert span.get_span_context().trace_id == parent.trace_id
    spans = exporter.get_finished_spans()
    assert [span.name for span in spans] == [name for name, _, sampled in contexts if sampled]
    assert all(span.context.trace_flags.sampled for span in spans)


@pytest.mark.parametrize("name,arg,decisions", [
    pytest.param("always_on", None, (True, True, True), id="always-on"),
    pytest.param("always_off", None, (False, False, False), id="always-off"),
    pytest.param("traceidratio", "0", (False, False, False), id="ratio-zero"),
    pytest.param("traceidratio", "1", (True, True, True), id="ratio-one"),
    pytest.param("traceidratio", None, (True, True, True), id="ratio-default-arg"),
    pytest.param("parentbased_always_on", None, (True, False, True), id="parentbased-on"),
    pytest.param("parentbased_always_off", None, (False, False, True), id="parentbased-off"),
    pytest.param("parentbased_traceidratio", "0", (False, False, True), id="parentbased-ratio-zero"),
    pytest.param("parentbased_traceidratio", None, (True, False, True), id="parentbased-ratio-default-arg"),
    pytest.param("ALWAYS_OFF", None, (False, False, False), id="sdk-case-insensitive-name"),
    pytest.param("always_off", "ignored", (False, False, False), id="non-ratio-ignores-arg"),
])
def test_auto_sampler_uses_otel_environment(fresh_state, monkeypatch, caplog, name, arg, decisions):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", name)
    if arg is not None:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", arg)
    exporter = InMemorySpanExporter()
    with caplog.at_level(logging.WARNING):
        provider = _manager.init(span_exporter=exporter, batch=False)
    # SDK diagnostics vary between supported versions; assert only our own diagnostics.
    assert not [record for record in caplog.records
                if record.name == "fi_instrumentation.auto" and record.levelno >= logging.WARNING]
    _assert_head_sampling(provider, exporter, *decisions)


@pytest.mark.parametrize("source", ["argument", "environment", "file"])
@pytest.mark.parametrize("rate,otel_sampler", [(0.0, "always_on"), (1.0, "always_off")])
def test_explicit_sample_rate_wins_over_otel_environment(
    fresh_state, monkeypatch, source, rate, otel_sampler,
):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", otel_sampler)
    kwargs = {}
    if source == "argument":
        kwargs["sample_rate"] = rate
    elif source == "environment":
        monkeypatch.setenv("FI_SAMPLE_RATE", str(rate))
    else:
        (fresh_state / "futureagi.toml").write_text(f"sample_rate = {rate}\n")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, **kwargs)
    _assert_head_sampling(provider, exporter, bool(rate), False, True)


def test_none_sampler_does_not_hide_explicit_sample_rate(fresh_state, monkeypatch):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_on")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, sampler=None, sample_rate=0.0)
    _assert_head_sampling(provider, exporter, False, False, True)


@pytest.mark.parametrize("name,arg", [
    pytest.param("unsupported", None, id="unsupported-name"),
    pytest.param("", None, id="empty-name"),
    pytest.param(" always_on ", None, id="untrimmed-name"),
    *[
        pytest.param(name, arg, id=f"{name}-{label}")
        for name in ("traceidratio", "parentbased_traceidratio")
        for label, arg in (
            ("non-numeric", "not-a-number"), ("empty", ""), ("negative", "-0.1"),
            ("above-one", "1.1"), ("nan", "nan"), ("infinity", "inf"), ("negative-infinity", "-inf"),
        )
    ],
])
def test_invalid_otel_sampler_falls_back_with_one_warning(fresh_state, monkeypatch, caplog, name, arg):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", name)
    if arg is not None:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", arg)
    exporter = InMemorySpanExporter()
    with caplog.at_level(logging.WARNING):
        provider = _manager.init(span_exporter=exporter, batch=False)
        assert _manager.init(span_exporter=exporter, batch=False) is provider
    warnings = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warnings) == 1, warnings
    assert "OTEL_TRACES_SAMPLER" in warnings[0]
    assert provider.sampler.get_description() == ParentBased(TraceIdRatioBased(1.0)).get_description()
    _assert_head_sampling(provider, exporter, True, False, True)


def test_unset_otel_sampler_keeps_default_without_warning(fresh_state, monkeypatch, caplog):
    # The argument is irrelevant unless a ratio sampler is selected.
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "ignored")
    exporter = InMemorySpanExporter()
    with caplog.at_level(logging.WARNING):
        provider = _manager.init(span_exporter=exporter, batch=False)
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert provider.sampler.get_description() == ParentBased(TraceIdRatioBased(1.0)).get_description()
    _assert_head_sampling(provider, exporter, True, False, True)


@pytest.mark.parametrize("explicit", ["rate", "sampler"])
def test_explicit_sampling_skips_invalid_otel_environment(fresh_state, monkeypatch, caplog, explicit):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "traceidratio")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "not-a-number")
    kwargs = {"sample_rate": 0.0} if explicit == "rate" else {"sampler": ALWAYS_OFF, "sample_rate": 1.0}
    exporter = InMemorySpanExporter()
    with caplog.at_level(logging.WARNING):
        provider = _manager.init(span_exporter=exporter, batch=False, **kwargs)
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    if explicit == "sampler":
        assert provider.sampler is ALWAYS_OFF
    _assert_head_sampling(provider, exporter, False, False, explicit == "rate")


@pytest.mark.parametrize("supplied", [False, True], ids=["global", "supplied"])
@pytest.mark.parametrize("sampler,sampled", [(ALWAYS_ON, True), (ALWAYS_OFF, False)], ids=["on", "off"])
@pytest.mark.parametrize("otel_sampler", ["always_on", "always_off", "unsupported"])
def test_auto_keeps_application_owned_sampler(
    fresh_state, monkeypatch, caplog, supplied, sampler, sampled, otel_sampler,
):
    app_exporter = InMemorySpanExporter()
    application = TracerProvider(sampler=sampler)
    application.add_span_processor(SimpleSpanProcessor(app_exporter))
    if not supplied:
        trace_api.set_tracer_provider(application)
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", otel_sampler)
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "not-a-number")
    try:
        with caplog.at_level(logging.WARNING):
            provider = _manager.init(
                tracer_provider=application if supplied else None,
                span_exporter=InMemorySpanExporter(), batch=False, sample_rate=float(not sampled),
            )
        assert provider is application
        assert provider.sampler is sampler
        assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
        _assert_head_sampling(provider, app_exporter, sampled, sampled, sampled)
    finally:
        _manager.shutdown()
        application.shutdown()


def _ratio_parent(fi=None, *, remote=True, sampled=True, trace_id=1):
    entries = [("vendor", "private-vendor-state")]
    if fi is not None:
        entries.append(("fi", fi))
    parent = SpanContext(trace_id, 1, remote,
                         TraceFlags(TraceFlags.SAMPLED if sampled else TraceFlags.DEFAULT),
                         TraceState(entries))
    return trace_api.set_span_in_context(NonRecordingSpan(parent), Context())


@pytest.mark.parametrize("source", ["argument", "environment", "file", "otel"])
def test_sampling_ratio_root_and_local_child(fresh_state, monkeypatch, source):
    # A deterministic trace ID that the ratio sampler keeps, not a statistical assertion.
    from opentelemetry.sdk.trace.id_generator import IdGenerator

    class KeptIdGenerator(IdGenerator):
        def generate_trace_id(self):
            return 1

        def generate_span_id(self):
            return 2

    kwargs = {}
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    if source == "argument":
        kwargs["sample_rate"] = 0.25
    elif source == "environment":
        monkeypatch.setenv("FI_SAMPLE_RATE", "0.25")
    elif source == "file":
        (fresh_state / "futureagi.toml").write_text("sample_rate = 0.25\n")
    else:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER", "parentbased_traceidratio")
        monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "0.25")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, **kwargs)
    monkeypatch.setattr(provider, "id_generator", KeptIdGenerator())
    tracer = provider.get_tracer(AI_SCOPE)
    with tracer.start_as_current_span("root", context=Context()):
        with tracer.start_as_current_span("child"):
            pass
    spans = exporter.get_finished_spans()
    assert [span.name for span in spans] == ["child", "root"]
    for span in spans:
        assert span.attributes["fi.sampling.ratio"] == 0.25
        assert isinstance(span.attributes["fi.sampling.ratio"], float)
        assert span.context.trace_state.get("fi") == "r:0.25"


@pytest.mark.parametrize("name,arg,rate,expected", [
    pytest.param(None, None, None, 0.5, id="default"),
    pytest.param("parentbased_always_on", None, None, 0.5, id="parentbased-always-on"),
    pytest.param(None, None, "1", 0.5, id="fi-rate-one"),
    pytest.param("parentbased_always_off", None, None, 0.5, id="parentbased-always-off"),
    pytest.param("parentbased_traceidratio", "0", None, 0.5, id="parentbased-ratio-zero"),
    pytest.param("parentbased_traceidratio", "0.25", None, 0.5, id="parentbased-ratio-fractional"),
    pytest.param("parentbased_traceidratio", "1", None, 0.5, id="parentbased-ratio-one"),
    pytest.param("always_on", None, None, None, id="nonparent-always-on"),
    pytest.param("traceidratio", "1", None, None, id="nonparent-ratio-one"),
])
def test_sampling_ratio_remote_to_local_exports(fresh_state, monkeypatch, name, arg, rate, expected):
    if name is not None:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER", name)
    if arg is not None:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", arg)
    if rate is not None:
        monkeypatch.setenv("FI_SAMPLE_RATE", rate)
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    tracer = provider.get_tracer(AI_SCOPE)
    context = _ratio_parent("r:0.5")
    parent = trace_api.get_current_span(context).get_span_context()
    with tracer.start_as_current_span("remote-child", context=context) as child:
        child_context = child.get_span_context()
        assert child.attributes.get("fi.sampling.ratio") == expected
        with tracer.start_as_current_span("local-child") as local_child:
            assert local_child.attributes.get("fi.sampling.ratio") == expected
    spans = exporter.get_finished_spans()
    assert [span.name for span in spans] == ["local-child", "remote-child"]
    assert spans[0].parent == child_context
    assert spans[1].parent == parent
    for span in spans:
        assert span.context.trace_id == parent.trace_id
        assert span.attributes.get("fi.sampling.ratio") == expected
        if expected is not None:
            assert type(span.attributes["fi.sampling.ratio"]) is float
        assert list(span.context.trace_state.items()) == list(parent.trace_state.items())


def test_sampling_ratio_default_root_and_unsampled_parent(fresh_state):
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    tracer = provider.get_tracer(AI_SCOPE)
    with tracer.start_span("root", context=Context()):
        pass
    with tracer.start_span("unsampled", context=_ratio_parent("r:0.5", sampled=False)) as span:
        assert not span.is_recording()
    root, = exporter.get_finished_spans()
    assert root.name == "root"
    assert "fi.sampling.ratio" not in root.attributes
    assert root.context.trace_state.get("fi") is None


@pytest.mark.parametrize("rate", [0.25, 1.0])
@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("fi,expected", [
    ("r:0.5", 0.5), ("r:0.125", 0.125), ("r:1e-07", 1e-7),
    (None, None), ("r:2", None), ("r:abc", None), ("r:0", None), ("r:1", None),
    ("r:-0.5", None), ("r:nan", None), ("r:inf", None), ("r:1e999", None),
    ("r:1e-999", None), ("0.5", None), ("r:", None), ("r:0.2_5", None),
    ("r: 0.5", None),
])
def test_sampling_ratio_parent_metadata(fresh_state, caplog, remote, fi, expected, rate):
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, sample_rate=rate)
    context = _ratio_parent(fi, remote=remote)
    parent_state = trace_api.get_current_span(context).get_span_context().trace_state
    with caplog.at_level(logging.DEBUG, logger="fi_instrumentation.auto"):
        with provider.get_tracer(AI_SCOPE).start_span("child", context=context):
            pass
    span, = exporter.get_finished_spans()
    assert span.attributes.get("fi.sampling.ratio") == expected
    assert list(span.context.trace_state.items()) == list(parent_state.items())
    assert parent_state.get("fi") == fi
    assert not [record for record in caplog.records if record.name == "fi_instrumentation.auto"]


@pytest.mark.parametrize("sampled", [False, True])
@pytest.mark.parametrize("remote", [False, True])
def test_sampling_ratio_nonparent_replaces_parent_ratio(fresh_state, monkeypatch, remote, sampled):
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "traceidratio")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "0.25")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    context = _ratio_parent("r:0.5", remote=remote, sampled=sampled)
    parent_state = trace_api.get_current_span(context).get_span_context().trace_state
    with provider.get_tracer(AI_SCOPE).start_span("child", context=context):
        pass
    span, = exporter.get_finished_spans()
    assert span.attributes["fi.sampling.ratio"] == 0.25
    assert dict(span.context.trace_state.items()) == {"fi": "r:0.25", "vendor": "private-vendor-state"}
    assert parent_state.get("fi") == "r:0.5"


@pytest.mark.parametrize("name,arg", [
    ("always_on", None), ("always_off", None), ("parentbased_always_on", None),
    ("parentbased_always_off", None), ("traceidratio", "1"),
    ("parentbased_traceidratio", "1"), ("traceidratio", "0"),
    ("unsupported", None), ("traceidratio", "nan"), (None, None),
])
def test_sampling_ratio_disabled_roots_only_inherit_for_parentbased(fresh_state, monkeypatch, name, arg):
    if name is not None:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER", name)
    if arg is not None:
        monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", arg)
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    for context in (Context(), _ratio_parent(), _ratio_parent("r:0.5")):
        expected_state = trace_api.get_current_span(context).get_span_context().trace_state
        result = provider.sampler.should_sample(context, 1, "test")
        # Missing/invalid selections fall back to the default parent-based sampler.
        parentbased = name not in ("always_on", "always_off", "traceidratio") or arg == "nan"
        expected = 0.5 if parentbased and expected_state.get("fi") == "r:0.5" else None
        assert result.attributes.get("fi.sampling.ratio") == expected
        assert dict((result.trace_state or TraceState()).items()) == dict(expected_state.items())


@pytest.mark.parametrize("rate", [0.0, 0.25, 1.0])
@pytest.mark.parametrize("parentbased", [False, True])
@pytest.mark.parametrize("trace_id", [1, (1 << 128) - 1])
@pytest.mark.parametrize("parent", ["root", "remote-on", "remote-off", "local-on", "local-off"])
def test_sampling_ratio_decisions_match_delegate(parentbased, trace_id, parent, rate):
    delegate = TraceIdRatioBased(rate)
    if parentbased:
        delegate = ParentBased(delegate)
    sampler = _manager._RatioMetadataSampler(delegate)
    context = (Context() if parent == "root" else
               _ratio_parent("r:0.5", remote=parent.startswith("remote"), sampled=parent.endswith("on")))
    expected = delegate.should_sample(context, trace_id, "test")
    actual = sampler.should_sample(context, trace_id, "test")
    assert actual.decision is expected.decision
    assert sampler.get_description() == delegate.get_description()
    if actual.decision is not Decision.RECORD_AND_SAMPLE:
        assert dict(actual.attributes) == dict(expected.attributes)
        assert actual.trace_state is expected.trace_state


@pytest.mark.parametrize("decision", list(Decision))
def test_sampling_ratio_preserves_delegate_result_and_inputs(monkeypatch, decision):
    delegate = TraceIdRatioBased(0.25)
    attributes = {"existing": "value", "fi.sampling.ratio": 0.75}
    state = TraceState([("vendor", "private-vendor-state"), ("fi", "r:0.5")])
    result = SamplingResult(decision, attributes, state)
    calls = []

    def should_sample(*args, **kwargs):
        calls.append((args, kwargs))
        return result

    monkeypatch.setattr(delegate, "should_sample", should_sample)
    sampler = _manager._RatioMetadataSampler(delegate)
    context, links = Context(), []
    actual = sampler.should_sample(context, 1, "test", trace_api.SpanKind.CLIENT, attributes, links, state)
    assert calls == [((context, 1, "test", trace_api.SpanKind.CLIENT, attributes, links, state), {})]
    assert result.attributes == attributes == {"existing": "value", "fi.sampling.ratio": 0.75}
    assert dict(state.items()) == {"vendor": "private-vendor-state", "fi": "r:0.5"}
    assert actual.decision is decision
    if decision is Decision.RECORD_AND_SAMPLE:
        assert dict(actual.attributes) == {"existing": "value", "fi.sampling.ratio": 0.25}
        assert list(actual.attributes) == ["fi.sampling.ratio", "existing"]
        assert dict(actual.trace_state.items()) == {"fi": "r:0.25", "vendor": "private-vendor-state"}
    else:
        assert actual is result


@pytest.mark.parametrize("decision", list(Decision))
@pytest.mark.parametrize("sampled", [False, True])
def test_sampling_ratio_parentbased_only_inherits_sampled_decisions(monkeypatch, decision, sampled):
    delegate = ParentBased(ALWAYS_ON)
    state = TraceState([("vendor", "private-vendor-state"), ("fi", "r:0.5")])
    result = SamplingResult(decision, {"existing": "value"}, state)
    monkeypatch.setattr(delegate, "should_sample", lambda *args, **kwargs: result)
    sampler = _manager._RatioMetadataSampler(delegate)
    actual = sampler.should_sample(_ratio_parent("r:0.5", sampled=sampled), 1, "child")
    assert actual.decision is decision
    assert actual.trace_state is state
    assert dict(result.attributes) == {"existing": "value"}
    if decision is Decision.RECORD_AND_SAMPLE and sampled:
        assert dict(actual.attributes) == {"fi.sampling.ratio": 0.5, "existing": "value"}
    else:
        assert actual is result


@pytest.mark.parametrize("existing_fi", [False, True])
def test_sampling_ratio_full_tracestate_keeps_most_recent_entries(existing_fi):
    entries = [(f"vendor{i}", f"opaque{i}") for i in range(32 - int(existing_fi))]
    if existing_fi:
        entries.append(("fi", "r:0.5"))
    state = TraceState(entries)
    parent = SpanContext(1, 1, True, TraceFlags(TraceFlags.SAMPLED), state)
    context = trace_api.set_span_in_context(NonRecordingSpan(parent), Context())
    sampler = _manager._RatioMetadataSampler(TraceIdRatioBased(0.25))
    result = sampler.should_sample(context, 1, "test")
    # W3C's 32-entry limit requires dropping the rightmost entry only when fi is new.
    assert list(result.trace_state.items()) == [("fi", "r:0.25"), *entries[:31]]
    assert list(state.items()) == entries
    assert result.attributes["fi.sampling.ratio"] == 0.25


@pytest.mark.parametrize("rate", [0.25, 0.1, 1e-7, 0.12345678901234568, 0.9999999999999999])
def test_sampling_ratio_shortest_round_trip_decimal(rate):
    sampler = _manager._RatioMetadataSampler(TraceIdRatioBased(rate))
    result = sampler.should_sample(Context(), 1, "test")
    assert result.attributes["fi.sampling.ratio"] == rate
    assert result.trace_state.get("fi") == "r:" + repr(rate)
    assert float(result.trace_state.get("fi")[2:]) == rate


@pytest.mark.parametrize("sampler", [
    TraceIdRatioBased(0.25), ParentBased(TraceIdRatioBased(0.25)),
    ParentBased(TraceIdRatioBased(1.0)), ParentBased(ALWAYS_ON),
])
@pytest.mark.parametrize("ownership", ["custom", "supplied", "global"])
def test_sampling_ratio_custom_and_application_samplers_untouched(fresh_state, sampler, ownership):
    exporter = InMemorySpanExporter()
    kwargs = {"sample_rate": 0.25, "span_exporter": exporter, "batch": False}
    application = None
    if ownership == "custom":
        kwargs["sampler"] = sampler
    else:
        application = TracerProvider(sampler=sampler)
        application.add_span_processor(SimpleSpanProcessor(exporter))
        # Keep the application's exporter independent of the agent's added route.
        kwargs["span_exporter"] = InMemorySpanExporter()
        if ownership == "supplied":
            kwargs["tracer_provider"] = application
        else:
            trace_api.set_tracer_provider(application)
    try:
        provider = _manager.init(**kwargs)
        assert provider.sampler is sampler
        with provider.get_tracer(AI_SCOPE).start_span("child", context=_ratio_parent("r:0.5")):
            pass
        span, = exporter.get_finished_spans()
        assert "fi.sampling.ratio" not in span.attributes
        assert span.context.trace_state.get("fi") == "r:0.5"
    finally:
        if application is not None:
            application.shutdown()


@pytest.mark.parametrize("decision", list(Decision))
def test_sampling_ratio_unknown_custom_sampler_untouched(fresh_state, decision):
    class CustomSampler(Sampler):
        def should_sample(self, *args, **kwargs):
            return SamplingResult(decision, {"custom": True}, TraceState([("vendor", "opaque")]))

        def get_description(self):
            # A custom sampler that describes itself like a known one is still unknown.
            return "TraceIdRatioBased{0.25}"

    custom = CustomSampler()
    provider = _manager.init(span_exporter=InMemorySpanExporter(), batch=False,
                             sample_rate=0.25, sampler=custom)
    assert provider.sampler is custom
    result = provider.sampler.should_sample(Context(), 1, "test")
    assert result.decision is decision
    assert dict(result.attributes) == {"custom": True}
    assert dict(result.trace_state.items()) == {"vendor": "opaque"}


@pytest.mark.parametrize("preexisting", [False, True])
def test_sampling_ratio_limit_one_preserves_initial_ai_classification(fresh_state, preexisting):
    from opentelemetry.sdk.trace import SpanLimits

    exporter, app_exporter = InMemorySpanExporter(), InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, sample_rate=0.25,
                             span_limits=SpanLimits(max_span_attributes=1))
    provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    attributes = {"gen_ai.span.kind": "LLM"}
    if preexisting:
        attributes["fi.sampling.ratio"] = 0.9
    with provider.get_tracer("application").start_span(
        "initial-ai", context=_ratio_parent("r:0.5"), attributes=attributes,
    ) as span:
        assert dict(span.attributes) == {"gen_ai.span.kind": "LLM"}
    original, = app_exporter.get_finished_spans()
    exported, = exporter.get_finished_spans()
    assert dict(original.attributes) == {"gen_ai.span.kind": "LLM"}
    assert dict(exported.attributes) == {"gen_ai.span.kind": "LLM", "fi.sampling.ratio": 0.5}
    assert exported is not original
    assert type(exported.attributes["fi.sampling.ratio"]) is float


@pytest.mark.parametrize("rate", [0.25, 1.0])
@pytest.mark.parametrize("limit", [0, 1, 2, 128])
def test_sampling_ratio_export_restores_late_eviction_without_changing_sdk_limits(fresh_state, limit, rate):
    from opentelemetry.sdk.trace import SpanLimits
    from fi_instrumentation import TraceConfig

    exporter, app_exporter = InMemorySpanExporter(), InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, sample_rate=rate,
                             span_limits=SpanLimits(max_span_attributes=limit),
                             config=TraceConfig(hide_inputs=True))
    provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    with provider.get_tracer(AI_SCOPE).start_span("late", context=_ratio_parent("r:0.5")) as span:
        span.set_attribute("fi.sampling.ratio", 0.9)
        span.set_attribute("input.value", "private input")
        span.set_attribute("late", "retained")
        assert len(span.attributes) <= limit
        original_attributes = dict(span.attributes)
    original, = app_exporter.get_finished_spans()
    exported, = exporter.get_finished_spans()
    assert dict(original.attributes) == original_attributes
    assert exported.attributes["fi.sampling.ratio"] == 0.5
    assert type(exported.attributes["fi.sampling.ratio"]) is float
    if limit:
        assert exported.attributes["late"] == "retained"
    if limit >= 2:
        assert exported.attributes["input.value"] != "private input"
        assert original.attributes["input.value"] == "private input"


@pytest.mark.parametrize("rate", [0.25, 1.0])
@pytest.mark.parametrize("sampled,fi,expected", [
    (False, "r:0.5", None), (True, "r:0.5", 0.5), (True, "r:1e-07", 1e-7),
    (True, "r:2", None), (True, "r:nan", None), (True, "r:1e999", None),
    (True, "r:1e-999", None), (True, "r:0.2_5", None),
])
def test_sampling_ratio_export_restoration_requires_sampled_valid_state(fresh_state, sampled, fi, expected, rate):
    from opentelemetry.sdk.trace import ReadableSpan

    provider = _manager.init(span_exporter=InMemorySpanExporter(), batch=False, sample_rate=rate)
    route = _manager._state.overlays[provider]
    context = trace_api.get_current_span(_ratio_parent(fi, sampled=sampled)).get_span_context()
    original = ReadableSpan(name="snapshot", context=context, attributes={})
    exported = route._future_agi_copy(original)
    assert exported.attributes.get("fi.sampling.ratio") == expected
    assert not original.attributes


@pytest.mark.parametrize("ownership", ["custom", "borrowed", "application"])
def test_sampling_ratio_export_does_not_restore_for_other_routes(fresh_state, ownership):
    from opentelemetry.sdk.trace import SpanLimits
    from fi_instrumentation import register

    exporter = FutureAGIExporter()
    kwargs = {"span_exporter": exporter, "batch": False}
    application = None
    if ownership == "borrowed":
        application = register(span_exporter=exporter, batch=False, verbose=False,
                               sampler=ParentBased(TraceIdRatioBased(0.25)),
                               span_limits=SpanLimits(max_span_attributes=1))
        kwargs = {"tracer_provider": application}
    elif ownership == "application":
        application = TracerProvider(sampler=ParentBased(TraceIdRatioBased(0.25)),
                                     span_limits=SpanLimits(max_span_attributes=1))
        kwargs["tracer_provider"] = application
    else:
        kwargs["span_limits"] = SpanLimits(max_span_attributes=1)
        if ownership == "custom":
            kwargs["sampler"] = ParentBased(TraceIdRatioBased(0.25))
    try:
        provider = _manager.init(sample_rate=0.25, **kwargs)
        with provider.get_tracer(AI_SCOPE).start_span("other", context=_ratio_parent("r:0.5")) as span:
            span.set_attribute("late", "retained")
        exported, = exporter.get_finished_spans()
        assert dict(exported.attributes) == {"late": "retained"}
    finally:
        if application is not None:
            application.shutdown()


def test_sampling_ratio_dropped_spans_not_exported(fresh_state):
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, sample_rate=0.25)
    with provider.get_tracer(AI_SCOPE).start_span(
        "dropped", context=_ratio_parent("r:0.5", sampled=False),
    ) as span:
        assert not span.is_recording()
    assert not exporter.get_finished_spans()


def test_sample_rate_on_an_application_provider_thins_only_the_future_agi_route(fresh_state):
    app_exporter, fi_exporter = InMemorySpanExporter(), InMemorySpanExporter()
    app_provider = TracerProvider()
    app_provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    trace_api.set_tracer_provider(app_provider)
    _manager.init(span_exporter=fi_exporter, batch=False, sample_rate=0.0)
    with app_provider.get_tracer("app").start_as_current_span("one"):
        pass
    assert [s.name for s in app_exporter.get_finished_spans()] == ["one"]
    assert not fi_exporter.get_finished_spans()


def test_init_reuses_a_registered_future_agi_provider(fresh_state):
    from fi_instrumentation import register

    exporter = FutureAGIExporter()
    registered = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                          set_global_tracer_provider=True)
    assert _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER") is registered
    assert len(registered._active_span_processor._span_processors) == 1  # no second Future AGI route
    import fakeailib

    fakeailib.complete("ping")
    assert [s.name for s in exporter.get_finished_spans()] == ["chat fake"]


def test_project_name_defaults_to_the_service(fresh_state, monkeypatch):
    from fi_instrumentation.auto import resolve

    assert resolve().project_name == fresh_state.name
    assert resolve().sources["project_name"] == "working directory name"
    monkeypatch.setenv("OTEL_SERVICE_NAME", "checkout")
    assert resolve().project_name == "checkout"
    monkeypatch.setenv("FI_PROJECT_NAME", "explicit")
    assert resolve().project_name == "explicit"


def test_repeated_init_reuses_app_processor_and_exporter(fresh_state):
    app_provider = TracerProvider()
    trace_api.set_tracer_provider(app_provider)
    exporter = InMemorySpanExporter()
    for _ in range(3):
        assert _manager.init(span_exporter=exporter, batch=False, project_name="coexist") is app_provider
    assert len(app_provider._active_span_processor._span_processors) == 1
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("one"):
        pass
    assert [s.name for s in exporter.get_finished_spans()] == ["one"]
    _manager.shutdown()


def test_repeated_init_preserves_original_project_and_exporter(fresh_state, monkeypatch):
    exporter = InMemorySpanExporter()
    calls = []
    monkeypatch.setattr(exporter, "shutdown", lambda: calls.append("shutdown"))
    provider = _manager.init(span_exporter=exporter, batch=False, project_name="first")
    assert _manager.init(span_exporter=exporter, batch=False, project_name="second") is provider
    assert calls == []
    with provider.get_tracer(AI_SCOPE).start_as_current_span("one"):
        pass
    (span,) = exporter.get_finished_spans()
    assert span.resource.attributes["project_name"] == "first"
    assert len(provider._active_span_processor._span_processors) == 1
    _manager.shutdown()
    assert calls == ["shutdown"]


def test_provider_replacement_never_transfers_ownership(fresh_state, monkeypatch):
    _manager.init(span_exporter=InMemorySpanExporter(), batch=False)
    application = TracerProvider()
    called = []
    monkeypatch.setattr(application, "shutdown", lambda: called.append(True))
    _manager.init(tracer_provider=application)
    _manager.shutdown()
    assert called == []


def test_second_init_cannot_replace_app_export_route(fresh_state):
    app_provider = TracerProvider()
    trace_api.set_tracer_provider(app_provider)
    first, second = InMemorySpanExporter(), InMemorySpanExporter()
    _manager.init(span_exporter=first, batch=False)
    _manager.init(span_exporter=second, batch=False)
    assert len(app_provider._active_span_processor._span_processors) == 1
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("one"):
        pass
    assert len(first.get_finished_spans()) == 1
    assert not second.get_finished_spans()
    _manager.shutdown()


def test_register_argument_passthrough_and_resource_parity(fresh_state):
    provider = _manager.init(project_type="experiment", project_version_name="release-1",
                             project_name="project", span_exporter=InMemorySpanExporter(), batch=False,
                             verbose=False)
    attrs = provider.resource.attributes
    assert attrs["project_name"] == "project"
    assert attrs["project_type"] == "experiment"
    assert attrs["project_version_name"] == "release-1"
    assert attrs["project_version_id"]
    assert attrs["eval_tags"] == "[]"
    assert attrs["metadata"] == "{}"
    assert attrs["semantic_convention"] == "fi"
    _manager.shutdown()


def test_app_resource_defaults_match_register(fresh_state):
    application = TracerProvider()
    trace_api.set_tracer_provider(application)
    exporter = InMemorySpanExporter()
    _manager.init(span_exporter=exporter, batch=False)
    with application.get_tracer(AI_SCOPE).start_as_current_span("one"):
        pass
    attrs = exporter.get_finished_spans()[0].resource.attributes
    assert attrs["project_name"] == fresh_state.name
    assert attrs["project_version_name"] == "DEFAULT_PROJECT_VERSION_NAME"
    assert attrs["project_type"] == "observe"
    assert attrs["eval_tags"] == "[]"
    assert attrs["metadata"] == "{}"
    assert attrs["semantic_convention"] == "fi"
    _manager.shutdown()


def test_attribute_mappers_change_only_the_future_agi_route(fresh_state, monkeypatch):
    mapped = Integration("mapped", ("fakeailib",), "traceAI-mapped", "traceai_fakemapped", "pipecat",
                         kind=_registry.SETUP, category="voice")
    monkeypatch.setattr(_registry, "ALL", (mapped,))
    app_exporter, fi_exporter = InMemorySpanExporter(), InMemorySpanExporter()
    app_provider = TracerProvider()
    app_provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    trace_api.set_tracer_provider(app_provider)
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False)
    assert {s.name: s.status for s in _manager.report()}["mapped"] == _manager.INSTRUMENTED
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("one"):
        pass
    assert "mapped" not in app_exporter.get_finished_spans()[0].attributes
    assert fi_exporter.get_finished_spans()[0].attributes["mapped"] is True


def _credential_bearing_span(tracer):
    # An application HTTP client span: a credential-named query parameter and an authorization header.
    attributes = {
        "url.full": "https://api.example.com/v1/orders?api_key=sk-test-PLACEHOLDER",
        "http.request.header.authorization": ("Bearer sk-test-PLACEHOLDER",),
    }
    with tracer.start_as_current_span("GET /v1/orders", kind=trace_api.SpanKind.CLIENT, attributes=attributes):
        pass


def _future_agi_text(exporter):
    """Everything Future AGI receives for each span: name, attributes, events, links and status."""
    return repr([(s.name, dict(s.attributes or {}),
                  [(e.name, dict(e.attributes or {})) for e in s.events],
                  [dict(link.attributes or {}) for link in s.links], s.status.description)
                 for s in exporter.get_finished_spans()])


def _web_stand_ins(root, monkeypatch):
    """The stand-in web server and AI library, as the only two integrations in the registry."""
    _write_packages(root, {"fakeweblib": FAKE_WEB_LIBRARY, "fakewebinstr": FAKE_WEB_INSTRUMENTOR})
    web = Integration("fakeweb", ("fakeweblib",), "opentelemetry-instrumentation-fakeweb", "fakewebinstr",
                      "FakeWebInstrumentor", category="web", scopes=(WEB_SCOPE,))
    fake = Integration("fake", ("fakeailib",), "traceAI-fake", "traceai_fakeailib", "FakeInstrumentor")
    monkeypatch.setattr(_registry, "ALL", (web, fake))


def _application_provider():
    """A provider the application configured, with its own exporter, set as the global provider."""
    app_exporter = InMemorySpanExporter()
    app_provider = TracerProvider()
    app_provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    trace_api.set_tracer_provider(app_provider)
    return app_provider, app_exporter


def test_future_agi_route_carries_only_ai_spans_on_an_application_provider(fresh_state):
    from fi_instrumentation import TraceConfig
    from fi_instrumentation.instrumentation.config import REDACTED_VALUE

    app_exporter, fi_exporter = InMemorySpanExporter(), InMemorySpanExporter()
    app_provider = TracerProvider()
    app_provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    trace_api.set_tracer_provider(app_provider)
    _manager.init(span_exporter=fi_exporter, batch=False, config=TraceConfig(hide_inputs=True))
    _credential_bearing_span(app_provider.get_tracer("checkout.http"))
    # A traceAI span that did not mask its own content is masked on the Future AGI copy.
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("raw", attributes={"input.value": "a prompt"}):
        pass
    import fakeailib

    fakeailib.complete("ping")
    # The application's own exporter still gets every span, unchanged.
    assert [s.name for s in app_exporter.get_finished_spans()] == ["GET /v1/orders", "raw", "chat fake"]
    assert app_exporter.get_finished_spans()[1].attributes["input.value"] == "a prompt"
    assert [s.name for s in fi_exporter.get_finished_spans()] == ["raw", "chat fake"]
    assert fi_exporter.get_finished_spans()[0].attributes["input.value"] == REDACTED_VALUE
    assert "PLACEHOLDER" not in _future_agi_text(fi_exporter)


def test_future_agi_route_carries_only_ai_spans_on_the_agent_provider(fresh_state):
    from fi_instrumentation import TraceConfig
    from fi_instrumentation.instrumentation.config import REDACTED_VALUE

    fi_exporter, app_exporter = InMemorySpanExporter(), InMemorySpanExporter()
    provider = _manager.init(span_exporter=fi_exporter, batch=False, config=TraceConfig(hide_inputs=True))
    assert provider is trace_api.get_tracer_provider()
    # A processor the application adds to the agent's provider, for its own backend.
    provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    _credential_bearing_span(trace_api.get_tracer("checkout.http"))
    with trace_api.get_tracer(AI_SCOPE).start_as_current_span("raw", attributes={"input.value": "a prompt"}):
        pass
    assert [s.name for s in app_exporter.get_finished_spans()] == ["GET /v1/orders", "raw"]
    assert app_exporter.get_finished_spans()[1].attributes["input.value"] == "a prompt"
    assert [s.name for s in fi_exporter.get_finished_spans()] == ["raw"]
    assert fi_exporter.get_finished_spans()[0].attributes["input.value"] == REDACTED_VALUE
    assert "PLACEHOLDER" not in _future_agi_text(fi_exporter)


def test_future_agi_route_keeps_only_request_roots_that_led_to_an_ai_call(fresh_state, monkeypatch):
    _web_stand_ins(fresh_state, monkeypatch)
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False)
    statuses = {s.name: s.status for s in _manager.report()}
    assert statuses == {"fakeweb": _manager.INSTRUMENTED, "fake": _manager.INSTRUMENTED}
    import fakeweblib

    # One route calls the AI library, one does not (a health check). The AI route's request
    # carries a credential in its query string and in a header.
    assert fakeweblib.handle("/chat?token=sk-test-PLACEHOLDER",
                             headers={"authorization": "Bearer sk-test-PLACEHOLDER"}) == "pong"
    assert fakeweblib.handle("/health") == "ok"
    # A request root from an instrumentation the agent did not enable stays with the application too.
    with app_provider.get_tracer("checkout.server").start_as_current_span(
            "POST /login", kind=trace_api.SpanKind.SERVER, attributes={"http.target": "/login?token=fi-secret-PLACEHOLDER"}):
        fakeailib = sys.modules["fakeailib"]
        fakeailib.complete("ping")
    app_spans = app_exporter.get_finished_spans()
    assert sorted(s.name for s in app_spans) == [
        "GET /chat", "GET /health", "POST /login", "chat fake", "chat fake", "http send", "http send"]
    # The application's own exporter keeps the request as it was.
    (app_root,) = [s for s in app_spans if s.name == "GET /chat"]
    assert app_root.attributes["http.target"] == "/chat?token=sk-test-PLACEHOLDER"
    # Only the AI route's request root and its AI child reach Future AGI, plus the other AI call.
    fi_spans = fi_exporter.get_finished_spans()
    assert [s.name for s in fi_spans] == ["chat fake", "GET /chat", "chat fake"]
    # Exactly what Future AGI receives for that request: its path, without the query string or headers.
    assert dict(fi_spans[1].attributes) == {"http.target": "/chat", "url.full": "http://shop.example.com/chat"}
    assert fi_spans[1].kind == trace_api.SpanKind.SERVER
    assert fi_spans[0].context.trace_id == fi_spans[1].context.trace_id
    assert "PLACEHOLDER" not in _future_agi_text(fi_exporter)


def test_a_registered_future_agi_provider_gets_the_same_route(fresh_state, monkeypatch):
    from fi_instrumentation import TraceConfig, register
    from fi_instrumentation.instrumentation.config import REDACTED_VALUE

    _web_stand_ins(fresh_state, monkeypatch)
    exporter = FutureAGIExporter()
    registered = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                          set_global_tracer_provider=True)
    assert _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                         config=TraceConfig(hide_inputs=True), lazy=False) is registered
    assert {s.name: s.status for s in _manager.report()} == {
        "fakeweb": _manager.INSTRUMENTED, "fake": _manager.INSTRUMENTED}
    # The route takes the place of the application's Future AGI export processor, in front of it.
    assert len(registered._active_span_processor._span_processors) == 1
    import fakeweblib

    assert fakeweblib.handle("/chat") == "pong"
    assert fakeweblib.handle("/health") == "ok"
    _credential_bearing_span(registered.get_tracer("checkout.http"))
    with registered.get_tracer(AI_SCOPE).start_as_current_span("raw", attributes={"input.value": "a prompt"}):
        pass
    # /health, the internal web span and the application's HTTP client span are not exported.
    assert [s.name for s in exporter.get_finished_spans()] == ["chat fake", "GET /chat", "raw"]
    assert exporter.get_finished_spans()[2].attributes["input.value"] == REDACTED_VALUE
    assert "PLACEHOLDER" not in _future_agi_text(exporter)


def test_agent_shutdown_leaves_a_registered_provider_exporting(fresh_state):
    from fi_instrumentation import register

    exporter = FutureAGIExporter()
    registered = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                          set_global_tracer_provider=True)
    _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER")
    _manager.shutdown()
    # The provider and its exporter belong to the application: they keep working.
    with registered.get_tracer(AI_SCOPE).start_as_current_span("after"):
        pass
    assert [s.name for s in exporter.get_finished_spans()] == ["after"]


def _replaced_export_processor(exporter):
    from fi_instrumentation import TracerProvider as FiTracerProvider

    provider = FiTracerProvider(verbose=False)
    # The application replaced the provider's Future AGI processor with one of its own, around a
    # Future AGI exporter.
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace_api.set_tracer_provider(provider)
    return provider, {}


def _agent_exporter_too(exporter):
    from fi_instrumentation import register

    provider = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                        set_global_tracer_provider=True)
    # The agent is given an exporter of its own, so the provider's export stays as the app set it up.
    return provider, {"span_exporter": InMemorySpanExporter(), "batch": False}


@pytest.mark.parametrize("setup", [_replaced_export_processor, _agent_exporter_too])
def test_web_servers_stay_off_on_a_registered_provider_without_a_route(fresh_state, monkeypatch, caplog, setup):
    _web_stand_ins(fresh_state, monkeypatch)
    exporter = FutureAGIExporter()
    provider, options = setup(exporter)
    with caplog.at_level(logging.WARNING):
        assert _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                             lazy=False, **options) is provider
    report = {s.name: s for s in _manager.report()}
    assert report["fakeweb"].status == _manager.DISABLED
    assert "Future AGI" in report["fakeweb"].detail
    assert report["fake"].status == _manager.INSTRUMENTED
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1, warnings
    assert "web server" in warnings[0]
    import fakeweblib

    # No request spans are made, so none can reach the application's Future AGI export unfiltered.
    assert fakeweblib.handle("/chat") == "pong"
    assert [s.name for s in exporter.get_finished_spans()] == ["chat fake"]


@pytest.mark.parametrize("routable", [True, False])
def test_auto_instrument_on_a_registered_provider_filters_it_as_init_does(fresh_state, monkeypatch, caplog, routable):
    from fi_instrumentation import register

    _web_stand_ins(fresh_state, monkeypatch)
    exporter = FutureAGIExporter()
    if routable:
        register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                 set_global_tracer_provider=True)
    else:
        _replaced_export_processor(exporter)
    # Called on its own, without init(): it traces with the global provider.
    with caplog.at_level(logging.WARNING):
        statuses = _manager.auto_instrument(lazy=False)
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    import fakeweblib

    assert fakeweblib.handle("/chat") == "pong"
    assert fakeweblib.handle("/health") == "ok"
    names = [s.name for s in exporter.get_finished_spans()]
    if routable:
        assert statuses == {"fakeweb": _manager.INSTRUMENTED, "fake": _manager.INSTRUMENTED}
        assert not [w for w in warnings if "web server" in w]
        # /health and the internal web spans are not exported; the AI request's root is.
        assert names == ["chat fake", "GET /chat"]
    else:
        assert statuses == {"fakeweb": _manager.DISABLED, "fake": _manager.INSTRUMENTED}
        assert len(warnings) == 1, warnings
        assert "web server" in warnings[0]
        assert names == ["chat fake"]


def test_a_registered_provider_exporting_elsewhere_keeps_its_exporter(fresh_state, monkeypatch):
    import io

    from opentelemetry.sdk.trace.export import ConsoleSpanExporter

    from fi_instrumentation import register

    _web_stand_ins(fresh_state, monkeypatch)
    printed = io.StringIO()
    # The application sends its register() provider's spans to the console, not to Future AGI.
    registered = register(project_name="mine", span_exporter=ConsoleSpanExporter(out=printed), batch=False,
                          verbose=False, set_global_tracer_provider=True)
    (app_processor,) = registered._active_span_processor._span_processors
    with MockServer() as server:
        assert _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER",
                             base_url=server.url, lazy=False) is registered
        # That processor stays first and as it was; the agent's Future AGI route is added next to it.
        processors = registered._active_span_processor._span_processors
        assert len(processors) == 2
        assert processors[0] is app_processor
        assert {s.name: s.status for s in _manager.report()} == {
            "fakeweb": _manager.INSTRUMENTED, "fake": _manager.INSTRUMENTED}
        import fakeweblib

        assert fakeweblib.handle("/chat") == "pong"
        assert fakeweblib.handle("/health") == "ok"
        assert registered.force_flush()
        exported = decode_spans(server.collected)
    # The console still prints every span, unfiltered.
    for name in ("GET /chat", "GET /health", "http send", "chat fake"):
        assert f'"{name}"' in printed.getvalue()
    # Future AGI receives the AI span and its request root only.
    assert sorted(s["name"] for s in exported) == ["GET /chat", "chat fake"]


def test_other_processors_on_a_registered_provider_still_see_every_span(fresh_state, monkeypatch):
    from fi_instrumentation import register

    _web_stand_ins(fresh_state, monkeypatch)
    exporter, app_exporter = FutureAGIExporter(), InMemorySpanExporter()
    registered = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                          set_global_tracer_provider=True)
    # A processor the application added for its own backend.
    registered.add_span_processor(SimpleSpanProcessor(app_exporter))
    _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER", lazy=False)
    import fakeweblib

    fakeweblib.handle("/chat?token=sk-test-PLACEHOLDER")
    fakeweblib.handle("/health")
    _credential_bearing_span(registered.get_tracer("checkout.http"))
    app_spans = app_exporter.get_finished_spans()
    assert sorted(s.name for s in app_spans) == [
        "GET /chat", "GET /health", "GET /v1/orders", "chat fake", "http send", "http send"]
    # It gets the original spans, unchanged.
    (app_root,) = [s for s in app_spans if s.name == "GET /chat"]
    assert app_root.attributes["http.target"] == "/chat?token=sk-test-PLACEHOLDER"
    assert [s.name for s in exporter.get_finished_spans()] == ["chat fake", "GET /chat"]


def test_ai_spans_still_open_when_a_registered_provider_shuts_down_are_exported(fresh_state):
    from fi_instrumentation import register

    exporter = FutureAGIExporter()
    registered = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                          set_global_tracer_provider=True)
    _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER")
    # A long agent span and a span of the application's own, both still open at exit.
    registered.get_tracer(AI_SCOPE).start_span("long agent")
    request = registered.get_tracer("checkout.http").start_span("GET /orders")
    registered.shutdown()
    # The provider's Future AGI export ends the open AI span and exports it, marked as leaked.
    (span,) = exporter.get_finished_spans()
    assert span.name == "long agent"
    assert span.attributes["gen_ai.span.leaked"] is True
    # The application's own span is not ended for it.
    assert request.is_recording()
    request.end()


@pytest.mark.parametrize("setup", ["package exporter", "plain exporter", "agent"])
def test_a_manual_integration_on_a_registered_provider_keeps_its_library_spans(fresh_state, monkeypatch, setup):
    from fi_instrumentation import register

    # An integration whose package converts its library's spans in an exporter wrapper: the app passes
    # that exporter to register() and then calls init(), as the integration's setup line says.
    _write_packages(fresh_state, {"wrappedlib": "", "traceai_wrapped": FAKE_WRAPPER})
    wrapped = Integration("wrapped", ("wrappedlib",), "traceai-wrapped", "traceai_wrapped", kind=_registry.MANUAL,
                          category="framework", note="pass WrappedSpanExporter to register()",
                          scopes=("wrappedlib.telemetry",))
    monkeypatch.setattr(_registry, "ALL", (wrapped,))
    exporter = FutureAGIExporter()
    if setup == "agent":
        # Started by the agent, the integration is not set up, so its raw library spans stay out.
        provider = _manager.init(span_exporter=exporter, batch=False)
    else:
        from traceai_wrapped import WrappedSpanExporter

        # Without the package's exporter, nothing converts the library's raw spans, so they stay out.
        chosen = WrappedSpanExporter(exporter) if setup == "package exporter" else exporter
        provider = register(project_name="mine", span_exporter=chosen, batch=False, verbose=False,
                            set_global_tracer_provider=True)
        _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER")
    assert {s.name: s.status for s in _manager.report()} == {"wrapped": _manager.STATUS_MANUAL}
    with provider.get_tracer("wrappedlib.telemetry").start_as_current_span("invoke_agent"):
        pass
    with provider.get_tracer("checkout.http").start_as_current_span("GET /orders"):
        pass
    assert [s.name for s in exporter.get_finished_spans()] == (
        ["invoke_agent"] if setup == "package exporter" else [])


def test_the_wrapper_based_integration_names_its_library_scope():
    # Its library's own spans carry the content; its exporter wrapper converts them.
    assert _registry.find("strands").scopes == ("strands.telemetry.tracer",)


@pytest.mark.parametrize("app_provider", [False, True])
def test_spans_marked_with_an_ai_span_kind_reach_future_agi(fresh_state, app_provider):
    from fi_instrumentation import FITracer, TraceConfig
    from fi_instrumentation.fi_types import FiSpanKindValues
    from fi_instrumentation.instrumentation.config import REDACTED_VALUE

    fi_exporter = InMemorySpanExporter()
    config = TraceConfig(hide_inputs=True)
    if app_provider:
        provider, _ = _application_provider()
        _manager.init(span_exporter=fi_exporter, batch=False, config=config)
    else:
        provider = _manager.init(span_exporter=fi_exporter, batch=False, config=config)
    # The manual pattern from the core docs, under the application's own module scope.
    tracer = FITracer(provider.get_tracer(__name__))
    import fakeailib

    with tracer.start_as_current_span("support agent", fi_span_kind=FiSpanKindValues.AGENT) as agent:
        agent.set_attribute("input.value", "a prompt")
        fakeailib.complete("ping")
    # A span from another library that carries the Future AGI span kind attribute.
    with provider.get_tracer("checkout.workflow").start_as_current_span("plan", attributes={"fi.span.kind": "CHAIN"}):
        pass
    with provider.get_tracer("checkout.http").start_as_current_span("GET /orders"):
        pass
    spans = fi_exporter.get_finished_spans()
    assert [s.name for s in spans] == ["chat fake", "support agent", "plan"]
    # The traceAI child arrives with its parent, and the parent is masked like every other span.
    assert spans[0].parent.span_id == spans[1].context.span_id
    assert spans[1].attributes["input.value"] == REDACTED_VALUE


def test_a_span_marked_with_an_ai_span_kind_lets_its_request_root_through(fresh_state, monkeypatch):
    from fi_instrumentation import FITracer
    from fi_instrumentation.fi_types import FiSpanKindValues

    _web_stand_ins(fresh_state, monkeypatch)
    app_provider, _ = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False)
    web = app_provider.get_tracer(WEB_SCOPE)
    # The only AI span in the request is the application's own, under its own module scope.
    agent = FITracer(app_provider.get_tracer("checkout.agent"))
    with web.start_as_current_span("POST /support", kind=trace_api.SpanKind.SERVER):
        with agent.start_as_current_span("support agent", fi_span_kind=FiSpanKindValues.AGENT):
            pass
    with web.start_as_current_span("GET /health", kind=trace_api.SpanKind.SERVER):
        with app_provider.get_tracer("checkout.agent").start_as_current_span("check"):
            pass
    assert [s.name for s in fi_exporter.get_finished_spans()] == ["support agent", "POST /support"]


def test_future_agi_copy_masks_events_links_and_error_details(fresh_state, monkeypatch):
    from fi_instrumentation import TraceConfig
    from fi_instrumentation.instrumentation.config import REDACTED_VALUE

    _web_stand_ins(fresh_state, monkeypatch)
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False,
                  config=TraceConfig(hide_inputs=True, hide_error_details=True))
    web, ai = app_provider.get_tracer(WEB_SCOPE), app_provider.get_tracer(AI_SCOPE)
    # A request that makes an AI call and then fails.
    with pytest.raises(ValueError):
        with web.start_as_current_span("POST /chat", kind=trace_api.SpanKind.SERVER) as root:
            root.add_event("request received", {"input.value": "a prompt"})
            link = trace_api.Link(root.get_span_context(), {"input.value": "a linked prompt"})
            with ai.start_as_current_span("raw call", links=[link]):
                pass
            raise ValueError("the model refused: a prompt")
    # The application's exporter keeps the error details and the content.
    app_root = app_exporter.get_finished_spans()[-1]
    assert [e.name for e in app_root.events] == ["request received", "exception"]
    assert "a prompt" in app_root.status.description
    call, root = fi_exporter.get_finished_spans()
    assert (call.name, root.name) == ("raw call", "POST /chat")
    assert call.links[0].attributes["input.value"] == REDACTED_VALUE
    # No exception event and no error description reach Future AGI; the status stays ERROR.
    assert [(e.name, dict(e.attributes)) for e in root.events] == [("request received", {"input.value": REDACTED_VALUE})]
    assert root.status.status_code == trace_api.StatusCode.ERROR
    assert root.status.description is None
    assert "a prompt" not in _future_agi_text(fi_exporter)
    assert "a linked prompt" not in _future_agi_text(fi_exporter)


def test_a_kept_error_description_is_redacted_for_future_agi(fresh_state):
    from fi_instrumentation import TraceConfig

    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False,
                  config=TraceConfig(pii_redaction=True, hide_error_details=False))
    with pytest.raises(ValueError):
        with app_provider.get_tracer(AI_SCOPE).start_as_current_span("call"):
            raise ValueError("refused for jane.doe@example.com")
    assert "jane.doe@example.com" in app_exporter.get_finished_spans()[0].status.description
    (span,) = fi_exporter.get_finished_spans()
    # Error details are kept, with the same PII redaction as attribute values.
    assert span.status.status_code == trace_api.StatusCode.ERROR
    assert "refused for" in span.status.description
    assert "<EMAIL_ADDRESS>" in span.status.description
    assert "jane.doe@example.com" not in span.status.description


def test_request_roots_of_a_web_server_the_app_instrumented_reach_future_agi(fresh_state, monkeypatch):
    _web_stand_ins(fresh_state, monkeypatch)
    app_provider, _ = _application_provider()
    import fakewebinstr

    # The application instrumented its web server itself, before the agent started.
    fakewebinstr.FakeWebInstrumentor().instrument(tracer_provider=app_provider)
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False)
    report = {s.name: s for s in _manager.report()}
    assert (report["fakeweb"].status, report["fakeweb"].detail) == (_manager.INSTRUMENTED, "already instrumented")
    import fakeweblib

    fakeweblib.handle("/chat")
    fakeweblib.handle("/health")
    # The request-root rule is the same: only the request that made an AI call.
    assert [s.name for s in fi_exporter.get_finished_spans()] == ["chat fake", "GET /chat"]


def test_a_request_root_may_have_a_remote_parent(fresh_state, monkeypatch):
    _web_stand_ins(fresh_state, monkeypatch)
    app_provider, _ = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False)
    web, ai = app_provider.get_tracer(WEB_SCOPE), app_provider.get_tracer(AI_SCOPE)
    # The caller sent its trace context, so the request root's parent is a remote span.
    remote = trace_api.SpanContext(trace_id=0x5E5E, span_id=0x1E1E, is_remote=True,
                                   trace_flags=trace_api.TraceFlags(trace_api.TraceFlags.SAMPLED))
    with web.start_as_current_span("GET /chat", context=trace_api.set_span_in_context(trace_api.NonRecordingSpan(remote)),
                                   kind=trace_api.SpanKind.SERVER):
        # A server span under a local parent is not a request root.
        with web.start_as_current_span("GET /nested", kind=trace_api.SpanKind.SERVER):
            with ai.start_as_current_span("call"):
                pass
    assert [s.name for s in fi_exporter.get_finished_spans()] == ["call", "GET /chat"]


def test_ai_traces_waiting_for_their_request_root_are_bounded(fresh_state, monkeypatch):
    _web_stand_ins(fresh_state, monkeypatch)
    monkeypatch.setattr(_manager, "_AI_TRACES_LIMIT", 1)
    app_provider, _ = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False)
    web, ai = app_provider.get_tracer(WEB_SCOPE), app_provider.get_tracer(AI_SCOPE)
    first = web.start_span("GET /first", kind=trace_api.SpanKind.SERVER)
    second = web.start_span("GET /second", kind=trace_api.SpanKind.SERVER)
    ai.start_span("first call", context=trace_api.set_span_in_context(first)).end()
    # The second trace's AI span pushes the first trace out of the bounded set.
    ai.start_span("second call", context=trace_api.set_span_in_context(second)).end()
    first.end()
    second.end()
    assert [s.name for s in fi_exporter.get_finished_spans()] == ["first call", "second call", "GET /second"]


def test_a_span_that_cannot_be_prepared_is_dropped_with_one_warning(fresh_state, caplog):
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)

    def broken(attributes):
        raise RuntimeError("mapping failed")

    _manager._state.overlays[app_provider].mappers.append(broken)
    with caplog.at_level(logging.WARNING):
        for name in ("one", "two"):
            with app_provider.get_tracer(AI_SCOPE).start_as_current_span(name):
                pass
    # span.end() never fails in the application, and its own exporter still gets every span.
    assert [s.name for s in app_exporter.get_finished_spans()] == ["one", "two"]
    assert not fi_exporter.get_finished_spans()
    assert caplog.text.count("could not be prepared for Future AGI") == 1


@pytest.mark.parametrize("batch", [False, True])
def test_the_route_shows_its_exporter_to_duplicate_checks(fresh_state, batch):
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=batch)
    # How integrations look for an exporter that already sends to the same place.
    found = []
    for processor in provider._active_span_processor._span_processors:
        candidate = getattr(processor, "span_exporter", None)
        if candidate is None:
            candidate = getattr(getattr(processor, "_batch_processor", None), "_exporter", None)
        found.append(candidate)
    assert found == [exporter]


def test_voice_route_rechecks_recordings_with_the_agent_config(fresh_state, monkeypatch):
    from fi_instrumentation import TraceConfig

    _write_packages(fresh_state, FAKE_LIVEKIT)
    voice = Integration("livekit", ("fakeailib",), "traceAI-livekit", "traceai_livekit", "livekit",
                        kind=_registry.SETUP, category="voice")
    monkeypatch.setattr(_registry, "ALL", (voice,))
    app_exporter, fi_exporter = InMemorySpanExporter(), InMemorySpanExporter()
    app_provider = TracerProvider()
    app_provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    trace_api.set_tracer_provider(app_provider)
    config = TraceConfig(hide_inputs=True)
    _manager.init(span_exporter=fi_exporter, batch=False, lazy=False, config=config)
    assert {s.name: s.status for s in _manager.report()}["livekit"] == _manager.INSTRUMENTED
    with app_provider.get_tracer("traceai_livekit.recording").start_as_current_span(
            "livekit.recording.snapshot", attributes={"lk.recording.operation": "snapshot"}):
        pass
    import traceai_livekit

    # The package's export step ran on the Future AGI copy, with the agent's TraceConfig among its policies.
    assert any(config in policies for policies in traceai_livekit.SEEN)
    (span,) = fi_exporter.get_finished_spans()
    assert span.attributes["mapped"] is True
    assert "mapped" not in app_exporter.get_finished_spans()[0].attributes


@pytest.mark.parametrize("takes_settings", [True, False])
def test_voice_route_gives_its_settings_to_the_package_exporter(fresh_state, takes_settings):
    from fi_instrumentation import TraceConfig

    packages = dict(FAKE_LIVEKIT)
    if takes_settings:
        packages["traceai_livekit"] = packages["traceai_livekit"].replace(
            "class BaseMappedSpanExporter:\n",
            "class BaseMappedSpanExporter:\n"
            "    def __init__(self, config=None):\n"
            "        SEEN.append(config)\n\n",
        )
    _write_packages(fresh_state, packages)
    import traceai_livekit

    config = TraceConfig(hide_inputs=True)
    # An older package release takes no settings and is still mapped.
    assert _registry._livekit_route_mapper(traceai_livekit, config) is not None
    assert traceai_livekit.SEEN == ([(TraceConfig(), config)] if takes_settings else [])


def test_voice_route_asks_the_package_how_its_settings_apply(fresh_state, monkeypatch):
    from fi_instrumentation import TraceConfig

    _write_packages(fresh_state, {**FAKE_LIVEKIT, "traceai_livekit/_content_policy": '''
class _Kept:
    def __init__(self, config):
        self._config = config

    def __getattr__(self, name):
        return getattr(self._config, name)

    def mask(self, key, value):
        return value


def settings_by_span(config):
    kept = _Kept(config)
    return lambda span: kept if span.instrumentation_scope.name == "livekit-agents" else config
'''})
    voice = Integration("livekit", ("fakeailib",), "traceAI-livekit", "traceai_livekit", "livekit",
                        kind=_registry.SETUP, category="voice")
    monkeypatch.setattr(_registry, "ALL", (voice,))
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    trace_api.set_tracer_provider(provider)
    _manager.init(span_exporter=exporter, batch=False, lazy=False, config=TraceConfig(pii_redaction=True))
    timed = '{"timestamp": 1735689600.6648784}'
    for scope in ("livekit-agents", "traceai_other"):
        provider.get_tracer(scope).start_span("s", attributes={
            "gen_ai.span.kind": "LLM", "lk.llm_metrics": timed}).end()
    livekit, other = exporter.get_finished_spans()
    assert livekit.attributes["lk.llm_metrics"] == timed
    assert "<PHONE_NUMBER>" in other.attributes["lk.llm_metrics"]


def test_flush_and_shutdown_honor_deadlines(fresh_state, monkeypatch):
    import threading
    import time

    release = threading.Event()

    class StuckProvider:
        def force_flush(self, timeout_millis):
            release.wait(2)
            return True

        def shutdown(self):
            release.wait(2)

    monkeypatch.setattr(_manager, "_lifecycle_lock", threading.Lock())
    _manager._state.provider = StuckProvider()
    _manager._state.owned_provider = True
    start = time.monotonic()
    try:
        assert _manager.flush(20) is False
        # A timed-out operation must not spawn more blocked workers.
        assert _manager.flush(20) is False
        _manager.shutdown(timeout_millis=20)
        assert time.monotonic() - start < 0.5
    finally:
        release.set()


def test_exit_flush_runs_inline_when_python_refuses_new_threads(fresh_state, monkeypatch):
    # Python 3.12+ raises this from Thread.start() inside atexit handlers.
    import threading

    def refuse(self):
        raise RuntimeError("can't create new thread at interpreter shutdown")

    calls = []
    lock = threading.Lock()
    monkeypatch.setattr(threading.Thread, "start", refuse)
    assert _manager._bounded_call(lambda: calls.append("flushed"), 100, lock) is True
    assert calls == ["flushed"]
    assert not lock.locked()


def test_sigterm_reentrant_flush_is_bounded_and_chains(fresh_state, monkeypatch):
    import threading
    import time

    called, entered = [], threading.Event()
    export_lock = threading.Lock()

    class Provider:
        def force_flush(self, timeout_millis):
            entered.set()
            with export_lock:
                return True

    monkeypatch.setattr(_manager, "_lifecycle_lock", threading.Lock())
    signal.signal(signal.SIGTERM, lambda *args: called.append(True))
    _manager._state.provider = provider = Provider()
    _manager._flush_on_sigterm(provider, timeout_millis=20)
    with export_lock:
        start = time.monotonic()
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        assert time.monotonic() - start < 0.5
        assert entered.is_set()
        assert called == [True]


def test_auto_instrument_cannot_disable_enabled_library(fresh_state, monkeypatch):
    import traceai_fakeailib

    calls = []
    instrumentor = traceai_fakeailib.FakeInstrumentor()
    monkeypatch.setattr(instrumentor, "uninstrument", lambda: calls.append("disabled"))
    _manager.auto_instrument(tracer_provider=TracerProvider(), lazy=False)
    statuses = _manager.auto_instrument(disabled_instrumentations=["fake"])
    assert calls == []
    assert statuses["fake"] == _manager.INSTRUMENTED
    _manager.shutdown()
    assert calls == ["disabled"]


def test_agent_shutdown_leaves_application_span_open(fresh_state):
    application = TracerProvider()
    trace_api.set_tracer_provider(application)
    _manager.init(span_exporter=InMemorySpanExporter(), batch=False)
    active = application.get_tracer("app").start_span("still working")
    _manager.shutdown()
    assert active.is_recording()
    active.end()


def test_shutdown_flushes_and_closes_processors_added_to_the_agent_provider(fresh_state):
    calls = []

    class SecondBackend(SpanProcessor):
        def on_end(self, span):
            calls.append(span.name)

        def force_flush(self, timeout_millis=30000):
            calls.append("flush")
            return True

        def shutdown(self):
            calls.append("shutdown")

    provider = _manager.init(span_exporter=InMemorySpanExporter(), batch=False)
    provider.add_span_processor(SecondBackend())
    with provider.get_tracer("app").start_as_current_span("one"):
        pass
    _manager.shutdown()
    assert calls == ["one", "flush", "shutdown"]


def test_libraries_and_packages_that_arrive_after_startup_are_enabled(fresh_state, monkeypatch, tmp_path_factory):
    late = Integration("late", ("latelib",), "traceAI-late", "traceai_latelib", "FakeInstrumentor")
    partial = Integration("partial", ("partiallib",), "traceAI-partial", "traceai_partiallib", "FakeInstrumentor")
    monkeypatch.setattr(_registry, "ALL", (late, partial))
    # At startup one library is missing entirely, the other has no traceAI package yet.
    _write_packages(fresh_state, {"partiallib": FAKE_LIBRARY})
    statuses = _manager.auto_instrument(tracer_provider=TracerProvider())
    assert statuses == {"late": _manager.NOT_INSTALLED, "partial": _manager.MISSING_INSTRUMENTOR}
    # Their path entries arrive later, as from a later-sorting .pth file or a sys.path change.
    later = tmp_path_factory.mktemp("later")
    _write_packages(later, {
        "latelib": FAKE_LIBRARY,
        "traceai_latelib": _instrumentor("latelib", fail=False),
        "traceai_partiallib": _instrumentor("partiallib", fail=False),
    })
    monkeypatch.syspath_prepend(str(later))
    import latelib
    import partiallib
    import traceai_latelib
    import traceai_partiallib

    assert {s.name: s.status for s in _manager.report()} == {"late": _manager.INSTRUMENTED,
                                                            "partial": _manager.INSTRUMENTED}
    assert latelib.complete("ping") == partiallib.complete("ping") == "pong"
    assert traceai_latelib.CALLS and traceai_partiallib.CALLS


def test_auto_instrument_cannot_rebind_enabled_instrumentor(fresh_state):
    import traceai_fakeailib

    first, second = TracerProvider(), TracerProvider()
    _manager.auto_instrument(tracer_provider=first, lazy=False)
    _manager.auto_instrument(tracer_provider=second, lazy=False)
    assert traceai_fakeailib.CALLS[-1]["tracer_provider"] is first


# A provider key shape: "sk-" and at least 20 more letters, digits, "-" or "_". Obviously fake.
_PROVIDER_KEY = "sk-test-PLACEHOLDER-PLACEHOLDER"


def test_a_credential_shaped_value_in_a_prompt_is_redacted_only_for_future_agi(fresh_state):
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    prompt = f"use {_PROVIDER_KEY} for the call"
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("call", attributes={"input.value": prompt}):
        pass
    # The application's own exporter gets the span as the code recorded it.
    assert app_exporter.get_finished_spans()[0].attributes["input.value"] == prompt
    (span,) = fi_exporter.get_finished_spans()
    assert span.attributes["input.value"] == "use <redacted> for the call"


# Made-up keys, in parts so that no scanner takes them for real ones.
_AWS_KEY = "AKIA" + "Q7RT2MNB4KLP8XYZ"
_GOOGLE_KEY = "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"
_GITHUB_KEY = "ghp_" + "z5UOJTp4FFTQQ2Bc3YzCi3zAIJfUZ0khwT02"
_DASHED_KEY = "sk-" + "proj-Jk8bcHqWq9cNMOEbBGIf-cZ3kcTO6DcuxBzAGz2iU"
_SIGNED = "5f1c0a9be27d4c6688aa0f3b1e7d92c4"
_COMPOUND = _AWS_KEY + ":wJalrXUtnFEMIbPxRfiCY99"
# (text, a part of it that must not leave, the text that leaves)
_KEYS_IN_TEXTS = [
    (f"get https://b.s3.example/r.pdf?X-Amz-Credential={_AWS_KEY}%2F2026&X-Amz-Expires=9&X-Amz-Signature={_SIGNED}", _SIGNED,
     "get https://b.s3.example/r.pdf?X-Amz-Credential=<redacted>&X-Amz-Expires=9&X-Amz-Signature=<redacted>"),
    (f"https://b.s3.example/a.pdf?AWSAccessKeyId={_AWS_KEY}&Expires=17&Signature={_SIGNED}", _SIGNED,
     "https://b.s3.example/a.pdf?AWSAccessKeyId=<redacted>&Expires=17&Signature=<redacted>"),
    (f"https://g.example/v1?key={_GOOGLE_KEY}&token={_SIGNED}&alt=sse", _SIGNED, "https://g.example/v1?key=<redacted>&token=<redacted>&alt=sse"),
    (f"https://bob:{_GITHUB_KEY}@h.example/x?token={_SIGNED}", _SIGNED, "https://<redacted>@h.example/x?token=<redacted>"),
    (f"密钥: {_DASHED_KEY}登录", "cZ3kcTO6", "密钥: <redacted>登录"),
    (f"upload with {_COMPOUND} failed", "wJalrXUt", "upload with <redacted> failed"),
    # A key that only the secret redaction knows still leaves as its marker.
    (f"push with {_GITHUB_KEY} now", "z5UOJTp4", "push with <API_KEY> now"),
]


@pytest.mark.parametrize("place", ["integration", "attribute", "status", "event", "exception", "own span"])
@pytest.mark.parametrize("text, secret, expected", _KEYS_IN_TEXTS)
def test_texts_with_keys_leave_the_agent_with_every_credential_replaced(fresh_state, monkeypatch, place, text, secret, expected):
    from fi_instrumentation import FITracer, TraceConfig

    monkeypatch.setenv("UPLOAD_SECRET", _COMPOUND)
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    tracer = provider.get_tracer(AI_SCOPE) if place == "own span" else FITracer(provider.get_tracer(AI_SCOPE), config=TraceConfig())
    if place == "integration":
        import fakeailib

        fakeailib.complete(text)
    else:
        with tracer.start_as_current_span("call") as span:
            if place == "status":
                span.set_status(trace_api.Status(trace_api.StatusCode.ERROR, text))
            elif place == "event":
                span.add_event("retry", {"input.value": text})
            elif place == "exception":
                span.record_exception(ValueError(text))
            else:
                span.set_attribute("input.value", text)
    (span,) = exporter.get_finished_spans()
    sent = {"status": lambda: span.status.description, "event": lambda: span.events[0].attributes["input.value"],
            "exception": lambda: span.events[0].attributes["exception.message"]}.get(place, lambda: span.attributes["input.value"])()
    assert sent == expected
    assert secret not in _future_agi_text(exporter)


@pytest.mark.parametrize("text, secret, expected", _KEYS_IN_TEXTS)
def test_texts_with_keys_leave_the_agent_the_same_way_with_pii_redaction(fresh_state, monkeypatch, text, secret, expected):
    monkeypatch.setenv("UPLOAD_SECRET", _COMPOUND)
    monkeypatch.setenv("FI_PII_REDACTION", "true")
    exporter = InMemorySpanExporter()
    _manager.init(span_exporter=exporter, batch=False)
    import fakeailib

    fakeailib.complete(text)
    assert secret not in _future_agi_text(exporter)


# Secrets as an environment holds them: a key and its secret half with quotes or line breaks around them.
_SECRETS_WITH_A_KEY = [
    '{"AccessKeyId":"%s","SecretAccessKey":"wJalrXUtnFEMIbPxRfiCY99"}' % _AWS_KEY,
    f"[default]\naws_access_key_id = {_AWS_KEY}\naws_secret_access_key = wJalrXUtnFEMIbPxRfiCY99\n",
    f'{_GITHUB_KEY}"wJalrXUtnFEMIbPxRfiCY99',
]


@pytest.mark.parametrize("pii", ["false", "true"])
@pytest.mark.parametrize("written_by", ["integration", "own span", "settings"])
@pytest.mark.parametrize("secret", _SECRETS_WITH_A_KEY)
def test_a_known_secret_with_a_key_is_replaced_in_the_json_of_messages(fresh_state, monkeypatch, secret, written_by, pii):
    import json

    from fi_instrumentation import FITracer, TraceConfig

    monkeypatch.setenv("UPLOAD_SECRET", secret)
    monkeypatch.setenv("FI_PII_REDACTION", pii)
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    messages = json.dumps([{"role": "tool", "content": f"env says {secret} for ann"}])
    if written_by == "settings":  # some integrations apply their settings to a text before they write it
        messages = TraceConfig().mask("gen_ai.input.messages", messages)
    tracer = provider.get_tracer(AI_SCOPE)
    if written_by == "integration":
        tracer = FITracer(tracer, config=TraceConfig())
    with tracer.start_as_current_span("call") as span:
        span.set_attribute("gen_ai.input.messages", messages)
        span.set_attribute("input.value", json.dumps({"messages": messages}))
    (span,) = exporter.get_finished_spans()
    assert json.loads(span.attributes["gen_ai.input.messages"]) == [{"role": "tool", "content": "env says <redacted> for ann"}]
    assert "wJalr" not in _future_agi_text(exporter)


def test_a_second_future_agi_export_receives_texts_without_keys(fresh_state, monkeypatch):
    from fi_instrumentation import FITracer, TraceConfig, register
    from fi_instrumentation.otel import SimpleSpanProcessor as FutureAGIProcessor

    monkeypatch.setenv("UPLOAD_SECRET", _COMPOUND)
    first, second = FutureAGIExporter(), InMemorySpanExporter()
    provider = register(project_name="mine", span_exporter=first, batch=False, verbose=False, set_global_tracer_provider=True)
    assert _manager.init(span_exporter=second, batch=False) is provider
    tracer = FITracer(provider.get_tracer(AI_SCOPE), config=TraceConfig())

    def sent(exporter, text):
        with tracer.start_as_current_span("call") as span:
            span.set_attribute("input.value", text)
        return exporter.get_finished_spans()[-1].attributes["input.value"]

    for text, _, expected in _KEYS_IN_TEXTS:
        assert sent(first, text) == sent(second, text) == expected
    # An export that joins later counts from the next span on.
    third = FutureAGIExporter()
    provider.add_span_processor(FutureAGIProcessor(span_exporter=third))
    assert sent(third, f"push with {_GITHUB_KEY} now") == "push with <API_KEY> now"


def test_an_own_exporter_next_to_the_agent_receives_texts_as_recorded(fresh_state):
    from fi_instrumentation import FITracer, TraceConfig

    own_provider, own_exporter = _application_provider()
    exporter = InMemorySpanExporter()
    _manager.init(span_exporter=exporter, batch=False)
    with FITracer(own_provider.get_tracer(AI_SCOPE), config=TraceConfig()).start_as_current_span("call") as span:
        span.set_attribute("input.value", f"push with {_GITHUB_KEY} now")
    assert own_exporter.get_finished_spans()[0].attributes["input.value"] == f"push with {_GITHUB_KEY} now"
    assert exporter.get_finished_spans()[0].attributes["input.value"] == "push with <API_KEY> now"


def test_a_tracer_replaces_keys_itself_when_the_agent_does_not(fresh_state):
    from fi_instrumentation import FITracer, TraceConfig

    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, config=TraceConfig(secret_redaction=False))
    with FITracer(provider.get_tracer(AI_SCOPE), config=TraceConfig()).start_as_current_span("call") as span:
        span.set_attribute("input.value", f"push with {_GITHUB_KEY} now")
    assert exporter.get_finished_spans()[0].attributes["input.value"] == "push with <API_KEY> now"


@pytest.mark.parametrize("place", ["attribute", "json", "list", "status", "event"])
@pytest.mark.parametrize("text, expected", [
    ("POST http://10.0.0.4:3000/clone?repo=http://git:hunterRED2024@gitlab/shop.git 500",
     "POST http://<IP_ADDRESS>:3000/clone?repo=http://<redacted>@gitlab/shop.git 500"),
    ("https://ci.example/clone?by=ann@corp.example&token=q8W2e4R6t1Y3&repo=http://git:hunterRED2024@localhost:8080/x",
     "https://ci.example/clone?by=<EMAIL_ADDRESS>&token=<redacted>&repo=http://<redacted>@localhost:8080/x"),
    ("https://ci.example/hosts/10.0.0.7/clone#repo=http://git:hunterRED2024@10.0.0.9/x",
     "https://ci.example/hosts/<IP_ADDRESS>/clone#repo=http://<redacted>@<IP_ADDRESS>/x"),
    ("GET http://10.0.0.5/x?auth=Basic dXNlcjpwYXNzd29yZDEy&page=2 200", "GET http://<IP_ADDRESS>/x?auth=<redacted>&page=2 200"),
    ("see http://10.0.0.5/open?page=2 or http://shop.example/list", "see http://<IP_ADDRESS>/open?page=2 or http://shop.example/list"),
])
def test_credentials_behind_personal_data_in_an_address_are_replaced(fresh_state, monkeypatch, place, text, expected):
    import json

    monkeypatch.setenv("FI_PII_REDACTION", "true")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    with provider.get_tracer(AI_SCOPE).start_as_current_span("call") as span:
        if place == "status":
            span.set_status(trace_api.Status(trace_api.StatusCode.ERROR, text))
        elif place == "event":
            span.add_event("retry", {"note": text})
        else:
            span.set_attribute("input.value", {"attribute": text, "json": json.dumps({"log": text}), "list": [text]}[place])
    (span,) = exporter.get_finished_spans()
    if place == "status":
        sent = span.status.description
    elif place == "event":
        sent = span.events[0].attributes["note"]
    else:
        sent = span.attributes["input.value"]
        sent = {"attribute": lambda: sent, "json": lambda: json.loads(sent)["log"], "list": lambda: sent[0]}[place]()
    assert sent == expected


class _TracerProxy(wrapt.ObjectProxy):
    """An application's own wrapper around a tracer."""


class _StartingProxy(_TracerProxy):
    def start_span(self, *args, **kwargs):
        return self.__wrapped__.start_span(*args, **kwargs)


class _ProcessorProxy(_TracerProxy):
    _self_other = None

    @property
    def span_processor(self):
        return self._self_other.span_processor


class _HoldingProxy(_TracerProxy):
    _self_other = None

    @property
    def _tracer(self):
        return self._self_other


class _AskingProxy(_TracerProxy):
    _self_other = None

    def __getattr__(self, name):
        return self._self_other if name == "_tracer" else getattr(self.__wrapped__, name)


class _CircleProxy(_TracerProxy):
    """Leads to the proxy it is given afterwards."""

    _self_next = None
    __wrapped__ = property(lambda self: self._self_next, lambda self, value: None)


@pytest.mark.parametrize("proxies", [
    pytest.param([_StartingProxy], id="own-start-span"),
    pytest.param([_TracerProxy, _StartingProxy, _TracerProxy], id="own-start-span-between-others"),
    pytest.param([_TracerProxy] * 64, id="many"),
])
def test_the_agent_replaces_keys_behind_an_applications_proxies(fresh_state, proxies):
    import time

    from fi_instrumentation import FITracer, TraceConfig

    own_provider, own_exporter = _application_provider()
    exporter = InMemorySpanExporter()
    _manager.init(span_exporter=exporter, batch=False)
    text = f"push with {_GITHUB_KEY} now"
    tracer = own_provider.get_tracer(AI_SCOPE)
    for proxy in proxies:
        tracer = proxy(tracer)
    started = time.monotonic()
    with FITracer(tracer, config=TraceConfig()).start_as_current_span("call") as span:
        span.set_attribute("input.value", text)
    assert time.monotonic() - started < 1
    # The tracer left the key to the agent, so the application's own exporter receives the text as recorded.
    assert [s.attributes["input.value"] for s in own_exporter.get_finished_spans()] == [text]
    assert [s.attributes["input.value"] for s in exporter.get_finished_spans()] == ["push with <API_KEY> now"]


@pytest.mark.parametrize("proxy_class", [_ProcessorProxy, _HoldingProxy, _AskingProxy])
def test_a_proxy_that_answers_for_another_tracer_is_asked(fresh_state, proxy_class):
    from fi_instrumentation.instrumentation._tracers import _agent_replaces_keys

    with_agent = _manager.init(span_exporter=InMemorySpanExporter(), batch=False).get_tracer(AI_SCOPE)
    without_agent = TracerProvider().get_tracer(AI_SCOPE)
    for wrapped, other, expected in ((with_agent, without_agent, False), (without_agent, with_agent, True)):
        proxy = proxy_class(wrapped)
        proxy._self_other = other
        assert _agent_replaces_keys(wrapped) is not expected
        assert _agent_replaces_keys(proxy) is expected
        assert _agent_replaces_keys(_TracerProxy(proxy)) is expected


@pytest.mark.parametrize("length", [1, 2])
def test_proxies_that_lead_back_to_one_another_are_left(length):
    from fi_instrumentation.instrumentation._tracers import _agent_replaces_keys

    proxies = [_CircleProxy(object()) for _ in range(length)]
    for index, proxy in enumerate(proxies):
        proxy._self_next = proxies[(index + 1) % length]
    assert _agent_replaces_keys(proxies[0]) is False


def _own_settings(kind):
    """Settings with a mask() of their own, as integrations and applications write them."""
    from fi_instrumentation import TraceConfig

    aliases = {"shop.question": "input.value", "shop.answer": "output.value"}

    class Wrapper(wrapt.ObjectProxy):
        def mask(self, key, value):
            return self.__wrapped__.mask(aliases.get(key, key), value)

    class Subclass(TraceConfig):
        def mask(self, key, value):
            return super().mask(aliases.get(key, key), value)

    class Delegate:  # passes every other name on
        def __init__(self, config):
            self._config = config

        def __getattr__(self, name):
            return getattr(self._config, name)

        def mask(self, key, value):
            return self._config.mask(aliases.get(key, key), value)

    class Lookalike:  # has only the names a span asks for
        secret_redaction = True
        hide_error_details = False

        def __init__(self, config):
            self.redact_value = config.redact_value
            self.mask = lambda key, value: config.mask(aliases.get(key, key), value)

    if kind == "subclass":
        return Subclass()
    return {"wrapper": Wrapper, "delegate": Delegate, "lookalike": Lookalike}[kind](TraceConfig())


@pytest.mark.parametrize("given_to", ["tracer", "init"])
@pytest.mark.parametrize("kind", ["wrapper", "subclass", "delegate", "lookalike"])
def test_the_mask_of_the_settings_stays_with_the_agent(fresh_state, monkeypatch, kind, given_to):
    from fi_instrumentation import FITracer

    monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    monkeypatch.setenv("SHOP_SECRET", f"{_GITHUB_KEY}:wJalrXUtnFEMI")
    exporter, settings = InMemorySpanExporter(), _own_settings(kind)
    tracer = _manager.init(span_exporter=exporter, batch=False,
                           config=settings if given_to == "init" else None).get_tracer(AI_SCOPE)
    if given_to == "tracer":
        tracer = FITracer(tracer, config=settings)
    context = SpanContext(1, 2, False, TraceFlags(1))
    with tracer.start_as_current_span("call", attributes={"shop.question": "umbrella"},
                                      links=[Link(context, {"shop.question": "umbrella"})]) as span:
        span.add_event("asked", {"shop.question": "umbrella"})
        span.set_attributes({"shop.question": "umbrella", "shop.note": f"login {_GITHUB_KEY}:wJalrXUtnFEMI, then {_GITHUB_KEY}"})
        span.set_attribute("shop.answer", "bring a coat")
    (sent,) = exporter.get_finished_spans()
    assert (sent.attributes["shop.answer"], sent.attributes["shop.note"]) == ("bring a coat", "login <redacted>, then <API_KEY>")
    assert "umbrella" not in _future_agi_text(exporter)


def _settings_with_parts(kind):
    """An application's own settings that lack names of a TraceConfig."""
    from fi_instrumentation import TraceConfig

    config = TraceConfig()

    class OnlyMask:
        def mask(self, key, value):
            return None if key == "shop.question" else config.mask(key, value)

    class HideSettings(OnlyMask):
        hide_inputs = hide_outputs = hide_input_messages = hide_output_messages = hide_error_details = False

    class Slots(OnlyMask):
        __slots__ = ("hide_error_details", "redact_value")

        def __init__(self):
            self.hide_error_details, self.redact_value = False, config.redact_value

    return {"mask": OnlyMask, "mask and hide settings": HideSettings, "slots": Slots}[kind]()


@pytest.mark.parametrize("given_to", ["init", "tracer", "init and tracer", "register"])
@pytest.mark.parametrize("kind", ["mask", "mask and hide settings", "slots"])
def test_settings_that_lack_a_name_send_spans(fresh_state, kind, given_to):
    from fi_instrumentation import FITracer, register

    exporter, settings = InMemorySpanExporter(), _settings_with_parts(kind)
    if given_to == "register":
        provider = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False, trace_config=settings)
    else:
        provider = _manager.init(span_exporter=exporter, batch=False, config=settings if "init" in given_to else None)
    tracer = provider.get_tracer(AI_SCOPE)
    if given_to != "init":
        tracer = FITracer(tracer, config=settings)
    with tracer.start_as_current_span("one", attributes={"shop.question": "umbrella"}) as span:
        span.set_attributes({"shop.question": "umbrella", "shop.note": f"login {_GITHUB_KEY}"})
        span.add_event("asked", {"shop.question": "umbrella", "shop.note": f"login {_GITHUB_KEY}"})
    # The application's own error reaches it.
    with pytest.raises(ValueError, match="no coat"):
        with tracer.start_as_current_span("two"):
            raise ValueError(f"no coat for {_GITHUB_KEY}")
    one, two = exporter.get_finished_spans()
    assert one.attributes["shop.note"] == one.events[0].attributes["shop.note"] == "login <API_KEY>"
    assert two.status.status_code.name == "ERROR"
    sent = _future_agi_text(exporter)
    assert "umbrella" not in sent and _GITHUB_KEY not in sent
    # The text of an error is sent where the settings allow it and redact it: by redact_value(), or in the event of a plain
    # tracer by mask().
    assert ("no coat for <API_KEY>" in sent) is (kind == "slots" or (kind == "mask and hide settings" and given_to == "init"))


def test_the_environment_decides_about_keys_where_the_settings_do_not_say(fresh_state, monkeypatch):
    monkeypatch.setenv("FI_SECRET_REDACTION", "false")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False, config=_settings_with_parts("mask"))
    with provider.get_tracer(AI_SCOPE).start_as_current_span("one", attributes={"shop.note": f"login {_GITHUB_KEY}"}):
        pass
    assert exporter.get_finished_spans()[0].attributes["shop.note"] == f"login {_GITHUB_KEY}"


@pytest.mark.parametrize("wrapped", [False, True])
def test_credentials_behind_personal_data_are_replaced_in_json_with_escaped_slashes(fresh_state, monkeypatch, wrapped):
    import json

    monkeypatch.setenv("FI_PII_REDACTION", "true")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    # As PHP writes it by default.
    log = json.dumps({"url": "http://10.0.0.4:3000/clone?repo=http://git:hunterRED2024@gitlab/shop.git", "status": 500}).replace("/", "\\/")
    with provider.get_tracer(AI_SCOPE).start_as_current_span("call") as span:
        span.set_attribute("input.value", json.dumps([{"role": "tool", "content": log}]) if wrapped else log)
    (span,) = exporter.get_finished_spans()
    sent = json.loads(span.attributes["input.value"])
    sent = json.loads(sent[0]["content"]) if wrapped else sent
    assert sent == {"url": "http://<IP_ADDRESS>:3000/clone?repo=http://<redacted>@gitlab/shop.git", "status": 500}


@pytest.mark.parametrize("ascii_json", [True, False])
@pytest.mark.parametrize("letter", ["é", "请", "の", "😀", "，", "\u00a0", "\n", "/", '"', "<"])
def test_personal_data_beside_a_character_that_json_can_escape_is_replaced(fresh_state, monkeypatch, letter, ascii_json):
    import json

    monkeypatch.setenv("FI_PII_REDACTION", "true")
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    values = ["415-555-2671", "123-45-6789", "10.21.3.44", "4111 1111 1111 1111", "ann.lee@example.com"]
    # The password makes the agent write the JSON anew, with the characters themselves.
    call = {"password": "EVPUXyKQTn88ZYBMtaYC", "to": [f"write to {value}{letter} now" for value in values]}
    text = json.dumps(call, ensure_ascii=ascii_json)
    with provider.get_tracer(AI_SCOPE).start_as_current_span("call", attributes={"input.value": text}) as span:
        span.set_attribute("gen_ai.input.messages", json.dumps([{"role": "tool", "content": text}], ensure_ascii=ascii_json))
        span.add_event("retry", {"note": text})
        span.set_status(trace_api.Status(trace_api.StatusCode.ERROR, text))
    sent = _future_agi_text(exporter)
    assert not [value for value in values if value in sent]
    assert json.loads(exporter.get_finished_spans()[0].attributes["input.value"])["to"] == [
        f"write to {token}{letter} now"
        for token in ("<PHONE_NUMBER>", "<SSN>", "<IP_ADDRESS>", "<CREDIT_CARD>", "<EMAIL_ADDRESS>")
    ]


@pytest.mark.parametrize("text, expected", [
    ("Authorization: Bearer q7Xk2LmP9vRt4WzB8nYc3HdQ.a7Xk2LmP9vRt4WzB8nYc3HdQ", "Authorization: <redacted>"),
    ("send Bearer q7Xk2LmP9vRt4WzB8nYc3HdQ~a7Xk2LmP9.vRt4WzB8= to it", "send <redacted> to it"),
    ("send Bearer q7Xk2LmP9vRt4WzB8nYc3HdQ. Then wait", "send <redacted>. Then wait"),
    ("send Bearer q7Xk2LmP9vRt4WzB8nYc3HdQ... and wait", "send <redacted>... and wait"),
])
def test_a_bearer_token_is_replaced_to_its_end(fresh_state, text, expected):
    exporter = InMemorySpanExporter()
    provider = _manager.init(span_exporter=exporter, batch=False)
    with provider.get_tracer(AI_SCOPE).start_as_current_span("call") as span:
        span.set_attribute("input.value", text)
    assert exporter.get_finished_spans()[0].attributes["input.value"] == expected


def test_tracing_set_up_by_hand_replaces_keys_when_the_span_is_written():
    from fi_instrumentation import FITracer, TraceConfig

    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with FITracer(provider.get_tracer("app"), config=TraceConfig()).start_as_current_span("call") as span:
        span.set_attribute("input.value", f"use {_DASHED_KEY}登录 or {_GITHUB_KEY}")
    assert exporter.get_finished_spans()[0].attributes["input.value"] == "use <API_KEY>登录 or <API_KEY>"


def test_an_application_attribute_named_like_a_credential_is_redacted_for_future_agi(fresh_state):
    import json

    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    attributes = {
        "gen_ai.span.kind": "LLM",
        "app.api_key": "PLACEHOLDER-app-value",
        "llm.invocation_parameters": json.dumps({"max_tokens": 64, "api_key": "PLACEHOLDER-parameter"}),
    }
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("call", attributes=attributes):
        pass
    assert dict(app_exporter.get_finished_spans()[0].attributes) == attributes
    (span,) = fi_exporter.get_finished_spans()
    assert span.attributes["app.api_key"] == "<redacted>"
    assert json.loads(span.attributes["llm.invocation_parameters"]) == {"max_tokens": 64, "api_key": "<redacted>"}
    assert span.attributes["gen_ai.span.kind"] == "LLM"
    assert "PLACEHOLDER" not in _future_agi_text(fi_exporter)


def test_token_usage_counts_keep_their_numbers_at_future_agi(fresh_state):
    app_provider, _ = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    usage = {
        "gen_ai.span.kind": "LLM",
        "llm.token_count.prompt": 12, "llm.token_count.completion": 3, "llm.token_count.total": 15,
        "gen_ai.usage.input_tokens": 12, "gen_ai.usage.output_tokens": 3, "gen_ai.usage.total_tokens": 15,
        "gen_ai.usage.cache_read_tokens": 4, "gen_ai.usage.output_tokens.reasoning": 1,
        "gen_ai.usage.input_tokens.audio": 2, "gen_ai.usage.output_tokens.audio": 5,
        "gen_ai.request.max_tokens": 64,
    }
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("chat", attributes=usage):
        pass
    (span,) = fi_exporter.get_finished_spans()
    assert dict(span.attributes) == usage


def test_a_session_id_from_the_context_helpers_reaches_future_agi_as_set(fresh_state):
    from fi_instrumentation import FITracer, using_session
    from fi_instrumentation.fi_types import FiSpanKindValues

    app_provider, _ = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    import fakeailib

    # A model call through a traceAI integration, under an agent span of the application's own.
    agent = FITracer(app_provider.get_tracer("checkout.agent"))
    with using_session("support-session-1"):
        with agent.start_as_current_span("support agent", fi_span_kind=FiSpanKindValues.AGENT):
            fakeailib.complete("ping")
    spans = {s.name: s for s in fi_exporter.get_finished_spans()}
    assert set(spans) == {"chat fake", "support agent"}
    assert spans["chat fake"].attributes["session.id"] == "support-session-1"
    assert spans["support agent"].attributes["session.id"] == "support-session-1"


def test_a_session_id_the_context_helpers_did_not_set_is_redacted_on_an_application_span(fresh_state):
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    # Another library's span marked as an AI span, with a session value of its own.
    attributes = {"fi.span.kind": "CHAIN", "session.id": "PLACEHOLDER-session-cookie"}
    with app_provider.get_tracer("checkout.workflow").start_as_current_span("plan", attributes=attributes):
        pass
    assert app_exporter.get_finished_spans()[0].attributes["session.id"] == "PLACEHOLDER-session-cookie"
    (span,) = fi_exporter.get_finished_spans()
    assert span.attributes["session.id"] == "<redacted>"
    assert span.attributes["fi.span.kind"] == "CHAIN"


def test_a_credential_shaped_session_id_is_still_redacted(fresh_state):
    from fi_instrumentation import using_session

    _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    import fakeailib

    for session in (_PROVIDER_KEY, _PROVIDER_KEY, _PROVIDER_KEY + "x"):
        with using_session(session):
            fakeailib.complete("ping")
    first, again, other = (span.attributes["session.id"] for span in fi_exporter.get_finished_spans())
    assert re.fullmatch("<API_KEY:[0-9a-f]{12}>", first)
    # The key is hidden, and two sessions stay two sessions.
    assert first == again != other


@pytest.mark.parametrize("own_span", ["FITracer", "OpenTelemetry"])
def test_a_span_of_the_application_has_the_session_marker_of_the_model_call_in_it(fresh_state, own_span):
    from opentelemetry import context

    from fi_instrumentation import FITracer, using_session

    app_provider, _ = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    import fakeailib

    tracer = app_provider.get_tracer("checkout.agent")
    markers = []
    for session in (_PROVIDER_KEY, _PROVIDER_KEY + "x"):
        fi_exporter.clear()
        with using_session(session):
            if own_span == "FITracer":
                span = FITracer(tracer).start_as_current_span("support agent", fi_span_kind="agent")
            else:
                attributes = {"fi.span.kind": "AGENT", "session.id": context.get_value("session.id")}
                span = tracer.start_as_current_span("support agent", attributes=attributes)
            with span:
                fakeailib.complete("ping")
        model_call, agent = (span.attributes["session.id"] for span in fi_exporter.get_finished_spans())
        assert re.fullmatch("<API_KEY:[0-9a-f]{12}>", agent)
        assert model_call == agent
        markers.append(agent)
    assert markers[0] != markers[1]


def test_a_registered_future_agi_provider_gets_the_privacy_catalog_too(fresh_state):
    from fi_instrumentation import register

    exporter = FutureAGIExporter()
    registered = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                          set_global_tracer_provider=True)
    _manager.init(api_key="fi-api-PLACEHOLDER", secret_key="fi-secret-PLACEHOLDER")
    with registered.get_tracer(AI_SCOPE).start_as_current_span(
            "raw", attributes={"app.client_secret": "PLACEHOLDER-registered", "input.value": "a prompt"}):
        pass
    (span,) = exporter.get_finished_spans()
    assert span.attributes["app.client_secret"] == "<redacted>"
    assert span.attributes["input.value"] == "a prompt"
    assert span.resource.attributes["project_name"] == "mine"


def test_known_keys_are_redacted_in_everything_future_agi_receives(fresh_state, monkeypatch):
    from fi_instrumentation.auto import _privacy

    # A registry of its own, so this test's keys do not stay registered for other tests.
    monkeypatch.setattr(_privacy, "_KNOWN", _privacy._KnownSecrets())
    monkeypatch.setenv("TRACEAI_TEST_PROVIDER_API_KEY", "provider-PLACEHOLDER-0001")
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(api_key="fi-api-PLACEHOLDER-0001", secret_key="fi-secret-PLACEHOLDER-0001",
                  span_exporter=fi_exporter, batch=False)
    text = "keys fi-secret-PLACEHOLDER-0001 and provider-PLACEHOLDER-0001"
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("echo", attributes={"output.value": text}):
        pass
    assert app_exporter.get_finished_spans()[0].attributes["output.value"] == text
    (span,) = fi_exporter.get_finished_spans()
    assert span.attributes["output.value"] == "keys <redacted> and <redacted>"


def test_future_agi_copy_applies_the_catalog_to_names_events_and_status(fresh_state):
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    url = "https://api.example.invalid/v1/chat?api_key=PLACEHOLDER-query&model=m"
    with pytest.raises(ValueError):
        with app_provider.get_tracer(AI_SCOPE).start_as_current_span("GET " + url) as span:
            span.add_event("retry", {"url.full": url})
            raise ValueError("request to " + url + " failed")
    assert app_exporter.get_finished_spans()[0].name == "GET " + url
    (fi_span,) = fi_exporter.get_finished_spans()
    clean = "https://api.example.invalid/v1/chat?api_key=<redacted>&model=m"
    assert fi_span.name == "GET " + clean
    assert fi_span.events[0].attributes["url.full"] == clean
    assert fi_span.status.description == "ValueError: request to " + clean + " failed"
    assert "PLACEHOLDER-query" not in _future_agi_text(fi_exporter)


def test_a_value_cut_by_the_attribute_length_limit_keeps_no_base64_run_at_future_agi(fresh_state):
    from opentelemetry.sdk.trace import SpanLimits

    prefix = '{"note": "ok", "x": "'
    body = prefix + 'QUJDREVGR0hJSktMTU5PUFFSU1RVVldY", "more": "text past the limit"}'
    limit = len(prefix) + 27
    app_exporter = InMemorySpanExporter()
    app_provider = TracerProvider(span_limits=SpanLimits(max_span_attribute_length=limit))
    app_provider.add_span_processor(SimpleSpanProcessor(app_exporter))
    trace_api.set_tracer_provider(app_provider)
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("call", attributes={"input.value": body}):
        pass
    # The provider cut the value at its limit, for the application's exporter too.
    assert app_exporter.get_finished_spans()[0].attributes["input.value"] == body[:limit]
    (span,) = fi_exporter.get_finished_spans()
    # The base64 run the cut left has no signature and no media member, but a cut value is not trusted.
    assert span.attributes["input.value"] == prefix + "<omitted: 27 base64 chars>"


def test_a_provider_whose_length_limits_cannot_be_read_is_named_in_one_debug_line(caplog):
    from opentelemetry.sdk.trace import SpanLimits

    class _NoLimits:
        """A provider that does not show the SDK's span limits."""

    with caplog.at_level(logging.DEBUG, logger="fi_instrumentation.auto"):
        # The cut rule stays off for it, as for a provider with no limit.
        assert _manager._value_limits(_NoLimits()) == (None, None)
        readable = TracerProvider(span_limits=SpanLimits(max_span_attribute_length=8))
        assert _manager._value_limits(readable)[0] == 8
    lines = [record.getMessage() for record in caplog.records if "length limits" in record.getMessage()]
    assert len(lines) == 1, lines
    assert "_NoLimits" in lines[0] and "not checked as cut text" in lines[0]


def test_an_integration_span_keeps_its_own_session_id_at_future_agi(fresh_state):
    app_provider, _ = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    # A traceAI integration that records the session id itself, without the context helpers.
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("turn", attributes={"session.id": "voice-session-7"}):
        pass
    (span,) = fi_exporter.get_finished_spans()
    assert span.attributes["session.id"] == "voice-session-7"


def test_a_mime_sibling_marks_its_payload_as_media_at_future_agi(fresh_state):
    app_provider, app_exporter = _application_provider()
    fi_exporter = InMemorySpanExporter()
    _manager.init(span_exporter=fi_exporter, batch=False)
    attributes = {"gen_ai.span.kind": "LLM", "x.mime_type": "audio/wav", "x.data": "AAAAAAAA"}
    with app_provider.get_tracer(AI_SCOPE).start_as_current_span("speech", attributes=attributes):
        pass
    assert dict(app_exporter.get_finished_spans()[0].attributes) == attributes
    (span,) = fi_exporter.get_finished_spans()
    assert dict(span.attributes) == {"gen_ai.span.kind": "LLM", "x.mime_type": "audio/wav",
                                     "x.data": "<omitted: 8 base64 chars>"}


def test_auto_instrument_alone_redacts_credential_named_environment_values(fresh_state, monkeypatch):
    from fi_instrumentation import register
    from fi_instrumentation.auto import _privacy

    # A registry of its own, so this test's value does not stay registered for other tests.
    monkeypatch.setattr(_privacy, "_KNOWN", _privacy._KnownSecrets())
    monkeypatch.setenv("TRACEAI_TEST_PROVIDER_API_KEY", "provider-PLACEHOLDER-0002")
    exporter = FutureAGIExporter()
    registered = register(project_name="mine", span_exporter=exporter, batch=False, verbose=False,
                          set_global_tracer_provider=True)
    _manager.auto_instrument(tracer_provider=registered, lazy=False)
    with registered.get_tracer(AI_SCOPE).start_as_current_span(
            "echo", attributes={"output.value": "key provider-PLACEHOLDER-0002"}):
        pass
    (span,) = exporter.get_finished_spans()
    assert span.attributes["output.value"] == "key <redacted>"
