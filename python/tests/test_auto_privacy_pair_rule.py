"""The pair rule groups of the shared privacy spec on the copy of a span sent to Future AGI.

Each test covers one rule group of the spec (the credential-named pair rule in text, whole-URL values, URL pairs after '#', a second '?'
and in the path, the extended name vocabulary, JSON quoted names, map keys, the name depth limit, fail-closed bounds, and the time bound).
The expected values are the spec reference's output for the same input; every value is synthetic. ``framed=False`` is free text.
"""

import time

import pytest

PARAMS = "value, path, framed, secrets, expected"


@pytest.fixture(autouse=True)
def text_rule(monkeypatch):
    """The text rule is on for every test of this file; what a release with the rule off sends is in test_auto_privacy_text.py."""
    from fi_instrumentation.auto import _privacy

    monkeypatch.setattr(_privacy, "_text_rule", True)


def _check(value, path, framed, secrets, expected):
    from fi_instrumentation.auto import _privacy

    assert _privacy.scrub(value, path, None, secrets, framed=framed) == expected
    # The output is stable: scrubbing it again changes nothing.
    assert _privacy.scrub(expected, path, None, secrets, framed=framed) == expected


@pytest.mark.parametrize(PARAMS, [
        ('login failed: password=SYNTHETIC_PRIVATE_1122 for user', '', False, (),
         'login failed: password=<redacted>'),
        ('api_key=<redacted> then x', '', False, (),
         'api_key=<redacted>'),
        ('note token: SYNTHETIC_PRIVATE_1122;rest ok', '', False, (),
         'note token: <redacted>'),
        ('secret=a b c SYNTHETIC_PRIVATE_1122 end', '', False, (),
         'secret=<redacted>'),
        ('x-api-key=SYNTHETIC_PRIVATE_1122&other=1', '', False, (),
         'x-api-key=<redacted>'),
        ('{"msg": "retry password=SYNTHETIC_PRIVATE_1122 now"}', 'input.value', True, (),
         '{"msg":"retry password=<redacted>"}'),
        ('dbpassword = SYNTHETIC_PRIVATE_1122', '', False, (),
         'dbpassword = <redacted>'),
        ('seen SYNTHETIC_PRIVATE_1122 then password=SYNTHETIC_PRIVATE_1122 tail', '', False, ('SYNTHETIC_PRIVATE_1122',),
         'seen <redacted> then password=<redacted>'),
])
def test_pair_rule_to_true_value_end(value, path, framed, secrets, expected):
    """Pair rule: a credential-named name=value or name: value runs to the true end of its value."""
    _check(value, path, framed, secrets, expected)


@pytest.mark.parametrize(PARAMS, [
        ('https://example.test/a/b?next=password%3DSYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/a/b?next=password%3D<redacted>'),
        ('https://example.test/?q=x&redirect=https://example.test/?password=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/?q=x&redirect=https://example.test/?password=<redacted>'),
        ('https://example.test/a?x=1&token=SYNTHETIC_PRIVATE_1122&note=password=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/a?x=1&token=<redacted>&note=password=<redacted>'),
        ('https://example.test/a?q=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl&note=password=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/a?q=<redacted>&note=password=<redacted>'),
        ('https://user:SYNTHETIC_PRIVATE_1122@example.test/p/password=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://<redacted>@example.test/p/password=<redacted>'),
        ('https://example.test/a;password=SYNTHETIC_PRIVATE_1122?x=1', '', True, (),
         'https://example.test/a;password=<redacted>?x=1'),
])
def test_whole_url_pair_rule_skips_only_catalog_spans(value, path, framed, secrets, expected):
    """Whole-URL value: the pair rule runs over the URL text and skips only spans the catalog itself replaced."""
    _check(value, path, framed, secrets, expected)


@pytest.mark.parametrize(PARAMS, [
        ('https://example.test/page#password=SYNTHETIC_PRIVATE_1122&a=1', '', True, (),
         'https://example.test/page#password=<redacted>&a=1'),
        ('https://example.test/p?a=1?password=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/p?a=1?password=<redacted>'),
        ('https://example.test/password=SYNTHETIC_PRIVATE_1122/x', '', True, (),
         'https://example.test/password=<redacted>/x'),
        ('https://example.test/password%3DSYNTHETIC_PRIVATE_1122/x', '', True, (),
         'https://example.test/password%3D<redacted>/x'),
        ('see https://example.test/p#token=SYNTHETIC_PRIVATE_1122 ok', '', False, (),
         'see https://example.test/p#token=<redacted>'),
        ('see https://example.test/p?a=1?secret=SYNTHETIC_PRIVATE_1122 ok', '', False, (),
         'see https://example.test/p?a=1?secret=<redacted>'),
        ('see https://example.test/password=SYNTHETIC_PRIVATE_1122/x ok', '', False, (),
         'see https://example.test/password=<redacted>'),
])
def test_url_pairs_after_fragment_second_query_and_path(value, path, framed, secrets, expected):
    """URL pairs after '#', after a second '?' and as a path segment are replaced like query pairs, as URL values and inside text."""
    _check(value, path, framed, secrets, expected)


@pytest.mark.parametrize(PARAMS, [
        ('https://example.test/?dbPass=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/?dbPass=<redacted>'),
        ('https://example.test/#user-pin=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/#user-pin=<redacted>'),
        ('https://example.test/pass=SYNTHETIC_PRIVATE_1122/x', '', True, (),
         'https://example.test/pass=<redacted>/x'),
        ('SYNTHETIC_PRIVATE_1122', 'db.pwd', True, (),
         '<redacted>'),
        ('SYNTHETIC_PRIVATE_1122', 'X-Pin', True, (),
         '<redacted>'),
        ('{"passphrase": "SYNTHETIC_PRIVATE_1122"}', 'input.value', True, (),
         '{"passphrase":"<redacted>"}'),
        ({'passcode': 'SYNTHETIC_PRIVATE_1122'}, 'input.value', True, (),
         {'passcode': '<redacted>'}),
        ('run passwd=SYNTHETIC_PRIVATE_1122 now', '', False, (),
         'run passwd=<redacted>'),
        ('a db.pwd: SYNTHETIC_PRIVATE_1122 b', '', False, (),
         'a db.pwd: <redacted>'),
])
def test_vocabulary_pwd_pass_passphrase_passwd_passcode_pin(value, path, framed, secrets, expected):
    """pwd, pass, passphrase, passwd, passcode and pin count as credential names at every site."""
    _check(value, path, framed, secrets, expected)


@pytest.mark.parametrize(PARAMS, [
        ('note: "password": "SYNTHETIC_PRIVATE_1122" and more', '', False, (),
         'note: "password": "<redacted>" and more'),
        ("note: 'password': 'SYNTHETIC_PRIVATE_1122' tail ok", '', False, (),
         "note: 'password': '<redacted>' tail ok"),
        ('note: \\"password\\": \\"SYNTHETIC_PRIVATE_1122\\" tail ok', '', False, (),
         'note: \\"password\\": \\"<redacted>\\" tail ok'),
        ('note: &quot;password&quot;: &quot;SYNTHETIC_PRIVATE_1122&quot; tail ok', '', False, (),
         'note: &quot;password&quot;: &quot;<redacted>&quot; tail ok'),
        ('note: "pin": 123456, "x": 1 tail ok', '', False, (),
         'note: "pin": "<redacted>", "x": 1 tail ok'),
        ('note: "pin": 123456} tail', '', False, (),
         'note: "pin": "<redacted>"} tail'),
        ('note: "token": true, next', '', False, (),
         'note: "token": "<redacted>", next'),
        ('note: "token": null] end', '', False, (),
         'note: "token": "<redacted>"] end'),
        ('note: "token": {"a": "SYNTHETIC_PRIVATE_1122", "b": 1} after', '', False, (),
         'note: "token": "<redacted>"'),
        ('note: "token": [1, "SYNTHETIC_PRIVATE_1122"] after', '', False, (),
         'note: "token": "<redacted>"'),
        ('note: "token": SYNTHETIC_PRIVATE_1122 and words, more', '', False, (),
         'note: "token": "<redacted>"'),
        ('note: "password": "a\\"bSYNTHETIC_PRIVATE_1122" tail ok', '', False, (),
         'note: "password": "<redacted>" tail ok'),
])
def test_json_quoted_names_value_end(value, path, framed, secrets, expected):
    """JSON quoted names: a quoted value ends at its closing quote, a scalar before , } ] or the end, anything else is prose."""
    _check(value, path, framed, secrets, expected)


@pytest.mark.parametrize(PARAMS, [
        ({'https://example.test/?password=SYNTHETIC_PRIVATE_1122': 1, 'k': 2}, 'input.value', True, (),
         {'https://example.test/?password=<redacted>': '<redacted>', 'k': 2}),
        ({'password=SYNTHETIC_PRIVATE_1122': 'v', 'ok': 'w'}, 'input.value', True, (),
         {'password=<redacted>': '<redacted>', 'ok': 'w'}),
        ({'a password=SYNTHETIC_PRIVATE_1122': 'v1', 'a password=SYNTHETIC_PRIVATE_11222': 'v2', 'z': '3'}, 'input.value', True, (),
         {'a password=<redacted>': '<redacted>', 'z': '3'}),
        ({'https://example.test/?token=a1': 'v', 'https://example.test/?token=b2': 'w'}, 'input.value', True, (),
         {'https://example.test/?token=<redacted>': '<redacted>'}),
        ('{"x password=SYNTHETIC_PRIVATE_1122": "v1", "x password=SYNTHETIC_PRIVATE_112": "v2", "z": "3"}', 'input.value', True, (),
         '{"x password=<redacted>":"<redacted>","z":"3"}'),
])
def test_map_keys_go_through_text_rules(value, path, framed, secrets, expected):
    """Map keys go through the export text rules; keys that collide after scrubbing keep one key with the placeholder value."""
    _check(value, path, framed, secrets, expected)


@pytest.mark.parametrize(PARAMS, [
        ('x', 'a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a', True, (),
         '<redacted>'),
        ('x', 'a[1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1]', True, (),
         '<redacted>'),
        ({'k': 'v'}, 'a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a', True, (),
         '<redacted>'),
        ('see a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a=SYNTHETIC_PRIVATE_1122 tail', '', False, (),
         '<redacted>'),
        ('see a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a.a: SYNTHETIC_PRIVATE_1122', '', False, (),
         '<redacted>'),
])
def test_depth_over_limit_redacts_whole_value(value, path, framed, secrets, expected):
    """More than limits.max_depth name components make the whole exported value the placeholder."""
    _check(value, path, framed, secrets, expected)


@pytest.mark.parametrize(PARAMS, [
        ('x aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=SYNTHETIC_PRIVATE_1122 tail', '', False, (),
         'x aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=<redacted>'),
        ('x passwordaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=SYNTHETIC_PRIVATE_1122 tail', '', False, (),
         'x passwordaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=<redacted>'),
        ('https://example.test/p?a?????????=SYNTHETIC_PRIVATE_1122&b=1', '', True, (),
         'https://example.test/p?a?????????=<redacted>&b=1'),
        ('https://example.test/p?aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/p?aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa=<redacted>'),
        ('https://example.test/p?q=1??????????=SYNTHETIC_PRIVATE_1122', '', True, (),
         'https://example.test/p?q=1??????????=<redacted>'),
])
def test_bounds_fail_closed(value, path, framed, secrets, expected):
    """A pair name past its 128-character window, or a name after '?' with more than 8 '?', is undecided: its value is replaced."""
    _check(value, path, framed, secrets, expected)


# 1.6M characters of each unit, repeated. The first four run as free text and as a whole URL; the
# others are the spec's timing shapes for name gaps, escapes, --name line breaks, single-dash flags
# and quoted names with '=', and run as free text. Each scrub must finish within TIME_BOUND seconds:
# the reads are linear, and on one core of a CI runner the slowest input takes about five seconds.
TIME_BOUND = 20
ADVERSARIAL_SIZE = 1_600_000
ADVERSARIAL_UNITS = {
    "question_runs": "a" * 120 + "?" * 9 + "=",
    "equals_runs": "x=" * 64,
    "colon_runs": ":" * 64 + "x",
    "long_names": "n" * 200 + "=",
}
ADVERSARIAL_TEXT_UNITS = {
    "gap_encoded": "a \t %3D",
    "encoded_gap_json": "a" + "\\t" * 60 + ":",
    "readback_hex": "ab%41%42%43cd%3D",
    "line_break_escapes": "--token\n" + "%41" * 40 + "=v ",
    "line_break_word": "--token\nv ",
    "single_dash": "-token v ",
    "word_separators": "--token a=b:c%3Dd ",
    "quoted_equals": '"model"=v ',
}


def _repeat(unit):
    return (unit * (ADVERSARIAL_SIZE // len(unit) + 1))[:ADVERSARIAL_SIZE]


def _timed(value, framed):
    from fi_instrumentation.auto import _privacy

    start = time.perf_counter()
    _privacy.scrub(value, "", None, (), framed=framed)
    return time.perf_counter() - start


@pytest.mark.parametrize("framed", [False, True], ids=["free_text", "whole_url"])
def test_adversarial_input_is_scrubbed_in_bounded_time(framed):
    """1.6M characters of adversarial input finish within TIME_BOUND seconds.

    This one may already pass before the pair rule is ported: it guards the new rule against super-linear scans.
    """
    units = dict(ADVERSARIAL_UNITS, **({} if framed else ADVERSARIAL_TEXT_UNITS))
    for label, unit in units.items():
        text = _repeat(unit)
        elapsed = _timed("https://example.test/p?" + text if framed else text, framed)
        print("%s framed=%s: %.2fs" % (label, framed, elapsed))
        assert elapsed < TIME_BOUND, (label, framed, elapsed)


def test_an_environment_name_past_the_depth_limit_does_not_stop_the_known_secrets(monkeypatch):
    """Each credential-named environment value is registered; a name of more than limits.max_depth components is not read,
    so its value is registered too (fail closed), and the names after it are still read."""
    from fi_instrumentation.auto import _privacy

    monkeypatch.setattr(_privacy, "_KNOWN", _privacy._KnownSecrets())
    monkeypatch.setattr(_privacy.os, "environ", {
        "A_API_TOKEN": "SYNTHETIC_ENV_FIRST_1122",
        ".".join(["x"] * 40): "SYNTHETIC_ENV_DEEP_1122",
        "Z_API_TOKEN": "SYNTHETIC_ENV_LAST_1122",
        "MODEL_NAME": "SYNTHETIC_ENV_MODEL_1122",
    })
    _privacy.seed_known_secrets()
    known = set(_privacy._KNOWN.snapshot())
    assert {"SYNTHETIC_ENV_FIRST_1122", "SYNTHETIC_ENV_DEEP_1122", "SYNTHETIC_ENV_LAST_1122"} <= known
    assert "SYNTHETIC_ENV_MODEL_1122" not in known


# The value shapes read whitespace as str.isspace, word characters as Python's re (combining marks, joiners and connector
# punctuation are none), and the i flag with Unicode case folding. Each expected text is the spec reference's output.
@pytest.mark.parametrize("value, expected", [
    ("́sk-TAIL1abcdefghijklmnopq", "́<redacted>"),
    ("Baſic TAIL2abcdefgh", "<redacted>"),
    ("‍AKIATAIL3ABCDEFGHIJK‌", "‍<redacted>‌"),
    ("‿eyJTAIL4abcd.TAIL4efgh.TAIL4ijkl", "‿<redacted>"),
    ("Bearer TAIL5abcdefgh", "<redacted>"),
    ("BEARER TAIL6abcdefgh̶", "<redacted>̶"),
    ("٣sk-TAIL7abcdefghijklmnopq", "٣sk-TAIL7abcdefghijklmnopq"),
    ("Basic TAIL8abcdefgh", "<redacted>"),
])
@pytest.mark.parametrize("path, framed", [("", False), ("output.value", True)])
def test_value_shapes_read_unicode_as_the_reference_does(value, expected, path, framed):
    _check(value, path, framed, (), expected)


# A JSON value followed by more text is no structured JSON: the whole string goes through the text rules.
@pytest.mark.parametrize("value", [
    "{} password=TAILV tail", "[1] token: TAILV", '{"a":1} trailing password=TAILV', '{"a":"x"} password=TAILV',
    "{}api_keydata:TAILVTAILV",
])
def test_json_followed_by_text_keeps_no_marker(value):
    import json

    from fi_instrumentation.auto import _privacy

    for path in ("", "input.value", "output.value", "http.url"):
        for framed in (True, False):
            assert "TAILV" not in _privacy.scrub(value, path, None, (), framed=framed)
    assert "TAILV" not in json.dumps(_privacy.scrub(json.dumps({"m": value}), "input.value"))
    assert "TAILV" not in json.dumps(_privacy.scrub({"m": value}, "input.value"))


# Known secrets are applied one at a time, longest first, as the reference applies them: a credential name that an
# overlapping or touching secret does not cover stays readable, and the value after it is replaced. The overlap union then
# writes each run of overlapping secret occurrences as one placeholder, over the part of the name a secret held too (the
# reference's escaped-spelling-joined-pair-protect-1 and -2 rows; the third row is derived from the same rule).
@pytest.mark.parametrize("value, secrets, expected", [
    ("D1XDZ11Bauth=TAILV6", ("XDZ11Bau", "D1XDZ11B"), "<redacted>th=<redacted>"),
    ("note YXXBDC1api_key: TAILV43 tail", ("api_key:", "YXXBDC1ap"), "note <redacted> <redacted>"),
    ("x AAAA-BBBB-01-CCCC password=TAILV7 y", ("AAAA-BBBB-01", "BBBB-01-CCCC"), "x <redacted> password=<redacted>"),
])
def test_overlapping_known_secrets_leave_the_credential_pair_readable(value, secrets, expected):
    _check(value, "", False, secrets, expected)


# a JSON-escaped '=' or ':' in prose (a backslash run, at any depth, and u003d, u003D, u003a or u003A) is a pair separator,
# read by a sweep that runs once on each final exported string, after every other step, so one pass hides the value. The rows are the
# shared spec rows
# (pair-rule-escaped-sep-*), each run as free text and as the "message" of a JSON body. The texts are built from a backslash constant and
# plain text.
BS = "\\"
ESCAPED_QUOTE = BS + '"'
EQ, EQ_UPPER, CO, CO_UPPER = BS + "u003d", BS + "u003D", BS + "u003a", BS + "u003A"
R = "<redacted>"
ESCAPED_SEP_ROWS = (
    ("quoted-equals", "cfg " + ESCAPED_QUOTE + "password" + EQ + '" TAILV', "cfg " + ESCAPED_QUOTE + "password" + EQ + R),
    ("quoted-equals-upper", "cfg " + ESCAPED_QUOTE + "password" + EQ_UPPER + '" TAILV', "cfg " + ESCAPED_QUOTE + "password" + EQ_UPPER + R),
    ("quoted-colon", "log " + ESCAPED_QUOTE + "note token" + CO + '" TAILV', "log " + ESCAPED_QUOTE + "note token" + CO + R),
    ("quoted-colon-upper", "log " + ESCAPED_QUOTE + "note token" + CO_UPPER + '" TAILV', "log " + ESCAPED_QUOTE + "note token" + CO_UPPER + R),
    ("bare-equals", "log password" + EQ + "TAILV then more", "log password" + EQ + R),
    ("bare-colon", "log api_key" + CO + " TAILV then more", "log api_key" + CO + " " + R),
    ("double-backslash", "log password" + BS + EQ + "TAILV then more", "log password" + BS + EQ + R),
    ("value-end", "log token" + EQ + "TAILV, model=keep", "log token" + EQ + R + ", model=keep"),
    ("list-header", "log cookie" + CO + " a=1; b=TAILX\nthen more", "log cookie" + CO + " " + R + "\nthen more"),
    ("quoted-name", "log " + ESCAPED_QUOTE + "password" + ESCAPED_QUOTE + EQ + "TAILV then more",
     "log " + ESCAPED_QUOTE + "password" + ESCAPED_QUOTE + EQ + R),
    ("json-in-json", '{"m":"cfg ' + BS * 3 + '"password' + BS * 2 + "u003d" + BS + '" TAILV"}',
     '{"m":"cfg ' + BS * 3 + '"password' + BS * 2 + "u003d" + R + '"}'),
    ("fragment", "x " + ESCAPED_QUOTE + "pre " + ESCAPED_QUOTE + " token" + BS + EQ + ESCAPED_QUOTE + "TAILV end",
     "x " + ESCAPED_QUOTE + "pre " + ESCAPED_QUOTE + " token" + BS + EQ + R),
    ("control-name", "log model" + EQ + "keep then more", "log model" + EQ + "keep then more"),
    ("control-other-escape", "log password" + BS + "u003bTAILV then more", "log password" + BS + "u003bTAILV then more"),
    ("control-quoted-model", "cfg " + ESCAPED_QUOTE + "model" + EQ + '" keep', "cfg " + ESCAPED_QUOTE + "model" + EQ + '" keep'),
)


def test_escaped_sep_escaped_separator_width():
    from fi_instrumentation.auto import _privacy

    width = _privacy._escaped_separator_width
    for tail in ("u003d", "u003D", "u003a", "u003A"):
        assert width("a" + BS + tail + "x", 1) == 6
        assert width(BS * 2 + tail, 0) == 7
        assert width(BS * 3 + tail, 0) == 8
        assert width(BS * 2 + tail, 1) == 6
        assert width(tail, 0) == 0
        # _separator_at is unchanged: a backslash is no separator.
        assert _privacy._separator_at(BS + tail, 0) == 0
    for text in (BS + "u003b", BS + "u003", BS + "U003d", BS + "u0030", BS + "u002d", BS, "=", "", BS + " u003d"):
        assert width(text, 0) == 0, text


@pytest.mark.parametrize("label, text, clean", ESCAPED_SEP_ROWS, ids=[row[0] for row in ESCAPED_SEP_ROWS])
def test_escaped_sep_one_pass_hides_the_value_after_an_escaped_separator(label, text, clean):
    """One scrub gives the shared row's expected text, as free text and as a JSON body's message; a second scrub changes nothing."""
    from fi_instrumentation.auto import _privacy

    _check(text, "", False, (), clean)
    assert _privacy.scrub({"message": text}, "", None, (), framed=True) == {"message": clean}
    assert _privacy.scrub({"message": clean}, "", None, (), framed=True) == {"message": clean}
    if label != "json-in-json":
        # The pair rule is the base pass alone and leaves the input as it is; the sweep over its output gives the row.
        catalog = _privacy._catalog()
        assert catalog._pairs(text, (), False) == text
        assert catalog.credential_pairs(text) == text
        assert catalog.sweep(catalog.credential_pairs(text)) == clean
    if "control" not in label:
        assert "TAIL" not in clean
        assert clean != text


def test_escaped_sep_sweep_never_hides_less_than_the_base_pass():
    """The sweep reads the base pass's output: a base replacement that runs past a later stop of the escaped pair is kept (a reader of
    the escaped '=' inside the base loop would stop at the ',' and leave ', user=y q" more' visible)."""
    from fi_instrumentation.auto import _privacy

    catalog = _privacy._catalog()
    text = "password" + EQ + ' abc token="x, user=y q" more'
    assert catalog._pairs(text, (), False) == "password" + EQ + " abc token=" + R
    assert catalog.credential_pairs(text) == "password" + EQ + " abc token=" + R
    # The sweep's value starts after the spaces that follow the separator (as in the bare-colon row) and ends before the next pair.
    assert catalog.sweep(catalog.credential_pairs(text)) == "password" + EQ + " " + R + " token=" + R
    # The helpers that read a separator are unchanged: a line after a --name that holds an escaped '=' is no pair line; its first word
    # is the value, as in the base pass.
    assert catalog.sweep(catalog.credential_pairs("--password\nabc" + EQ + " xyz")) == "--password\n" + R + " xyz"
    # The skip spans of a whole URL value still hold for the base pass.
    assert catalog.sweep(catalog.credential_pairs("password=" + R + "&model=keep", [(9, 19)])) == "password=" + R + "&model=keep"


def test_escaped_sep_sweep_overwrites_a_placeholder_but_never_a_marker():
    """there is no stop at the placeholder. A sweep value that starts at or runs into a placeholder is replaced
    whole, so the tail after it is hidden. A value that starts at an omission marker writes nothing; one that reaches a marker stops
    before it, so every omission marker is still in the output."""
    from fi_instrumentation.auto import _privacy

    catalog = _privacy._catalog()
    # Input 1: the value starts at a placeholder.
    text = "log password" + EQ + R + " tail"
    assert catalog.credential_pairs(text) == text
    assert catalog.sweep(text) == "log password" + EQ + R
    assert catalog.sweep(catalog.sweep(text)) == catalog.sweep(text)
    _check(text, "", False, (), "log password" + EQ + R)
    # Input 2: a value shape turns the start of the value into a placeholder first; the tail after it is hidden too.
    shaped = "log password" + EQ + " sk-" + "a" * 24 + " SECRETTAIL more"
    _check(shaped, "", False, (), "log password" + EQ + " " + R)
    # The value runs into a placeholder: the placeholder and the tail after it are replaced.
    _check("log password" + EQ + "abc " + R + " tail", "", False, (), "log password" + EQ + R)
    # An omission marker at the value start: nothing is written.
    marker = "password" + EQ + " <omitted: 12 base64 chars>"
    assert catalog.sweep(marker) == marker
    touching = "log password" + EQ + "<omitted: 12 base64 chars> tail"
    assert catalog.sweep(touching) == touching
    # Input 3: the value runs into a marker and stops before it (the marker and the text after it stay, as in BASE).
    reaching = catalog.sweep("password" + EQ + " abc <omitted: 12 base64 chars> tail")
    assert reaching == "password" + EQ + " " + R + "<omitted: 12 base64 chars> tail"
    assert catalog.sweep(reaching) == reaching


# The secret and value-shape passes match the raw JSON before the sweep redacts a pair in another member.
AWS_KEY_ID = "AKIA" + "EXAMPLETAILQ0000"
# The backslash after the AWS key ID marks a word boundary in raw JSON; the decoded letter does not.
KEY_ID_JSON = '{"a": "' + AWS_KEY_ID + BS + 'u00e9", "b": "log password' + BS * 2 + 'u003dTAILV"}'
KEY_ID_JSON_CLEAN = '{"a": "' + R + BS + 'u00e9", "b": "log password' + BS * 2 + 'u003d' + R + '"}'
# The registered secret includes the JSON punctuation between two members.
CROSS_MEMBER_SECRET = 'SEC12345", "y": "RET67890'
CROSS_MEMBER_JSON = '{"b": "log password' + BS * 2 + 'u003dX", "x": "SEC12345", "y": "RET67890"}'
CROSS_MEMBER_JSON_CLEAN = '{"b": "log password' + BS * 2 + 'u003d' + R + '", "x": "' + R + '"}'


def test_escaped_sep_shapes_and_secrets_match_raw_json_before_the_sweep():
    import json

    from fi_instrumentation.auto import _privacy

    clean = _privacy.scrub(KEY_ID_JSON, "note")
    assert clean == KEY_ID_JSON_CLEAN
    assert AWS_KEY_ID not in clean and "TAILV" not in clean
    assert json.loads(clean) == {"a": R + chr(0xE9), "b": "log password" + BS + "u003d" + R}
    assert _privacy.scrub(clean, "note") == clean
    # The same document as the value of an attribute object member.
    assert _privacy.scrub({"m": KEY_ID_JSON}, "note") == {"m": KEY_ID_JSON_CLEAN}

    clean = _privacy.scrub(CROSS_MEMBER_JSON, "note", None, (CROSS_MEMBER_SECRET,))
    assert clean == CROSS_MEMBER_JSON_CLEAN
    assert "SEC12345" not in clean and "RET67890" not in clean
    json.loads(clean)
    assert _privacy.scrub(clean, "note", None, (CROSS_MEMBER_SECRET,)) == clean


def test_escaped_sep_document_sweep_stays_inside_one_json_string():
    """A document is swept with its JSON structure kept: a value stops at the close of its string, a separator in an object key is not
    read, and the output parses to the same keys."""
    import json

    from fi_instrumentation.auto import _privacy

    catalog = _privacy._catalog()
    # A separator inside an object key: nothing is written (the key set is kept).
    keyed = '{"a":"x","password' + BS * 2 + 'u003dK":1}'
    assert catalog.sweep(keyed, True) == keyed
    clean = _privacy.scrub(keyed, "note")
    assert set(json.loads(clean)) == {"a", "password" + BS + "u003dK"}
    # A value stops at the close of its string; the next member stays.
    member = '{"b":"log password' + BS * 2 + 'u003dTAILV more","model":"keep"}'
    clean = _privacy.scrub(member, "note")
    assert clean == '{"b":"log password' + BS * 2 + 'u003d' + R + '","model":"keep"}'
    assert json.loads(clean) == {"b": "log password" + BS + "u003d" + R, "model": "keep"}
    # The shared json-in-json row: the escaped quote inside the value is stepped over, and the value stops at the string's close.
    for text, expected in ((row[1], row[2]) for row in ESCAPED_SEP_ROWS if row[0] == "json-in-json"):
        assert catalog.sweep(text, True) == expected
        json.loads(expected)


# Tests on a value a length limit may have cut (scrub with cut=True): the base output (BASE: the pair rule without the
# sweep, then cut_text) omits a base64 run whole; a sweep before cut_text split that run and left words of it visible. Each case
# lists what BASE's output hides; the output must hide all of it and keep BASE's omission marker.
ESCAPED_SEP_CUT_CASES = (
    # The shared list-header row. BASE: "log cookie" + CO + " a=1; b=<omitted: 10 base64 chars> more".
    ("list-header", "log cookie" + CO + " a=1; b=TAILX\nthen more", ("TAILX", "then"), "<omitted: 10 base64 chars>"),
    # BASE: "log token" + BS + "<omitted: 20 base64 chars>xyz" (the escape's spelling is part of the omitted run).
    ("spelling", "log token" + EQ + "secret1\nabcdef=xyz", ("u003d", "secret1", "abcdef"), "<omitted: 20 base64 chars>"),
    # A cut value that parses as JSON: its leaf is read with the base pass only (it is never swept), and cut_text reads the raw text,
    # as at BASE; the document sweep after cut_text finds no escaped separator left.
    ("json-leaf", '{"m":"log token' + BS * 2 + 'u003dTAILV, model=keep"}', ("u003d", "TAILV"), "<omitted: 10 base64 chars>"),
)


@pytest.mark.parametrize("label, value, hidden, marker", ESCAPED_SEP_CUT_CASES, ids=[case[0] for case in ESCAPED_SEP_CUT_CASES])
def test_escaped_sep_cut_value_hides_what_the_base_output_hides(label, value, hidden, marker):
    from fi_instrumentation.auto import _privacy

    clean = _privacy.scrub(value, "note", cut=True)
    for part in hidden:
        assert part not in clean, (label, part, clean)
    assert marker in clean, (label, clean)
    # Scrubbing the output again (cut) changes nothing.
    assert _privacy.scrub(clean, "note", cut=True) == clean
    if label == "spelling":
        # The sweep finds no escaped separator left after cut_text: the output is BASE's.
        assert clean == "log token" + BS + "<omitted: 20 base64 chars>xyz"
    # An uncut value is swept as before.
    assert _privacy.scrub("log password" + EQ + "TAILV then more", "", None, (), framed=False) == "log password" + EQ + R


def test_escaped_sep_cut_value_keeps_the_sweep_after_cut_text():
    """After cut_text, the sweep still reads the cut text: the short words left after an escaped separator are hidden too."""
    from fi_instrumentation.auto import _privacy

    # Every run here is shorter than eight characters, so cut_text keeps the text as it is (as the bare-colon row, the value runs on
    # over its spaces to the end).
    clean = _privacy.scrub("log token" + EQ + " abc then", "note", cut=True)
    assert "abc" not in clean and "then" not in clean
    assert clean.startswith("log token" + EQ)


# Media, length, tracestate and name-collision checks read the walk's output. Only the final export sweeps it.


def test_escaped_sep_media_path_reads_the_raw_key_and_only_the_exported_key_is_swept():
    """A map key that the sweep changes. The value's media decision reads the raw key as its path
    (its last part, 'audio', is an audio field), so the value is omitted as at BASE; only the exported key is swept."""
    import json

    from fi_instrumentation.auto import _privacy

    key = "z" * 140 + EQ + ".audio"
    shown = "z" * 140 + EQ + R
    value = {key: "call notes for Tuesday"}
    # The walk alone is BASE: the raw key, the value omitted.
    assert _privacy._catalog().scrub(value, "") == {key: "<omitted: media>"}
    # The export: the walk, then the emit over the key.
    assert _privacy.scrub(value, "") == {shown: "<omitted: media>"}
    # A span attribute object: the walk decides on the raw name, the emit sweeps the exported name.
    walker = _privacy._Walker(_privacy._catalog(), ())
    assert walker.attributes(dict(value)) == {shown: "<omitted: media>"}
    # A JSON document whose key holds the escaped separator: the separator is in an object key, so the document keeps its keys.
    clean = _privacy.scrub(json.dumps(value), "output.value")
    assert "call notes" not in clean and "Tuesday" not in clean
    assert json.loads(clean) == {key: "<omitted: media>"}


def test_escaped_sep_the_walk_keeps_base_length_for_the_value_length_cut():
    """A text the sweep would shorten across the value length limit. Nothing before the export emit
    sweeps, so the text the SDK stores and cuts is BASE's, cut_keys sees the cut, and cut_text omits every run of eight or more."""
    from fi_instrumentation.auto import _privacy

    text = "Order for Bartholomew Fitzgerald shipped. cfg password" + EQ + "q" * 1200
    assert len(text) == 1260
    # The walk leaves the text whole (no literal separator, no shape): its length is BASE's.
    assert _privacy._catalog().scrub(text, "output.value") == text
    # Exported whole, only the emit hides the value.
    assert _privacy.scrub(text, "output.value") == "Order for Bartholomew Fitzgerald shipped. cfg password" + EQ + R
    # The SDK cuts the stored text at the value length limit (1000); the export sees the cut and omits each long run.
    stored = text[:1000]
    assert _privacy.cut_keys({"output.value": stored}, 1000) == frozenset({"output.value"})
    clean = _privacy.scrub(stored, "output.value", cut=True)
    for part in ("Bartholomew", "Fitzgerald", "password", "qqqqqqqq", "u003d"):
        assert part not in clean, (part, clean)
    assert "<omitted: " in clean
    assert _privacy.scrub(clean, "output.value", cut=True) == clean


def test_escaped_sep_tracestate_checks_read_the_walk_output():
    """The tracestate value check (at most 256 characters) reads the walk's output. BASE grows each
    password:x to password:<redacted> (291 characters) and drops the member; a sweep before the check would cut the 'ab cd' run to
    about 121 characters and export the member."""
    from opentelemetry import trace as trace_api

    from fi_instrumentation.auto import _privacy

    value = "token" + EQ + "ab cd " * 30 + " password:x" * 5
    assert len(value) == 246
    state = trace_api.TraceState([("vendor", "keep"), ("note", value)])
    assert state.get("note") == value
    context = trace_api.SpanContext(trace_id=0x1F, span_id=0x2F, is_remote=False,
                                    trace_flags=trace_api.TraceFlags(trace_api.TraceFlags.SAMPLED), trace_state=state)
    assert len(_privacy._catalog().scrub(value, "note")) == 291
    clean = _privacy._Walker(_privacy._catalog(), ()).context(context)
    assert dict(clean.trace_state) == {"vendor": "keep"}


def test_escaped_sep_emit_runs_after_the_attribute_name_collision():
    """The walk's attribute name collision reads the walk's names; two names that are one only after the sweep keep the first one's
    place, and the later value is the placeholder."""
    from fi_instrumentation.auto import _privacy

    walker = _privacy._Walker(_privacy._catalog(), ())
    first, second = "password" + EQ + "one", "password" + EQ + "two"
    attributes = {first: "keep", second: "also"}
    walked = walker._walk_attributes(attributes)
    # The walk reads two names (no literal separator in either).
    assert list(walked) == [first, second]
    clean = walker.attributes(attributes)
    assert list(clean) == ["password" + EQ + R]
    # The first name keeps its place and its (emitted) walk value; the later one is not exported.
    assert clean["password" + EQ + R] == _privacy._catalog().emit(walked[first])
    assert "also" not in clean.values()


# each escaped pair's value end was read over the whole rest of the text before the end rule cut it back. The bound is
# now computed first and every value-end read stops at it, so the reads add up to at most the text's length.
ESCAPED_SEP_LINEAR_SIZE = 200_000


def _escaped_sep_linear_cases():
    units = ESCAPED_SEP_LINEAR_SIZE // 20
    prose = ("token" + EQ + "<omitted ") * units
    cut = ("token" + EQ + "X<omitted ") * units
    document = '{"m":"' + ("token" + BS * 2 + "u003d<omitted ") * units + '"}'
    members = "{" + ",".join('"a' + str(k) + '":"token' + BS * 2 + 'u003dx"' for k in range(units)) + "}"
    return (
        ("prose", prose, False, prose),
        ("prose-cut-at-marker", cut, False, ("token" + EQ + R + "<omitted ") * units),
        ("document", document, True, document),
        ("short-strings", members, True,
         "{" + ",".join('"a' + str(k) + '":"token' + BS * 2 + 'u003d' + R + '"' for k in range(units)) + "}"),
    )


@pytest.mark.parametrize("label, text, document, expected", _escaped_sep_linear_cases(), ids=[case[0] for case in _escaped_sep_linear_cases()])
def test_escaped_sep_sweep_reads_each_value_once(monkeypatch, label, text, document, expected):
    """A structural bound, not a clock: every value-end read the sweep makes (pair_value_end and consumed_end, each counted as the
    characters from its start to its result) adds up to at most the text's length. Before the bound came first, each pair read to the
    end of the text (about length^2 / 40 characters)."""
    from fi_instrumentation.auto import _privacy

    assert len(text) >= ESCAPED_SEP_LINEAR_SIZE
    read = [0]
    pair_value_end, consumed_end = _privacy._pair_value_end, _privacy._consumed_end

    def counting_pair_value_end(text, start, limit=None):
        end = pair_value_end(text, start, limit)
        read[0] += max(0, end - start)
        return end

    def counting_consumed_end(text, start, stop, decide, limit=None):
        end = consumed_end(text, start, stop, decide, limit)
        read[0] += max(0, end - stop)
        return end

    monkeypatch.setattr(_privacy, "_pair_value_end", counting_pair_value_end)
    monkeypatch.setattr(_privacy, "_consumed_end", counting_consumed_end)
    catalog = _privacy._catalog()
    assert catalog.sweep(text, document) == expected
    assert read[0] <= len(text), (label, read[0], len(text))
    if not document:
        # The export entry (the walk, then the emit) gives the same text; the walk leaves these units as they are.
        read[0] = 0
        assert _privacy.scrub(text, "", None, (), framed=False) == expected
        assert read[0] <= 2 * len(text), (label, read[0], len(text))


_FABLE = ('FABLE/123',)
_URL_PREFIX = r'go https:\/\/h.invalid\/p?'
_SPELLINGS = (
    ('mixed-escape', r'pre "F\u0041BLE\/123" post', _FABLE, 'pre "<redacted>" post'),
    ('backslash-quoted', r'pre \"FABLE\/123\" post', _FABLE, r'pre \"<redacted>\" post'),
    ('unicode-escape', r'xF\u0041BLE/123y', _FABLE, 'x<redacted>y'),
    ('surrogate-pair', r'xFABLE\uD83D\uDE80123y', ('FABLE\U0001F680123',), 'x<redacted>y'),
    ('quote-backslash', r'xFABLE\"\\123y', (r'FABLE"\123',), 'x<redacted>y'),
    ('public-escape-beside-hit', r'"a\/b" F\u0041BLE\/123', _FABLE, r'"a\/b" <redacted>'),
    ('unpaired-high-surrogate', r'x\uD83D\u0046ABLE\/123y', _FABLE, r'x\uD83D<redacted>y'),
    ('unpaired-low-surrogate', r'x\uDE80F\u0041BLE\/123y', _FABLE, r'x\uDE80<redacted>y'),
    ('invalid-escape', r'x\qF\u0041BLE\/123y', _FABLE, r'x\q<redacted>y'),
    ('truncated-escape', r'x\u12F\u0041BLE\/123y', _FABLE, r'x\u12<redacted>y'),
    ('userinfo', r'go https:\/\/user:pass@host/ now', (), r'go https:\/\/<redacted>@host/ now'),
    ('userinfo-escaped-colon-at', r'go HTTPS:\/\/al\u003Apw\u0040h.invalid\/p now', (),
     r'go HTTPS:\/\/<redacted>\u0040h.invalid\/p now'),
    ('query-value', _URL_PREFIX + r's\u0076=demo&model=ok#f', (), _URL_PREFIX + r's\u0076=<redacted>&model=ok#f'),
    ('control-double-escaped', r'a FABLE\\/123 b F\\u0041BLE/123 c', _FABLE, None),
    ('control-case', r'fABLE\/123 and F\u0061BLE\/123', _FABLE, None),
    ('control-double-escaped-url', r'go https:\\/\\/user:pass@host/ now', (), None),
    ('control-userinfo-name-only', r'go https:\/\/name@h.invalid\/p now', (), None),
    ('control-plain-backslashes', r'C:\temp\new folder\q.txt and https:\/\/example.invalid\/docs?page=2', _FABLE, None),
    ('control-budget-at-max', _URL_PREFIX + r'0\u002e' * 31 + 'field=demo now', (), None),
    ('budget-over-max', _URL_PREFIX + r'0\u002e' * 32 + 'field=demo now', (), R),
)


@pytest.mark.parametrize('value,framed,secrets,expected', [
    pytest.param(value if prose else {'message': value}, not prose, secrets,
                 clean if prose or label == 'budget-over-max' else {'message': clean},
                 id='escaped-spelling-' + label + ('-prose' if prose else '-json'))
    for label, value, secrets, expected in _SPELLINGS
    for clean in (value if expected is None else expected,)
    for prose in (True, False)
])
def test_escaped_spelling(value, framed, secrets, expected):
    _check(value, '', framed, secrets, expected)


@pytest.mark.parametrize('value, expected', [
    pytest.param({r'F\u0041BLE\/123 note': 'keep', 'model': 'keep'}, {'<redacted> note': 'keep', 'model': 'keep'},
                 id='escaped-spelling-map-key'),
    pytest.param({r'F\u0041BLE\/123': 'first', r'FABLE\/123': 'second'}, {R: R}, id='native-key-collision'),
    pytest.param(r'{ "msg": "F\\u0041BLE\\/123", "public": "a\/b", "n": 2e-01 }',
                 r'{ "msg": "<redacted>", "public": "a\/b", "n": 2e-01 }', id='serialized-siblings'),
    pytest.param(r'{"FABLE\\/123":1,"F\\u0041BLE/123":{"sub":true}, "ok":7}',
                 '{"<redacted>":"<redacted>", "ok":7}', id='serialized-key-collision'),
])
def test_escaped_spelling_owners(value, expected):
    _check(value, '', True, _FABLE, expected)


@pytest.mark.parametrize('value, secrets, expected', [
    (r'xF\b\f\n\r\t\/ABz', ('F\b\f\n\r\t/AB',), 'x<redacted>z'),
    (r'abc\u0064efgh\u0069jklm', ('abcdefghi', 'efghijklm'), R),
    (r'go https:\/\/al:pw\u0040host\/p and https:\/\/b:c@other', ('pw@host/',),
     r'go https:\/\/<redacted>p and https:\/\/<redacted>@other'),
    (_URL_PREFIX + r's\u0076=private<omitted: media>&ok=y', (), _URL_PREFIX + r's\u0076=<redacted><omitted: media>&ok=y'),
    (_URL_PREFIX + r'\u002561udio=notes&model=x', (), _URL_PREFIX + r'\u002561udio=<omitted: 5 base64 chars>&model=x'),
    (_URL_PREFIX + r'model=n?%73\u0076=demo&ok=y', (), _URL_PREFIX + r'model=n?%73\u0076=<redacted>&ok=y'),
    (r'log token\u003d"FABLE\/123" tail', _FABLE, r'log token\u003d<redacted>'),
    (r'public p\u0061ssword=keep FABLE\/123', _FABLE, r'public p\u0061ssword=keep <redacted>'),
    ('see ' + BS + '/p?s' + BS + 'u0076=demo&ok=y', (), 'see ' + BS + '/p?s' + BS + 'u0076=<redacted>&ok=y'),
    (r'go https:\/\/user:ba' + BS + 'u0064 space@host/', ('bad space',), r'go https:\/\/<redacted>@host/'),
    (r'left\qR' + BS + 'u0049GHT', (r'left\qRIGHT',), r'left\qR' + BS + 'u0049GHT'),
    ('left<redacted>R' + BS + 'u0049GHT', ('left<redacted>RIGHT',), 'left<redacted>R' + BS + 'u0049GHT'),
    ('left<omitted: media>R' + BS + 'u0049GHT', ('left<omitted: media>RIGHT',), 'left<omitted: media>R' + BS + 'u0049GHT'),
])
def test_escaped_spelling_merged_coverage(value, secrets, expected):
    _check(value, '', False, secrets, expected)


def test_escaped_spelling_charges_remaining_value_budget(monkeypatch):
    from fi_instrumentation.auto import _privacy

    text = r'FABLE\/123'
    value = {'a': [text, text]}
    # The walk charges the key and both strings, and the joined-edit read of each string (a backslash and a known secret of
    # eight characters or more); the emit charges the escaped-spelling read of each string. All of it must fit the *same*
    # remaining budget.
    needed = 1 + 6 * len(text)
    catalog = _privacy._catalog()
    monkeypatch.setattr(catalog, 'max_text', needed)
    assert _privacy.scrub(value, secrets=_FABLE) == {'a': [R, R]}
    monkeypatch.setattr(catalog, 'max_text', needed - 1)
    assert _privacy.scrub(value, secrets=_FABLE) == R


def test_escaped_spelling_process_snapshot(monkeypatch):
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.trace import Status, StatusCode

    from fi_instrumentation.auto import _privacy

    monkeypatch.setattr(_privacy, '_KNOWN', _privacy._KnownSecrets())
    _privacy.register_secret(_FABLE[0])
    spelling = r'F\u0041BLE\/123'
    span = ReadableSpan(name=spelling, context=None, parent=None, attributes={spelling + ' note': spelling},
                        events=(), links=(), status=Status(StatusCode.UNSET))
    clean = _privacy.sanitize_span(span)
    assert clean.name == R and dict(clean.attributes) == {R + ' note': R}
    again = _privacy.sanitize_span(clean)
    assert again.name == clean.name and again.attributes == clean.attributes
    assert span.name == spelling and dict(span.attributes) == {spelling + ' note': spelling}


def test_escaped_spelling_malformed_regions_have_bounded_reads(monkeypatch):
    from fi_instrumentation.auto import _privacy

    unit = r'\q"\u12 https:\/x '
    text = unit * 10_000 + r'FABLE\/123'
    read = last = views = 0

    class Counted(str):
        def __getitem__(self, index):
            nonlocal read
            piece = super().__getitem__(index)
            read += len(piece)
            return piece

    source = Counted(text)
    original = _privacy._json_escape

    def counted(_, i):
        nonlocal last
        assert i >= last  # no suffix decode per quote, slash, or failed scheme
        c, last = original(source, i)
        return c, last

    original_view = _privacy._spelling_view

    def view(text):
        # Each spelling view is one forward read: the walk's joined-edit read (its view is reused by the overlap union) and the
        # emit's escaped-spelling read are two, and each starts at the beginning of the text.
        nonlocal last, views
        last, views = 0, views + 1
        return original_view(text)

    monkeypatch.setattr(_privacy, '_json_escape', counted)
    monkeypatch.setattr(_privacy, '_spelling_view', view)
    assert _privacy.scrub(text, secrets=_FABLE, framed=False) == unit * 10_000 + R
    assert views == 2
    assert 0 < read <= 2 * len(text)


# Joined edits and the overlap union: the spec reference's escaped-spelling-joined-* rows (generate_privacy_fixtures.py), each
# run in prose (free text) and as the "message" of a JSON body. _check also exports each result a second time with the same
# secrets and asserts it is byte-identical. Every secret is synthetic.
_LONG, _SHORT = 'ABCDEFGHIJ', 'J0123456'
_JOINED = (
    # The raw hit starts inside the escaped spelling (its escaped 'A') and runs past its end.
    ('end', BS + 'u0041BCDEFGHIJ0123456 x', (_LONG, _SHORT), R + ' x'),
    # The raw hit ends inside the escaped spelling (its escaped 'I'), which it starts before.
    ('start', '56789ABCDEFGH' + BS + 'u0049J x', (_LONG, '56789ABC'), R + ' x'),
    # The raw hit is inside the escaped spelling (escaped 'A' and 'L').
    ('inside', 'x ' + BS + 'u0041BCDEFGHIJK' + BS + 'u004C y', ('ABCDEFGHIJKL', 'CDEFGHIJ'), 'x ' + R + ' y'),
    # One raw hit overlaps two escaped spellings that touch each other: one placeholder for all three.
    ('two-escaped', BS + 'u0041BCDEFGHIJKLMNO' + BS + 'u0050 z', ('ABCDEFGH', 'EFGHIJKL', 'IJKLMNOP'), R + ' z'),
    # Controls: an escaped spelling that touches a raw hit without overlapping it stays its own placeholder, and a text with no
    # backslash takes the raw steps alone.
    ('control-adjacent', BS + 'u0041BCDEFGHIJKLMNOP z', ('ABCDEFGH', 'IJKLMNOP'), R + R + ' z'),
    ('control-no-backslash', _LONG + ' then ' + _SHORT + ' x', (_LONG, _SHORT), R + ' then ' + R + ' x'),
    # Two secrets that share "J": the longer is replaced first and the rest of the shorter is closed with it.
    ('raw-overlap', 'ABCDEFGHIJ0123456 x', (_LONG, _SHORT), R + ' x'),
    # A chain of three: the middle one is replaced first, and both ends are closed with it.
    ('raw-three', 'ABCDEFGHIJKLMNOPQRST z', ('ABCDEFGH', 'FGHIJKLMNO', 'MNOPQRST'), R + ' z'),
    # A self-overlapping secret, found at 0 and at 2 (I3).
    ('raw-self', 'ABABABABAB q', ('ABABABAB',), R + ' q'),
    # D1XDZ11B is replaced first, the pair rule reads "auth" (the value is replaced), then the run is closed, its "au" with it.
    ('pair-protect-1', 'D1XDZ11Bauth=TAILV6', ('XDZ11Bau', 'D1XDZ11B'), R + 'th=' + R),
    # The longer secret takes "ap" of "api_key"; the pair rule reads "i_key" (a credential name), so the value is replaced; then
    # the run is closed over the rest of "api_key:".
    ('pair-protect-2', 'note YXXBDC1api_key: TAILV43 tail', ('api_key:', 'YXXBDC1ap'), 'note ' + R + ' ' + R),
    # Two raw occurrences and an escaped one (its escaped 'P') in one run.
    ('raw-escaped', 'ABCDEFGHIJKLMNO' + BS + 'u0050QRST z', ('ABCDEFGHIJ', 'HIJKLMNO', 'MNOPQRST'), R + ' z'),
    # Control: two occurrences that only touch stay two placeholders.
    ('control-raw-touching', 'ABCDEFGHIJK0123456 x', (_LONG, 'K0123456'), R + R + ' x'),
    # URL path-pair rewrites record source positions, so only the secret run is redacted; in prose the pair rule first runs
    # the path pair's value to the end of the text.
    ('url-path-run', 'see https://h.invalid/ABCDEFGHIJ0123456/password=TAILP/b next', (_LONG, _SHORT),
     'see https://h.invalid/' + R + '/password=' + R),
)
_PATH_URL = 'https://h.invalid/ABCDEFGHIJ0123456/password=TAILP/b'


@pytest.mark.parametrize('value,framed,secrets,expected', [
    pytest.param(value if prose else {'message': value}, not prose, secrets, clean if prose else {'message': clean},
                 id='escaped-spelling-joined-' + label + ('-prose' if prose else '-json'))
    for label, value, secrets, clean in _JOINED
    for prose in (True, False)
] + [
    # The same URL as the whole text in prose (one URL token) and as a whole URL value at a JSON site (framed_url over the value).
    pytest.param(_PATH_URL, False, (_LONG, _SHORT), 'https://h.invalid/' + R + '/password=' + R,
                 id='escaped-spelling-joined-url-whole-value-run-prose'),
    pytest.param({'url': _PATH_URL}, True, (_LONG, _SHORT), {'url': 'https://h.invalid/' + R + '/password=' + R + '/b'},
                 id='escaped-spelling-joined-url-whole-value-run-json'),
    # Map keys go through the same text step, before the collision check.
    pytest.param({BS + 'u0041BCDEFGHIJ0123456 x': 'keep', 'model': 'keep'}, True, (_LONG, _SHORT),
                 {R + ' x': 'keep', 'model': 'keep'}, id='escaped-spelling-joined-map-key'),
    pytest.param({'ABCDEFGHIJ0123456 x': 'keep', 'model': 'keep'}, True, (_LONG, _SHORT),
                 {R + ' x': 'keep', 'model': 'keep'}, id='escaped-spelling-joined-raw-overlap-map-key'),
])
def test_escaped_spelling_joined_and_overlap_union(value, framed, secrets, expected):
    _check(value, '', framed, secrets, expected)


# The spec README's overlap-union table row that is not generated as a fixture row (two disjoint raw replacements joined by a
# third occurrence that overlaps both), in prose and as the "message" of a JSON body.
@pytest.mark.parametrize('value, secrets, expected', [
    ('ABCDEFGHIJKLMNOPQRST z', ('ABCDEFGHIJ', 'HIJKLMNO', 'MNOPQRST'), R + ' z'),
])
def test_overlap_union_table(value, secrets, expected):
    _check(value, '', False, secrets, expected)
    _check({'message': value}, '', True, secrets, {'message': expected})


def _monotonic(once, twice):
    """The spec reference's monotonic check (check_overlap_invariant): twice (the export of once) hides at least every character
    once hid. twice is split at its placeholders and omission markers into literal pieces; the pieces are found in once in order,
    each on characters outside once's markers, the first piece at the start of once and the last at its end (greedy, earliest
    match). A twice with no marker equals once."""
    import re

    markers = re.compile(r'<redacted>|<omitted: (?:[0-9]+ base64 chars|media|data URI)>')
    hidden = [False] * len(once)
    for marker in markers.finditer(once):
        hidden[marker.start():marker.end()] = [True] * (marker.end() - marker.start())
    pieces = markers.split(twice)
    if len(pieces) == 1:
        return twice == once

    def shown(at, piece):
        return once.startswith(piece, at) and not any(hidden[at:at + len(piece)])

    if not shown(0, pieces[0]):
        return False
    position = len(pieces[0])
    for piece in pieces[1:-1]:
        at = once.find(piece, position)
        while at >= 0 and any(hidden[at:at + len(piece)]):
            at = once.find(piece, at + 1)
        if at < 0:
            return False
        position = at + len(piece)
    last = len(once) - len(pieces[-1])
    return last >= position and shown(last, pieces[-1])


def test_the_monotonic_check_rejects_shown_or_added_text():
    # The reference's own controls of the check.
    assert _monotonic(R + 'key=val', R + 'key=' + R)
    assert not _monotonic(R + 'key=' + R, R + 'key=val')
    assert not _monotonic('x ' + R + ' y', 'x ' + R + ' y z')
    assert not _monotonic('x ' + R + ' y', 'x y')


def test_overlap_union_second_export_is_monotonic():
    """The spec's monotonic second export example: the pair rule read "monkey" (an excluded name) before the union shortened it,
    so a second export reads "key" and hides its value too; it hides more, and nothing the first export hid comes back."""
    from fi_instrumentation.auto import _privacy

    secrets = ('ABCDEFGH', 'DEFGHmon')
    once = _privacy.scrub('ABCDEFGHmonkey=val', '', None, secrets, framed=False)
    assert once == R + 'key=val'
    twice = _privacy.scrub(once, '', None, secrets, framed=False)
    assert twice == R + 'key=' + R
    assert _monotonic(once, twice)
    for label, value, secrets, clean in _JOINED:
        again = _privacy.scrub(clean, '', None, secrets, framed=False)
        assert _monotonic(clean, again), label


@pytest.mark.parametrize('value, secrets, charges', [
    # A run of two overlapping raw occurrences: the walk charges the string and the overlap-union read.
    ('ABCDEFGHIJ0123456 x', (_LONG, _SHORT), 2),
    # A backslash and a known secret: the walk charges the string, the joined-edit read and the overlap-union read (the raw and
    # the escaped occurrence are one run); the emit reads "<redacted> x", which holds no backslash.
    (BS + 'u0041BCDEFGHIJ0123456 x', (_LONG, _SHORT), 3),
])
def test_joined_edits_and_overlap_union_charge_the_text_budget(monkeypatch, value, secrets, charges):
    from fi_instrumentation.auto import _privacy

    catalog = _privacy._catalog()
    needed = charges * len(value)
    monkeypatch.setattr(catalog, 'max_text', needed)
    assert _privacy.scrub(value, secrets=secrets, framed=False) == R + ' x'
    # The last charge is the overlap-union read: its exhaustion fails closed, and the whole exported value is the placeholder.
    monkeypatch.setattr(catalog, 'max_text', needed - 1)
    assert _privacy.scrub(value, secrets=secrets, framed=False) == R


def test_a_run_of_one_occurrence_is_not_charged(monkeypatch):
    from fi_instrumentation.auto import _privacy

    value = 'ABCDEFGHIJ x'
    monkeypatch.setattr(_privacy._catalog(), 'max_text', len(value))
    # The walk charges the string only: the overlap-union read of a run that holds one occurrence is not charged.
    assert _privacy.scrub(value, secrets=(_LONG, _SHORT), framed=False) == R + ' x'


@pytest.mark.parametrize('value, framed, secrets, expected', [
    ('password=TOPSECRET', False, ('password=',), R + R),
    ('password=TOPSECRET', False, ('password',), R + '=' + R),
    ('password = TOPSECRET', False, ('password =',), R + ' ' + R),
    ('password = TOPSECRET', False, ('password',), R + ' = ' + R),
    ('api_key_x=TOPSECRET', False, ('api_key_x=',), R + R),
    ('api_key_ABCDEFGH=TOPSECRET', False, ('ABCDEFGH',), 'api_key_' + R + '=' + R),
    ('cfg api_key: TOPSECRET', False, ('api_key:',), 'cfg ' + R + ' ' + R),
    ('cfg "password"=TOPSECRET', False, ('"password"=',), 'cfg ' + R + R),
    ('cfg "password": "TOPSECRET" end', False, ('"password":',), 'cfg ' + R + ' "' + R + '" end'),
    ('cfg "password": "TOPSECRET" end', False, ('"password": "TOP',), 'cfg ' + R + ' end'),
    ('cfg --password TOPSECRET end', False, ('--password',), 'cfg ' + R + ' ' + R + ' end'),
    ('cfg api_key%3DTOPSECRET', False, ('api_key%3D',), 'cfg ' + R + R),
    ('password=TOPSECRET', False, ('password=TOP',), R),
    ('a=1 password=TOPSECRET', False, ('password=', 'd=TOPSEC'), 'a=1 ' + R),
    ('password' + EQ + 'TOPSECRET', False, ('password',), R + EQ + R),
    ('password' + EQ + 'TOPSECRET', False, ('password' + EQ,), R + R),
    ('password' + EQ + 'TOPSECRET', False, ('password=',), R + R),
    ('note ' + BS + 'u0078_password=TOPSECRET', False, ('x_password=', '_password='), 'note ' + R + R),
    ('https://e.invalid/?q=password=TOPSECRET', True, ('password=',), 'https://e.invalid/?q=' + R + R),
    ('api_key=SECRET1, token=SECRET2', False, ('SECRET1, token=',), 'api_key=' + R),
    ('model_name=keepvalue', False, ('model_name=',), R + 'keepvalue'),
])
def test_secret_ending_at_pair_separator_never_exposes_value(value, framed, secrets, expected):
    _check(value, '', framed, secrets, expected)
    _check({'message': value}, '', True, secrets, {'message': expected})
