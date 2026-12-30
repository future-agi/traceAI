"""Tests for default-on credential redaction and oversized plain-text truncation."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.instrumentation._image_cap import (
    _OVERSIZED_WHOLE,
    _reset_oversized_warnings_for_test,
    cap_base64_images,
)
from fi_instrumentation.instrumentation.pii_redaction import (
    key_carries_free_text,
    redact_pii_in_string,
    redact_secrets_in_string,
    redact_secrets_in_value,
)

SHARED_VECTORS_PATH = (
    Path(__file__).resolve().parents[2] / "spec" / "fixtures" / "secret_redaction_vectors.json"
)


def _sample_secrets() -> dict[str, str]:
    return {
        "openrouter": "sk-or-v1-" + "a1b2c3d4" * 6,
        "bearer": "Bearer " + "opaqueTokenValue0123456789abcdefghijklmnop",
        "github_classic": "ghp_" + "a1B2c3D4e5" * 4,
        "github_pat": "github_pat_" + "AbCdEf0123456789_" * 2,
        "slack": "xoxb-" + "1234567890" + "-" + "abcdefghijklmno",
        "google": "AIza" + "SyA1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q",
    }


def test_default_trace_config_redacts_credentials_without_pii_opt_in(monkeypatch):
    monkeypatch.delenv("FI_PII_REDACTION", raising=False)
    monkeypatch.delenv("FI_SECRET_REDACTION", raising=False)

    secrets = _sample_secrets()
    payload = (
        f"email bob@example.com or={secrets['openrouter']} "
        f"auth={secrets['bearer']} gh={secrets['github_classic']} "
        f"pat={secrets['github_pat']} slack={secrets['slack']} g={secrets['google']}"
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("default-secret-redaction"), config=TraceConfig())

    with tracer.start_as_current_span("prompt", fi_span_kind="llm") as span:
        span.set_input(payload)

    recorded = exporter.get_finished_spans()[-1].attributes["input.value"]
    assert "bob@example.com" in recorded
    assert secrets["openrouter"] not in recorded
    assert "opaqueTokenValue0123456789abcdefghijklmnop" not in recorded
    assert secrets["github_classic"] not in recorded
    assert secrets["github_pat"] not in recorded
    assert secrets["slack"] not in recorded
    assert secrets["google"] not in recorded
    assert "or=<API_KEY>" in recorded
    assert "auth=Bearer <API_KEY>" in recorded
    assert "gh=<API_KEY>" in recorded
    assert "slack=<API_KEY>" in recorded


def test_secret_redaction_can_be_disabled_via_env_or_option(monkeypatch):
    monkeypatch.delenv("FI_PII_REDACTION", raising=False)
    monkeypatch.setenv("FI_SECRET_REDACTION", "false")
    secrets = _sample_secrets()
    sample = f"key={secrets['openrouter']} auth={secrets['bearer']}"

    cfg_env = TraceConfig()
    assert cfg_env.secret_redaction is False
    assert cfg_env.mask("input.value", sample) == sample

    monkeypatch.delenv("FI_SECRET_REDACTION", raising=False)
    cfg_opt = TraceConfig(secret_redaction=False)
    assert cfg_opt.mask("input.value", sample) == sample


def test_redact_secrets_helpers_leave_non_secret_pii_untouched():
    secrets = _sample_secrets()
    text = f"contact alice@example.com ssn 123-45-6789 token {secrets['openrouter']}"
    out = redact_secrets_in_string(text)
    assert "alice@example.com" in out
    assert "123-45-6789" in out
    assert secrets["openrouter"] not in out
    assert "<API_KEY>" in out

    nested = {"prompt": [text, b"auth " + secrets["bearer"].encode("utf-8")]}
    redacted_nested = redact_secrets_in_value(nested)
    assert secrets["openrouter"] not in redacted_nested["prompt"][0]
    assert b"opaqueTokenValue0123456789abcdefghijklmnop" not in redacted_nested["prompt"][1]


def test_oversized_plain_text_truncates_and_redacts_prefix_secrets_and_pii(monkeypatch):
    monkeypatch.delenv("FI_SECRET_REDACTION", raising=False)
    secrets = _sample_secrets()
    header = f"Intro email bob@example.com key {secrets['openrouter']} {secrets['bearer']}\n"
    body = "Plain document paragraph line for long context testing.\n" * 40_000
    plain_2mb = header + body
    assert len(plain_2mb) > 2_000_000

    # Default config: truncates with byte count AND redacts secrets in prefix.
    cfg_default = TraceConfig(pii_redaction=False)
    masked_default = cfg_default.mask("input.value", plain_2mb)
    assert masked_default != "[image-redacted]"
    assert masked_default.startswith("Intro email bob@example.com key <API_KEY> Bearer <API_KEY>")
    assert masked_default.endswith(f"... [truncated, {len(plain_2mb)} bytes]")
    assert secrets["openrouter"] not in masked_default

    # With pii_redaction=True: truncates AND redacts both email and secrets in prefix.
    cfg_pii = TraceConfig(pii_redaction=True)
    masked_pii = cfg_pii.mask("input.value", plain_2mb)
    assert masked_pii != "[image-redacted]"
    assert "bob@example.com" not in masked_pii
    assert "<EMAIL_ADDRESS>" in masked_pii
    assert secrets["openrouter"] not in masked_pii
    assert masked_pii.endswith(f"... [truncated, {len(plain_2mb)} bytes]")


def test_shared_cross_sdk_secret_redaction_vectors_and_key_exemptions():
    fixture = json.loads(SHARED_VECTORS_PATH.read_text(encoding="utf-8"))
    for vec in fixture["vectors"]:
        token = "".join(vec["parts"])
        expected = vec["expected_redacted"]
        # Both secret-only mode and full PII mode must redact cleanly (including Slack
        # tokens with card-like numeric runs before credit-card matching).
        assert redact_secrets_in_string(f"tok={token}") == f"tok={expected}", vec["name"]
        assert redact_pii_in_string(f"tok={token}") == f"tok={expected}", vec["name"]

    cfg_pii = TraceConfig(pii_redaction=True, secret_redaction=True)
    openrouter = "".join(fixture["vectors"][0]["parts"])
    for key in fixture["exempt_correlation_keys"]:
        assert not key_carries_free_text(key)
        # PII-only values stay intact on correlation keys, but embedded secrets are still redacted.
        assert cfg_pii.mask(key, "alice@example.com") == "alice@example.com"
        assert openrouter not in str(cfg_pii.mask(key, f"sess-{openrouter}"))
    for key in fixture["non_exempt_keys"]:
        assert key_carries_free_text(key)
        assert cfg_pii.mask(key, "alice@example.com") == "<EMAIL_ADDRESS>"


@pytest.mark.parametrize(
    "text", json.loads(SHARED_VECTORS_PATH.read_text(encoding="utf-8"))["unchanged_texts"]
)
def test_names_links_and_paths_that_start_like_a_key_stay_unchanged(text):
    text = "".join(text)  # a text that key scanners stop at is stored in parts
    for value in (text, f"See {text}, then continue.", json.dumps({"link": text, "next": "line\n" + text})):
        assert redact_secrets_in_string(value) == value


def test_a_model_provider_key_is_found_in_the_places_errors_put_it():
    fixture = json.loads(SHARED_VECTORS_PATH.read_text(encoding="utf-8"))
    names = ("groq", "xai", "hugging_face", "replicate", "cerebras", "fireworks", "perplexity", "together", "voyage")
    keys = ["".join(v["parts"]) for v in fixture["vectors"] if v["name"].startswith(names)]
    assert len(keys) == len(names)
    for key in keys:
        for text in (
            f"Incorrect API key provided: {key}.",
            f"Invalid key '{key}' (401)",
            json.dumps({"error": f"bad key\n{key}"}),
            f"https://api.example.com/v1?api_key={key}&x=1",
            f"export PROVIDER_KEY={key}",
        ):
            assert redact_secrets_in_string(text) == text.replace(key, "<API_KEY>")


def test_oversized_image_past_header_window_and_unscannable_warnings(caplog):
    _reset_oversized_warnings_for_test()
    # 1) Image starting past the 1,024-char header window is caught and emits a warning.
    late_image = ("plain intro text " * 200) + "data:image/png;base64," + ("A" * 1_100_000)
    assert late_image.index("data:image/") > 1024
    with caplog.at_level(logging.WARNING, logger="fi_instrumentation.instrumentation._image_cap"):
        redacted_img = cap_base64_images(late_image, 64, "__REDACTED__")
    assert redacted_img == "[image-redacted]"
    assert any("image payload" in rec.message for rec in caplog.records)

    # 2) Unscannable oversized binary/control payload uses distinct '[oversized-value-redacted]' marker + warning.
    caplog.clear()
    _reset_oversized_warnings_for_test()
    unscannable = "\x00\x01\x02binary-blob" + ("B" * 1_100_000)
    with caplog.at_level(logging.WARNING, logger="fi_instrumentation.instrumentation._image_cap"):
        redacted_bin = cap_base64_images(unscannable, 64, "__REDACTED__")
    assert redacted_bin == _OVERSIZED_WHOLE == "[oversized-value-redacted]"
    assert any("[oversized-value-redacted]" in rec.message for rec in caplog.records)

    # 3) Plain oversized text emits warning and truncates with byte count.
    caplog.clear()
    _reset_oversized_warnings_for_test()
    plain = "Readable plain text line.\n" * 50_000
    with caplog.at_level(logging.WARNING, logger="fi_instrumentation.instrumentation._image_cap"):
        truncated = cap_base64_images(plain, 64, "__REDACTED__")
    assert truncated.endswith(f"... [truncated, {len(plain)} bytes]")
    assert any("truncating plain text" in rec.message for rec in caplog.records)
