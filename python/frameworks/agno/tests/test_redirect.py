"""Keys are sent only to the configured host; any other redirect is a failed export."""

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests
from traceai_agno import setup_traceai_exporter
from traceai_agno._http import _same_host_target, follow_same_host
from urllib3.util import parse_url

PATH = "/tracer/v1/traces"


def export_one_span(url):
    provider = setup_traceai_exporter(
        url + PATH,
        headers={"X-Api-Key": "synthetic-api", "X-Secret-Key": "synthetic-secret"},
        set_global=False,
    )
    try:
        provider.get_tracer("t").start_span("s").end()
        provider.force_flush(5000)
    finally:
        provider.shutdown()


@pytest.fixture
def collector():
    """Starts servers that answer PATH with ``redirect`` and anything else with 200."""
    running = []

    def start(redirect=None):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                key = self.headers.get("X-Api-Key")
                server.seen.append((self.command, self.path, body != b"", key))
                server.authorization = self.headers.get("Authorization")
                if redirect and self.path == PATH:
                    self.send_response(redirect[0])
                    self.send_header("Location", redirect[1])
                else:
                    self.send_response(200)
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.seen = []
        server.url = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return server

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [301, 302, 307, 308])
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])  # the second: another port
def test_other_redirect_is_a_failed_export(status, host, collector):
    other = collector()
    first = collector((status, f"http://{host}:{other.server_port}/"))
    export_one_span(first.url)
    assert first.seen == [("POST", PATH, True, "synthetic-api")]
    with pytest.raises(requests.exceptions.RequestException, match="final URL"):
        follow_same_host(requests.Session()).post(first.url + PATH, data=b"x")
    assert other.seen == []


@pytest.mark.parametrize("status", [307, 308])
def test_redirect_on_the_same_host_delivers_the_spans(status, collector, caplog):
    first = collector((status, "/moved"))
    with caplog.at_level(logging.WARNING):
        export_one_span(first.url)
    assert first.seen == [
        ("POST", PATH, True, "synthetic-api"),
        ("POST", "/moved", True, "synthetic-api"),
    ]
    assert caplog.text == ""


def test_redirect_loop_is_a_failed_export(collector):
    first = collector((307, PATH))
    with pytest.raises(requests.exceptions.RequestException, match="final URL"):
        follow_same_host(requests.Session()).post(first.url + PATH, data=b"x")
    assert len(first.seen) == 6


@pytest.mark.parametrize("same_host", [True, False])
@pytest.mark.parametrize("signal", ["", "TRACES_"])
def test_credential_provider_of_opentelemetry_is_used(
    signal, same_host, collector, monkeypatch
):
    common = pytest.importorskip("opentelemetry.exporter.otlp.proto.http._common")

    def provider():
        session = requests.Session()
        session.headers["Authorization"] = "Bearer synthetic"
        return session

    entry_point = SimpleNamespace(load=lambda: provider)
    monkeypatch.setattr(common, "entry_points", lambda **_kwargs: [entry_point])
    monkeypatch.setenv(
        f"OTEL_PYTHON_EXPORTER_OTLP_HTTP_{signal}CREDENTIAL_PROVIDER", "synthetic"
    )
    other = collector()
    location = "/moved" if same_host else f"http://localhost:{other.server_port}/"
    first = collector((307, location))
    export_one_span(first.url)
    paths = [PATH, "/moved"] if same_host else [PATH]
    assert [path for _, path, _, _ in first.seen] == paths
    assert first.authorization == "Bearer synthetic"
    assert other.seen == []


def target_of(url, location):
    # http.client reads a header as latin-1.
    headers = {"Location": location.encode().decode("latin-1")} if location else {}
    return _same_host_target(url, SimpleNamespace(status_code=307, headers=headers))


@pytest.mark.parametrize(
    ("url", "location", "target"),
    [
        ("https://a.example/v1", "/v2", "https://a.example/v2"),
        ("https://a.example/v1", "HTTPS://A.EXAMPLE/v2", "https://a.example/v2"),
        ("https://a.example/v1", "https://a.example:443/", "https://a.example:443/"),
        ("https://[::1]/v1", "https://[::1]/v2", "https://[::1]/v2"),
        ("https://u:p@a.example/v1", "/v2", "https://u:p@a.example/v2"),
        ("http://a.example/v1", "https://a.example/v1", "https://a.example/v1"),
        ("http://a.example:1/v", "https://a.example:1/v", "https://a.example:1/v"),
        ("http://a.example/v1", "https://a.example:8443/v1", None),
        ("http://a.example:4318/v1", "https://a.example/v1", None),
        ("https://a.example/v1", "https://a.example:8443/v1", None),
        ("https://a.example/v1", "http://a.example/v1", None),
        ("https://a.example:8443/v1", "http://a.example:8443/v1", None),
        ("https://a.example/v1", "https://b.example/v1", None),
        ("https://a.example/v1", "//b.example/v1", None),
        ("https://a.example/v1", None, None),
    ],
)
def test_same_host_and_port(url, location, target):
    assert target_of(url, location) == target


@pytest.mark.parametrize(
    "location",
    [
        "https://b.example\\@a.example/",
        "https://b.example\\.a.example/",
        "https://b.example:443\\@a.example/",
        "https:\\\\b.example/",
        "/\\b.example/",
        "\\\\b.example/",
        "https://a.example@b.example/",
        "https://u:p@a.example/",
        "https://a.example@b.example@a.example/",
        "https://b.example%5c@a.example/",
        "https://b.example%40a.example/",
        "https://b.example#@a.example/",
        "https://b.example?@a.example/",
        "https://b.example;@a.example/",
        "https://[a.example]/",
        "https://[::1",
        "https://a.example]@b.example/",
        "https://a\u3002example/",
        "https://b\u3002example/",
        "https://a.example\uff0fb.example/",
        "https://b.example\uff20a.example/",
        "https://a.example%2eb.example/",
        "https://b.example\t@a.example/",
        "https://a.example\t.b.example/",
        "https://b.exa\nmple/",
        "ht\ntps://b.example/",
        " https://b.example/",
        "///b.example/",
        "////b.example/",
        "https:///b.example/",
        "https:/b.example/",
        "https:b.example/",
        "b.example/",
        "https://a.example./",
        "https://a.example.:443/",
        "https://a.example:/",
        "https://a.example:99999/",
        "https://a.example:443:80/",
        "https://a.example,b.example/",
        "https://*.example/",
        "httpx://a.example/",
        "ftp://a.example/",
        "file:///etc/hosts",
    ],
)
def test_odd_address_goes_to_the_same_host_or_nowhere(location):
    target = target_of("https://a.example/v1", location)
    if target is not None:
        assert urlsplit(target).hostname == parse_url(target).host == "a.example"
