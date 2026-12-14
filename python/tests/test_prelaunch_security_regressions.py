"""Pre-launch security and reliability regression tests for TraceAI."""

from __future__ import annotations

import json
import os
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor as OTelSimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import FITracer, TraceConfig, suppress_tracing
from fi_instrumentation.instrumentation._attributes import _json_serialize
from fi_instrumentation.instrumentation.pii_redaction import (
    redact_pii_in_string,
    redact_pii_in_value,
)
from fi_instrumentation.otel import SimpleSpanProcessor
from fi_instrumentation.settings import parse_env_headers


def test_pii_redaction_recursive_nested_dicts_lists_bytes_and_cycles():
    payload = {
        "user": {
            "email": "alice@example.com",
            "ssn": "123-45-6789",
            "notes": ["Call 555-123-4567", b"Secret sk-proj-abcdefghijklmnopqrstuvwx"],
        }
    }
    redacted = redact_pii_in_value(payload)
    assert "alice@example.com" not in str(redacted)
    assert "123-45-6789" not in str(redacted)
    assert "555-123-4567" not in str(redacted)
    assert "sk-proj-abcdefghijklmnopqrstuvwx" not in str(redacted)

    # Circular dict must not raise RecursionError
    cyclic: dict = {"email": "bob@example.com"}
    cyclic["self"] = cyclic
    res = redact_pii_in_value(cyclic)
    assert res["email"] == "<EMAIL_ADDRESS>"


def test_pii_redaction_after_json_escapes_and_llm_secrets():
    # JSON-escaped strings put \n, \t, \r directly before the PII/secret
    encoded = json.dumps(
        {
            "line": "SSN:\n123-45-6789\tIP:\t10.0.0.1\nKey:\nsk-ant-api03-abcdefghijklmnopqrstuvwx",
            "aws": "Key:\nAKIAIOSFODNN7EXAMPLE",
            "openai": "Token:\tsk-proj-1234567890abcdefghijklmnop",
        }
    )
    redacted = redact_pii_in_string(encoded)
    assert "123-45-6789" not in redacted
    assert "10.0.0.1" not in redacted
    assert "sk-ant-api03-abcdefghijklmnopqrstuvwx" not in redacted
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "sk-proj-1234567890abcdefghijklmnop" not in redacted


def test_json_serialize_survives_non_string_keys_and_cycles():
    weird = {(1, 2): "tuple-key-value"}
    out = _json_serialize(weird)
    assert "tuple-key-value" in out

    cyclic: dict = {"a": 1}
    cyclic["self"] = cyclic
    out2 = _json_serialize(cyclic)
    assert isinstance(out2, str)


def test_bad_exception_str_does_not_replace_user_exception():
    class BadStrError(RuntimeError):
        def __str__(self) -> str:
            raise ValueError("broken __str__")

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(OTelSimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test"), config=TraceConfig())

    try:
        with tracer.start_span("op"):
            raise BadStrError()
    except BadStrError:
        pass  # User's exact exception type was preserved!


def test_invalid_max_active_spans_env_does_not_crash_on_start(monkeypatch):
    monkeypatch.setenv("FI_MAX_ACTIVE_SPANS_TRACKED", "not-an-int")
    exporter = InMemorySpanExporter()
    proc = SimpleSpanProcessor(span_exporter=exporter)
    provider = TracerProvider()
    provider.add_span_processor(proc)
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("safe-span"):
        pass


def test_fitracer_default_config_not_frozen_at_import(monkeypatch):
    monkeypatch.setenv("FI_PII_REDACTION", "true")
    provider = TracerProvider()
    tracer = FITracer(provider.get_tracer("test"))
    assert tracer._self_config.pii_redaction is True


def test_suppress_tracing_reuses_module_contextvar():
    with suppress_tracing():
        with suppress_tracing():
            pass


def test_parse_env_headers_skips_malformed_entry():
    parsed = parse_env_headers("valid=123,malformed_without_equals,other=abc")
    assert parsed == {"valid": "123", "other": "abc"}


def test_ome1682_decorators_survive_cycles_non_string_keys_and_hostile_objects():
    """OME-1682: @tracer.chain/@tracer.agent/@tracer.tool must never crash the host function."""
    import asyncio
    from dataclasses import dataclass

    @dataclass
    class CyclicNode:
        name: str
        ref: object = None

    class BadStr:
        def __str__(self) -> str:
            raise RuntimeError("boom in __str__")

        def __repr__(self) -> str:
            raise RuntimeError("boom in __repr__")

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(OTelSimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test-ome1682"), config=TraceConfig())

    @tracer.chain
    def return_cyclic():
        d: dict = {"ok": True}
        d["self"] = d
        return d

    @tracer.chain
    def return_tuple_keys():
        return {(2, 3): "b", frozenset({1, 2}): "c"}

    @tracer.chain
    def accept_cyclic(x):
        return x["ok"]

    @tracer.agent
    async def async_cyclic(x):
        out: dict = {"got": x["ok"]}
        out["loop"] = out
        return out

    @tracer.tool
    def tool_with_bad_str(x):
        node = CyclicNode(name="root")
        node.ref = node
        return {(1, 2): node, "bad": BadStr()}

    @tracer.chain
    def accept_tuple_keys(x):
        return x[(1, 2)]

    @tracer.chain
    def gen_cyclic():
        d: dict = {"step": 1}
        d["self"] = d
        yield d

    res_cyclic = return_cyclic()
    assert res_cyclic["ok"] is True and res_cyclic["self"] is res_cyclic

    res_tuple = return_tuple_keys()
    assert res_tuple[(2, 3)] == "b"

    tuple_in = {(1, 2): "tuple-in-ok"}
    assert accept_tuple_keys(tuple_in) == "tuple-in-ok"

    cyclic_in: dict = {"ok": 42}
    cyclic_in["self"] = cyclic_in
    assert accept_cyclic(cyclic_in) == 42

    res_async = asyncio.run(async_cyclic(cyclic_in))
    assert res_async["got"] == 42 and res_async["loop"] is res_async

    res_tool = tool_with_bad_str(BadStr())
    assert res_tool[(1, 2)].name == "root"

    gen_items = list(gen_cyclic())
    assert len(gen_items) == 1 and gen_items[0]["step"] == 1

    # Assert finished spans actually recorded the defensive fallback values on input/output.
    spans_by_name = {s.name: s for s in exporter.get_finished_spans()}
    assert "<circular reference>" in str(spans_by_name["return_cyclic"].attributes.get("output.value", ""))
    assert "<circular reference>" in str(spans_by_name["accept_cyclic"].attributes.get("input.value", ""))
    assert "tuple-in-ok" in str(spans_by_name["accept_tuple_keys"].attributes.get("input.value", ""))
    assert "b" in str(spans_by_name["return_tuple_keys"].attributes.get("output.value", ""))

    # Even if span.set_output itself raises unexpectedly, the decorated host function still returns.
    from fi_instrumentation.instrumentation._spans import FiSpan

    orig_set_output = FiSpan.set_output
    try:
        def _exploding_set_output(self, *args, **kwargs):
            raise RuntimeError("forced instrumentation failure")

        FiSpan.set_output = _exploding_set_output  # type: ignore[method-assign]
        assert accept_cyclic({"ok": 99}) == 99
    finally:
        FiSpan.set_output = orig_set_output  # type: ignore[method-assign]


def test_ome1704_redacts_openrouter_bearer_github_slack_and_google_tokens():
    """OME-1704: PII/secret redaction masks OpenRouter, Bearer, GitHub, Slack, and Google keys."""
    import time

    openrouter_key = "sk-or-v1-" + "a1b2c3d4" * 6
    opaque_bearer = "Bearer " + "opaqueTokenValue0123456789abcdefghijklmnop"
    base64_bearer = "Bearer " + "dXNlcjpwYXNzMTIzNDU2Nzg5MA=="
    gh_classic = "ghp_" + "a1B2c3D4e5" * 4
    gh_pat = "github_pat_" + "AbCdEf0123456789_" * 2
    slack_bot = "xoxb-" + "1234567890" + "-" + "abcdefghijklmno"
    slack_user = "xoxp-" + "9876543210" + "-" + "pqrstuvwxyz1234"
    google_key = "AIza" + "SyA1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q"

    payload = (
        f"openrouter={openrouter_key} auth={opaque_bearer} b64={base64_bearer} "
        f"gh={gh_classic} pat={gh_pat} slack1={slack_bot} slack2={slack_user} g={google_key}"
    )
    redacted = redact_pii_in_string(payload)

    for secret in (
        openrouter_key,
        "opaqueTokenValue0123456789abcdefghijklmnop",
        "dXNlcjpwYXNzMTIzNDU2Nzg5MA==",
        gh_classic,
        gh_pat,
        slack_bot,
        slack_user,
        google_key,
    ):
        assert secret not in redacted, f"Secret leaked in redacted output: {secret[:12]}..."

    assert "openrouter=<API_KEY>" in redacted
    assert "auth=Bearer <API_KEY>" in redacted
    assert "b64=Bearer <API_KEY>" in redacted
    assert "gh=<API_KEY>" in redacted
    assert "pat=<API_KEY>" in redacted
    assert "slack1=<API_KEY>" in redacted
    assert "slack2=<API_KEY>" in redacted
    assert "g=<API_KEY>" in redacted

    # Also works through TraceConfig(pii_redaction=True) on span attributes.
    cfg = TraceConfig(pii_redaction=True)
    masked = cfg.mask("input.value", f"key {openrouter_key} {opaque_bearer}")
    assert openrouter_key not in masked
    assert "opaqueTokenValue0123456789abcdefghijklmnop" not in masked

    # ReDoS guard: adversarial repeated Bearer spaces must complete in milliseconds.
    adversarial = ("Bearer" + " " * 1000 + "!") * 100
    t0 = time.monotonic()
    assert redact_pii_in_string(adversarial) == adversarial
    assert time.monotonic() - t0 < 0.5


def test_ome1706_oversized_plain_text_truncates_with_byte_count_not_image_redacted():
    """OME-1706: >1 MiB plain text truncates gracefully while >1 MiB images still fail closed."""
    from fi_instrumentation.instrumentation._image_cap import cap_base64_images

    plain_2mb = ("Hello traceAI plain text line.\n" * 70_000)
    assert len(plain_2mb) > 2_000_000

    out = cap_base64_images(plain_2mb, 1024, "__REDACTED__")
    assert out != "[image-redacted]"
    assert out.startswith("Hello traceAI plain text line.\n")
    assert out.endswith(f"... [truncated, {len(plain_2mb)} bytes]")

    # End-to-end through FITracer span recording:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(OTelSimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test-ome1706"), config=TraceConfig())
    with tracer.start_as_current_span("huge-text", fi_span_kind="chain") as span:
        span.set_input(plain_2mb)
    recorded = exporter.get_finished_spans()[-1].attributes["input.value"]
    assert recorded != "[image-redacted]"
    assert f"[truncated, {len(plain_2mb)} bytes]" in recorded

    # Actual >1 MiB image payloads MUST still fail closed to '[image-redacted]'.
    huge_data_uri = "data:image/png;base64," + "QUJD" * 400_000
    assert cap_base64_images(huge_data_uri, 1024, "__REDACTED__") == "[image-redacted]"

    huge_json_image = '{"type":"image","data":"' + "QUJD" * 400_000 + '"}'
    assert cap_base64_images(huge_json_image, 1024, "__REDACTED__") == "[image-redacted]"

    huge_obfuscated = "\\u0064ata:image/png;base64," + "QUJD" * 400_000
    assert cap_base64_images(huge_obfuscated, 1024, "__REDACTED__") == "[image-redacted]"

    assert cap_base64_images("A" * 1_500_000, 1024, "__REDACTED__", image_key=True) == "[image-redacted]"
