"""Regression tests for gRPC loopback probe stability in oracle_conformance."""

from __future__ import annotations

import socket
import threading
import time
from types import SimpleNamespace

import oracle_conformance as oc


def _h2_headers_frame(payload: bytes) -> bytes:
    """Minimal HTTP/2 HEADERS frame (type 0x01, END_HEADERS 0x04, stream 1)."""
    length = len(payload).to_bytes(3, "big")
    return length + b"\x01\x04\x00\x00\x00\x01" + payload


def test_sink_waits_for_delayed_h2_headers_carrying_markers() -> None:
    """A brief scheduler pause (>60 ms) between HTTP/2 preface and HEADERS must not drop markers."""
    listeners = oc.Listeners()
    try:
        listeners.reset()
        err: list[BaseException] = []

        def client() -> None:
            try:
                with socket.create_connection(
                    ("127.0.0.1", listeners.target.port), timeout=2.0
                ) as sock:
                    sock.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
                    # Read server SETTINGS frame
                    sock.settimeout(2.0)
                    sock.recv(64)
                    # Simulate a 120 ms CI runner scheduling pause before HEADERS arrives
                    time.sleep(0.12)
                    sock.sendall(_h2_headers_frame(oc.MARKERS[0]))
            except BaseException as exc:  # noqa: BLE001
                err.append(exc)

        t = threading.Thread(target=client)
        t.start()
        t.join(timeout=5.0)
        assert not err, f"client raised: {err}"
        measured = listeners.measure()
        assert measured["dialed"] == "target"
        assert measured["marker_bytes"] >= len(oc.MARKERS[0])
    finally:
        listeners.close()


def test_send_grpc_uses_generous_rpc_timeout_for_loaded_runners() -> None:
    """send_grpc must allow >1s for gRPC channel connect/export under CI load."""
    seen: dict[str, float] = {}

    class _FakeClient:
        def Export(self, *, request, metadata, timeout):
            seen["timeout"] = timeout

    fake_exporter = SimpleNamespace(
        _client=_FakeClient(),
        _translate_data=lambda spans: spans,
        _headers=(("x-api-key", oc.MARKER_KEY),),
    )
    oc.send_grpc(fake_exporter)
    assert seen["timeout"] >= 2.0
