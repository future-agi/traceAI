"""What `fi-agent status hermes` reads after the server refused spans."""
import http.server
import json
import threading

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest, ExportTraceServiceResponse,
)

from traceai_hermes_agent import build_tracer_provider


@pytest.fixture
def server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            request = ExportTraceServiceRequest.FromString(self.rfile.read(int(self.headers["Content-Length"])))
            names = [s.name for r in request.resource_spans for sc in r.scope_spans for s in sc.spans]
            answer = ExportTraceServiceResponse()
            if "model" in names:
                answer.partial_success.rejected_spans = len(names)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()
            self.wfile.write(answer.SerializeToString())

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def test_a_refused_batch_stays_in_the_state_until_a_newer_turn_is_delivered(server, tmp_path, monkeypatch):
    monkeypatch.setattr("traceai_hermes_agent.permitted", lambda config: True)
    monkeypatch.setattr("traceai_hermes_agent._delivery.permitted", lambda config: True)
    path = tmp_path / "state" / "hermes.json"
    config = dict(state=path, diagnostic_binding="binding")

    def process(*names):
        """One Hermes process with one turn; every span is a batch of its own."""
        provider = build_tracer_provider(api_key="synthetic-key", secret_key="synthetic-secret",
                                         base_url=server, project_name="test", config=config)
        started = json.loads(path.read_text())
        tracer = provider.get_tracer("test")
        with tracer.start_as_current_span("turn"):
            for name in names:
                tracer.start_span(name).end()
                provider.force_flush(timeout_millis=5000)
        provider.force_flush(timeout_millis=5000)
        provider.shutdown(timeout_millis=5000)
        return started, json.loads(path.read_text())

    _, state = process("model")
    assert (state["exported"], state["dropped"]) == (1, 1)
    assert (state["lastError"], state["lastDropped"]) == ("PARTIAL_REJECTION", 1)
    assert state["lastAcceptedAt"]

    started, state = process("tool")
    assert started["lastError"] == "PARTIAL_REJECTION"
    assert (state["exported"], state["dropped"]) == (2, 0)
    assert not state["lastError"] and not state["lastDroppedAt"]
