"""Where gRPC spans go when FI_BASE_URL or FI_TRACES_URL names a host other than api.futureagi.com."""

import json
import logging
from concurrent import futures

import pytest

grpc = pytest.importorskip("grpc")
pytest.importorskip("opentelemetry.exporter.otlp.proto.grpc")

from opentelemetry.exporter.otlp.proto.grpc import exporter as grpc_base
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc
from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor as SdkSimpleSpanProcessor

from fi_instrumentation import otel, register, settings
from fi_instrumentation.auto import _cli, _manager
from fi_instrumentation.auto._config import resolve
from fi_instrumentation.fi_types import ProjectType
from fi_instrumentation.otel import GRPCSpanExporter, Transport

DEFAULT = "grpc.futureagi.com"
EU = "https://eu.api.futureagi.com"
OWN = "https://traces.example.com"
MESSAGE = (
    "gRPC export is off: FI_BASE_URL or FI_TRACES_URL names another host (traces.example.com) and FI_GRPC_URL is not "
    "set. No spans are sent over gRPC. Set FI_GRPC_URL to the gRPC address of your Future AGI server, or use HTTP "
    "export, which works without it."
)


@pytest.fixture(autouse=True)
def only_the_keys(monkeypatch):
    for name in ("FI_BASE_URL", "FI_TRACES_URL", "FI_GRPC_URL", "FI_CONFIG_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
    monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-PLACEHOLDER")
    monkeypatch.setattr(otel, "_grpc_off_warned", set())


@pytest.fixture
def wire(monkeypatch):
    """The targets the real exporter opens and the spans that arrive. Every target leads to a local collector."""
    targets, names = [], []

    class Collector(trace_service_pb2_grpc.TraceServiceServicer):
        def Export(self, request, context):
            names.extend(s.name for r in request.resource_spans for ss in r.scope_spans for s in ss.spans)
            return trace_service_pb2.ExportTraceServiceResponse()

    server = grpc.server(futures.ThreadPoolExecutor(2))
    trace_service_pb2_grpc.add_TraceServiceServicer_to_server(Collector(), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    connect = grpc.insecure_channel

    def local(target, *args, **kwargs):
        targets.append(target)
        return connect(f"127.0.0.1:{port}")

    monkeypatch.setattr(grpc_base, "secure_channel", local)
    monkeypatch.setattr(grpc_base, "insecure_channel", local)
    yield targets, names
    server.stop(None)


def _span(provider):
    with provider.get_tracer("test").start_as_current_span("chat"):
        pass
    assert provider.force_flush()
    provider.shutdown()


def _registered(batch):
    return register(project_name="p", project_type=ProjectType.OBSERVE, transport=Transport.GRPC, batch=batch,
                    set_global_tracer_provider=False, verbose=False)


def _exporter_alone():
    provider = SdkTracerProvider()
    provider.add_span_processor(SdkSimpleSpanProcessor(GRPCSpanExporter()))
    return provider


BUILDS = {
    "register, batch": lambda: _registered(True),
    "register, simple": lambda: _registered(False),
    "TracerProvider": lambda: otel.TracerProvider(transport=Transport.GRPC, verbose=False),
    "exporter": _exporter_alone,
}


@pytest.mark.parametrize("build", sorted(BUILDS))
@pytest.mark.parametrize("environment", [{"FI_BASE_URL": OWN}, {"FI_TRACES_URL": OWN}, {"FI_BASE_URL": OWN + "/", "FI_TRACES_URL": "https://api.futureagi.com"}])
def test_spans_do_not_go_to_the_default_endpoint_beside_another_host(wire, monkeypatch, caplog, build, environment):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING):
        _span(BUILDS[build]())
    assert wire == ([], [])
    assert [record.getMessage() for record in caplog.records] == [MESSAGE]


@pytest.mark.parametrize("build", sorted(BUILDS))
@pytest.mark.parametrize(
    "environment,target",
    [
        ({}, DEFAULT),
        ({"FI_BASE_URL": "https://api.futureagi.com"}, DEFAULT),
        ({"FI_BASE_URL": "https://API.futureagi.com:443/", "FI_TRACES_URL": " "}, DEFAULT),
        ({"FI_BASE_URL": "api.futureagi.com"}, DEFAULT),
        ({"FI_BASE_URL": OWN, "FI_GRPC_URL": "https://grpc.example.com:4317"}, "grpc.example.com:4317"),
        ({"FI_BASE_URL": EU, "FI_GRPC_URL": "https://grpc.futureagi.com"}, DEFAULT),
    ],
)
def test_the_default_and_a_named_endpoint_work_as_before(wire, monkeypatch, caplog, build, environment, target):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING):
        _span(BUILDS[build]())
    targets, names = wire
    assert set(targets) == {target}
    assert names == ["chat"]
    assert "gRPC export is off" not in caplog.text


def test_an_explicit_endpoint_is_used_beside_another_host(wire, monkeypatch, caplog):
    monkeypatch.setenv("FI_BASE_URL", OWN)
    provider = SdkTracerProvider()
    provider.add_span_processor(SdkSimpleSpanProcessor(GRPCSpanExporter(endpoint="https://grpc.futureagi.com")))
    _span(provider)
    assert wire == ([DEFAULT], ["chat"])
    assert "gRPC export is off" not in caplog.text


class Rebuilt(GRPCSpanExporter):
    """What the voice packages put in the place of an exporter: a new one with its endpoint and headers."""


@pytest.mark.parametrize("batch", [True, False])
def test_an_exporter_rebuilt_from_one_that_is_off_stays_off(wire, tmp_path, monkeypatch, caplog, batch):
    monkeypatch.chdir(tmp_path)
    # The address comes from the program, so the environment names no other host.
    exporter = _manager._exporter(resolve({"base_url": OWN}), {"transport": Transport.GRPC})
    for endpoint in (exporter._endpoint, str(exporter._endpoint)):
        rebuilt = Rebuilt(endpoint=endpoint, headers={"x-api-key": "k", "x-secret-key": "s"})
        provider = SdkTracerProvider()
        provider.add_span_processor((otel.BatchSpanProcessor if batch else SdkSimpleSpanProcessor)(rebuilt))
        _span(provider)
    assert wire == ([], [])
    assert caplog.text.count("gRPC export is off") == 1


def test_a_given_exporter_brings_no_warning(wire, monkeypatch, caplog):
    monkeypatch.setenv("FI_BASE_URL", OWN)
    _span(register(project_name="p", project_type=ProjectType.OBSERVE, transport=Transport.GRPC, verbose=False,
                   set_global_tracer_provider=False, span_exporter=GRPCSpanExporter(endpoint="https://grpc.futureagi.com")))
    assert wire == ([DEFAULT], ["chat"])
    assert "gRPC export is off" not in caplog.text


@pytest.mark.parametrize("environment,shown", [({}, "https://grpc.futureagi.com"), ({"FI_BASE_URL": OWN}, "none, gRPC export is off (set FI_GRPC_URL)")])
def test_the_start_banner_names_the_endpoint(wire, monkeypatch, capsys, environment, shown):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    register(project_name="p", project_type=ProjectType.OBSERVE, transport=Transport.GRPC, set_global_tracer_provider=False).shutdown()
    printed = [line for line in capsys.readouterr().err.splitlines() if "Collector Endpoint" in line]
    assert len(printed) == 1 and shown.replace("https://", "") in printed[0]


def test_http_export_does_not_change(monkeypatch):
    monkeypatch.setenv("FI_BASE_URL", OWN)
    exporter = otel.HTTPSpanExporter()
    assert exporter._endpoint == f"{OWN}/tracer/v1/traces"
    exporter.shutdown()


@pytest.mark.parametrize("source", ["file", "argument"])
def test_zero_code_start_reads_the_address_it_resolved(wire, monkeypatch, tmp_path, caplog, source):
    monkeypatch.chdir(tmp_path)
    if source == "file":
        (tmp_path / "futureagi.toml").write_text(f'base_url = "{OWN}"\n', encoding="utf-8")
        monkeypatch.setenv("FI_CONFIG_FILE", str(tmp_path / "futureagi.toml"))
    found = resolve({"base_url": OWN} if source == "argument" else None)
    assert found.base_url == OWN
    exporter = _manager._exporter(found, {"transport": Transport.GRPC})
    exporter.shutdown()
    assert wire == ([], [])
    assert MESSAGE in caplog.text


@pytest.mark.parametrize("command", [["doctor", "--offline"], ["validate", "--offline"]])
def test_doctor_and_validate_say_it(monkeypatch, tmp_path, capsys, command):
    monkeypatch.chdir(tmp_path)
    assert _cli.main(command) == 0
    assert "gRPC" not in capsys.readouterr().out
    monkeypatch.setenv("FI_BASE_URL", OWN)
    assert _cli.main(command) == 0
    assert f"Note: {MESSAGE}" in capsys.readouterr().out
    monkeypatch.setenv("FI_GRPC_URL", "https://grpc.example.com")
    assert _cli.main(command) == 0
    assert "gRPC" not in capsys.readouterr().out


def test_doctor_reports_it_as_json(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FI_BASE_URL", OWN)
    assert _cli.main(["doctor", "--offline", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["grpc"] == MESSAGE


def test_the_endpoint_helper_returns_none_beside_another_host(monkeypatch):
    monkeypatch.setenv("FI_BASE_URL", EU)
    assert settings.get_env_grpc_collector_endpoint() is None
    monkeypatch.setenv("FI_BASE_URL", "http://[broken")
    assert settings.get_env_grpc_collector_endpoint() is None
