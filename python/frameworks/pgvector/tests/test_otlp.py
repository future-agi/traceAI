"""Serialize actual OTLP HTTP exports to a localhost-only receiver."""

import asyncio
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import psycopg2
import pytest
from google.protobuf.json_format import MessageToDict
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from .test_instrumentor import (  # noqa: F401
    AsyncCursor3,
    SyntheticDriverError,
    open_cursor,
    telemetry,
)


def test_otlp_wire_privacy_and_shape(telemetry):  # noqa: F811 - imported pytest fixture
    provider, _, instrumentor = telemetry
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            request = ExportTraceServiceRequest()
            request.ParseFromString(body)
            requests.append(request)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    exporter = OTLPSpanExporter(
        endpoint=f"http://127.0.0.1:{server.server_port}/v1/traces"
    )
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        cursor = open_cursor(psycopg2)
        with provider.get_tracer("wire-test").start_as_current_span("parent"):
            cursor.execute(
                query="SELECT private_column <=> '[0.8675309,0.1234567]' FROM documents LIMIT 3"
            )
            cursor.executemany(
                "DELETE FROM documents WHERE private_column <=> %s < 1", [("private-param",)]
            )

            async def fail():
                with pytest.raises(SyntheticDriverError):
                    await AsyncCursor3().execute("SELECT private_column <-> %s", "FAIL")

            asyncio.run(fail())
        provider.force_flush()
        wire = json.dumps([MessageToDict(request) for request in requests])
        for forbidden in ("8675309", "1234567", "private-param", "db.statement", "db.query.text"):
            assert forbidden not in wire
        spans = [
            s
            for r in requests
            for resource in r.resource_spans
            for scope in resource.scope_spans
            for s in scope.spans
        ]
        search, delete, failed, parent = spans
        assert parent.name == "parent"
        assert all(s.kind == 3 for s in spans[:3])  # SPAN_KIND_CLIENT
        assert all(s.parent_span_id == parent.span_id for s in spans[:3])
        assert failed.status.code == 2  # STATUS_CODE_ERROR
        assert failed.status.message == "SyntheticDriverError: vector must have 3 dimensions"
        attributes = {a.key: a.value for a in search.attributes}
        assert attributes["db.vector.collection.name"].string_value == "documents"
        assert attributes["db.vector.query.top_k"].int_value == 3
        attributes = {a.key: a.value for a in delete.attributes}
        assert attributes["db.vector.batch.size"].int_value == 1
    finally:
        instrumentor.uninstrument()
        provider.force_flush()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
