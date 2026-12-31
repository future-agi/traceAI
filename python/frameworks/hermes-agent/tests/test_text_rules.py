"""The rules for free text: the same as in the TypeScript agents, except that plain links and local paths stay."""
import json
import time

import pytest

from traceai_hermes_agent._privacy import redact
from traceai_hermes_agent._recorder import HermesSpanRecorder

VALUE = "SYNTH-7f3a-value"
BASE = dict(session_id="s", turn_id="t", model="m")


def key(label="PRIVATE KEY", separator="\n"):
    return separator.join([f"-----BEGIN {label}-----", VALUE, VALUE, f"-----END {label}-----"])


# text -> what must be readable afterwards
HIDDEN = {
    f"database:\n  user: shop\n  password: {VALUE}\n  pool: 5": ["user: shop", "pool: 5"],
    f"mail:\n  smtp_password: '{VALUE}'\n  port: 25": ["port: 25"],
    f"private_key: |\n  first {VALUE}\n  second {VALUE}\nafter: 1": ["after: 1"],
    f"token: >-\r\n  {VALUE}\r\nafter: 1": ["after: 1"],
    f"server.port=8080\nspring.datasource.password={VALUE}\nlogging.level=info": ["server.port=8080", "logging.level=info"],
    f"export DB_PASSWORD='{VALUE}'\nPORT=3000": ["PORT=3000"],
    f"Authorization: Bearer {VALUE}\nhost: api": ["host: api"],
    f'done {{"user": "shop", "password": "{VALUE}"}} ok': ['"shop"', "ok"],
    f'cut {{"user": "shop", "password": "{VALUE}': ['"shop"'],
    f'{{\\"token\\": \\"{VALUE}\\"}} ok': ["ok"],
    f"mysql -u root --password={VALUE} -e 'select 1'": ["mysql -u root", "select 1"],
    f"deploy --api-token {VALUE} now": ["deploy", "now"],
    f"postgres://app:{VALUE}@db:5432/shop ok": ["@db:5432/shop ok"],
    f"login ok {VALUE}@example.com from 10.0.0.1": ["login ok", "from 10.0.0.1"],
    f"open https://auth.example.com/reset?code={VALUE} within one hour": ["open", "within one hour"],
    f"open https://auth.example.com/callback#state={VALUE} now": ["now"],
    json.dumps([{"name": "DB_PASSWORD", "value": VALUE}, {"name": "PORT", "value": "3000"}]): ["DB_PASSWORD", "3000"],
    f"registry=x\n//registry.example.com/:_authToken={VALUE}\nalways-auth=true": ["//registry.example.com/", "always-auth=true"],
    f"$ cat server.key\n{key()}\nport: 1": ["$ cat server.key", "port: 1"],
    f"PRIVATE_KEY={key()}\nport: 1": ["port: 1"],
    f"PRIVATE_KEY={key(separator=chr(92) + 'n')}\nport: 1": ["port: 1"],
    f'PRIVATE_KEY="{key(separator=chr(92) + "n")}"\nport: 1': ["port: 1"],
    f"private_key: {key('EC PRIVATE KEY')}\nport: 1": ["port: 1"],
    f"tls:\n  key: |\n    {key('ENCRYPTED PRIVATE KEY', chr(10) + '    ')}\nport: 1": ["tls:", "port: 1"],
    f"a\n{key('OPENSSH PRIVATE KEY')}\n{key('PGP PRIVATE KEY BLOCK')}\nport: 1": ["port: 1"],
    f"line 1\n-----BEGIN RSA PRIVATE KEY-----\n{VALUE}": ["line 1"],
    json.dumps({"pem": key(), "port": 1}): ['"port": 1'],
}
ORDINARY = [
    "see https://docs.example.com/guide/start and http://localhost:3000/health",
    "error in /Users/alice/projects/acme/main.py, /home/alice/x.txt and /tmp/build.log",
    "max_tokens: 100\ninput_tokens=5\ntokenizer: bpe\nmaxTokens: 5\nrun --max-tokens 100\ncompletion_tokens=7",
    'def f(a, b):\n    return {"x": a[0], "y": [1, 2]}  # it\'s "quoted"',
    json.dumps([{"name": "max_tokens", "value": 100}]),
    "a@b, 3 @ 4, नमस्ते दुनिया 😀",
    f"a\n{key('PUBLIC KEY')}\n{key('CERTIFICATE')}\nb",
    "def __init__(self, _name=1, _token_count=5): pass",
    "ls -la --color=auto && git log --oneline -5",
]


@pytest.mark.parametrize("text", HIDDEN)
def test_text_shows_no_credential_and_keeps_the_rest(provider, exporter, text):
    r = HermesSpanRecorder(provider.get_tracer("test"), capture_content=True)
    r.on_pre_llm_call(**BASE, user_message=text)
    r.on_pre_api_request(**BASE, api_request_id="r", request_messages=[{"role": "user", "content": text}])
    r.on_post_api_request(**BASE, api_request_id="r", assistant_message={"content": text})
    r.on_post_tool_call(**BASE, tool_name="read", tool_call_id="a", args={"command": text}, result=text)
    r.on_post_tool_call(**BASE, tool_name="read", tool_call_id="b", result=json.dumps({"output": text}),
                        status="error", error_type="E", error_message=text)
    r.on_post_llm_call(**BASE, assistant_response=text)
    r.on_session_end(**BASE, completed=True)
    spans = exporter.get_finished_spans()
    dump = json.dumps([[dict(s.attributes), s.status.description] for s in spans], ensure_ascii=False)
    assert len(spans) == 4 and VALUE not in dump
    clean = redact(text)
    for part in HIDDEN[text]:
        assert part in clean


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_text_stays_as_it_is(text):
    assert redact(text) == text
    assert json.loads(redact(json.dumps({"output": text}))) == {"output": text}


@pytest.mark.parametrize("text", [*HIDDEN, *ORDINARY])
def test_a_second_pass_changes_nothing(text):
    for value in (text, json.dumps({"output": text})):
        once = redact(value)
        assert redact(once) == once


def test_a_known_key_that_is_a_word_of_a_rule_hides_no_less():
    for text in HIDDEN:
        for known in ("password", "token", "example.com", "--password", "postgres"):
            clean = redact(f"{text}\nuse {known} here", (known,))
            assert VALUE not in clean and known not in clean


@pytest.mark.parametrize("piece", ["x", "a.", "a@", "@", "{", '{"a', "[1,[2]] ", "\\", "://", "http://", "password: ",
                                   "password: |\n", '\\"token\\": \\"x', "--token ", "bearer ", "token: | #" + "a" * 199, "-----BEGIN PRIVATE KEY-----\n",
                                   "-----BEGIN CERTIFICATE-----\n", "_"])
def test_time_grows_with_the_length_only(piece):
    def seconds(size):
        text = (piece * (size // len(piece) + 1))[:size]
        best = float("inf")
        for _ in range(3):
            start = time.perf_counter()
            redact(text)
            best = min(best, time.perf_counter() - start)
        return best
    # Eight times the text: a quadratic scan needs 64 times as long.
    assert seconds(160_000) < 30 * seconds(20_000) + 0.05
