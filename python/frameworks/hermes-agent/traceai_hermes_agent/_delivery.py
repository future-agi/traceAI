"""Bounded metadata-only diagnostics and a send-time disable fence."""
from __future__ import annotations

import datetime
import json
import os
import stat
import tempfile
import threading

from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from ._config import permitted, read_json, shared_writable


LOSS = ("lastError", "lastDropped", "lastDroppedAt")


def refused_spans(content: bytes) -> int:
    """Spans an OTLP server refused inside a successful answer; the SDK's exporter does not read this."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
    try:
        return ExportTraceServiceResponse.FromString(content).partial_success.rejected_spans
    except Exception:
        return 0


class Delivery(SpanExporter):
    def __init__(self, exporter: SpanExporter, config: dict, refused=lambda: 0):
        self.exporter, self.config, self.refused = exporter, config, refused
        self._lock = threading.Lock()
        self._state = dict(pending=0, exported=0, dropped=0, activatedAt=self.now(),
                           binding=config["diagnostic_binding"], **self._open_loss())
        self.record()

    def _open_loss(self) -> dict:
        """The loss an earlier process recorded; a new turn that arrives ends it, not a new process."""
        try:
            old = read_json(self.config["state"])
        except Exception:
            return {}
        if old.get("binding") != self.config["diagnostic_binding"] or not old.get("lastDroppedAt"):
            return {}
        return {key: old[key] for key in LOSS if key in old}

    def _lost(self, count: int, error: str) -> None:
        self.record(dropped=self._state["dropped"] + count, lastError=error,
                    lastDropped=(self._state.get("lastDropped") or 0) + count, lastDroppedAt=self.now())

    def _settled(self, spans) -> dict:
        """Other batches of a turn are accepted while one is refused, so only the root of a turn
        that began after the loss ends it."""
        dropped_at = self._state.get("lastDroppedAt")
        if dropped_at:
            after = datetime.datetime.fromisoformat(dropped_at).timestamp() * 1e9
            if not any(span.parent is None and span.start_time > after for span in spans):
                return {}
        return dict.fromkeys(LOSS)

    @staticmethod
    def now():
        return datetime.datetime.now(datetime.timezone.utc).isoformat()

    def record(self, **values):
        # Telemetry state must never wait for another Hermes process. Counters
        # are this process's latest snapshot, not a durable exactly-once ledger.
        with self._lock:
            self._state.update(values)
            path = self.config["state"]
            temporary = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                for parent in path.parents:
                    st = parent.lstat()
                    if not stat.S_ISDIR(st.st_mode) or (shared_writable(st) and not st.st_mode & stat.S_ISVTX):
                        return
                if path.parent.stat().st_uid != os.getuid() or path.parent.stat().st_mode & 0o077:
                    return
                read_json(path)  # reject symlink/non-owner/public destination
                fd, temporary = tempfile.mkstemp(prefix=".hermes-", dir=path.parent)
                with os.fdopen(fd, "w") as f:
                    json.dump(self._state, f)
                os.replace(temporary, path)
                temporary = None
            except Exception:
                pass
            finally:
                if temporary:
                    os.unlink(temporary)

    def export(self, spans):
        if not permitted(self.config):
            self._lost(len(spans), "DISABLED")
            return SpanExportResult.SUCCESS  # deliberately discarded, never retry
        result = self.exporter.export(spans)
        if result != SpanExportResult.SUCCESS:
            self._lost(len(spans), "EXPORT_NOT_ACCEPTED")
            return result
        refused = min(self.refused(), len(spans))
        if refused:
            self._state["exported"] += len(spans) - refused
            self._lost(refused, "PARTIAL_REJECTION")
        else:
            self.record(exported=self._state["exported"] + len(spans), lastAcceptedAt=self.now(),
                        **self._settled(spans))
        return result

    def shutdown(self):
        return self.exporter.shutdown()

    def force_flush(self, timeout_millis=2000):
        return self.exporter.force_flush(timeout_millis)
