"""Runs the commands of psycopg and psycopg2 cursors inside a span."""

import logging
from collections.abc import Callable, Iterator, Sized
from contextlib import contextmanager
from typing import Any

from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer, use_span

from traceai_pgvector._wrappers import query_attributes

logger = logging.getLogger(__name__)


class CursorTracing:
    """The wrappers of one ``instrument()``; ``enabled`` turns all of them off."""

    def __init__(self, tracer: Tracer) -> None:
        self._tracer = tracer
        self.enabled = True

    def execute(self, wrapped: Callable, cursor: Any, args: tuple, kwargs: dict) -> Any:
        with self._span(cursor, args, kwargs):
            return wrapped(*args, **kwargs)

    def executemany(self, wrapped: Callable, cursor: Any, args: tuple, kwargs: dict) -> Any:
        with self._span(cursor, args, kwargs, batch=True):
            return wrapped(*args, **kwargs)

    async def execute_async(
        self, wrapped: Callable, cursor: Any, args: tuple, kwargs: dict
    ) -> Any:
        with self._span(cursor, args, kwargs):
            return await wrapped(*args, **kwargs)

    async def executemany_async(
        self, wrapped: Callable, cursor: Any, args: tuple, kwargs: dict
    ) -> Any:
        with self._span(cursor, args, kwargs, batch=True):
            return await wrapped(*args, **kwargs)

    def connect_psycopg2(
        self, wrapped: Callable, instance: Any, args: tuple, kwargs: dict
    ) -> Any:
        """Trace the default cursors of a new psycopg2 connection."""
        from psycopg2.extensions import connection as Connection
        from psycopg2.extensions import cursor as Cursor

        connection = wrapped(*args, **kwargs)
        factory = getattr(connection, "cursor_factory", None)
        # A connection class with an own cursor(), such as RealDictConnection,
        # chooses its cursors only while cursor_factory is not set.
        if factory is None and getattr(type(connection), "cursor", None) is Connection.cursor:
            factory = Cursor
        if isinstance(factory, type):
            connection.cursor_factory = self._traced(factory)
        return connection

    def _traced(self, base: type) -> type:
        tracing = self

        class TracedCursor(base):
            def execute(self, *args: Any, **kwargs: Any) -> Any:
                return tracing.execute(super().execute, self, args, kwargs)

            def executemany(self, *args: Any, **kwargs: Any) -> Any:
                return tracing.executemany(super().executemany, self, args, kwargs)

        return TracedCursor

    @contextmanager
    def _span(
        self, cursor: Any, args: tuple, kwargs: dict, batch: bool = False
    ) -> Iterator[None]:
        attributes = {}
        if self.enabled and is_instrumentation_enabled():
            query = args[0] if args else kwargs.get("query")
            attributes = query_attributes(query, cursor)
        if "db.vector.operator" not in attributes:
            yield
            return
        if batch:
            rows = args[1] if len(args) > 1 else kwargs.get("params_seq", kwargs.get("vars_list"))
            if isinstance(rows, Sized):  # an iterator belongs to the driver
                attributes["db.vector.batch.size"] = len(rows)
        try:
            span = self._tracer.start_span(
                f"pgvector {attributes['db.operation.name']}",
                kind=SpanKind.CLIENT,
                attributes={
                    "gen_ai.span.kind": "VECTOR_DB",
                    "db.system": "postgresql",
                    **attributes,
                },
            )
        except Exception:  # noqa: BLE001 - settings that fail must not stop the command
            logger.warning("traceAI: no span for a pgvector command", exc_info=True)
            yield
            return
        with use_span(
            span, end_on_exit=True, record_exception=False, set_status_on_exception=False
        ):
            try:
                yield
            except BaseException as error:
                try:
                    _set_error(span, error)
                except Exception:  # noqa: BLE001 - the application gets its own error
                    logger.warning("traceAI: no error on a pgvector span", exc_info=True)
                raise
            span.set_status(StatusCode.OK)


def _set_error(span: Span, error: BaseException) -> None:
    """Record the exception and set the status text ``<class>: <message>``.

    FITracer would cut the class name. The message gets the same redaction here,
    and hidden error details leave out the whole text.
    """
    try:
        message = str(error)
    except Exception:  # noqa: BLE001 - an error without a text still fails the span
        message = ""
    config = getattr(span, "_self_config", None)
    if config is not None:
        message = config.mask("exception.message", message)
    text = None if message is None else f"{type(error).__name__}: {message}"
    getattr(span, "__wrapped__", span).set_status(Status(StatusCode.ERROR, text))
    span.record_exception(error)
