"""Unit tests for contact-consistent sampling and dual-exporter span filtering."""

from __future__ import annotations

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

from fi_instrumentation import (
    SAMPLE_BUCKET_ATTRIBUTE,
    SAMPLE_BUCKET_MODULUS,
    ContactFilteringSpanProcessor,
    ContactSampler,
    SampleBucketSpanProcessor,
    contact_sample_bucket,
    parent_based_contact_sampler,
    using_session,
    using_user,
)


def test_contact_sample_bucket_is_deterministic_and_bounded():
    b1 = contact_sample_bucket("contact-alpha")
    b2 = contact_sample_bucket("contact-alpha")
    b3 = contact_sample_bucket("contact-alpha", salt="experiment-a")
    assert b1 == b2
    assert 0 <= b1 < SAMPLE_BUCKET_MODULUS
    assert 0 <= b3 < SAMPLE_BUCKET_MODULUS
    assert b1 != b3


@pytest.mark.parametrize("bad_rate", [-0.01, 1.01, float("nan"), float("inf"), True])
def test_invalid_sampling_rates_raise_value_error(bad_rate):
    with pytest.raises(ValueError, match="rate"):
        ContactSampler(bad_rate)
    exporter = InMemorySpanExporter()
    with pytest.raises(ValueError, match="rate"):
        ContactFilteringSpanProcessor(SimpleSpanProcessor(exporter), bad_rate)


def test_contact_sampler_keeps_all_or_no_traces_per_contact_and_stamps_bucket():
    rate = 0.25
    threshold = int(round(rate * SAMPLE_BUCKET_MODULUS))
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=parent_based_contact_sampler(rate))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test.contact.sampler")

    kept_contacts = set()
    dropped_contacts = set()
    for idx in range(40):
        cid = f"session-{idx}"
        bucket = contact_sample_bucket(cid)
        if bucket < threshold:
            kept_contacts.add(cid)
        else:
            dropped_contacts.add(cid)
        # Emit 3 separate root traces + child spans for each contact.
        for turn in range(3):
            with using_session(cid):
                with tracer.start_as_current_span(f"root-{turn}", attributes={"contact_tag": cid}):
                    with tracer.start_as_current_span(f"child-{turn}"):
                        pass

    assert kept_contacts and dropped_contacts
    finished = exporter.get_finished_spans()
    roots = [s for s in finished if s.name.startswith("root-")]
    children = [s for s in finished if s.name.startswith("child-")]

    seen_kept = {s.attributes["contact_tag"] for s in roots}
    assert seen_kept == kept_contacts
    assert seen_kept.isdisjoint(dropped_contacts)
    # Every kept contact must have all 3 root traces and all 3 child spans.
    assert len(roots) == len(kept_contacts) * 3
    assert len(children) == len(kept_contacts) * 3
    for span in roots:
        cid = span.attributes["contact_tag"]
        assert span.attributes[SAMPLE_BUCKET_ATTRIBUTE] == contact_sample_bucket(cid)

    provider.shutdown()


def test_contact_sampler_supports_custom_contact_attribute_and_001_percent_granularity():
    # Find a user ID that hashes into bucket 0 (or pick rate just above its bucket).
    uid = "user-high-precision"
    bucket = contact_sample_bucket(uid)
    just_above = (bucket + 1) / SAMPLE_BUCKET_MODULUS
    just_below = bucket / SAMPLE_BUCKET_MODULUS

    exp_keep = InMemorySpanExporter()
    prov_keep = TracerProvider(
        sampler=ContactSampler(just_above, contact_attribute="user.id")
    )
    prov_keep.add_span_processor(SimpleSpanProcessor(exp_keep))
    with using_user(uid):
        with prov_keep.get_tracer("test").start_as_current_span("op"):
            pass
    assert len(exp_keep.get_finished_spans()) == 1
    assert exp_keep.get_finished_spans()[0].attributes[SAMPLE_BUCKET_ATTRIBUTE] == bucket
    prov_keep.shutdown()

    exp_drop = InMemorySpanExporter()
    prov_drop = TracerProvider(
        sampler=ContactSampler(just_below, contact_attribute="user.id")
    )
    prov_drop.add_span_processor(SimpleSpanProcessor(exp_drop))
    with using_user(uid):
        with prov_drop.get_tracer("test").start_as_current_span("op"):
            pass
    assert len(exp_drop.get_finished_spans()) == 0
    prov_drop.shutdown()


def test_dual_exporter_filtering_preserves_full_primary_stream_and_keeps_errors():
    full_exporter = InMemorySpanExporter()
    filtered_exporter = InMemorySpanExporter()

    # Pick one contact that drops at 10% and one that keeps at 10%.
    rate = 0.10
    threshold = int(round(rate * SAMPLE_BUCKET_MODULUS))
    kept_cid = next(f"c-{i}" for i in range(500) if contact_sample_bucket(f"c-{i}") < threshold)
    dropped_cid = next(f"c-{i}" for i in range(500) if contact_sample_bucket(f"c-{i}") >= threshold)

    provider = TracerProvider()
    provider.add_span_processor(SampleBucketSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(full_exporter))
    provider.add_span_processor(
        ContactFilteringSpanProcessor(
            SimpleSpanProcessor(filtered_exporter),
            rate=rate,
            keep_errors=True,
        )
    )
    tracer = provider.get_tracer("test.dual.exporter")

    with using_session(kept_cid):
        with tracer.start_as_current_span("kept-ok"):
            pass
    with using_session(dropped_cid):
        with tracer.start_as_current_span("dropped-ok"):
            pass
        with tracer.start_as_current_span("dropped-err") as err_span:
            err_span.set_status(Status(StatusCode.ERROR, "boom"))

    full_names = [s.name for s in full_exporter.get_finished_spans()]
    filtered_names = [s.name for s in filtered_exporter.get_finished_spans()]

    assert full_names == ["kept-ok", "dropped-ok", "dropped-err"]
    assert filtered_names == ["kept-ok", "dropped-err"]
    for s in full_exporter.get_finished_spans():
        assert SAMPLE_BUCKET_ATTRIBUTE in s.attributes

    assert provider.force_flush() is True
    provider.shutdown()
