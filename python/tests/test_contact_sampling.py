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
from fi_instrumentation import SimpleSpanProcessor as FiSimpleSpanProcessor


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


def test_filtering_processor_stamp_bucket_false_preserves_context_consistency_without_mutating_sibling():
    full_exporter = InMemorySpanExporter()
    filtered_exporter = InMemorySpanExporter()
    rate = 0.25
    threshold = int(round(rate * SAMPLE_BUCKET_MODULUS))

    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(full_exporter))
    provider.add_span_processor(
        ContactFilteringSpanProcessor(
            SimpleSpanProcessor(filtered_exporter),
            rate=rate,
            keep_errors=False,
            stamp_bucket=False,
        )
    )
    tracer = provider.get_tracer("test.no.stamp")

    kept_contacts = set()
    dropped_contacts = set()
    for idx in range(30):
        cid = f"ctx-only-{idx}"
        if contact_sample_bucket(cid) < threshold:
            kept_contacts.add(cid)
        else:
            dropped_contacts.add(cid)
        for turn in range(3):
            with using_session(cid):
                with tracer.start_as_current_span(f"s-{turn}", attributes={"cid": cid}):
                    pass

    assert kept_contacts and dropped_contacts
    full_spans = full_exporter.get_finished_spans()
    filtered_spans = filtered_exporter.get_finished_spans()

    assert len(full_spans) == 90
    # Sibling exporter must not receive fi.sample.bucket when stamp_bucket=False.
    assert all(SAMPLE_BUCKET_ATTRIBUTE not in (s.attributes or {}) for s in full_spans)
    assert {s.attributes["cid"] for s in filtered_spans} == kept_contacts
    assert len(filtered_spans) == len(kept_contacts) * 3
    provider.shutdown()


def test_filtering_processor_ignores_out_of_range_preexisting_bucket_attribute():
    filtered_exporter = InMemorySpanExporter()
    # Rate 0.01 (threshold 100); pick a contact whose true bucket is >= 100.
    rate = 0.01
    threshold = int(round(rate * SAMPLE_BUCKET_MODULUS))
    dropped_cid = next(
        f"drop-{i}" for i in range(500) if contact_sample_bucket(f"drop-{i}") >= threshold
    )
    kept_cid = next(
        f"keep-{i}" for i in range(500) if contact_sample_bucket(f"keep-{i}") < threshold
    )

    proc = ContactFilteringSpanProcessor(
        SimpleSpanProcessor(filtered_exporter),
        rate=rate,
        keep_errors=False,
        stamp_bucket=False,
    )
    provider = TracerProvider()
    provider.add_span_processor(proc)
    tracer = provider.get_tracer("test.bounds")

    # Spoofed negative bucket must not bypass filtering when contact hashes above threshold.
    with tracer.start_as_current_span(
        "spoofed-neg",
        attributes={"session.id": dropped_cid, SAMPLE_BUCKET_ATTRIBUTE: -1},
    ):
        pass
    # Spoofed out-of-range high bucket must not drop a kept contact.
    with tracer.start_as_current_span(
        "spoofed-high",
        attributes={"session.id": kept_cid, SAMPLE_BUCKET_ATTRIBUTE: SAMPLE_BUCKET_MODULUS},
    ):
        pass
    # Even without session.id, a negative pre-existing bucket is ignored (falls back to trace_id).
    assert proc._span_bucket(
        type("FakeSpan", (), {"attributes": {SAMPLE_BUCKET_ATTRIBUTE: -1}, "get_span_context": lambda self: None})(),
        remembered=None,
    ) is None
    assert proc._span_bucket(
        type("FakeSpan", (), {"attributes": {SAMPLE_BUCKET_ATTRIBUTE: SAMPLE_BUCKET_MODULUS}, "get_span_context": lambda self: None})(),
        remembered=None,
    ) is None

    assert [s.name for s in filtered_exporter.get_finished_spans()] == ["spoofed-high"]
    provider.shutdown()


def test_filtering_processor_custom_salt_and_contact_attribute_ignore_default_bucket():
    filtered_exporter = InMemorySpanExporter()
    rate = 0.25
    threshold = int(round(rate * SAMPLE_BUCKET_MODULUS))
    salt = "custom-salt-v2"

    # Find a contact that drops under default salt (bucket >= threshold) but keeps under custom salt.
    chosen = next(
        f"u-{i}"
        for i in range(2000)
        if contact_sample_bucket(f"u-{i}") >= threshold
        and contact_sample_bucket(f"u-{i}", salt=salt) < threshold
    )

    provider = TracerProvider()
    provider.add_span_processor(SampleBucketSpanProcessor(contact_attribute="user.id"))
    provider.add_span_processor(
        ContactFilteringSpanProcessor(
            SimpleSpanProcessor(filtered_exporter),
            rate=rate,
            contact_attribute="user.id",
            salt=salt,
            keep_errors=False,
        )
    )
    tracer = provider.get_tracer("test.salt")

    with using_user(chosen):
        with tracer.start_as_current_span("kept-under-salt"):
            pass

    assert [s.name for s in filtered_exporter.get_finished_spans()] == ["kept-under-salt"]
    provider.shutdown()


def test_contact_sampler_preserves_caller_attributes_when_stamp_bucket_false():
    exporter = InMemorySpanExporter()
    provider = TracerProvider(
        sampler=ContactSampler(1.0, stamp_bucket=False),
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test.preserve.attrs")

    with using_session("sess-preserve"):
        with tracer.start_as_current_span(
            "op", attributes={"contact_tag": "sess-preserve", "custom.key": "val"}
        ):
            pass

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    attrs = spans[0].attributes or {}
    assert attrs["contact_tag"] == "sess-preserve"
    assert attrs["custom.key"] == "val"
    assert SAMPLE_BUCKET_ATTRIBUTE not in attrs
    provider.shutdown()


def _three_level_traces(tracer, count):
    for idx in range(count):
        with tracer.start_as_current_span("root") as root:
            root.set_attribute("session.id", f"root-only-{idx}")
            with tracer.start_as_current_span("child"):
                with tracer.start_as_current_span("grandchild"):
                    pass


def _by_trace(spans):
    traces = {}
    for span in spans:
        traces.setdefault(span.context.trace_id, []).append(span)
    return traces.values()


@pytest.mark.parametrize("stamp_bucket", [True, False])
@pytest.mark.parametrize("fallback_to_trace_id", [True, False])
def test_filtering_processor_keeps_or_drops_whole_traces_when_only_the_root_names_the_contact(
    stamp_bucket, fallback_to_trace_id
):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(
        ContactFilteringSpanProcessor(
            SimpleSpanProcessor(exporter),
            rate=0.5,
            stamp_bucket=stamp_bucket,
            fallback_to_trace_id=fallback_to_trace_id,
        )
    )
    _three_level_traces(provider.get_tracer("test.root.contact"), 60)

    kept = _by_trace(exporter.get_finished_spans())
    expected = [i for i in range(60) if contact_sample_bucket(f"root-only-{i}") < 5_000]
    assert len(kept) == len(expected)
    assert all(len(trace) == 3 for trace in kept)
    provider.shutdown()


def _bucket_traces(emit, **options):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SampleBucketSpanProcessor(**options))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    emit(provider.get_tracer("test.root.bucket"), 10)
    provider.shutdown()
    traces = _by_trace(exporter.get_finished_spans())
    assert len(traces) == 10
    for trace in traces:
        root = next(span for span in trace if span.name == "root")
        yield root, [span.attributes.get(SAMPLE_BUCKET_ATTRIBUTE) for span in trace]


def test_bucket_processor_gives_descendants_the_contact_bucket_of_the_root():
    for root, buckets in _bucket_traces(_session_on_root_start):
        assert buckets == [contact_sample_bucket(root.attributes["session.id"])] * 3


def test_bucket_processor_gives_one_bucket_to_a_trace_whose_root_gets_the_contact_late():
    for root, buckets in _bucket_traces(_three_level_traces):
        assert root.attributes["session.id"]
        assert buckets == [contact_sample_bucket(f"{root.context.trace_id:032x}")] * 3


def test_bucket_processor_without_fallback_uses_the_late_contact_of_the_parent():
    for root, buckets in _bucket_traces(_three_level_traces, fallback_to_trace_id=False):
        contact_bucket = contact_sample_bucket(root.attributes["session.id"])
        # Spans end from the inside out; the root had no contact when it started.
        assert buckets == [contact_bucket, contact_bucket, None]


def _kept_trace_sizes(sampler, emit, count=400):
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=sampler)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    emit(provider.get_tracer("test.sizes"), count)
    provider.shutdown()
    return [len(trace) for trace in _by_trace(exporter.get_finished_spans())]


def _session_in_context(tracer, count):
    for idx in range(count):
        with using_session(f"in-context-{idx}"):
            _three_level_traces_without_contact(tracer)


def _three_level_traces_without_contact(tracer, root_attributes=None):
    with tracer.start_as_current_span("root", attributes=root_attributes):
        with tracer.start_as_current_span("child"):
            with tracer.start_as_current_span("grandchild"):
                pass


def _session_on_root_start(tracer, count):
    for idx in range(count):
        _three_level_traces_without_contact(tracer, {"session.id": f"on-root-{idx}"})


@pytest.mark.parametrize("emit", [_three_level_traces, _session_in_context])
def test_contact_sampler_alone_keeps_whole_traces(emit):
    # _three_level_traces sets the session after the root started, so the trace ID decides.
    sizes = _kept_trace_sizes(ContactSampler(0.25), emit)
    assert 60 <= len(sizes) <= 140
    assert set(sizes) == {3}


@pytest.mark.parametrize("emit", [_three_level_traces, _session_in_context, _session_on_root_start])
def test_parent_based_contact_sampler_keeps_whole_traces(emit):
    sizes = _kept_trace_sizes(parent_based_contact_sampler(0.25), emit)
    assert 60 <= len(sizes) <= 140
    assert set(sizes) == {3}


def _root_without_session_and_children_inside_one(tracer, session_id):
    with tracer.start_as_current_span("root"):
        with using_session(session_id):
            with tracer.start_as_current_span("child"):
                with tracer.start_as_current_span("grandchild"):
                    pass


@pytest.mark.parametrize("fallback_to_trace_id", [True, False])
def test_a_root_started_before_the_session_does_not_get_the_contact_bucket(fallback_to_trace_id):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(
        SampleBucketSpanProcessor(fallback_to_trace_id=fallback_to_trace_id)
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _root_without_session_and_children_inside_one(provider.get_tracer("test.late"), "late-session")

    spans = {span.name: span for span in exporter.get_finished_spans()}
    contact_bucket = contact_sample_bucket("late-session")
    assert spans["child"].attributes[SAMPLE_BUCKET_ATTRIBUTE] == contact_bucket
    assert spans["grandchild"].attributes[SAMPLE_BUCKET_ATTRIBUTE] == contact_bucket
    root = spans["root"]
    expected = (
        contact_sample_bucket(f"{root.context.trace_id:032x}") if fallback_to_trace_id else None
    )
    assert root.attributes.get(SAMPLE_BUCKET_ATTRIBUTE) == expected
    provider.shutdown()


def test_filter_without_fallback_drops_a_root_started_before_a_kept_session():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(
        ContactFilteringSpanProcessor(
            SimpleSpanProcessor(exporter), rate=0.5, fallback_to_trace_id=False
        )
    )
    tracer = provider.get_tracer("test.late.filter")
    kept = next(f"s-{i}" for i in range(100) if contact_sample_bucket(f"s-{i}") < 5_000)
    dropped = next(f"s-{i}" for i in range(100) if contact_sample_bucket(f"s-{i}") >= 5_000)

    _root_without_session_and_children_inside_one(tracer, dropped)
    assert exporter.get_finished_spans() == ()
    _root_without_session_and_children_inside_one(tracer, kept)
    assert [span.name for span in exporter.get_finished_spans()] == ["grandchild", "child"]
    provider.shutdown()


def test_filtered_spans_are_released_by_the_wrapped_processor():
    exporter = InMemorySpanExporter()
    delegate = FiSimpleSpanProcessor(exporter)
    provider = TracerProvider()
    provider.add_span_processor(ContactFilteringSpanProcessor(delegate, rate=0.0))
    tracer = provider.get_tracer("test.release")

    for idx in range(150):
        with tracer.start_as_current_span(f"filtered-{idx}"):
            pass
    assert delegate._active_spans == {}

    tracer.start_span("still-open")
    assert [span.name for span in delegate._active_spans.values()] == ["still-open"]
    provider.shutdown()
