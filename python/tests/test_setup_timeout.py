"""How long the evaluation setup requests of a starting program wait: FI_SETUP_TIMEOUT, else 60 seconds."""
import http.server
import json
import threading
import time
from types import SimpleNamespace

import pytest
import requests
from fi_instrumentation import otel, settings

# The suite's autouse fixtures replace these with mocks; the originals are taken at import time.
GET_TEMPLATE = settings.get_custom_eval_template
CHECK_EXISTS = otel.check_custom_eval_config_exists
REAL_POST = requests.post

SITES = {
    "eval-template": lambda base: GET_TEMPLATE("some-eval", base_url=base),
    "eval-exists": lambda base: CHECK_EXISTS("project", ["tag"], base_url=base),
}


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    for name in ("FI_SETUP_TIMEOUT", "FI_API_KEY", "FI_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def waits(monkeypatch):
    """The timeouts the requests were sent with."""
    seen = []

    def post(url, timeout=None, **kwargs):
        seen.append(timeout)
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"result": {}})

    monkeypatch.setattr(requests, "post", post)
    return seen


@pytest.fixture
def slow_server(monkeypatch):
    """The address of a server that answers after 0.6 s: the headers at once, or everything late."""
    monkeypatch.setattr(requests, "post", REAL_POST)

    class Slow(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"result": {"exists": True}}).encode()
            halfway = self.path.startswith("/halfway")
            if not halfway:
                time.sleep(0.6)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if halfway:
                time.sleep(0.6)
            try:
                self.wfile.write(body)
            except OSError:  # the client stopped waiting
                pass

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


# One number is the limit of requests for the connection, and then for the answer.
@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("setting, expected", [(None, 60), ("", 60), ("120", 120), (" 0.5 ", 0.5), ("1e30", 10**9)])
def test_one_setting_limits_both_waits(site, setting, expected, monkeypatch, waits):
    if setting is not None:
        monkeypatch.setenv("FI_SETUP_TIMEOUT", setting)
    SITES[site]("https://collector.example")
    assert waits == [expected]


@pytest.mark.parametrize("setting", ["soon", "0", "-1", "nan", "inf"])
def test_a_bad_setting_keeps_the_default(setting, monkeypatch, waits, caplog):
    monkeypatch.setenv("FI_SETUP_TIMEOUT", setting)
    SITES["eval-template"]("https://collector.example")
    assert waits == [60]
    assert ["FI_SETUP_TIMEOUT" in record.getMessage() for record in caplog.records] == [True]


def test_a_request_with_its_own_limit_keeps_it(monkeypatch, waits):
    monkeypatch.setenv("FI_SETUP_TIMEOUT", "120")
    otel._post_with_keys("https://collector.example/x", False, timeout=5)
    assert waits == [5]


@pytest.mark.parametrize("path", ["", "/halfway"])
def test_an_answer_within_the_limit_is_used(path, slow_server, monkeypatch):
    monkeypatch.setenv("FI_SETUP_TIMEOUT", "30")
    assert SITES["eval-template"](slow_server + path) == {"exists": True}
    assert SITES["eval-exists"](slow_server + path) is True


@pytest.mark.parametrize("path", ["", "/halfway"])
def test_the_error_of_a_wait_that_ended_names_the_setting(path, slow_server, monkeypatch, capsys):
    monkeypatch.setenv("FI_SETUP_TIMEOUT", "0.2")
    with pytest.raises(ValueError, match="Failed to check custom eval template: .*timed out.*limit is 0.2 seconds; set FI_SETUP_TIMEOUT"):
        SITES["eval-template"](slow_server + path)
    assert SITES["eval-exists"](slow_server + path) is False
    assert "FI_SETUP_TIMEOUT" in capsys.readouterr().err


def test_another_error_does_not_name_the_setting(monkeypatch):
    monkeypatch.setattr(requests, "post", REAL_POST)
    with pytest.raises(ValueError) as raised:
        SITES["eval-template"]("http://127.0.0.1:1")
    assert "FI_SETUP_TIMEOUT" not in str(raised.value)
