"""Spans go to the host of the endpoint only; any other redirect answer is a failed export."""

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import requests

from traceai_temporal import configure
from traceai_temporal._http import SameHostSession, _same_host_target


def export_one_span(url):
    handle = configure(
        project_name="p",
        base_url=url,
        api_key="synthetic-api",
        secret_key="synthetic-secret",
    )
    try:
        handle.provider.get_tracer("t").start_span("s").end()
        handle.force_flush(5000)
    finally:
        handle.shutdown()


@pytest.fixture
def servers():
    running = []

    def serve(answer):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.body = self.rfile.read(
                    int(self.headers.get("Content-Length") or 0)
                )
                answer(self)

            do_GET = do_POST

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return server

    yield serve
    for server in running:
        server.shutdown()
        server.server_close()


def redirect_to(location, status, seen):
    def answer(handler):
        seen.append(handler.command)
        handler.send_response(status)
        handler.send_header("Location", location)
        handler.end_headers()

    return answer


def record(seen):
    def answer(handler):
        seen.append(
            (handler.command, len(handler.body), handler.headers.get("X-Api-Key"))
        )
        handler.send_response(200)
        handler.end_headers()

    return answer


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_to_another_host_is_a_failed_export(status, servers):
    first, second = [], []
    target = servers(record(second))
    location = f"http://localhost:{target.server_port}/"
    collector = servers(redirect_to(location, status, first))
    url = f"http://127.0.0.1:{collector.server_port}"
    export_one_span(url)
    assert first == ["POST"]
    assert second == []
    with pytest.raises(requests.exceptions.RequestException, match="final URL"):
        SameHostSession().post(url, data=b"x")
    assert second == []


@pytest.mark.parametrize("status", [307, 308])
def test_redirect_on_the_same_host_delivers_the_spans(status, servers, caplog):
    first, second = [], []
    target = servers(record(second))
    location = f"http://127.0.0.1:{target.server_port}/tracer/v1/traces"
    collector = servers(redirect_to(location, status, first))
    with caplog.at_level(logging.WARNING):
        export_one_span(f"http://127.0.0.1:{collector.server_port}")
    assert first == ["POST"]
    [(command, size, key)] = second
    assert (command, key) == ("POST", "synthetic-api") and size > 0
    assert caplog.text == ""


def test_redirect_loop_is_a_failed_export(servers):
    seen = []
    collector = servers(redirect_to("/tracer/v1/traces", 307, seen))
    with pytest.raises(requests.exceptions.RequestException, match="final URL"):
        SameHostSession().post(f"http://127.0.0.1:{collector.server_port}", data=b"x")
    assert len(seen) == 6


@pytest.mark.parametrize(
    ("url", "location", "target"),
    [
        ("http://a.example/v1", "https://a.example/v1", "https://a.example/v1"),
        ("https://a.example/v1", "/v2", "https://a.example/v2"),
        ("https://a.example/v1", "https://A.example:8443/", "https://A.example:8443/"),
        ("https://a.example/v1", "http://a.example/v1", None),
        ("https://a.example/v1", "https://b.example/v1", None),
        ("https://a.example/v1", "//b.example/v1", None),
        ("https://a.example/v1", "https://a.example@b.example/v1", None),
        ("https://a.example/v1", "file:///etc/hosts", None),
        ("https://a.example/v1", "https://[bad", None),
        ("https://a.example/v1", None, None),
    ],
)
def test_same_host_target(url, location, target):
    headers = {"Location": location} if location else {}
    answer = SimpleNamespace(status_code=307, headers=headers)
    assert _same_host_target(url, answer) == target
