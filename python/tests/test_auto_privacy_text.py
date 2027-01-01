"""Credentials inside texts on the copy of a span sent to Future AGI, as this release ships it: ordinary text stays whole and
credentials are replaced as in fi-instrumentation-otel 1.5.2, a Bearer token with dots to its end. Every credential in these
texts is made up."""

import json
from pathlib import Path

import pytest

CASES = [json.loads(line) for line in (Path(__file__).parent / "auto_privacy_text.jsonl").read_text("utf-8").splitlines()]
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiI0MjE3In0.Qm9ndXNTaWduYXR1cmVWYWx1ZTEyMw"
KEY = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkq\n-----END PRIVATE KEY-----"


def _exported(value, key="input.value", secrets=()):
    from fi_instrumentation.auto import _privacy

    return _privacy.scrub(value, key, None, secrets)


@pytest.mark.parametrize("case", CASES, ids=range(len(CASES)))
def test_a_text_leaves_as_the_released_version_sends_it(case):
    assert _exported(case["value"], case["key"]) == case["expected"]


@pytest.mark.parametrize("value, expected", [
    ("https://x.example.com/cb#access_token=q8W2e4R6t1Y3&state=7", "https://x.example.com/cb#access_token=<redacted>&state=7"),
    ("open https://x.example.com/token=q8W2e4R6t1Y3/list now", "open https://x.example.com/token=<redacted>/list now"),
    ("https://x.example.com/a?next=/b?token=q8W2e4R6t1Y3&page=2", "https://x.example.com/a?next=/b?token=<redacted>&page=2"),
    # A path without a scheme is a file.
    ("read /data/session_date=2026-01-01/part-0.parquet", "read /data/session_date=2026-01-01/part-0.parquet"),
])
def test_values_in_every_part_of_a_url_are_replaced(value, expected):
    assert _exported(value) == expected


@pytest.mark.parametrize("head, login", [
    ("/token=", "ann:q8W2e4R6t1Y3"),
    ("/token=;", "ann:q8W2e4R6t1Y3"),
    ("https://x.example.com/token=", "ann:q8W2e4R6t1Y3"),
    ("https://x.example.com/cb#token=", "ann:q8W2e4R6t1Y3"),
    ("/cb#token=", "ann:q8W2&e4R6t1Y3"),
    ("/a?b=1?token=", "ann:q8W2&e4R6t1Y3"),
])
def test_the_login_of_an_address_inside_an_address_is_replaced(head, login):
    assert "e4R6t1Y3" not in _exported(json.dumps({"next": head + "https://" + login + "@y.example.com/list"}))


@pytest.mark.parametrize("head", ["https://x.example.com/cb#token=", "https://x.example.com/token=", "https://x.example.com/a?b=1?token="])
@pytest.mark.parametrize("credential, expected", [
    ("Bearer q8W2e4R6t1Y3u5I7", "<redacted>"),
    ("Bearer " + JWT, "Bearer <redacted>"),
    ("Basic Ym9iOmxhZG9rYW0=", "<redacted>"),
    (KEY, "<redacted>"),
], ids=["bearer", "bearer-jwt", "basic", "private-key"])
def test_a_credential_that_runs_past_the_end_of_a_url_is_replaced_whole(head, credential, expected):
    assert _exported("see " + head + credential) == "see " + head + expected


def test_a_query_name_past_the_path_limits_keeps_no_value():
    for name, outcome in (("a" * 1024, "kept"), ("a" * 1025, "value"), ("a." * 32, "kept"), ("a." * 33, "whole")):
        url = "https://example.invalid/search?q=1&" + name + "=1"
        assert _exported(url, "url.full") == {"kept": url, "value": url[:-1] + "<redacted>", "whole": "<redacted>"}[outcome]


@pytest.mark.parametrize("text", [
    "see https://x.example.com/cb#token=%s, then go on",
    "see https://x.example.com/token=%s/list",
    '{"token": "%s", "n": [1,',
    "{'note': '%s'}",
    "a %s b",
])
@pytest.mark.parametrize("secret", ["correct horse battery", 'pa"ss wo\'rd77', "ab/cd+ef==gh99"], ids=["spaces", "quotes", "slashes"])
def test_a_registered_secret_is_replaced_whole(text, secret):
    exported = _exported(text % secret, secrets=(secret,))
    assert not [secret[at:at + 4] for at in range(len(secret) - 3) if secret[at:at + 4] in exported]


def test_the_text_rule_is_read_at_each_call(monkeypatch):
    from fi_instrumentation.auto import _privacy

    count = '{"loginPass": 7}'
    assert _exported(count) == count
    monkeypatch.setattr(_privacy, "_text_rule", True)
    assert _exported("retry password=q8W2e4R6t1Y3") == "retry password=<redacted>"
    assert _exported(count) == '{"loginPass":"<redacted>"}'
    monkeypatch.setattr(_privacy, "_text_rule", False)
    assert _exported(count) == count
