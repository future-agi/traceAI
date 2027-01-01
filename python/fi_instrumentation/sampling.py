"""Contact-consistent sampling and dual-exporter filtering for OpenTelemetry spans.

Provides deterministic contact-level sampling (`fi.sample.bucket` in `0..9999`) so
all traces belonging to a given contact/session share the same keep/drop decision:

- `contact_sample_bucket(contact_id, *, salt="")`: deterministic SHA-256 hash mod 10,000.
- `ContactSampler` / `parent_based_contact_sampler`: OTel head sampler that samples by
  contact identity (default `session.id`) down to 0.01% (1/10,000) and stamps
  `fi.sample.bucket` on kept spans.
- `SampleBucketSpanProcessor`: stamps `fi.sample.bucket` on every span on start so an
  external OTel Collector can apply `numeric_attribute` tail-sampling policies consistently.
- `ContactFilteringSpanProcessor`: wraps a single destination `SpanProcessor` so an
  application sharing one `TracerProvider` across multiple exporters (e.g. full traces
  to one backend, sampled contacts + errors to Future AGI) filters only the wrapped leg.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import math
import threading
from typing import Mapping, Optional, Sequence, Tuple

from opentelemetry.context import Context, get_value
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.sdk.trace.sampling import (
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
)
from opentelemetry.trace import Link, SpanKind, StatusCode, get_current_span
from opentelemetry.trace.span import TraceState
from opentelemetry.util.types import Attributes

SAMPLE_BUCKET_ATTRIBUTE = "fi.sample.bucket"
SAMPLE_BUCKET_MODULUS = 10_000
DEFAULT_CONTACT_ATTRIBUTE = "session.id"
_MAX_INFLIGHT_BUCKETS = 65_536


def _validate_rate(rate: float) -> float:
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        raise ValueError("rate must be a finite number between 0.0 and 1.0")
    value = float(rate)
    if not math.isfinite(value) or value < 0.0 or value > 1.0:
        raise ValueError("rate must be a finite number between 0.0 and 1.0")
    return value


def _rate_threshold(rate: float) -> int:
    if rate <= 0.0:
        return 0
    if rate >= 1.0:
        return SAMPLE_BUCKET_MODULUS
    return int(round(rate * SAMPLE_BUCKET_MODULUS))


def contact_sample_bucket(contact_id: str, *, salt: str = "") -> int:
    """Return a deterministic integer bucket in ``[0, 9999]`` for ``contact_id``."""
    payload = f"{salt}:{contact_id}" if salt else str(contact_id)
    digest = hashlib.sha256(payload.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % SAMPLE_BUCKET_MODULUS


def _extract_contact_id(
    parent_context: Optional[Context],
    attributes: Optional[Mapping[str, object]],
    contact_attribute: str,
) -> Optional[str]:
    if attributes:
        raw = attributes.get(contact_attribute)
        if raw is not None:
            text = str(raw).strip()
            if text:
                return text
    ctx_val = get_value(contact_attribute, context=parent_context)
    if ctx_val is not None:
        text = str(ctx_val).strip()
        if text:
            return text
    return None


def _parent_contact_id(
    parent_context: Optional[Context], contact_attribute: str
) -> Optional[str]:
    """The contact that the local parent span carries.

    For the span processors only. ``ContactSampler`` must not look at the parent: its root
    may be sampled by the trace ID already, and the children have to follow that decision.
    """
    return _extract_contact_id(
        Context(), _parent_attributes(parent_context), contact_attribute
    )


def _parent_attributes(parent_context: Optional[Context]) -> Mapping[str, object]:
    """Attributes of the local parent span; empty for a root span or a remote parent."""
    return getattr(get_current_span(parent_context), "attributes", None) or {}


def _is_bucket(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 <= value < SAMPLE_BUCKET_MODULUS
    )


class ContactSampler(Sampler):
    """Head sampler that makes a consistent keep/drop decision per contact/session.

    Resolves ``contact_attribute`` (default ``"session.id"``) from the span's start
    attributes or active OpenTelemetry context, hashes it into ``0..9999``, and keeps
    every trace whose bucket is strictly below ``round(rate * 10_000)``.

    ``fallback_to_trace_id``: a trace without a contact is sampled by its trace ID, at the
    same rate. With ``False`` every trace without a contact is dropped at any rate below
    1.0, also at 0.99 and also when it contains an error.

    Used as the provider's sampler, this class decides every span on its own, from that
    span's start attributes and context. Traces stay whole when the contact is in the
    OpenTelemetry context (``using_session``) before the root starts. When only some spans
    of a trace start with the contact, as with ``session.id`` in the root's start attributes,
    a trace can lose spans. Use :func:`parent_based_contact_sampler` to keep whole traces.
    """

    def __init__(
        self,
        rate: float,
        *,
        contact_attribute: str = DEFAULT_CONTACT_ATTRIBUTE,
        salt: str = "",
        fallback_to_trace_id: bool = True,
        stamp_bucket: bool = True,
    ) -> None:
        self._rate = _validate_rate(rate)
        self._threshold = _rate_threshold(self._rate)
        self._contact_attribute = contact_attribute
        self._salt = salt
        self._fallback_to_trace_id = fallback_to_trace_id
        self._stamp_bucket = stamp_bucket

    @property
    def rate(self) -> float:
        return self._rate

    @property
    def contact_attribute(self) -> str:
        return self._contact_attribute

    def should_sample(
        self,
        parent_context: Optional[Context],
        trace_id: int,
        name: str,
        kind: Optional[SpanKind] = None,
        attributes: Attributes = None,
        links: Optional[Sequence[Link]] = None,
        trace_state: Optional[TraceState] = None,
    ) -> SamplingResult:
        if trace_state is None:
            parent_span_ctx = get_current_span(parent_context).get_span_context()
            trace_state = parent_span_ctx.trace_state

        contact_id = _extract_contact_id(
            parent_context, attributes, self._contact_attribute
        )
        bucket: Optional[int] = None
        if contact_id is not None:
            bucket = contact_sample_bucket(contact_id, salt=self._salt)
        elif self._fallback_to_trace_id:
            bucket = contact_sample_bucket(f"{trace_id:032x}", salt=self._salt)

        if self._threshold >= SAMPLE_BUCKET_MODULUS:
            decision = Decision.RECORD_AND_SAMPLE
        elif self._threshold <= 0 or bucket is None:
            decision = Decision.DROP
        elif bucket < self._threshold:
            decision = Decision.RECORD_AND_SAMPLE
        else:
            decision = Decision.DROP

        if decision == Decision.DROP:
            result_attrs: Attributes = None
        elif self._stamp_bucket and bucket is not None:
            result_attrs = (
                {**attributes, SAMPLE_BUCKET_ATTRIBUTE: bucket}
                if attributes
                else {SAMPLE_BUCKET_ATTRIBUTE: bucket}
            )
        else:
            result_attrs = attributes
        return SamplingResult(
            decision=decision,
            attributes=result_attrs,
            trace_state=trace_state,
        )

    def get_description(self) -> str:
        return (
            f"ContactSampler(rate={self._rate}, "
            f"contact_attribute={self._contact_attribute!r})"
        )


def parent_based_contact_sampler(
    rate: float,
    *,
    contact_attribute: str = DEFAULT_CONTACT_ATTRIBUTE,
    salt: str = "",
    fallback_to_trace_id: bool = True,
    stamp_bucket: bool = True,
) -> ParentBased:
    """Return ``ParentBased(root=ContactSampler(...))`` so child spans follow their root.

    See :class:`ContactSampler` for the arguments; ``fallback_to_trace_id=False`` drops
    every trace that has no contact when its root starts, at any rate below 1.0.
    """
    return ParentBased(
        root=ContactSampler(
            rate,
            contact_attribute=contact_attribute,
            salt=salt,
            fallback_to_trace_id=fallback_to_trace_id,
            stamp_bucket=stamp_bucket,
        )
    )


class SampleBucketSpanProcessor(SpanProcessor):
    """Stamp ``fi.sample.bucket`` on every span on start for OTel Collector tail sampling.

    A span without a contact of its own gets the bucket of its parent. The bucket is set when
    a span starts, so set the contact before the root starts, or in its start attributes. A
    trace whose root gets its contact later has the bucket of the trace ID on every span.

    ``fallback_to_trace_id``: a span without a contact and without a parent bucket gets the
    bucket of its trace ID. With ``False`` it gets no bucket, so a policy on the bucket never
    keeps it: a trace without a contact then reaches the destination only through another
    policy, such as one for errors.
    """

    def __init__(
        self,
        *,
        contact_attribute: str = DEFAULT_CONTACT_ATTRIBUTE,
        salt: str = "",
        fallback_to_trace_id: bool = True,
    ) -> None:
        self._contact_attribute = contact_attribute
        self._salt = salt
        self._fallback_to_trace_id = fallback_to_trace_id

    def on_start(
        self,
        span: Span,
        parent_context: Optional[Context] = None,
    ) -> None:
        if not span.is_recording():
            return
        span_attrs = getattr(span, "attributes", None)
        if span_attrs and SAMPLE_BUCKET_ATTRIBUTE in span_attrs:
            return
        contact_id = _extract_contact_id(
            parent_context, span_attrs, self._contact_attribute
        )
        if contact_id is None:
            # Before the parent's contact: the parent may have got it after its own bucket.
            parent_bucket = _parent_attributes(parent_context).get(SAMPLE_BUCKET_ATTRIBUTE)
            if _is_bucket(parent_bucket):
                span.set_attribute(SAMPLE_BUCKET_ATTRIBUTE, parent_bucket)
                return
            contact_id = _parent_contact_id(parent_context, self._contact_attribute)
        if contact_id is not None:
            span.set_attribute(
                SAMPLE_BUCKET_ATTRIBUTE,
                contact_sample_bucket(contact_id, salt=self._salt),
            )
        elif self._fallback_to_trace_id:
            span_ctx = span.get_span_context()
            if span_ctx is not None and span_ctx.trace_id:
                span.set_attribute(
                    SAMPLE_BUCKET_ATTRIBUTE,
                    contact_sample_bucket(
                        f"{span_ctx.trace_id:032x}", salt=self._salt
                    ),
                )

    def on_end(self, span: ReadableSpan) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class ContactFilteringSpanProcessor(SpanProcessor):
    """Filter spans for one exporter by contact bucket without affecting sibling exporters.

    ``fallback_to_trace_id``: a trace without a contact is kept or dropped by its trace ID, at
    the same rate. With ``False`` every span without a contact is dropped at any rate below
    1.0, except error spans when ``keep_errors`` is on.

    A span without a contact of its own follows its parent as long as the parent has not ended.
    When only the root span carries the contact, a span that starts after its parent ended, as
    background work does, is kept or dropped by its trace ID, apart from its trace. Set the
    contact with ``using_session`` around the root span to keep such a trace whole: the context
    carries it to every span.

    ``stamp_bucket``: a root span that gets its contact after it started carries the bucket of its
    trace ID, while the filter decides by the contact.
    """

    def __init__(
        self,
        delegate: SpanProcessor,
        rate: float,
        *,
        contact_attribute: str = DEFAULT_CONTACT_ATTRIBUTE,
        salt: str = "",
        keep_errors: bool = True,
        fallback_to_trace_id: bool = True,
        stamp_bucket: bool = True,
    ) -> None:
        self._delegate = delegate
        self._rate = _validate_rate(rate)
        self._threshold = _rate_threshold(self._rate)
        self._contact_attribute = contact_attribute
        self._salt = salt
        self._keep_errors = keep_errors
        self._fallback_to_trace_id = fallback_to_trace_id
        self._stamp_bucket = stamp_bucket
        self._bucket_lock = threading.Lock()
        self._inflight_buckets: OrderedDict[Tuple[int, int], int] = OrderedDict()

    def _remember_bucket(self, span: Span, bucket: int) -> None:
        span_ctx = span.get_span_context()
        if span_ctx is None or not span_ctx.trace_id or not span_ctx.span_id:
            return
        key = (span_ctx.trace_id, span_ctx.span_id)
        with self._bucket_lock:
            self._inflight_buckets[key] = bucket
            self._inflight_buckets.move_to_end(key)
            while len(self._inflight_buckets) > _MAX_INFLIGHT_BUCKETS:
                self._inflight_buckets.popitem(last=False)

    def _parent_bucket(self, parent_context: Optional[Context]) -> Optional[int]:
        parent_ctx = get_current_span(parent_context).get_span_context()
        with self._bucket_lock:
            return self._inflight_buckets.get((parent_ctx.trace_id, parent_ctx.span_id))

    def _pop_remembered_bucket(self, span: ReadableSpan) -> Optional[int]:
        span_ctx = span.get_span_context()
        if span_ctx is None or not span_ctx.trace_id or not span_ctx.span_id:
            return None
        key = (span_ctx.trace_id, span_ctx.span_id)
        with self._bucket_lock:
            return self._inflight_buckets.pop(key, None)

    def on_start(
        self,
        span: Span,
        parent_context: Optional[Context] = None,
    ) -> None:
        if span.is_recording():
            span_attrs = getattr(span, "attributes", None)
            contact_id = _extract_contact_id(
                parent_context, span_attrs, self._contact_attribute
            ) or _parent_contact_id(parent_context, self._contact_attribute)
            bucket: Optional[int] = None
            if contact_id is not None:
                bucket = contact_sample_bucket(contact_id, salt=self._salt)
            else:
                bucket = self._parent_bucket(parent_context)
            if bucket is None and self._fallback_to_trace_id:
                span_ctx = span.get_span_context()
                if span_ctx is not None and span_ctx.trace_id:
                    bucket = contact_sample_bucket(
                        f"{span_ctx.trace_id:032x}", salt=self._salt
                    )
            if bucket is not None:
                self._remember_bucket(span, bucket)
                if self._stamp_bucket and not (
                    span_attrs and SAMPLE_BUCKET_ATTRIBUTE in span_attrs
                ):
                    span.set_attribute(SAMPLE_BUCKET_ATTRIBUTE, bucket)
        self._delegate.on_start(span, parent_context=parent_context)

    def _span_bucket(
        self, span: ReadableSpan, remembered: Optional[int]
    ) -> Optional[int]:
        attrs = span.attributes or {}
        raw_contact = attrs.get(self._contact_attribute)
        if raw_contact is not None:
            text = str(raw_contact).strip()
            if text:
                return contact_sample_bucket(text, salt=self._salt)
        if remembered is not None:
            return remembered
        if not self._salt and self._contact_attribute == DEFAULT_CONTACT_ATTRIBUTE:
            existing = attrs.get(SAMPLE_BUCKET_ATTRIBUTE)
            if _is_bucket(existing):
                return existing
        if self._fallback_to_trace_id:
            span_ctx = span.get_span_context()
            if span_ctx is not None and span_ctx.trace_id:
                return contact_sample_bucket(
                    f"{span_ctx.trace_id:032x}", salt=self._salt
                )
        return None

    def _should_export(
        self, span: ReadableSpan, remembered: Optional[int]
    ) -> bool:
        if (
            self._keep_errors
            and span.status is not None
            and span.status.status_code == StatusCode.ERROR
        ):
            return True
        if self._threshold >= SAMPLE_BUCKET_MODULUS:
            return True
        if self._threshold <= 0:
            return False
        bucket = self._span_bucket(span, remembered)
        return bucket is not None and bucket < self._threshold

    def on_end(self, span: ReadableSpan) -> None:
        remembered = self._pop_remembered_bucket(span)
        if self._should_export(span, remembered):
            self._delegate.on_end(span)
            return
        # A delegate that tracks open spans (fi_instrumentation's SimpleSpanProcessor) saw this one start.
        stop_tracking = getattr(self._delegate, "stop_tracking", None)
        if callable(stop_tracking):
            stop_tracking(span)

    def shutdown(self) -> None:
        with self._bucket_lock:
            self._inflight_buckets.clear()
        self._delegate.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._delegate.force_flush(timeout_millis)
