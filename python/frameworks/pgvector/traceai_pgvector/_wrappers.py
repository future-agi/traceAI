"""Metadata-only enrichment for spans owned by the OTel PostgreSQL drivers.

This is deliberately not a SQL parser. Only recognized SQL operations and
pgvector operators become attributes; query text, identifiers and values never
leave this module. Unknown queries still get their driver's database span.
"""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from opentelemetry.trace import SpanKind

VECTOR_OPERATORS = {
    "<->": "l2_distance",
    "<=>": "cosine_distance",
    "<#>": "inner_product",
    "<+>": "l1_distance",
    "<~>": "hamming_distance",
    "<%>": "jaccard_distance",
}
VECTOR_OP_PATTERN = re.compile(r"<->|<=>|<#>|<\+>|<~>|<%>")
# Mask literals, quoted identifiers and comments before recognizing operators.
# Dollar-quoted strings and nested comments are handled by the scanner below.
_SQL_TOKEN = re.compile(
    r"--[^\n]*|/\*|\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$|"
    r"'(?:''|\\.|[^'\\])*'|\"(?:\"\"|[^\"])*\"",
    re.DOTALL,
)
_OPERATION = re.compile(
    r"^\s*(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|WITH|BEGIN|COMMIT|ROLLBACK)\b",
    re.IGNORECASE,
)
_QUERY_ATTRIBUTES = ContextVar("pgvector_query_attributes", default=None)


def _structure(query: str) -> str:
    """Remove SQL data before best-effort structural matching."""
    parts = []
    position = 0
    while match := _SQL_TOKEN.search(query, position):
        parts.append(query[position : match.start()])
        token = match.group()
        end = match.end()
        if token == "/*":
            depth = 1
            while depth and end < len(query):
                next_token = re.search(r"/\*|\*/", query[end:])
                if next_token is None:
                    end = len(query)
                    break
                depth += 1 if next_token.group() == "/*" else -1
                end += next_token.end()
        elif token.startswith("$"):
            closing = query.find(token, end)
            end = len(query) if closing < 0 else closing + len(token)
        parts.append(" ")
        position = end
    parts.append(query[position:])
    return "".join(parts)


def _outer_limit(structure: str, vector_start: int) -> int | None:
    """Only attribute an unambiguous outer LIMIT to an outer vector search.

    SQL is not fully parsed here. Parenthesis depth is enough to exclude nested
    SELECT limits; anything less certain is left unreported rather than wrong.
    """
    if ";" in structure.strip().rstrip(";"):
        return None
    depth = 0
    vector_depth = None
    limits = []
    pattern = r"\(|\)|\bLIMIT\s+(\d+)\b|" + VECTOR_OP_PATTERN.pattern
    for match in re.finditer(pattern, structure, re.IGNORECASE):
        if match.start() == vector_start:
            vector_depth = depth
        if match.group() == "(":
            depth += 1
        elif match.group() == ")":
            depth -= 1
            if depth < 0:
                return None
        elif depth == 0 and match.start() > vector_start:
            limits.append(int(match.group(1)))
    if depth != 0 or vector_depth != 0 or len(limits) != 1:
        return None
    return limits[0] if limits[0] <= 2**63 - 1 else None


def query_attributes(query: Any, cursor: Any = None) -> dict:
    """Read query metadata without consuming parameters or exporting SQL."""
    try:
        if isinstance(query, bytes):
            query = query.decode("utf-8", "replace")
        elif hasattr(query, "as_string"):
            query = query.as_string(cursor)
        if not isinstance(query, str):
            return {}
        # Bound enrichment work; the driver still receives the complete query.
        structure = _structure(query[:65536])
        attributes = {}
        operation = _OPERATION.match(structure)
        if operation:
            attributes["db.operation.name"] = operation.group(1).lower()
        vector = VECTOR_OP_PATTERN.search(structure)
        if vector:
            attributes.update(
                {
                    "db.vector.extension": "pgvector",
                    "db.vector.operator": vector.group(),
                    "db.vector.distance_type": VECTOR_OPERATORS[vector.group()],
                    "db.vector.query.metric": VECTOR_OPERATORS[vector.group()],
                }
            )
            if re.search(
                r"ORDER\s+BY\b[^;]*" + re.escape(vector.group()),
                structure,
                re.IGNORECASE,
            ):
                attributes["db.vector.query.type"] = "similarity_search"
            top_k = _outer_limit(structure, vector.start())
            if top_k is not None:
                attributes["db.vector.query.top_k"] = top_k
        return attributes
    except Exception:  # noqa: BLE001 - metadata is best-effort; never block the driver
        # Fail open. Error strings/tracebacks can contain SQL and credentials,
        # so the diagnostic deliberately omits exception details.
        logging.getLogger(__name__).warning("Could not enrich pgvector query metadata")
        return {}


def detect_vector_operation(query: Any) -> tuple[str, dict] | None:
    """Compatibility helper; only structural vector metadata is returned."""
    attributes = query_attributes(query)
    distance = attributes.get("db.vector.distance_type")
    return (distance, attributes) if distance else None


def _await_inside_span(tracer: Any) -> None:
    """Keep the span of an async query open until the query has finished.

    Before 0.58b0 the OTel driver ends it when the coroutine is created, so the
    span has no duration and no error.
    """
    integration = getattr(tracer, "_db_api_integration", None)
    if not hasattr(integration, "_tracer"):
        return

    async def traced_execution(cursor, query_method, *args, **kwargs):
        # DriverTracerProvider sets the name and the attributes.
        with integration._tracer.start_as_current_span(
            "postgresql", kind=SpanKind.CLIENT
        ):
            return await query_method(*args, **kwargs)

    tracer.traced_execution = traced_execution


def enrich_cursor_factory(
    base: type, enabled: Callable[[], bool], asynchronous: bool = False
) -> type:
    """Add context to a maintained driver cursor, without creating a span."""

    # Each maintained driver factory closes over a per-connection CursorTracer.
    # OTel's instrument() ignores meter_provider and its new database semconv
    # metrics carry unfiltered SQL/connection identifiers. Disable only this
    # connection's metric recording; never change the application's meters.
    try:
        tracer = inspect.getclosurevars(base.execute).nonlocals.get("_cursor_tracer")
    except Exception:  # noqa: BLE001 - e.g. a C-level execute has no closure
        tracer = None
    if tracer is None:
        # Fail open. This runs after the driver opened the connection, so
        # raising would break (and leak) every connect() in the application.
        # The driver's spans still pass through DriverTracerProvider; they
        # only lose pgvector metadata.
        logging.getLogger(__name__).warning(
            "Unsupported OpenTelemetry PostgreSQL cursor factory; "
            "pgvector metadata is disabled for this connection"
        )
        return base
    if hasattr(tracer, "_record_metrics"):
        tracer._record_metrics = lambda *args, **kwargs: None
    if asynchronous and not hasattr(tracer, "traced_execution_async"):
        _await_inside_span(tracer)

    def untraced(args, kwargs):
        if not is_instrumentation_enabled():
            return True  # OpenTelemetry's own drivers check this from 0.55b0 on.
        query = args[0] if args else kwargs.get("query")
        # Older OTel drivers index split()[0] before entering our filtered
        # tracer. Pass these statements straight to the underlying driver,
        # preserving its result or exception (including psycopg2 errors).
        return isinstance(query, str) and not _structure(query).strip()

    @contextmanager
    def query_context(cursor, args, kwargs):
        if not enabled():
            yield
            return
        # psycopg2 and psycopg3 both name the SQL argument `query`.
        query = args[0] if args else kwargs.get("query")
        token = _QUERY_ATTRIBUTES.set(query_attributes(query, cursor))
        try:
            yield
        finally:
            _QUERY_ATTRIBUTES.reset(token)

    class Cursor(base):
        def execute(self, *args, **kwargs):
            if untraced(args, kwargs):
                return super(base, self).execute(*args, **kwargs)
            with query_context(self, args, kwargs):
                return super().execute(*args, **kwargs)

        def executemany(self, *args, **kwargs):
            if untraced(args, kwargs):
                return super(base, self).executemany(*args, **kwargs)
            with query_context(self, args, kwargs):
                return super().executemany(*args, **kwargs)

    class AsyncCursor(base):
        async def execute(self, *args, **kwargs):
            if untraced(args, kwargs):
                return await super(base, self).execute(*args, **kwargs)
            with query_context(self, args, kwargs):
                return await super().execute(*args, **kwargs)

        async def executemany(self, *args, **kwargs):
            if untraced(args, kwargs):
                return await super(base, self).executemany(*args, **kwargs)
            with query_context(self, args, kwargs):
                return await super().executemany(*args, **kwargs)

    return AsyncCursor if asynchronous else Cursor
