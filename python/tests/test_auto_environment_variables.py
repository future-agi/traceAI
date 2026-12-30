"""Which environment variables the zero-code agent reads as secrets, from the cases all agents share."""

import json
from pathlib import Path

import pytest

CASES = json.loads((Path(__file__).resolve().parents[2] / "spec" / "auto-instrumentation"
                    / "environment-variables.json").read_text(encoding="utf-8"))


@pytest.fixture
def seeded(monkeypatch):
    """Seeds from ``environ`` only and returns how ``text`` is exported afterwards."""
    from fi_instrumentation.auto import _privacy

    def export(environ, text):
        monkeypatch.setattr(_privacy, "_KNOWN", _privacy._KnownSecrets())
        monkeypatch.setattr(_privacy.os, "environ", environ)
        _privacy.seed_known_secrets()
        return _privacy.scrub(text, "input.value", None, _privacy._KNOWN.snapshot())

    return export


@pytest.mark.parametrize("name, value", [(row["name"], row["value"]) for row in CASES["secret"]])
def test_the_value_of_a_secret_variable_is_replaced(seeded, name, value):
    assert seeded({name: value}, f"open {value} now") == "open <redacted> now"


@pytest.mark.parametrize("name, value", [(row["name"], row["value"]) for row in CASES["not_secret"]])
def test_the_value_of_any_other_variable_stays_readable(seeded, name, value):
    assert seeded({name: value}, f"open {value} now") == f"open {value} now"


def test_paths_below_the_current_folder_stay_readable(seeded):
    environ = {"PWD": "/home/me/my-app", "OPENAI_API_KEY": "synthetic-provider-key"}
    text = 'File "/home/me/my-app/src/main.py", line 4, with synthetic-provider-key'
    assert seeded(environ, text) == 'File "/home/me/my-app/src/main.py", line 4, with <redacted>'
