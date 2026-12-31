"""PII redaction reads the finished JSON text of an attribute. The text stays JSON: a number that is replaced becomes a
string, and what is left of a line break before an address becomes a space. TypeScript has the same cases in
piiNumbersInJson.test.ts."""

import json
import random
import time

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.instrumentation.pii_redaction import _apply_pii_rules, redact_pii_in_string, redact_pii_in_value

PHONE = "<PHONE_NUMBER>"


def answer(message=None, **more):
    message = {"role": "assistant", "content": "The museum opens at nine.", **(message or {})}
    return {
        "id": "chatcmpl-1", "object": "chat.completion", "created": 1798690616, "model": "gpt-4o",
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 6, "total_tokens": 15}, **more,
    }


@pytest.fixture
def sent(monkeypatch):
    """The ``output.value`` of a span, as the exporter gets it."""
    monkeypatch.setenv("FI_PII_REDACTION", "true")
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test"), config=TraceConfig())

    def send(value):
        exporter.clear()
        with tracer.start_as_current_span("chat") as span:
            span.set_attribute("output.value", json.dumps(value))
        (only,) = exporter.get_finished_spans()
        return only.attributes["output.value"]

    yield send
    provider.shutdown()


def test_an_answer_with_the_time_of_today(sent):
    assert json.loads(sent(answer())) == answer(created=PHONE)


@pytest.mark.parametrize("more,clean", [
    pytest.param({"cost": 0.1234567891}, {"cost": f"0.{PHONE}"}, id="price"),
    pytest.param({"user": 17986906160}, {"user": PHONE}, id="id"),
    pytest.param({"card": 4111111111111111}, {"card": "<CREDIT_CARD>"}, id="card"),
    pytest.param({"list": [5, -4155550142, 1.5e3]}, {"list": [5, f"-{PHONE}", 1500]}, id="list"),
])
def test_a_number_with_as_many_digits_as_a_phone_or_card_number(sent, more, clean):
    assert json.loads(sent(answer(created=17, **more))) == answer(created=17, **clean)


@pytest.mark.parametrize("before", ["\n", "\t", "\r\n"])
def test_an_email_address_at_the_start_of_a_line(sent, before):
    clean = json.loads(sent(answer({"content": f"Write to:{before}jo@shop.example"}, created=17)))
    assert clean["choices"][0]["message"]["content"].split() == ["Write", "to:", "<EMAIL_ADDRESS>"]


def test_a_phone_number_in_the_answer_and_in_the_arguments_of_a_tool(sent):
    arguments = json.dumps({"call": 4155550142, "or": "415-555-0143"})
    calls = [{"id": "call_1", "type": "function", "function": {"name": "dial", "arguments": arguments}}]
    raw = sent(answer({"content": "Call 415-555-0144.", "tool_calls": calls}))
    message = json.loads(raw)["choices"][0]["message"]
    assert message["content"] == f"Call {PHONE}." and message["tool_calls"][0]["function"]["name"] == "dial"
    assert "555" not in raw


def test_the_same_characters_are_replaced_with_quotes_around_a_number():
    value = {"415-555-0142": [4155550142, 'a \\" 4155550143', {"b": 12, "c": 0.4155550144}], "ip": "10.1.2.3"}
    text = json.dumps(value, indent=2)
    clean = redact_pii_in_string(text)
    assert json.loads(clean) == {PHONE: [PHONE, f'a \\" {PHONE}', {"b": 12, "c": f"0.{PHONE}"}], "ip": "<IP_ADDRESS>"}
    bare = clean.replace(f': "0.{PHONE}"', f": 0.{PHONE}").replace(f'\n    "{PHONE}",', f"\n    {PHONE},")
    assert bare == _apply_pii_rules(text)
    assert redact_pii_in_value({"a": [text]}) == {"a": [clean]} and redact_pii_in_value(text.encode()) == clean.encode()


def test_a_control_character_before_an_address_or_a_card_number():
    text = json.dumps(["a\u0001jo@shop.example", "b\u0001 4111 1111 1111 1111", "C:\\new\\jo@shop.example"])
    assert json.loads(redact_pii_in_string(text)) == ["a <EMAIL_ADDRESS>", "b <CREDIT_CARD>", "C:\\new\\<EMAIL_ADDRESS>"]


@pytest.mark.parametrize("text,clean", [
    pytest.param("📧jo@shop.example", " <EMAIL_ADDRESS>", id="emoji"),
    pytest.param("Hi👋🏽jo@shop.example 👋🏽", "Hi👋 <EMAIL_ADDRESS> 👋🏽", id="emoji of two parts"),
    pytest.param("👨\u200d👩\u200d👧jo@shop.example", "👨\u200d👩\u200d <EMAIL_ADDRESS>", id="family"),
    pytest.param("🇮🇳jo@shop.example", "🇮 <EMAIL_ADDRESS>", id="flag"),
    pytest.param("❤️jo@shop.example", "❤ <EMAIL_ADDRESS>", id="emoji with one escape each"),
    pytest.param("📧 jo@shop.example, 📞 415-555-0142", "📧 <EMAIL_ADDRESS>, 📞 <PHONE_NUMBER>", id="emoji that stays"),
    pytest.param("\\ud83djo@shop.example", "\\<EMAIL_ADDRESS>", id="backslash and letters"),
    pytest.param("a\ud83db \ude00c \ude00\ud83d 😀", "ab c  😀", id="halves of the text itself"),
])
def test_no_half_of_an_emoji_is_left(text, clean):
    for written in (json.dumps([text, 4155550142]), json.dumps([text, 4155550142]).replace("\\ud", "\\uD")):
        value = json.loads(redact_pii_in_string(written))
        value[0].encode()  # raises for half a character
        assert value == [clean, PHONE]


@pytest.mark.parametrize("text", [
    "[INFO] call 4155550142", "{call} 4155550142", "4155550142", '{"cut": 4155550142, "b', '{"text": "call 415-555-0142"}',
])
def test_other_texts_are_written_as_before(text):
    assert redact_pii_in_string(text) == _apply_pii_rules(text)
    assert PHONE in redact_pii_in_string(text)


def test_random_values_stay_json():
    pick = random.Random(7)
    words = ["a", "Paris\n", "\n", "\t", "jo@shop.example", "10.1.2.3", "415-555-0142", '"', "\\", "é", "4111 1111 1111 1111", "n", "😀"]
    hidden = ("jo@shop.example", "10.1.2.3", "415-555-0142", "4111 1111 1111 1111")
    for number in range(4_000):
        text = "".join(pick.choice(words) for _ in range(6))
        value = {"text": text, "list": [pick.random(), pick.randrange(10 ** 9, 10 ** 17), text]}
        written = json.dumps(value, ensure_ascii=number % 2 == 0, indent=number % 3 or None)
        clean, before = redact_pii_in_string(written), _apply_pii_rules(written)
        json.dumps(json.loads(clean), ensure_ascii=False).encode()
        assert not [word for word in hidden if word in clean and word not in before]


def test_a_long_text_takes_time_in_proportion_to_its_length():
    text = json.dumps([4155550142, "9" * 1_000_000, '\\"<A>' * 200_000, *[4155550142] * 20_000])
    before = time.process_time()
    _apply_pii_rules(text)
    rules = time.process_time() - before
    clean = json.loads(redact_pii_in_string(text))
    assert time.process_time() - before - 2 * rules < 5 + rules
    assert clean[-1] == PHONE
