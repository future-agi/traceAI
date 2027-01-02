"""Keys are sent only to the configured host; any other redirect is reported as a failure."""

import contextlib
import io
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from traceai_elevenlabs_agents._http import _SameHostRedirect
from traceai_elevenlabs_agents.backfill import BackfillError, fetch_conversation
from traceai_elevenlabs_agents.exporter import ExportError, OTLPJsonExporter


@pytest.fixture
def server():
    """Starts servers that answer with ``redirect``, except for the path ``/moved``."""
    running = []

    def start(redirect=None):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                started.seen.append((self.command, self.headers.get("xi-api-key")))
                if redirect and self.path != "/moved":
                    self.send_response(redirect[0])
                    self.send_header("Location", redirect[1])
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"moved": true}')

            do_POST = do_GET

            def log_message(self, *_args):
                pass

        started = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        started.seen = []
        started.url = "http://127.0.0.1:%d" % started.server_port
        threading.Thread(target=started.serve_forever, daemon=True).start()
        running.append(started)
        return started

    yield start
    for started in running:
        started.shutdown()
        started.server_close()


STATUSES = [301, 302, 303, 307, 308]


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])  # the second: another port
def test_other_redirect_is_a_failure(status, host, server):
    other = server()
    first = server((status, "http://%s:%d/" % (host, other.server_port)))
    with pytest.raises(ExportError, match="final URL as FI_BASE_URL") as info:
        OTLPJsonExporter(first.url, "synthetic-api", "synthetic-secret", timeout=5).export({"resourceSpans": []})
    assert info.value.status == status
    with pytest.raises(BackfillError, match="%d.*final URL as FI_ELEVENLABS_API_BASE_URL" % status):
        fetch_conversation("conv_1", "synthetic-key", first.url, timeout=5)
    assert other.seen == []


@pytest.mark.parametrize("status", STATUSES)
def test_backfill_follows_a_redirect_on_the_same_host(status, server):
    if status == 308 and sys.version_info < (3, 11):
        pytest.skip("urllib follows a 308 from Python 3.11")
    first = server((status, "/moved"))
    assert fetch_conversation("conv_1", "synthetic-key", first.url, timeout=5) == {"moved": True}
    assert first.seen == [("GET", "synthetic-key")] * 2


@pytest.mark.parametrize("status", STATUSES)
def test_export_reports_a_redirect_on_the_same_host(status, server):
    first = server((status, "/moved"))
    with pytest.raises(ExportError, match="final URL"):
        OTLPJsonExporter(first.url, "synthetic-api", "synthetic-secret", timeout=5).export({"resourceSpans": []})
    assert len(first.seen) == 1


def request_after_redirect(url, location):
    """The request that urllib would send next, or None."""
    sent = []

    class Opener:
        def open(self, request, timeout=None):
            sent.append(request)

    handler = _SameHostRedirect()
    handler.parent = Opener()
    request = urllib.request.Request(url)
    request.timeout = 5
    # http.client reads a header as latin-1.
    headers = {"location": location.encode().decode("latin-1")}
    with contextlib.suppress(urllib.error.HTTPError, ValueError):
        handler.http_error_302(request, io.BytesIO(), 307, "", headers)
    return sent[0] if sent else None


@pytest.mark.parametrize(
    ("url", "location", "followed"),
    [
        ("https://a.example/v1", "/v2", True),
        ("https://a.example/v1", "HTTPS://A.EXAMPLE/v2", True),
        ("https://a.example/v1", "https://a.example:443/", True),
        ("http://a.example/v1", "https://a.example/v1", True),
        ("http://a.example:1/v1", "https://a.example:1/v1", True),
        ("http://a.example/v1", "https://a.example:8443/v1", False),
        ("http://a.example:4318/v1", "https://a.example/v1", False),
        ("https://a.example/v1", "https://a.example:8443/v1", False),
        ("https://a.example/v1", "http://a.example/v1", False),
        ("https://a.example:8443/v1", "http://a.example:8443/v1", False),
        ("https://a.example/v1", "https://b.example/v1", False),
        ("https://a.example/v1", "//b.example/v1", False),
    ],
)
def test_same_host_and_port(url, location, followed):
    assert (request_after_redirect(url, location) is not None) == followed


@pytest.mark.parametrize(
    "location",
    [
        "https://b.example\\@a.example/",
        "https://b.example\\.a.example/",
        "https:\\\\b.example/",
        "/\\b.example/",
        "\\\\b.example/",
        "https://a.example@b.example/",
        "https://u:p@a.example/",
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
        "https://a.example:/",
        "https://a.example:99999/",
        "https://a.example:443:80/",
        "https://a.example,b.example/",
        "ftp://a.example/",
        "file:///etc/hosts",
    ],
)
def test_odd_address_goes_to_the_same_host_or_nowhere(location):
    request = request_after_redirect("https://a.example/v1", location)
    # urllib connects to request.host.
    assert request is None or request.host == "a.example"
