"""A traced program can fork: the child goes on, however tracing was started."""

import gzip
import importlib.util
import os
import signal
import subprocess
import sys
import textwrap
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace import TracerProvider

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")

STARTS = {
    "register": """
        from fi_instrumentation import register
        from fi_instrumentation.fi_types import ProjectType
        register(project_name="test", project_type=ProjectType.OBSERVE, set_global_tracer_provider=True, verbose=False)
    """,
    "init": "import fi_instrumentation; fi_instrumentation.init()",
    "automatic": "from fi_instrumentation.auto import _bootstrap; _bootstrap.start()",
}
# Many libraries load the thread pools of Python after tracing has started. In a double fork the first child does.
FORKS = {
    "os.fork": """
        import concurrent.futures.thread
        pid = os.fork()
        if pid == 0:
            os._exit(7)
        print(os.WEXITSTATUS(os.waitpid(pid, 0)[1]))
    """,
    "double fork": """
        pid = os.fork()
        if pid == 0:
            second = os.fork()
            if second == 0:
                os._exit(7)
            os._exit(os.WEXITSTATUS(os.waitpid(second, 0)[1]))
        print(os.WEXITSTATUS(os.waitpid(pid, 0)[1]))
    """,
    "preexec_fn": """
        import concurrent.futures.thread
        print(subprocess.run([sys.executable, "-S", "-c", "raise SystemExit(7)"], preexec_fn=os.getpid).returncode)
    """,
}


def run(tmp_path, *parts, **variables):
    """The output of a program that ends well."""
    script = tmp_path / "program.py"
    script.write_text("\n".join(textwrap.dedent(part) for part in ("import os, subprocess, sys", *parts)))
    env = {name: value for name, value in os.environ.items() if not name.startswith(("FI_", "OTEL_"))}
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]), FI_BASE_URL="http://127.0.0.1:9",
               FI_API_KEY="synthetic", FI_SECRET_KEY="synthetic")
    env.update(variables)
    # A group of its own: a child that waits for ever keeps the pipes open after its parent is gone.
    program = subprocess.Popen([sys.executable, str(script)], env=env, cwd=tmp_path, start_new_session=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        output, errors = program.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        os.killpg(program.pid, signal.SIGKILL)
        program.communicate()
        pytest.fail("the program does not end after a fork")
    assert program.returncode == 0, errors
    return output


@pytest.mark.parametrize("fork", FORKS.values(), ids=FORKS)
@pytest.mark.parametrize("start", STARTS.values(), ids=STARTS)
def test_a_traced_program_can_fork(tmp_path, start, fork):
    assert run(tmp_path, start, fork) == "7\n"


@pytest.mark.skipif(importlib.util.find_spec("grpc") is not None, reason="the gRPC exporter loads them")
@pytest.mark.parametrize("start", STARTS.values(), ids=STARTS)
def test_tracing_does_not_load_the_thread_pools(tmp_path, start):
    """gevent and eventlet patch a program after tracing has started. A lock that is made before stops their greenlets."""
    assert run(tmp_path, start, "print('concurrent.futures.thread' in sys.modules)") == "False\n"


def test_a_child_has_an_instance_id_of_its_own(tmp_path):
    lines = run(tmp_path, STARTS["register"], """
        from opentelemetry import trace
        provider = trace.get_tracer_provider()
        tracer = provider.get_tracer("test")
        pid = os.fork()
        attributes = tracer.start_span("span").resource.attributes
        assert attributes == provider.resource.attributes
        print(attributes["project_name"], attributes.get("service.instance.id"), flush=True)
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)
    """).splitlines()
    (first, one), (second, other) = (line.split() for line in lines)
    assert first == second == "test"
    # OpenTelemetry before 1.44 gives a child no id of its own.
    if hasattr(TracerProvider, "_handle_fork"):
        assert one != other


REGISTER = ("from fi_instrumentation import TraceConfig, register; "
            "register(project_name='test', set_global_tracer_provider=True, verbose=False, {settings})\n")
INIT = "import fi_instrumentation; from fi_instrumentation import TraceConfig; fi_instrumentation.init({settings})"
HIDE = "TraceConfig(hide_inputs=True, hide_outputs=True)"
PII = "TraceConfig(pii_redaction=True)"
HIDE_VARIABLES = {"FI_HIDE_INPUTS": "true", "FI_HIDE_OUTPUTS": "true"}
PII_VARIABLES = {"FI_PII_REDACTION": "true"}
# register() leaves personal data in the spans of other libraries: there it is FITracer that replaces it.
FI_TRACER = "from fi_instrumentation import FITracer; wrap = lambda tracer: FITracer(tracer, config=TraceConfig())"
SETTINGS = {
    "register(trace_config=hide)": (REGISTER.format(settings=f"trace_config={HIDE}"), {}),
    "register(trace_config=hide), init": (REGISTER.format(settings=f"trace_config={HIDE}") + INIT.format(settings=""), {}),
    "register, FI_HIDE": (REGISTER.format(settings=""), HIDE_VARIABLES),
    "register, FI_PII_REDACTION": (REGISTER.format(settings="") + FI_TRACER, PII_VARIABLES),
    "init(trace_config=hide)": (INIT.format(settings=f"trace_config={HIDE}"), {}),
    "init(config=hide)": (INIT.format(settings=f"config={HIDE}"), {}),
    "init(config=pii)": (INIT.format(settings=f"config={PII}"), {}),
    "init, FI_HIDE": (INIT.format(settings=""), HIDE_VARIABLES),
    "init, FI_PII_REDACTION": (INIT.format(settings=""), PII_VARIABLES),
}
# A tracer from before the fork and a new one, of another library and of traceAI, in the parent, a child and its child.
SPANS = """
    import json
    from opentelemetry import trace
    SCOPES = ("opentelemetry.instrumentation.openai_v2", "traceai_openai")
    wrap = globals().get("wrap", lambda tracer: tracer)
    OLD = [wrap(trace.get_tracer(scope)) for scope in SCOPES]

    def work(where):
        for tracer in OLD + [wrap(trace.get_tracer(scope)) for scope in SCOPES]:
            with tracer.start_as_current_span(where) as span:
                span.set_attribute("gen_ai.span.kind", "LLM")
                for name in ("input.value", "output.value"):
                    span.set_attribute(name, "write to private@shop.example")
                span.set_attribute("gen_ai.input.messages", json.dumps([{"role": "user", "content": "private@shop.example"}]))
        trace.get_tracer_provider().force_flush()

    def fork(go_on):
        pid = os.fork()
        if pid == 0:
            go_on()
            os._exit(0)
        assert os.waitpid(pid, 0)[1] == 0

    work("parent")
    fork(lambda: (work("child"), fork(lambda: work("grandchild"))))
    work("parent")
"""


@pytest.fixture
def collector():
    """What arrives at a collector: the name and the whole text of each span."""
    arrived = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
                arrived.extend((span.name, str(span)) for scope in resource.scope_spans for span in scope.spans)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", arrived
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("before", ["", "import concurrent.futures.thread"], ids=["plain", "thread pools loaded"])
@pytest.mark.parametrize("start, variables", SETTINGS.values(), ids=SETTINGS)
def test_a_child_hides_what_its_parent_hides(tmp_path, collector, start, variables, before):
    address, arrived = collector
    run(tmp_path, start, before, SPANS, **{**variables, "FI_BASE_URL": address})
    assert Counter(name for name, _ in arrived) == {"parent": 8, "child": 4, "grandchild": 4}
    assert {name for name, text in arrived if "private@shop.example" in text} == set()
