"""A session, user or conversation id that holds a key: the key is hidden, and two ids stay two ids."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from fi_instrumentation import TraceConfig
from fi_instrumentation.auto import _privacy
from fi_instrumentation.instrumentation import _id_marker
from fi_instrumentation.otel import _with_fi_auth_headers

NAMES = ("session.id", "user.id", "gen_ai.conversation.id", "conversation.id")
FIRST, SECOND = ("user of sk-" + letter * 24 for letter in "ab")
SPEC = Path(__file__).resolve().parents[2] / "spec" / "auto-instrumentation" / "id-marker.json"
EXAMPLES = json.loads(SPEC.read_text(encoding="utf-8"))["examples"]


@pytest.fixture(autouse=True)
def process_without_a_key(monkeypatch):
    for name in ("FI_SECRET_REDACTION", "FI_PII_REDACTION", "FI_SECRET_KEY", "FI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_id_marker, "_secret_key", "")
    monkeypatch.setattr(_id_marker, "_api_key", "")


@pytest.fixture
def walker():
    return _privacy._Walker(_privacy._catalog(), ())


def mark(value, name="session.id"):
    return TraceConfig().mask(name, value)


@pytest.mark.parametrize("name", NAMES)
def test_a_hand_written_setup_marks_each_id_on_its_own(name):
    marks = [mark(value, name) for value in (FIRST, FIRST, SECOND)]
    assert marks[0] == marks[1] != marks[2]
    assert re.fullmatch("<API_KEY:[0-9a-f]{12}>", marks[0])
    assert mark("u-42", name) == "u-42"
    assert mark(FIRST, "input.value") == "user of <API_KEY>"


@pytest.mark.parametrize("name", NAMES)
def test_the_zero_code_agent_marks_each_id_on_its_own(walker, name):
    marks = [walker.attributes({name: value}, session_id=value)[name] for value in (FIRST, FIRST, SECOND)]
    assert marks[0] == marks[1] != marks[2]
    assert re.fullmatch("<redacted:[0-9a-f]{12}>", marks[0])
    # An id without a key, and one that TraceConfig has marked, stay as they are.
    for value in ("u-42", "<API_KEY:3f2a9c1be07d>"):
        assert walker.attributes({name: value}, session_id=value) == {name: value}


@pytest.mark.parametrize("name", NAMES)
def test_the_zero_code_agent_marks_an_id_with_the_value_of_a_key_variable(name):
    walker = _privacy._Walker(_privacy._catalog(), ("acme-prod-key-2026",))
    marks = [walker.attributes({name: value}, session_id=value)[name]
             for value in ("chat-1:acme-prod-key-2026", "chat-1:acme-prod-key-2026", "chat-2:acme-prod-key-2026")]
    assert marks[0] == marks[1] != marks[2]
    assert re.fullmatch("<redacted:[0-9a-f]{12}>", marks[0])


def test_a_session_id_of_another_library_is_still_hidden_by_its_name(walker):
    assert walker.attributes({"session.id": FIRST}) == {"session.id": "<redacted>"}


@pytest.mark.parametrize("example", EXAMPLES, ids=[example["expected"] for example in EXAMPLES])
def test_the_shared_examples(monkeypatch, walker, example):
    monkeypatch.setenv("FI_SECRET_KEY", example["secret_key"])
    monkeypatch.setenv("FI_API_KEY", example["api_key"])
    value = "".join(example["id_parts"]) + example.get("repeat", "") * example.get("times", 0)
    assert mark(value) == f"<API_KEY:{example['expected']}>"
    assert walker.attributes({"user.id": value}) == {"user.id": f"<redacted:{example['expected']}>"}


def other_process(**keys):
    environment = {name: value for name, value in os.environ.items() if not name.startswith("FI_")}
    program = f"from fi_instrumentation import TraceConfig; print(TraceConfig().mask('session.id', {FIRST!r}))"
    return subprocess.run([sys.executable, "-c", program], env={**environment, **keys}, check=True,
                          capture_output=True, text=True, timeout=120).stdout.strip().splitlines()[-1]


def test_processes_with_the_same_key_write_the_same_marker(monkeypatch):
    monkeypatch.setenv("FI_SECRET_KEY", "synthetic-secret-key")
    first, second = other_process(FI_SECRET_KEY="synthetic-secret-key"), other_process(FI_SECRET_KEY="another-secret-key")
    assert first == mark(FIRST) != second


def test_processes_without_a_key_write_different_markers():
    marks = {other_process(), other_process(), mark(FIRST)}
    assert len(marks) == 3
    assert all(re.fullmatch("<API_KEY:[0-9a-f]{12}>", item) for item in marks)


def test_a_key_that_is_set_after_the_start_counts_from_then_on(monkeypatch):
    without = mark(FIRST)
    assert mark(FIRST) == without
    monkeypatch.setenv("FI_SECRET_KEY", "synthetic-secret-key")
    assert mark(FIRST) == "<API_KEY:cdbea73ad51c>" != without


def test_the_keys_given_in_code_go_before_the_variables(monkeypatch, walker):
    monkeypatch.setenv("FI_SECRET_KEY", "another-secret-key")
    _with_fi_auth_headers({"X-Api-Key": "synthetic-api-key", "X-Secret-Key": b"synthetic-secret-key"})
    assert mark(FIRST) == "<API_KEY:cdbea73ad51c>"
    # The zero-code agent of the same process, and an exporter to another service with a key of its own.
    assert walker.attributes({"user.id": FIRST}) == {"user.id": "<redacted:cdbea73ad51c>"}
    _with_fi_auth_headers({"x-api-key": "key-of-another-service"})
    assert mark(FIRST) == "<API_KEY:cdbea73ad51c>"


def test_the_zero_code_start_gives_its_keys(monkeypatch):
    monkeypatch.setattr(_privacy, "_KNOWN", _privacy._KnownSecrets())
    _privacy.seed_known_secrets("synthetic-api-key", "synthetic-secret-key")
    assert mark(FIRST) == "<API_KEY:cdbea73ad51c>"


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
@pytest.mark.parametrize("key", [None, "synthetic-secret-key"])
def test_forked_workers_write_the_marker_of_their_parent(key):
    program = f"""
import os
from fi_instrumentation import TraceConfig
if os.fork() == 0:
    print(TraceConfig().mask("session.id", {FIRST!r}), flush=True)
    os._exit(0)
os.wait()
print(TraceConfig().mask("session.id", {FIRST!r}))
"""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("FI_")}
    output = subprocess.run([sys.executable, "-W", "ignore", "-c", program], check=True, capture_output=True, text=True,
                            env={**environment, **({"FI_SECRET_KEY": key} if key else {})}, timeout=120).stdout
    child, parent = output.split()
    assert child == parent
    assert re.fullmatch("<API_KEY:[0-9a-f]{12}>", child)


def test_long_ids_that_differ_at_the_end_stay_two_ids(walker):
    long_ids = [FIRST + " " + "x" * 200_000 + end for end in "12"]
    assert len({mark(value) for value in long_ids}) == 2
    assert len({walker.attributes({"user.id": value})["user.id"] for value in long_ids}) == 2


def test_ids_that_are_not_a_text():
    assert mark(42) == 42
    assert mark(True) is True
    assert mark(b"u-42") == b"u-42"
    assert mark(["u-42", "u-43"]) == ["u-42", "u-43"]
    assert mark(FIRST.encode()) == mark(FIRST).encode() != mark(SECOND.encode())
    assert mark(("u-42", FIRST)) == ("u-42", mark(FIRST))
