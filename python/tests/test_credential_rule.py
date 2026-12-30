"""The shared credential rule on the copy of a span that the zero-code agent sends to Future AGI.

``spec/auto-instrumentation/credential-rule-fixtures.jsonl`` holds the examples of the rule, for every language.
The tests here run them, and add what the examples do not show: known secrets and escapes next to a pair, the
spelling of JSON, and the time a long text takes. Every credential is made up.
"""

import json
import time
from pathlib import Path

import pytest

SPEC = Path(__file__).resolve().parents[2] / "spec" / "auto-instrumentation"
R = "<redacted>"
MEGABYTE = 1_000_000


@pytest.fixture(scope="module")
def privacy():
    from fi_instrumentation.auto import _privacy

    _privacy.scrub("warm up", "input.value")
    return _privacy


def _examples():
    """(id, attribute name, value, expected). A text with a made-up key in it is stored in parts."""
    with open(SPEC / "credential-rule-fixtures.jsonl", encoding="utf-8") as lines:
        for example in map(json.loads, lines):
            value, expected = (example[name] if name in example else "".join(example[name + "_parts"])
                               for name in ("value", "expected"))
            yield example["id"], example["key"], value, expected


def test_every_shared_example_gives_its_exact_result(privacy):
    examples = list(_examples())
    assert len(examples) == 7587
    failures = []
    for number, key, value, expected in examples:
        actual = privacy.scrub(value, key)
        if actual != expected:
            failures.append(f"{number}: {value!r} became {actual!r}, not {expected!r}")
        elif privacy.scrub(actual, key) != actual:
            failures.append(f"{number}: a second pass changes {actual!r}")
    assert not failures, f"{len(failures)} of {len(examples)}: " + "\n".join(failures[:10])


def test_the_word_lists_are_the_shared_ones(privacy):
    assert Path(privacy.WORDS_PATH).read_bytes() == (SPEC / "credential-rule.json").read_bytes()


@pytest.mark.parametrize("text", [
    '{"pass": true, "score": 0.9}',
    '{"score":7,"reason":"The answer names both cities.","pass":"partial"}',
    "Token: the smallest unit a model reads",
    "The key: practice every day",
    "Next token = the most likely word",
    "PASS: 12 tests in 3.4s, session: morning",
    "def load(token: Optional[str] = None, *, key: str = 'id'): ...",
    "password: required, at least 8 characters",
])
def test_ordinary_text_stays_byte_for_byte(privacy, text):
    assert privacy.scrub(text, "output.value") == text


@pytest.mark.parametrize("text, clean", [
    ("DB_PASSWORD=Tr0ub4dor&3 npm start", "DB_PASSWORD=" + R + " npm start"),
    ("login failed: password=hunter2 for bob", "login failed: password=" + R + " for bob"),
    ("Authorization: Bearer abcDEF123.ghi456", "Authorization: " + R),
    ('{"user": "bob", "pass": "swordfish"}', '{"user": "bob", "pass": "' + R + '"}'),
    ("https://bob:hunter2@db.example.com/a?token=abc&page=2", "https://" + R + "@db.example.com/a?token=" + R + "&page=2"),
    ("curl --token q7Xk2LmP9vRt4WzB8nYc https://api.example.com", "curl --token " + R + " https://api.example.com"),
])
def test_a_credential_is_hidden_and_the_text_around_it_stays(privacy, text, clean):
    assert privacy.scrub(text, "input.value") == clean


def test_json_keeps_its_spelling_around_a_hidden_value(privacy):
    body = '{ "api_key": "abc", "n": 2e-01, "path": "a\\/b", "note": "x", "note": "y", "text": "say \\"password=hunter2\\"" }'
    assert privacy.scrub(body, "input.value") == (
        '{ "api_key": "<redacted>", "n": 2e-01, "path": "a\\/b", "note": "x", "note": "y",'
        ' "text": "say \\"password=<redacted>\\"" }')


def test_json_below_the_depth_limit_is_read_as_text(privacy):
    deep = "[" * 40 + '{"token": "abcdef"}' + "]" * 40
    assert privacy.scrub(deep, "input.value") == deep.replace("abcdef", R)
    # Too deep for the JSON parser itself.
    assert privacy.scrub("[" * 200_000, "input.value") == "[" * 200_000


def test_a_private_key_without_its_end_line_ends_the_text(privacy):
    header = "-----BEGIN RSA PRIVATE KEY-----"
    assert privacy.scrub("before " + header + "\nMIIB", "input.value") == "before " + R
    body = '{"a": [{"note": "' + header + '\\nMIIB"}, "later"], "b": 1}'
    clean = privacy.scrub(body, "input.value")
    assert clean == '{"a": [{"note": "' + R + '"}]}'
    assert json.loads(clean) == {"a": [{"note": R}]}


# Known secrets -----------------------------------------------------------------------------------

SECRET = ("FABLE/123",)
ESCAPED = "F\\u0041BLE\\/123"


@pytest.mark.parametrize("text, secrets, clean", [
    ("see FABLE/123 and password=hunter2", SECRET, "see <redacted> and password=<redacted>"),
    ("password=FABLE/123x", SECRET, "password=<redacted>"),
    ("password=hunter2", ("password",), "<redacted>=<redacted>"),
    ("password=hunter2", ("password=",), "<redacted><redacted>"),
    ("password=hunter2", ("password=hun",), R),
    ("https://bob:FABLE/123@h.example.com/p", SECRET, "https://<redacted>@h.example.com/p"),
    # Occurrences that overlap become one placeholder; occurrences that touch stay two.
    ("ABCDEFGHIJ0123456 x", ("ABCDEFGHIJ", "J0123456"), "<redacted> x"),
    ("ABABABABAB q", ("ABABABAB",), "<redacted> q"),
    ("ABCDEFGHIJK0123456 x", ("ABCDEFGHIJ", "K0123456"), "<redacted><redacted> x"),
    # JSON string escapes, valid and broken ones.
    ('pre "' + ESCAPED + '" post', SECRET, 'pre "<redacted>" post'),
    ("xFABLE\\uD83D\\uDE80123y", ("FABLE\U0001F680123",), "x<redacted>y"),
    ('xFABLE\\"\\\\123y', ('FABLE"\\123',), "x<redacted>y"),
    ("x\\uD83D\\u0046ABLE\\/123y", SECRET, "x\\uD83D<redacted>y"),
    ("x\\q" + ESCAPED + "y", SECRET, "x\\q<redacted>y"),
    ("x\\u12" + ESCAPED + "y", SECRET, "x\\u12<redacted>y"),
    ("a FABLE\\\\/123 b", SECRET, "a FABLE\\\\/123 b"),
    # A marker is no part of a secret.
    ("left<redacted>RIGHT", ("left<redacted>RIGHT",), "left<redacted>RIGHT"),
])
def test_known_secrets_in_text_and_in_json(privacy, text, secrets, clean):
    assert privacy.scrub(text, "input.value", None, secrets) == clean
    assert privacy.scrub(clean, "input.value", None, secrets) == clean
    assert json.loads(privacy.scrub(json.dumps({"message": text}), "input.value", None, secrets)) == {"message": clean}


def test_known_secrets_in_names_and_numbers(privacy):
    names = {ESCAPED + " note": "keep", ESCAPED: "first", "FABLE/123": "second"}
    # Two names that become one: the first one's place, and no value.
    assert privacy.scrub(names, secrets=SECRET) == {R + " note": "keep", R: R}
    body = '{"FABLE/123": 1, "id": 1234567890}'
    clean = privacy.scrub(body, "input.value", None, SECRET + ("1234567890",))
    assert json.loads(clean) == {R: 1, "id": R}


def test_the_values_of_credential_named_variables_become_known_secrets(privacy, monkeypatch):
    monkeypatch.setattr(privacy, "_KNOWN", privacy._KnownSecrets())
    monkeypatch.setattr(privacy.os, "environ", {
        "A_API_TOKEN": "SYNTHETIC_FIRST_1122",
        ".".join(["x"] * 40): "SYNTHETIC_DEEP_1122",  # a name too deep to read counts as one
        "DB_PASS": "SYNTHETIC_LAST_1122",
        "MODEL_NAME": "SYNTHETIC_MODEL_1122",
        "PINK_THEME": "SYNTHETIC_THEME_1122",
    })
    privacy.seed_known_secrets()
    assert set(privacy._KNOWN.snapshot()) == {"SYNTHETIC_FIRST_1122", "SYNTHETIC_DEEP_1122", "SYNTHETIC_LAST_1122"}


@pytest.mark.parametrize("text, clean", [
    ("go https:\\/\\/user:pass@host/ now", "go https:\\/\\/<redacted>@host/ now"),
    ("https:\\/\\/h.example.com\\/p?s\\u0069g=demo&model=ok", "https:\\/\\/h.example.com\\/p?s\\u0069g=<redacted>&model=ok"),
    ('{\\"db_password\\": \\"hunter2\\"', '{\\"db_password\\": \\"<redacted>\\"'),
    ("next=password%3Dhunter2%26page%3D2", "next=password%3D<redacted>%26page%3D2"),
    ("&quot;password&quot;: &quot;hunter2&quot;", "&quot;password&quot;: &quot;<redacted>&quot;"),
])
def test_escaped_text_keeps_its_escapes(privacy, text, clean):
    assert privacy.scrub(text, "input.value") == clean


# Time --------------------------------------------------------------------------------------------

LONG_TEXTS = {
    "pairs on one line": "key=value a: b, ",
    "names without a value": "password:\n",
    "a name in every sentence": "password: the user asks ",
    "names of names": "key=",
    "colons": "x:",
    "open brackets": "password=[",
    "open quotes": "password=' ",
    "slashes and users": "a/b://c@",
    "schemes": "a:b://a:b/",
    "cookies": "cookie: theme=dark ",
    "settings": "PASSWORD=ab cd ",
    "headers": "Authorization: Bearer ",
    "flags": "--token x ",
    "private keys": "-----BEGIN PRIVATE KEY----- ",
    "other private keys": "-----BEGIN PGP PRIVATE KEY BLOCK-----\na: b\n",
    "escaped quotes": '\\"token\\": ',
    "percent escapes": "%74oken%3D",
    "tags": "<password>",
    "curl": "curl -u ",
    "sentences": "password is x ",
    "one word": "a",
    "letters and digits": "a1B2c3D4",
}


@pytest.mark.parametrize("name", sorted(LONG_TEXTS))
def test_the_work_grows_with_the_length_of_the_text(privacy, name):
    """Twice the text takes about twice the time, whatever it is made of; a text that needs more is hidden whole."""
    def seconds(size):
        text = (LONG_TEXTS[name] * (size // len(LONG_TEXTS[name]) + 1))[:size]
        best = None
        for _ in range(3):
            start = time.process_time()
            privacy.scrub(text, "input.value")
            elapsed = time.process_time() - start
            best = elapsed if best is None else min(best, elapsed)
        return best

    short, long = seconds(50_000), seconds(200_000)
    assert long < 0.5 + 8 * short, f"{short:.3f}s for 50,000 characters, {long:.3f}s for 200,000"


def test_a_long_prompt_is_read_whole(privacy):
    """No limit cuts a prompt of a megabyte: the credential at its end is found, and every other word stays."""
    sentence = "The keynote began with a story: a small team, one question. What does a token: the smallest unit, mean?\n"
    text = sentence * (MEGABYTE // len(sentence))
    assert privacy.scrub(text + "DB_PASSWORD=Tr0ub4dor&3", "input.value") == text + "DB_PASSWORD=" + R
    body = json.dumps({"messages": [{"role": "user", "content": text + "DB_PASSWORD=Tr0ub4dor&3"}]})
    assert json.loads(privacy.scrub(body, "input.value")) == {
        "messages": [{"role": "user", "content": text + "DB_PASSWORD=" + R}]}
