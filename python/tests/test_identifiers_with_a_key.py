"""A session, user or conversation id that holds a key: the key is hidden, and two ids stay two ids."""

import re

import pytest

NAMES = ("session.id", "user.id", "gen_ai.conversation.id", "conversation.id")
FIRST, SECOND = ("user of sk-" + letter * 24 for letter in "ab")


@pytest.fixture
def walker():
    from fi_instrumentation.auto import _privacy

    return _privacy._Walker(_privacy._catalog(), ())


@pytest.mark.parametrize("name", NAMES)
def test_a_hand_written_setup_marks_each_id_on_its_own(monkeypatch, name):
    from fi_instrumentation import TraceConfig

    monkeypatch.delenv("FI_SECRET_REDACTION", raising=False)
    monkeypatch.delenv("FI_PII_REDACTION", raising=False)
    config = TraceConfig()
    marks = [config.mask(name, value) for value in (FIRST, FIRST, SECOND)]
    assert marks[0] == marks[1] != marks[2]
    assert re.fullmatch("<API_KEY:[0-9a-f]{12}>", marks[0])
    assert config.mask(name, "u-42") == "u-42"
    assert config.mask("input.value", FIRST) == "user of <API_KEY>"


@pytest.mark.parametrize("name", NAMES)
def test_the_zero_code_agent_marks_each_id_on_its_own(walker, name):
    marks = [walker.attributes({name: value}, session_id=value)[name] for value in (FIRST, FIRST, SECOND)]
    assert marks[0] == marks[1] != marks[2]
    assert re.fullmatch("<redacted:[0-9a-f]{12}>", marks[0])
    # An id without a key, and one that TraceConfig has marked, stay as they are.
    for value in ("u-42", "<API_KEY:3f2a9c1be07d>"):
        assert walker.attributes({name: value}, session_id=value) == {name: value}


def test_a_session_id_of_another_library_is_still_hidden_by_its_name(walker):
    assert walker.attributes({"session.id": FIRST}) == {"session.id": "<redacted>"}
