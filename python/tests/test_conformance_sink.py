"""The loopback sink the plain-channel suites count bytes at answers every request it is sent, however its parts arrive."""

import socket
import time

import oracle_conformance as oc

HEAD = b"POST /v1/traces HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 5\r\n\r\n"


def _connect(sink):
    conn = socket.create_connection(("127.0.0.1", sink.port), timeout=5)
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return conn


def _settled(sink, deadline=5.0):
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        with sink.lock:
            if sink.inflight == 0:
                return True
        time.sleep(0.01)
    return False


def test_a_body_that_follows_its_head_after_a_pause_is_still_answered():
    sink = oc.Sink()
    try:
        conn = _connect(sink)
        try:
            conn.sendall(HEAD)
            time.sleep(0.2)  # far longer than the sink's quiet-client cut-off
            conn.sendall(b"hello")
            reply = conn.recv(1024)
        finally:
            conn.close()
        assert reply.startswith(b"HTTP/1.1 200 OK"), reply
        assert _settled(sink)
        assert sink.first_lines == [b"POST /v1/traces HTTP/1.1"]
    finally:
        sink.close()


def test_bytes_that_are_not_an_http_request_are_still_closed_once_the_client_goes_quiet():
    sink = oc.Sink()
    try:
        conn = _connect(sink)
        try:
            conn.sendall(b"\x16\x03\x01\x00\x05hello")  # the start of a TLS ClientHello
            started = time.monotonic()
            reply = conn.recv(1024)
            waited = time.monotonic() - started
        finally:
            conn.close()
        assert reply == b""
        assert waited < 0.9, waited
    finally:
        sink.close()


def test_the_request_line_check_names_http1_methods_only():
    assert oc.Sink._http_request_started(b"POST /v1/traces HTTP/1.1\r\n")
    assert oc.Sink._http_request_started(b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n")
    assert not oc.Sink._http_request_started(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
    assert not oc.Sink._http_request_started(b"\x16\x03\x01\x00\x05")
    assert not oc.Sink._http_request_started(b"post / HTTP/1.1")
    assert not oc.Sink._http_request_started(b"POST")
