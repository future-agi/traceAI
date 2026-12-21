"""Size-bounded OTLP/HTTP span export.

The HTTP span exporter measures each batch with the encoder the OpenTelemetry exporter builds the request
body with. A batch over the limit is split at span boundaries above the transport, into one upstream
export per part; the requests session and its adapters are not read, copied or replaced. Most cases
stand in for the upstream ``export`` so they observe exactly which spans each request would carry; the
end-to-end cases send to a local server.
"""

import logging
import sys

import pytest
import requests
from opentelemetry.exporter.otlp.proto.common.trace_encoder import (
    encode_spans as common_encode_spans,
)
from opentelemetry.exporter.otlp.proto.http import trace_exporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from auto_mock_server import MockServer, decode_spans
from fi_instrumentation import otel

SUCCESS = SpanExportResult.SUCCESS
FAILURE = SpanExportResult.FAILURE
# Synthetic content that must not reach a log record.
MARKER = "zq-synthetic-content-7731"
# Not a Future AGI endpoint, and not contacted: the upstream export is replaced in these cases.
STUB_ENDPOINT = "http://collector.invalid:4318/v1/traces"


@pytest.fixture(autouse=True)
def local_http_env(monkeypatch, clean_env):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_COMPRESSION", "none")
    for name in (
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
        "OTEL_EXPORTER_OTLP_COMPRESSION",
        "OTEL_EXPORTER_OTLP_TIMEOUT",
        "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT",
        "FI_TRACES_URL",
        "FI_OTLP_HTTP_MAX_REQUEST_BYTES",
    ):
        monkeypatch.delenv(name, raising=False)
    # The missing-encoder warning is once per process; each case starts before it.
    monkeypatch.setattr(otel, "_span_encoder_missing_warned", False)


def _spans(*lengths):
    provider = TracerProvider(
        resource=Resource({}),
        sampler=ALWAYS_ON,
        span_limits=SpanLimits(max_span_attributes=8, max_span_attribute_length=1 << 20),
    )
    tracer = provider.get_tracer("size-test")
    spans = []
    try:
        for i, length in enumerate(lengths):
            span = tracer.start_span(f"{MARKER}-{i}", attributes={"sample": MARKER + "z" * length})
            span.end()
            spans.append(span)
    finally:
        provider.shutdown()
    return spans


def _size(spans):
    return len(common_encode_spans(list(spans)).SerializeToString())


def _names(bodies):
    return [s["name"] for s in decode_spans(bodies)]


class Upstream:
    """Stands in for the OpenTelemetry exporter's ``export``: records the spans of each request instead of sending."""

    def __init__(self, results=(), on_call=None):
        self.calls = []
        self.results = list(results)
        self.on_call = on_call

    def __call__(self, exporter, spans, kwargs):
        self.calls.append((spans, kwargs))
        if self.on_call is not None:
            self.on_call(exporter, len(self.calls))
        result = self.results.pop(0) if self.results else SUCCESS
        if isinstance(result, BaseException):
            raise result
        return result

    def sent(self):
        return [span for spans, _ in self.calls for span in spans]


def _stub_upstream(monkeypatch, upstream, with_timeout=False):
    if with_timeout:

        def export(self, spans, timeout_millis=None):
            return upstream(self, spans, {"timeout_millis": timeout_millis})

    else:

        def export(self, spans):
            return upstream(self, spans, {})

    monkeypatch.setattr(otel._HTTPSpanExporter, "export", export)


def _same_spans(actual, expected):
    return len(actual) == len(expected) and all(a is b for a, b in zip(actual, expected))


def _records(caplog):
    return [r for r in caplog.records if r.name == otel.__name__]


# ---- under the limit: today's single request ---------------------------------------------------------------------------


@pytest.mark.parametrize("spare_bytes", [0, 1])
@pytest.mark.parametrize("container", [list, tuple])
def test_batch_within_the_limit_is_one_upstream_export_of_the_same_object(monkeypatch, spare_bytes, container):
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    spans = container(_spans(64, 64, 64))
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=_size(spans) + spare_bytes)
    try:
        assert exporter.export(spans) == SUCCESS
    finally:
        exporter.shutdown()
    assert len(upstream.calls) == 1
    assert upstream.calls[0][0] is spans
    assert upstream.calls[0][1] == {}
    assert exporter.oversize_spans_dropped == 0


def test_measurement_uses_the_encoder_the_upstream_exporter_calls(monkeypatch):
    """Pins, on the installed release, that the upstream ``export`` encodes with its module's ``encode_spans``."""
    assert trace_exporter.encode_spans is common_encode_spans
    assert otel._upstream_span_encoder() is trace_exporter.encode_spans
    calls = []
    real = trace_exporter.encode_spans

    def counting(batch):
        calls.append(len(batch))
        return real(batch)

    monkeypatch.setattr(trace_exporter, "encode_spans", counting)
    spans = _spans(64, 64, 64)
    body = common_encode_spans(spans).SerializeToString()
    with MockServer() as server:
        exporter = otel.HTTPSpanExporter(endpoint=f"{server.url}/v1/traces", max_request_bytes=len(body))
        try:
            assert exporter.export(spans) == SUCCESS
        finally:
            exporter.shutdown()
    # Once to measure, once by the upstream exporter to build the body it sent.
    assert calls == [3, 3]
    assert server.collected == [body]


# ---- over the limit: split above the transport ---------------------------------------------------------------------------


def test_batch_over_the_limit_is_split_in_order_into_parts_that_fit(monkeypatch):
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    spans = _spans(*([2048] * 7))
    limit = _size(spans[:3])
    assert _size(spans) > limit
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=limit)
    try:
        assert exporter.export(spans) == SUCCESS
    finally:
        exporter.shutdown()
    assert len(upstream.calls) > 1
    assert _same_spans(upstream.sent(), spans)
    assert all(_size(part) <= limit for part, _ in upstream.calls)
    assert exporter.oversize_spans_dropped == 0


@pytest.mark.parametrize("compression", ["none", "gzip"])
def test_split_requests_reach_the_collector_each_within_the_uncompressed_limit(monkeypatch, compression):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_COMPRESSION", compression)
    spans = _spans(*([2048] * 5))
    limit = _size(spans[:2])
    with MockServer() as server:
        exporter = otel.HTTPSpanExporter(endpoint=f"{server.url}/v1/traces", max_request_bytes=limit)
        try:
            assert exporter.export(spans) == SUCCESS
        finally:
            exporter.shutdown()
    requests_seen = server.trace_requests()
    assert len(requests_seen) > 1
    # The mock server decompresses gzip bodies, so these are the uncompressed sizes.
    assert all(len(r["body"]) <= limit for r in requests_seen)
    assert _names(server.collected) == [s.name for s in spans]


# ---- a span that cannot fit on its own -------------------------------------------------------------------------------------


def test_oversize_span_is_dropped_counted_and_reported_without_content(monkeypatch, caplog):
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    spans = _spans(64, 16384, 64)
    limit = max(_size([spans[0]]), _size([spans[2]]))
    big = _size([spans[1]])
    assert big > limit
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=limit)
    try:
        with caplog.at_level(logging.DEBUG, logger=otel.__name__):
            assert exporter.export(spans) == FAILURE
    finally:
        exporter.shutdown()
    assert _same_spans(upstream.sent(), [spans[0], spans[2]])
    assert exporter.oversize_spans_dropped == 1
    drops = [r.getMessage() for r in _records(caplog) if r.levelno == logging.WARNING and "Dropped" in r.getMessage()]
    assert len(drops) == 1
    assert "Dropped 1 of 3 spans" in drops[0] and str(big) in drops[0] and str(limit) in drops[0]
    for record in caplog.records:
        assert MARKER not in record.getMessage()
        assert MARKER not in repr(record.args)


def test_single_oversize_span_is_not_sent_and_the_count_accumulates(monkeypatch):
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    small, big = _spans(64, 16384)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=_size([small]))
    try:
        # SimpleSpanProcessor exports a tuple of one span.
        assert exporter.export((big,)) == FAILURE
        assert exporter.export((big,)) == FAILURE
    finally:
        exporter.shutdown()
    assert upstream.calls == []
    assert exporter.oversize_spans_dropped == 2


def _drop_warnings(caplog):
    return [r.getMessage() for r in _records(caplog) if r.levelno == logging.WARNING and "Dropped" in r.getMessage()]


def test_oversize_warning_is_logged_at_most_once_a_minute_and_every_drop_is_counted(monkeypatch, caplog):
    clock = Clock()
    monkeypatch.setattr(otel, "_monotonic", clock)
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    small, big = _spans(64, 16384)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=_size([small]))
    try:
        with caplog.at_level(logging.WARNING, logger=otel.__name__):
            # One span per export, as SimpleSpanProcessor sends: 100 s, 130 s and 159 s, then 160 s.
            for at in (100.0, 130.0, 159.0, 160.0):
                clock.seconds = at
                assert exporter.export((big,)) == FAILURE
    finally:
        exporter.shutdown()
    assert upstream.calls == []
    assert exporter.oversize_spans_dropped == 4
    drops = _drop_warnings(caplog)
    assert len(drops) == 2
    assert "0 more dropped since the last such warning" in drops[0]
    assert "2 more dropped since the last such warning" in drops[1]


def test_oversize_warning_names_the_exporters_own_limit_when_it_is_lower(monkeypatch, caplog):
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    spans = _spans(64, 16384, 64)
    native = max(_size([spans[0]]), _size([spans[2]]))
    big = _size([spans[1]])
    assert big > native
    # The configured limit fits every span, so only the release's own limit can drop one.
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=2 * big)
    exporter._max_request_size = int(native)
    try:
        with caplog.at_level(logging.WARNING, logger=otel.__name__):
            assert exporter.export(spans) == FAILURE
    finally:
        exporter.shutdown()
    assert _same_spans(upstream.sent(), [spans[0], spans[2]])
    assert exporter.oversize_spans_dropped == 1
    drops = _drop_warnings(caplog)
    assert len(drops) == 1
    assert str(native) in drops[0] and "_max_request_size" in drops[0]
    assert "FI_OTLP_HTTP_MAX_REQUEST_BYTES" not in drops[0]


# ---- failures, shutdown and the deadline ---------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", [FAILURE, RuntimeError("synthetic transport error")], ids=["result", "exception"])
def test_failed_part_returns_failure_and_later_parts_are_not_sent(monkeypatch, failure):
    upstream = Upstream(results=[SUCCESS, failure])
    _stub_upstream(monkeypatch, upstream)
    spans = _spans(*([2048] * 5))
    limit = max(_size([s]) for s in spans)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=limit)
    try:
        assert exporter.export(spans) == FAILURE
    finally:
        exporter.shutdown()
    assert len(upstream.calls) == 2
    assert _same_spans(upstream.sent(), spans[:2])


def test_nothing_is_sent_after_shutdown_during_a_split_export(monkeypatch):
    upstream = Upstream(on_call=lambda exporter, n: exporter.shutdown() if n == 1 else None)
    _stub_upstream(monkeypatch, upstream)
    spans = _spans(*([2048] * 4))
    limit = max(_size([s]) for s in spans)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=limit)
    assert exporter.export(spans) == FAILURE
    assert len(upstream.calls) == 1
    assert exporter.export(spans) == FAILURE
    assert len(upstream.calls) == 1


@pytest.mark.parametrize("over_limit", [False, True], ids=["within-limit", "over-limit-with-oversize-span"])
def test_export_after_shutdown_encodes_counts_and_sends_nothing(monkeypatch, caplog, over_limit):
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    encoded = []
    real = trace_exporter.encode_spans

    def counting(batch):
        encoded.append(len(batch))
        return real(batch)

    spans = _spans(64, 16384, 64)
    limit = max(_size([spans[0]]), _size([spans[2]])) if over_limit else _size(spans)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=limit)
    exporter.shutdown()
    # Counted from here, so only the export after shutdown is observed.
    monkeypatch.setattr(trace_exporter, "encode_spans", counting)
    with caplog.at_level(logging.WARNING, logger=otel.__name__):
        assert exporter.export(spans) == FAILURE
        assert exporter.export(tuple(spans)) == FAILURE
    assert upstream.calls == []
    assert encoded == []
    assert exporter.oversize_spans_dropped == 0
    assert _drop_warnings(caplog) == []


def test_nothing_reaches_the_collector_after_shutdown():
    spans = _spans(*([2048] * 4))
    with MockServer() as server:
        for limit in (_size(spans), max(_size([s]) for s in spans)):
            exporter = otel.HTTPSpanExporter(endpoint=f"{server.url}/v1/traces", max_request_bytes=limit)
            exporter.shutdown()
            assert exporter.export(spans) == FAILURE
    assert server.trace_requests() == []


class Clock:
    def __init__(self):
        self.seconds = 100.0

    def __call__(self):
        return self.seconds


@pytest.mark.parametrize("with_timeout", [False, True], ids=["export(spans)", "export(spans, timeout_millis)"])
def test_no_part_starts_after_the_deadline(monkeypatch, with_timeout):
    clock = Clock()
    monkeypatch.setattr(otel, "_monotonic", clock)

    def two_seconds_per_request(exporter, n):
        clock.seconds += 2.0

    upstream = Upstream(on_call=two_seconds_per_request)
    _stub_upstream(monkeypatch, upstream, with_timeout=with_timeout)
    spans = _spans(*([2048] * 5))
    limit = max(_size([s]) for s in spans)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=limit, timeout=5)
    try:
        assert exporter.export(spans) == FAILURE
    finally:
        exporter.shutdown()
    # 5 s budget: parts start at 0 s, 2 s and 4 s; the fourth would start at 6 s and is not sent.
    assert len(upstream.calls) == 3
    assert _same_spans(upstream.sent(), spans[:3])
    if with_timeout:
        assert [kwargs["timeout_millis"] for _, kwargs in upstream.calls] == pytest.approx([5000.0, 3000.0, 1000.0])
    else:
        assert all(kwargs == {} for _, kwargs in upstream.calls)


def test_with_the_installed_export_signature_no_part_starts_after_the_deadline(monkeypatch):
    """The installed OpenTelemetry ``export(self, spans)`` sends each part to a local collector; only the clock is
    replaced. The deadline is checked before each part. The part in flight when it passes is not cut off: that one
    is delivered after the deadline, which is the documented limit on releases whose export takes no per-call timeout.
    """
    clock = Clock()
    monkeypatch.setattr(otel, "_monotonic", clock)
    installed = otel._HTTPSpanExporter.export
    starts = []

    # The same parameters as the installed release's export: no timeout_millis, so none can be passed through.
    def export(self, spans):
        starts.append(clock.seconds)
        result = installed(self, spans)
        # Each request takes 2 s of the fake clock, counted once it has been sent.
        clock.seconds += 2.0
        return result

    monkeypatch.setattr(otel._HTTPSpanExporter, "export", export)
    assert not otel._upstream_export_takes_timeout()
    spans = _spans(*([2048] * 5))
    limit = max(_size([s]) for s in spans)
    with MockServer() as server:
        exporter = otel.HTTPSpanExporter(endpoint=f"{server.url}/v1/traces", max_request_bytes=limit, timeout=5)
        try:
            assert exporter.export(spans) == FAILURE
        finally:
            exporter.shutdown()
    deadline = 100.0 + 5
    # Parts start at 0 s, 2 s and 4 s of a 5 s timeout; the fourth would start at 6 s and is not sent.
    assert starts == pytest.approx([100.0, 102.0, 104.0])
    assert all(start < deadline for start in starts)
    assert len(server.trace_requests()) == 3
    assert _names(server.collected) == [s.name for s in spans[:3]]
    # The third part was in flight at the deadline and ended after it; it was still delivered.
    assert clock.seconds > deadline


# ---- the encoder cannot be loaded: fail closed to a single export ---------------------------------------------------------


def test_missing_encoder_sends_the_batch_whole_and_warns_once(monkeypatch, caplog):
    monkeypatch.delattr(trace_exporter, "encode_spans", raising=False)
    # A None entry makes the import of the common encoder fail.
    monkeypatch.setitem(sys.modules, "opentelemetry.exporter.otlp.proto.common.trace_encoder", None)
    assert otel._upstream_span_encoder() is None
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    spans = _spans(*([2048] * 4))
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=max(_size([s]) for s in spans))
    try:
        with caplog.at_level(logging.WARNING, logger=otel.__name__):
            assert exporter.export(spans) == SUCCESS
            assert exporter.export(spans) == SUCCESS
    finally:
        exporter.shutdown()
    assert len(upstream.calls) == 2
    assert all(part is spans for part, _ in upstream.calls)
    warnings = [r for r in _records(caplog) if "encoder" in r.getMessage()]
    assert len(warnings) == 1


def test_exporter_module_without_its_encoder_sends_the_batch_whole_and_warns_once(monkeypatch, caplog):
    # The common encoder still imports, but it is not the function the exporter builds the body with, so the
    # batch is not measured with it: it goes out whole, as before the bound.
    monkeypatch.delattr(trace_exporter, "encode_spans", raising=False)
    assert otel._upstream_span_encoder() is None
    upstream = Upstream()
    _stub_upstream(monkeypatch, upstream)
    spans = _spans(*([2048] * 4))
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=max(_size([s]) for s in spans))
    try:
        with caplog.at_level(logging.WARNING, logger=otel.__name__):
            assert exporter.export(spans) == SUCCESS
            assert exporter.export(spans) == SUCCESS
    finally:
        exporter.shutdown()
    assert len(upstream.calls) == 2
    assert all(part is spans for part, _ in upstream.calls)
    warnings = [r.getMessage() for r in _records(caplog) if "encoder" in r.getMessage()]
    assert len(warnings) == 1
    assert MARKER not in warnings[0]


def test_encoder_present_in_the_exporter_module_logs_no_encoder_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=otel.__name__):
        assert otel._upstream_span_encoder() is trace_exporter.encode_spans
    assert not [r for r in _records(caplog) if "encoder" in r.getMessage()]


# ---- the transport is not touched ---------------------------------------------------------------------------------------


def _transport_state(exporter):
    session = otel._requests_session_of(exporter)
    assert session is not None
    return {
        "session": session,
        "adapter_map": session.adapters,
        "adapters": dict(session.adapters),
        "hooks": session.hooks,
        "request": session.__dict__.get("request"),
        "sender": exporter.__dict__.get("_fi_sender"),
    }


@pytest.mark.parametrize("case", ["future-agi-plain-channel", "own-session", "caller-session"])
def test_split_exports_keep_the_session_adapters_and_isolation_objects(monkeypatch, case):
    spans = _spans(*([2048] * 4))
    limit = max(_size([s]) for s in spans)
    caller = requests.Session() if case == "caller-session" else None
    with MockServer() as server:
        if case == "future-agi-plain-channel":
            monkeypatch.setenv("FI_TRACES_URL", server.url)
            monkeypatch.setenv("FI_API_KEY", "fi-api-PLACEHOLDER")
            monkeypatch.setenv("FI_SECRET_KEY", "fi-secret-PLACEHOLDER")
            exporter = otel.HTTPSpanExporter(timeout=5, max_request_bytes=limit)
        else:
            kwargs = {"session": caller} if caller is not None else {}
            exporter = otel.HTTPSpanExporter(
                endpoint=f"{server.url}/v1/traces", timeout=5, max_request_bytes=limit, **kwargs
            )
        try:
            before = _transport_state(exporter)
            caller_adapters = dict(caller.adapters) if caller is not None else None
            if case == "future-agi-plain-channel":
                # The isolated sender exists, so its identity below is a real check.
                assert before["sender"] is not None and before["sender"][0] is before["session"]
            assert exporter.export(spans) == SUCCESS
            assert exporter.export(spans) == SUCCESS
            after = _transport_state(exporter)
        finally:
            exporter.shutdown()
            if caller is not None:
                caller.close()
    assert len(server.trace_requests()) == 2 * len(spans)
    assert _names(server.collected) == [s.name for s in spans] * 2
    assert after["session"] is before["session"]
    assert after["adapter_map"] is before["adapter_map"]
    assert list(after["adapters"]) == list(before["adapters"])
    assert all(after["adapters"][prefix] is adapter for prefix, adapter in before["adapters"].items())
    assert after["hooks"] is before["hooks"]
    assert after["request"] is before["request"]
    assert after["sender"] is before["sender"]
    if caller is not None:
        assert all(caller.adapters[prefix] is adapter for prefix, adapter in caller_adapters.items())


# ---- configuration -------------------------------------------------------------------------------------------------------


def test_limit_defaults_to_15_mib_and_reads_the_environment(monkeypatch, caplog):
    assert otel._http_max_request_bytes(None) == 15 * 1024 * 1024
    monkeypatch.setenv("FI_OTLP_HTTP_MAX_REQUEST_BYTES", "4096")
    assert otel._http_max_request_bytes(None) == 4096
    assert otel._http_max_request_bytes(8192) == 8192
    with caplog.at_level(logging.WARNING, logger=otel.__name__):
        monkeypatch.setenv("FI_OTLP_HTTP_MAX_REQUEST_BYTES", "0")
        assert otel._http_max_request_bytes(None) == 15 * 1024 * 1024
    assert any("FI_OTLP_HTTP_MAX_REQUEST_BYTES" in r.getMessage() for r in _records(caplog))


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "4096"])
def test_invalid_keyword_limit_is_refused(value):
    with pytest.raises(ValueError, match="positive integer"):
        otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=value)


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("explicit", [False, True], ids=["env", "keyword-over-env"])
def test_register_splits_with_the_configured_limit(monkeypatch, batch, explicit):
    limit = 8192
    monkeypatch.setenv("FI_OTLP_HTTP_MAX_REQUEST_BYTES", "1" if explicit else str(limit))
    options = {"max_request_bytes": limit} if explicit else {}
    if batch:
        options.update(max_export_batch_size=8, schedule_delay_millis=60_000)
    with MockServer() as server:
        monkeypatch.setenv("FI_TRACES_URL", server.url)
        provider = otel.register(
            batch=batch,
            verbose=False,
            sampler=ALWAYS_ON,
            span_limits=SpanLimits(max_span_attributes=8, max_span_attribute_length=1 << 20),
            **options,
        )
        try:
            tracer = provider.get_tracer("size-test")
            for name, length in (("first", 3000), ("too-large", 2 * limit), ("second", 3000), ("third", 3000)):
                tracer.start_span(name, attributes={"sample": "z" * length}).end()
            provider.force_flush()
        finally:
            provider.shutdown()
    attempts = server.trace_requests()
    assert attempts
    assert all(len(r["body"]) <= limit for r in attempts)
    assert _names(server.collected) == ["first", "second", "third"]


# Kept apart from the gRPC case below so that a CI profile deselecting tests named for gRPC still runs this one.
def test_caller_supplied_exporter_is_not_wrapped():
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    supplied = InMemorySpanExporter()
    processor = otel.SimpleSpanProcessor(span_exporter=supplied, max_request_bytes=1)
    assert processor.span_exporter is supplied


def test_grpc_exporter_is_not_wrapped():
    if not otel._GRPC_INSTALLED:
        pytest.skip("the gRPC exporter is not installed")
    assert not hasattr(otel.GRPCSpanExporter, "oversize_spans_dropped")


# ---- reactive HTTP 413 splitting ---------------------------------------------------------------------------------------


def test_reactive_413_splits_batch_in_order_and_succeeds(monkeypatch):
    spans = _spans(200, 200, 200, 200)
    attempts = []
    delivered = []

    def export(self, batch, **_kwargs):
        attempts.append(list(batch))
        if len(batch) > 1:
            self._fi_record_status(413)
            return FAILURE
        self._fi_record_status(200)
        delivered.extend(batch)
        return SUCCESS

    monkeypatch.setattr(otel._HTTPSpanExporter, "export", export)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=100_000)
    try:
        assert exporter.export(spans) == SUCCESS
        assert _same_spans(delivered, spans)
        assert [len(call) for call in attempts] == [4, 2, 1, 1, 2, 1, 1]
        assert exporter.oversize_spans_dropped == 0
    finally:
        exporter.shutdown()


def test_reactive_413_drops_single_oversize_span_without_retrying_and_keeps_others(monkeypatch, caplog):
    spans = _spans(200, 300, 200)
    oversize_span = spans[1]
    single_reject_count = 0
    delivered = []

    def export(self, batch, **_kwargs):
        nonlocal single_reject_count
        if any(s is oversize_span for s in batch):
            if len(batch) == 1:
                single_reject_count += 1
            self._fi_record_status(413)
            return FAILURE
        self._fi_record_status(200)
        delivered.extend(batch)
        return SUCCESS

    monkeypatch.setattr(otel._HTTPSpanExporter, "export", export)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=100_000)
    try:
        with caplog.at_level(logging.WARNING, logger=otel.__name__):
            assert exporter.export(spans) == FAILURE
        assert _same_spans(delivered, [spans[0], spans[2]])
        assert single_reject_count == 1
        assert exporter.oversize_spans_dropped == 1
        warnings = [r.getMessage() for r in _records(caplog) if r.levelno == logging.WARNING]
        assert any("HTTP 413" in msg and "Dropped 1 of 3 spans" in msg for msg in warnings)
        assert all(MARKER not in msg for msg in warnings)
    finally:
        exporter.shutdown()


def test_reactive_413_respects_max_split_depth(monkeypatch):
    spans = _spans(200, 200, 200, 200)
    attempts = []

    def export(self, batch, **_kwargs):
        attempts.append(len(batch))
        self._fi_record_status(413)
        return FAILURE

    monkeypatch.setattr(otel, "_DEFAULT_HTTP_MAX_SPLIT_DEPTH", 1)
    monkeypatch.setattr(otel._HTTPSpanExporter, "export", export)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=100_000)
    try:
        assert exporter.export(spans) == FAILURE
        # Depth 0 splits 4 -> (2, 2) at depth 1; depth 1 cannot split further, so stops after first 2-span chunk.
        assert attempts == [4, 2]
    finally:
        exporter.shutdown()


def test_reactive_413_stops_at_shutdown(monkeypatch):
    spans = _spans(200, 200, 200, 200)
    attempts = []

    def export(self, batch, **_kwargs):
        attempts.append(len(batch))
        if len(attempts) == 1:
            self._fi_record_status(413)
            self._fi_shut_down = True
            return FAILURE
        self._fi_record_status(200)
        return SUCCESS

    monkeypatch.setattr(otel._HTTPSpanExporter, "export", export)
    exporter = otel.HTTPSpanExporter(endpoint=STUB_ENDPOINT, max_request_bytes=100_000)
    try:
        assert exporter.export(spans) == FAILURE
        assert attempts == [4]
    finally:
        exporter.shutdown()


def test_reactive_413_end_to_end_against_local_http_server():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    spans = _spans(2500, 2500)
    single_size = _size([spans[0]])
    pair_size = _size(spans)
    assert single_size < pair_size
    cap_bytes = single_size + 100
    assert cap_bytes < pair_size

    statuses = []
    received_bodies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            if len(body) > cap_bytes:
                statuses.append(413)
                self.send_response(413)
                self.end_headers()
                return
            statuses.append(200)
            received_bodies.append(body)
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        exporter = otel.HTTPSpanExporter(
            endpoint=f"http://127.0.0.1:{port}/v1/traces",
            max_request_bytes=pair_size + 50_000,
        )
        try:
            assert exporter.export(spans) == SUCCESS
            assert statuses == [413, 200, 200]
            assert exporter.oversize_spans_dropped == 0
            assert _names(received_bodies) == [spans[0].name, spans[1].name]
        finally:
            exporter.shutdown()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_reactive_413_single_span_end_to_end_does_not_loop(caplog):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    spans = _spans(2500)
    statuses = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            statuses.append(413)
            self.send_response(413)
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        exporter = otel.HTTPSpanExporter(
            endpoint=f"http://127.0.0.1:{port}/v1/traces",
            max_request_bytes=100_000,
        )
        try:
            with caplog.at_level(logging.WARNING, logger=otel.__name__):
                assert exporter.export(spans) == FAILURE
            assert statuses == [413]
            assert exporter.oversize_spans_dropped == 1
            warnings = [r.getMessage() for r in _records(caplog) if r.levelno == logging.WARNING]
            assert any("HTTP 413" in msg for msg in warnings)
            assert all(MARKER not in msg for msg in warnings)
        finally:
            exporter.shutdown()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
