"""Spans go to the configured endpoint only; a redirect answer is a failed export."""

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from traceai_agno import setup_traceai_exporter


@pytest.mark.parametrize("status", [302, 307])
def test_redirect_answer_is_a_failed_export(status, caplog):
    first, second = [], []

    def serve(answer):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                answer(self)

            do_GET = do_POST

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def record(handler):
        second.append(handler.command)
        handler.send_response(200)
        handler.end_headers()

    def redirect(handler):
        first.append(handler.command)
        handler.send_response(status)
        handler.send_header("Location", f"http://localhost:{target.server_port}/")
        handler.end_headers()

    target, collector = serve(record), serve(redirect)
    provider = setup_traceai_exporter(
        f"http://127.0.0.1:{collector.server_port}/tracer/v1/traces",
        headers={"X-Api-Key": "synthetic-api", "X-Secret-Key": "synthetic-secret"},
        set_global=False,
    )
    try:
        with caplog.at_level(logging.WARNING):
            provider.get_tracer("t").start_span("s").end()
            provider.force_flush(5000)
    finally:
        provider.shutdown()
        for server in (collector, target):
            server.shutdown()
            server.server_close()
    assert first == ["POST"]
    assert second == []
    assert "redirect" in caplog.text
