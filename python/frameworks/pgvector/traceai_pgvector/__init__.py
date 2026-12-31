"""Spans for the pgvector commands that a program sends with psycopg or psycopg2."""

import logging
from collections.abc import Collection
from typing import Any

from opentelemetry import trace
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.instrumentation.utils import unwrap
from wrapt import wrap_function_wrapper

from traceai_pgvector._context import settings_tracer
from traceai_pgvector._tracing import CursorTracing
from traceai_pgvector.package import _instruments
from traceai_pgvector.version import __version__

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class PgVectorInstrumentor(BaseInstrumentor):
    """One span for each command with a pgvector operator.

    psycopg connections may be open already. psycopg2 cursors are C types, so
    there only connections opened after ``instrument()`` are traced. The
    OpenTelemetry instrumentors of both drivers can be enabled as well.
    """

    def instrumentation_dependencies(self) -> Collection[str]:
        return _instruments

    def _instrument(self, **kwargs: Any) -> None:
        provider = kwargs.get("tracer_provider") or trace.get_tracer_provider()
        tracer = trace.get_tracer(__name__, __version__, provider)
        self._tracing = tracing = CursorTracing(
            settings_tracer(tracer, kwargs.get("config"), provider)
        )
        targets = []
        try:
            import psycopg

            targets += [
                (psycopg.Cursor, "execute", tracing.execute),
                (psycopg.Cursor, "executemany", tracing.executemany),
                (psycopg.AsyncCursor, "execute", tracing.execute_async),
                (psycopg.AsyncCursor, "executemany", tracing.executemany_async),
            ]
        except ImportError:
            logger.debug("psycopg is not available")
        try:
            import psycopg2

            targets.append((psycopg2, "connect", tracing.connect_psycopg2))
        except ImportError:
            logger.debug("psycopg2 is not available")
        self._patched = []
        try:
            for target, name, wrapper in targets:
                wrap_function_wrapper(target, name, wrapper)
                self._patched.append((target, name))
        except Exception:
            self._uninstrument()
            raise

    def _uninstrument(self, **kwargs: Any) -> None:
        self._tracing.enabled = False  # for the psycopg2 cursors that exist
        for target, name in reversed(self._patched):
            unwrap(target, name)
        self._patched.clear()


__all__ = ["PgVectorInstrumentor", "__version__"]
