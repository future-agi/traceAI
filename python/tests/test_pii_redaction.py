"""PR244/#195 controls reconciled with dev's whole-span redaction pipeline."""

import json
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Link, SpanContext, Status, StatusCode, TraceFlags

from fi_instrumentation.instrumentation._tracers import FITracer
from fi_instrumentation.instrumentation.config import TraceConfig
from fi_instrumentation.instrumentation.pii_redaction import (
    key_carries_free_text,
    redact_pii_in_string,
    redact_pii_in_value,
)

# The same fixture drives typescript/packages/fi-core/src/__tests__/piiCardParity.test.ts,
# so both SDKs give the same output for every row.
CARD_AND_ID_CASES = json.loads(
    (
        Path(__file__).resolve().parents[2] / "spec/pii-redaction/card-and-ids.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize(
    "case", CARD_AND_ID_CASES, ids=[case["name"] for case in CARD_AND_ID_CASES]
)
def test_card_and_identifier_policy_parity(clean_env, case):
    config = TraceConfig(pii_redaction=True)
    assert config.mask(case["key"], case["input"]) == case["expected"]


@pytest.mark.parametrize(
    "case", CARD_AND_ID_CASES, ids=[case["name"] for case in CARD_AND_ID_CASES]
)
def test_card_and_identifier_fixture_is_the_content_scan(clean_env, case):
    key, text = case["key"], case["input"]
    if TraceConfig(pii_redaction=False).mask(key, text) != text:
        return  # The image cap decides this row, with or without PII redaction.
    # Every other row uses a scanned key: the content scan alone gives its output.
    assert key_carries_free_text(key)
    assert redact_pii_in_string(text) == case["expected"]


EMAIL = "jane@example.com"
UUID = "73630065-0794-4450-a1f9-8cc987a02b09"
PHONE = "+1 415 555 0100"
# Identifier fields are exempt from PII redaction (#195). Metadata is free-form and
# stays redacted when the flag is on (the scope agreed in #244).
ID_KEYS = (
    "session.id",
    "user.id",
    "gen_ai.conversation.id",
    "conversation.id",
)
METADATA_KEYS = (
    "metadata",
    "metadata.request_id",
    "metadata.message.content",
)
STRUCTURED_KEYS = ID_KEYS + METADATA_KEYS


@pytest.mark.parametrize("key", ID_KEYS)
@pytest.mark.parametrize("value", (UUID, "1234567890123", EMAIL, PHONE))
def test_identifier_values_are_exempt_from_pii(clean_env, key, value):
    config = TraceConfig(pii_redaction=True)
    assert not key_carries_free_text(key)
    assert config.mask(key, value) == value


@pytest.mark.parametrize("key", METADATA_KEYS)
def test_metadata_is_redacted_when_pii_redaction_is_on(clean_env, key):
    config = TraceConfig(pii_redaction=True)
    assert key_carries_free_text(key)
    assert config.mask(key, EMAIL) == "<EMAIL_ADDRESS>"
    assert config.mask(key, f"call {PHONE}") == "call <PHONE_NUMBER>"
    assert config.mask(key, '{"contact": "jane@example.com", "safe": "kept"}') == (
        '{"contact": "<EMAIL_ADDRESS>", "safe": "kept"}'
    )
    # #244's pattern fixes still keep identifier-shaped metadata values intact.
    assert config.mask(key, UUID) == UUID
    assert config.mask(key, "1234567890123") == "1234567890123"


@pytest.mark.parametrize("escape", ("\\n", "\\t", "\\r"))
def test_phone_after_a_json_escape_in_metadata_is_redacted(clean_env, escape):
    # Metadata is JSON-serialized; a newline before a phone becomes backslash-n.
    config = TraceConfig(pii_redaction=True)
    value = '{"contact": "call' + escape + '2125550199"}'
    assert config.mask("metadata", value) == '{"contact": "call' + escape + '<PHONE_NUMBER>"}'
    # A long identifier after an escape is still not a phone number.
    assert config.mask("metadata", '{"id": "x' + escape + '9123456789012"}') == '{"id": "x' + escape + '9123456789012"}'


@pytest.mark.parametrize("escape", ("\\n", "\\t", "\\r"))
@pytest.mark.parametrize(
    "card", ("4111111111111111", "4111 1111 1111 1111", "5555-5555-5555-4444", "3782 822463 10005")
)
def test_card_after_a_json_escape_is_redacted_whole(clean_env, escape, card):
    # Serialized messages and metadata hold a line break before a card as backslash-n.
    config = TraceConfig(pii_redaction=True)
    for key in ("gen_ai.input.messages", "metadata", "input.value"):
        value = '{"content": "card:' + escape + card + '"}'
        assert config.mask(key, value) == '{"content": "card:' + escape + '<CREDIT_CARD>"}'


@pytest.mark.parametrize("key", ("metadata.session_id", "metadata.user_id"))
def test_metadata_id_fields_are_scanned(clean_env, key):
    # Only the correlation identifier keys are exempt; metadata fields named
    # after them are free-form metadata and stay scanned.
    config = TraceConfig(pii_redaction=True)
    assert key_carries_free_text(key)
    assert config.mask(key, EMAIL) == "<EMAIL_ADDRESS>"
    assert config.mask(key, "4111 1111 1111 1111") == "<CREDIT_CARD>"


@pytest.mark.parametrize("key", METADATA_KEYS)
def test_metadata_is_unchanged_when_pii_redaction_is_off(clean_env, key):
    assert TraceConfig(pii_redaction=False).mask(key, EMAIL) == EMAIL


@pytest.mark.parametrize("key", STRUCTURED_KEYS)
def test_image_cap_is_not_bypassed_by_pii_exemption(clean_env, key):
    config = TraceConfig(pii_redaction=True)
    assert config.mask(key, "data:image/png;base64,AAAA") == "[image-redacted]"


@pytest.mark.parametrize(
    "key",
    (
        "input.value",
        "output.value",
        "raw.input",
        "raw.output",
        "gen_ai.input.messages",
        "gen_ai.input.messages.0.message.content",
        "gen_ai.output.messages.0.message.contents.0.message_content.text",
        "gen_ai.system_instructions",
        "gen_ai.prompt.template.variables",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "retrieval.documents.0.document.content",
        "embedding.embeddings.0.embedding.text",
        "exception.message",
        "exception.stacktrace",
        "error.message",
        "retry.reason",
        "extra",
        "later",
        "value",
        "metadata_extra",
        "user.identity_note",
    ),
)
def test_existing_free_text_and_custom_key_coverage_is_retained(clean_env, key):
    config = TraceConfig(pii_redaction=True)
    assert key_carries_free_text(key)
    assert config.mask(key, EMAIL) == "<EMAIL_ADDRESS>"


def test_unkeyed_value_redaction_still_protects_exception_and_status_text(clean_env):
    config = TraceConfig(pii_redaction=True)
    assert config.redact_value(EMAIL) == "<EMAIL_ADDRESS>"
    assert config.redact_value(EMAIL, False) == "<EMAIL_ADDRESS>"
    assert config.redact_value(EMAIL, attribute_key="session.id") == EMAIL
    assert TraceConfig(pii_redaction=False).redact_value(EMAIL) == EMAIL


@pytest.mark.parametrize("value", (0, 12345678901234567, 3.14159, False, None))
def test_numeric_and_other_non_string_values_are_unchanged(clean_env, value):
    assert TraceConfig(pii_redaction=True).mask("input.value", value) == value


@pytest.mark.parametrize(
    "text",
    (
        "4111111111111111",
        "4111 1111 1111 1111",
        "4111-1111-1111-1111",
        "5555 5555 5555 4444",
        "3782 822463 10005",
        "3056 930902 5904",
        "4222 2222 2222 2",
        "4000 0000 0000 0000 006",
        "４１１１ １１１１ １１１１ １１１１",
    ),
)
def test_valid_card_candidates_are_redacted(text):
    assert redact_pii_in_string("card " + text + " today") == "card <CREDIT_CARD> today"


@pytest.mark.parametrize(
    "text",
    (
        "4111111111111111",
        "4111 1111 1111 1111",
        "5555-5555-5555-4444",
        "3782 822463 10005",
        "４１１１ １１１１ １１１１ １１１１",
    ),
)
@pytest.mark.parametrize(
    "before,after",
    (
        ("", ""),
        ("2 ", ""),
        ("", " 12"),
        ("2026-11-30 ", " 7"),
        ("212-555-0199 ", "-99"),
        ("1 2 3 ", " 4 5 6"),
    ),
)
def test_whole_joined_digit_run_around_a_card_is_one_token(text, before, after):
    assert redact_pii_in_string("pay " + before + text + after + " now") == "pay <CREDIT_CARD> now"


@pytest.mark.parametrize(
    "text",
    (
        # A card followed by more digit groups: no trailing group stays readable.
        "4111 1111 1111 1111 1111 1111",
        "4111 1111 1111 1111 1",
        "4111 1111 1111 1111 999",
        "12 4111 1111 1111 1111",
    ),
)
def test_no_group_of_a_card_run_stays_readable(text):
    assert redact_pii_in_string("pay " + text + " now") == "pay <CREDIT_CARD> now"


@pytest.mark.parametrize(
    "space",
    # No-break, figure, narrow no-break and ideographic spaces (category Zs).
    (0x00A0, 0x2007, 0x202F, 0x3000),
)
def test_card_grouped_with_unicode_spaces_is_one_token(space):
    card = chr(space).join(("4111", "1111", "1111", "1111"))
    assert redact_pii_in_string("pay " + card + " now") == "pay <CREDIT_CARD> now"
    run = chr(space).join(("2", "4111", "1111", "1111", "1111", "9"))
    assert redact_pii_in_string("pay " + run + " now") == "pay <CREDIT_CARD> now"


@pytest.mark.parametrize(
    "before,after",
    (("ref_", "x"), ("card_", ""), ("id", "_v2"), ("", "x"), ("order", "")),
)
def test_card_digits_inside_a_longer_identifier_stay_intact(before, after):
    for card in ("4111111111111111", "4111-1111-1111-1111"):
        text = before + card + after
        assert redact_pii_in_string(text) == text


@pytest.mark.parametrize("before,after", (("sess-", ""), ("", "."), ("(", ")"), ('"', '"')))
def test_card_digits_after_punctuation_are_redacted(before, after):
    for card in ("4111111111111111", "4111-1111-1111-1111"):
        assert redact_pii_in_string(before + card + after) == before + "<CREDIT_CARD>" + after


@pytest.mark.parametrize(
    "groups",
    (
        ("4111", "1111", "1111", "1111"),
        ("3782", "822463", "10005"),
        ("2", "4111", "1111", "1111", "1111", "9"),
    ),
)
def test_tab_joins_card_digit_groups_like_a_space(groups):
    assert redact_pii_in_string("pay " + "\t".join(groups) + " now") == "pay <CREDIT_CARD> now"
    assert redact_pii_in_string("pay " + " ".join(groups) + " now") == "pay <CREDIT_CARD> now"
    # A line break still ends a digit run.
    lines = "\n".join(groups)
    assert "<CREDIT_CARD>" not in redact_pii_in_string("pay " + lines + " now")


@pytest.mark.parametrize(
    "text",
    (
        "212.555.0199 4111 1111 1111 1111",
        "10.0.0.1 4111 1111 1111 1111",
        "4111111111111111 212.555.0199",
        "4111111111111111 10.0.0.1",
        "4111 1111 1111 1111 12 10.0.0.1",
        "4111 1111 1111 1111 172.16.0.1",
        "4111 1111 1111 1111 3.0.0.1",
        "4111111111111111 3.5 4111111111111111",
        "4111111111111111 １０.０.０.１",
    ),
)
def test_number_joined_to_a_card_run_is_covered_by_the_card_token(text):
    # A dotted or line-broken phone or IPv4 address touching a card run could be
    # read by a later rule across the run's edge. The card token covers it too,
    # so no digit of the card or of the number stays readable.
    assert redact_pii_in_string("see " + text + " now") == "see <CREDIT_CARD> now"


@pytest.mark.parametrize(
    "text,expected",
    (
        ("123.45.6789 4111111111111111", "see <SSN> <CREDIT_CARD> now"),
        ("123.45.6789 12 4111 1111 1111 1111", "see <SSN> <CREDIT_CARD> now"),
        ("4111 1111 1111 1111 123.45.6789", "see <CREDIT_CARD> <SSN> now"),
        ("4111 1111 1111 1111 101.45.6789", "see <CREDIT_CARD> <SSN> now"),
        ("4111 1111 1111 1111 3.1.123.45-6789", "see <CREDIT_CARD>.<SSN> now"),
        ("1.2.123.45.6789 4111 1111 1111 1111", "see 1.2.<SSN> <CREDIT_CARD> now"),
        (
            "4111111111111111 123 45.6789 4111 1111 1111 1111",
            "see <CREDIT_CARD> <SSN> <CREDIT_CARD> now",
        ),
        ("123\n45\n6789 4111111111111111", "see <SSN> <CREDIT_CARD> now"),
        # Python's SSN rule reads digits of every script.
        ("１２３.４５.６７８９ 4111111111111111", "see <SSN> <CREDIT_CARD> now"),
    ),
)
def test_ssn_beside_a_card_run_is_replaced_before_the_card_step(text, expected):
    # The SSN pass runs before the card step, so an SSN touching a card run is
    # its own token and the card run beside it is one card token.
    assert redact_pii_in_string("see " + text + " now") == expected


@pytest.mark.parametrize(
    "text,expected",
    (
        # Only number characters join: a letter, comma or colon ends the cover.
        ("4111111111111111, 3.5", "<CREDIT_CARD>, 3.5"),
        ("4111111111111111 x 3.5", "<CREDIT_CARD> x 3.5"),
        ("10:30 4111111111111111", "10:<CREDIT_CARD>"),
        # A phone's leading bracket or plus sign is covered with it.
        ("(212) 555 0199 4111111111111111", "<CREDIT_CARD>"),
        ("+1 555 123 4567 4111 1111 1111 1111", "<CREDIT_CARD>"),
        ("+1 (212) 555-0199 4111111111111111", "<CREDIT_CARD>"),
        ("+15551234567 4111111111111111", "<CREDIT_CARD>"),
        # A bracket or plus sign that starts no phone number stays.
        ("(4111111111111111)", "(<CREDIT_CARD>)"),
        ("+4111111111111111", "+<CREDIT_CARD>"),
        ("(555) 4111111111111111", "(<CREDIT_CARD>"),
        # Digits glued to a word are covered; the word is kept.
        ("ph555-123-4567 4111111111111111", "ph<CREDIT_CARD>"),
        ("id_555 123 4567 4111111111111111", "id_<CREDIT_CARD>"),
        ("4111 1111 1111 1111 12ab", "<CREDIT_CARD>ab"),
    ),
)
def test_number_cover_stops_at_text(text, expected):
    assert redact_pii_in_string(text) == expected


def test_long_number_chain_beside_a_card_is_covered_in_one_pass():
    chain = "1234." * 2000
    assert redact_pii_in_string("see " + chain + "5 4111111111111111 now") == "see <CREDIT_CARD> now"
    assert redact_pii_in_string("see 4111111111111111 5" + "." + chain + "6 now") == (
        "see <CREDIT_CARD> now"
    )


@pytest.mark.parametrize(
    "space,expected",
    (
        # Whitespace to Python: the SSN pass, which runs first, reads it.
        (0x85, "<SSN> <CREDIT_CARD>"),
        (0x1C, "<SSN> <CREDIT_CARD>"),
        (0x2028, "<SSN> <CREDIT_CARD>"),
        # Whitespace to JavaScript only: it still joins the number to the card run.
        (0xFEFF, "<CREDIT_CARD>"),
    ),
)
def test_whitespace_of_either_sdk_joins_a_number_to_a_card_run(space, expected):
    text = "123" + chr(space) + "45.6789 4111 1111 1111 1111"
    assert redact_pii_in_string(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    (
        ("user4111111111111111@example.com", "<EMAIL_ADDRESS>"),
        ("4111111111111111@example.com", "<EMAIL_ADDRESS>"),
        ("a.4111-1111-1111-1111@x.co", "<EMAIL_ADDRESS>"),
        ("john.4111111111111111@example.com", "<EMAIL_ADDRESS>"),
        ("ref_4111111111111111@mail.example.org today", "<EMAIL_ADDRESS> today"),
        # A card in a domain label.
        ("a@4111111111111111.example.com", "<EMAIL_ADDRESS>"),
        ("mail a@b.4111-1111-1111-1111.example.org now", "mail <EMAIL_ADDRESS> now"),
    ),
)
def test_card_in_an_email_address_redacts_the_whole_address(text, expected):
    assert redact_pii_in_string(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    (
        ("4111 1111 1111 1111@x.com", "4111 1111 1111 <EMAIL_ADDRESS>"),
        ("contact 4111 1111 1111 1111@example.com", "contact 4111 1111 1111 <EMAIL_ADDRESS>"),
    ),
)
def test_card_groups_before_an_address_follow_the_email_first_order(text, expected):
    # The email pass runs first and takes the last group as the local part; the
    # groups before it are too short for a card on their own.
    assert redact_pii_in_string(text) == expected


def test_card_digits_in_an_api_key_body_leave_the_key_to_the_api_key_rule():
    key = "-".join(("sk", "live", "4111111111111111abcdefghijklmnopqrst"))  # synthetic
    assert redact_pii_in_string("key " + key) == "key <API_KEY>"


@pytest.mark.parametrize("body", ("abcdefghijklmnopqrs1", "12345678901234567890"))
@pytest.mark.parametrize("joiner", ("\n", ".", " ", "-", "\t"))
def test_card_token_does_not_take_the_digits_that_end_an_api_key(body, joiner):
    # The key body ends in digits right before a card run. Credentials are
    # replaced before the card step, so the whole key is one key token.
    key = "-".join(("sk", "live", body))  # synthetic
    text = "key " + key + joiner + "4111111111111111"
    assert redact_pii_in_string(text) == "key <API_KEY>" + joiner + "<CREDIT_CARD>"


@pytest.mark.parametrize("body", ("abcdefghijklmnopqrs1", "12345678901234567890"))
@pytest.mark.parametrize("joiner", ("\n", ".", " ", "-", "\t"))
def test_key_before_a_unicode_digit_is_replaced_whole(body, joiner):
    # Python's word boundary does not hold between an ASCII digit and a Unicode
    # digit, but a key is ASCII, so it ends there. The card token covers the
    # Unicode digit with the card.
    key = "-".join(("sk", "live", body))  # synthetic
    text = "key " + key + chr(0x663) + joiner + "4111111111111111"  # ARABIC-INDIC DIGIT THREE
    assert redact_pii_in_string(text) == "key <API_KEY><CREDIT_CARD>"


def test_card_run_adjacent_to_letter_and_non_ascii_digit():
    # Python treats Unicode digits as word characters, so the leading group
    # glued to an ASCII letter and an Arabic-Indic digit stays outside the run,
    # while the full card run after the gap is replaced as one card token.
    arabic_three = chr(0x663)
    text = f"x{arabic_three}4111   1111 1111 1111 4111 1111 1111 1111"
    assert redact_pii_in_string(text) == f"x{arabic_three}4111   <CREDIT_CARD>"
    trailing = f"4111111111111111 5555   123456780{arabic_three}x"
    assert redact_pii_in_string(trailing) == f"<CREDIT_CARD>   123456780{arabic_three}x"


@pytest.mark.parametrize(
    "text",
    (
        "request 20240115103045123 failed",
        "request 1234567890123 failed",
        "request 4111111111111112 failed",
        "request " + UUID + " failed",
        "request 1234567890123456789012345 failed",
    ),
)
def test_non_card_numeric_content_survives_both_card_and_phone_passes(text):
    assert redact_pii_in_string(text) == text


@pytest.mark.parametrize(
    "text",
    (
        # An unbroken digit group is checked whole, not searched for a card inside it.
        "acct 124111111111111111 ok",
        "card 41111111111111110125 exp",
    ),
)
def test_an_unbroken_digit_group_is_checked_whole(text):
    assert redact_pii_in_string(text) == text


@pytest.mark.parametrize("phone", ("212-555-0199", "(212) 555-0199", "+1 (212) 555-0199", "2125550199"))
def test_phone_boundary_keeps_complete_phone_replacement(phone):
    assert redact_pii_in_string("call " + phone + " today") == "call <PHONE_NUMBER> today"


@pytest.mark.parametrize("ascii_json", (True, False), ids=("escaped", "as-it-is"))
@pytest.mark.parametrize("letter", ("é", "ß", "请", "の", "й", "अ", "😀", "，"))
@pytest.mark.parametrize("value, token", (
    ("415-555-2671", "<PHONE_NUMBER>"), ("4155552671", "<PHONE_NUMBER>"), ("+44 20 7946 0958", "<PHONE_NUMBER>"),
    ("123-45-6789", "<SSN>"), ("4111 1111 1111 1111", "<CREDIT_CARD>"), ("10.21.3.44", "<IP_ADDRESS>"),
    ("ann.lee@example.com", "<EMAIL_ADDRESS>"),
))
def test_personal_data_directly_before_a_letter_of_another_script(value, token, letter, ascii_json):
    text = json.dumps({"t": f"write to {value}{letter} now"}, ensure_ascii=ascii_json)
    assert json.loads(redact_pii_in_string(text)) == {"t": f"write to {token}{letter} now"}
    if not ascii_json:
        text = json.dumps({"t": f"{letter}{value}"}, ensure_ascii=False)
        assert json.loads(redact_pii_in_string(text)) == {"t": f"{letter}{token}"}


@pytest.mark.parametrize("zero", (0xFF10, 0x0660, 0x0966), ids=("full-width", "arabic-indic", "devanagari"))
def test_numbers_in_the_digits_of_other_scripts(zero):
    def written(text):
        return "".join(chr(zero + int(char)) if char.isdecimal() else char for char in text)

    assert redact_pii_in_string(written("call 4155552671 now")) == "call <PHONE_NUMBER> now"
    assert redact_pii_in_string(written("call 415-555-2671 now")) == "call <PHONE_NUMBER> now"
    assert redact_pii_in_string(written("id 123-45-6789 now")) == "id <SSN> now"
    assert redact_pii_in_string(written("pay 4111111111111111 now")) == "pay <CREDIT_CARD> now"
    # A longer number is not split into a phone number and a rest.
    assert redact_pii_in_string(written("order 41555526712345 now")) == written("order 41555526712345 now")
    # Neither is it read as a part of an ASCII number beside it.
    assert redact_pii_in_string("call 4155552671" + chr(zero + 3)) == "call <PHONE_NUMBER>" + chr(zero + 3)


@pytest.mark.parametrize("text", (
    "Bestellung 2024-10-31, Rechnung 4711-0815, Version 3.12.1, § 823 Abs. 1",
    "Commande n° 100245 du 31/12/2026, total 1 249,00 €, réf. é2024-55",
    "订单号20241231，版本3.12.1，共12件，单价1,299元",
    "注文番号20241231、バージョン3.12.1、2026年12月31日",
    "ऑर्डर 20241231, संस्करण 3.12.1, 31 दिसंबर 2026",
))
def test_ordinary_numbers_beside_letters_of_other_scripts_stay(text):
    assert redact_pii_in_string(text) == text


def test_card_and_phone_in_one_run_are_one_card_token():
    # A phone joined to a card by a space is part of the card's digit run: the
    # one card token covers it.
    assert redact_pii_in_string("4111 1111 1111 1111 212-555-0199") == "<CREDIT_CARD>"
    assert redact_pii_in_string("212-555-0199 4111 1111 1111 1111") == "<CREDIT_CARD>"


def test_card_and_phone_in_separate_runs_keep_both_redactions():
    assert redact_pii_in_string("4111 1111 1111 1111, 212-555-0199") == (
        "<CREDIT_CARD>, <PHONE_NUMBER>"
    )


@pytest.mark.parametrize("container", (list, tuple))
def test_sequence_shape_and_unchanged_identity_survive(container):
    original = container(["jane@example.com", "request 20240115103045123", 7])
    result = redact_pii_in_value(original)
    assert type(result) is container
    assert result == container(["<EMAIL_ADDRESS>", "request 20240115103045123", 7])
    unchanged = container(["ordinary text", 7])
    assert redact_pii_in_value(unchanged) is unchanged


def test_exported_surfaces_keep_correlation_and_redact_custom_content(clean_env):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer(__name__), config=TraceConfig(pii_redaction=True))
    context = SpanContext(trace_id=1, span_id=2, is_remote=True, trace_flags=TraceFlags(1))
    original = {"session.id": UUID, "user.id": "1234567890123", "metadata": EMAIL, "extra": EMAIL}
    try:
        span = tracer.start_span("case", attributes=original, links=[Link(context, attributes=original)])
        span.set_attribute("gen_ai.conversation.id", UUID)
        span.set_attribute("later", EMAIL)
        span.add_event("retry", attributes=original)
        try:
            raise ValueError(EMAIL)
        except ValueError as error:
            span.record_exception(error, attributes=original)
            span.set_status(Status(StatusCode.ERROR, str(error)))
        span.end()
        (exported,) = exporter.get_finished_spans()
        collections = [exported.attributes, exported.links[0].attributes]
        collections.extend(event.attributes for event in exported.events)
        for attributes in collections:
            assert attributes["session.id"] == UUID
            assert attributes["user.id"] == "1234567890123"
            assert attributes["metadata"] == "<EMAIL_ADDRESS>"
            assert attributes["extra"] == "<EMAIL_ADDRESS>"
        assert exported.attributes["gen_ai.conversation.id"] == UUID
        assert exported.attributes["later"] == "<EMAIL_ADDRESS>"
        assert exported.status.description == "<EMAIL_ADDRESS>"
        (exception,) = [event for event in exported.events if event.name == "exception"]
        assert exception.attributes["exception.message"] == "<EMAIL_ADDRESS>"
        assert EMAIL not in exception.attributes["exception.stacktrace"]
        assert original["extra"] == EMAIL
    finally:
        provider.shutdown()
