"""Requests go to the configured host only; a redirect answer is reported as a failure."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from traceai_elevenlabs_agents.backfill import BackfillError, fetch_conversation
from traceai_elevenlabs_agents.exporter import ExportError, OTLPJsonExporter


@pytest.fixture(params=[301, 302, 303, 307, 308])
def redirecting(request):
    """``(status, base_url, reached)``: a server that redirects to a second one, which records what reaches it."""
    reached = []

    def serve(answer):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                answer(self)

            do_POST = do_GET

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def record(handler):
        reached.append(handler.command)
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"{}")

    def redirect(handler):
        handler.send_response(request.param)
        handler.send_header("Location", "http://localhost:%d/" % second.server_port)
        handler.end_headers()

    second, first = serve(record), serve(redirect)
    yield request.param, "http://127.0.0.1:%d" % first.server_port, reached
    for server in (first, second):
        server.shutdown()
        server.server_close()


def test_export_reports_a_redirect(redirecting):
    status, base_url, reached = redirecting
    with pytest.raises(ExportError) as info:
        OTLPJsonExporter(base_url, "synthetic-api", "synthetic-secret", timeout=5).export({"resourceSpans": []})
    assert info.value.status == status
    assert reached == []


def test_backfill_reports_a_redirect(redirecting):
    status, base_url, reached = redirecting
    with pytest.raises(BackfillError, match=str(status)):
        fetch_conversation("conv_1", "synthetic-key", base_url, timeout=5)
    assert reached == []
