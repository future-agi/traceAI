"""
TraceAI Pinecone Instrumentation

Provides OpenTelemetry instrumentation for Pinecone vector database operations.

Usage:
    from fi_instrumentation import register
    from traceai_pinecone import PineconeInstrumentor

    trace_provider = register(project_name="my-rag-app")
    PineconeInstrumentor().instrument(tracer_provider=trace_provider)

    # Now all Pinecone operations are automatically traced
    import pinecone
    pc = pinecone.Pinecone(api_key="...")
    index = pc.Index("my-index")
    results = index.query(vector=[0.1] * 1536, top_k=10)
"""

import logging
from importlib import import_module
from typing import Any, Collection

from fi_instrumentation import FITracer
from fi_instrumentation.instrumentation import TraceConfig
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from wrapt import wrap_function_wrapper

from traceai_pinecone.version import __version__
from traceai_pinecone.package import _instruments
from traceai_pinecone._wrappers import (
    QueryWrapper,
    UpsertWrapper,
    DeleteWrapper,
    FetchWrapper,
    UpdateWrapper,
    DescribeIndexStatsWrapper,
)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

_MODULE = "pinecone"


class PineconeInstrumentor(BaseInstrumentor):
    """
    OpenTelemetry instrumentor for Pinecone vector database.

    Instruments the following operations:
    - query: Vector similarity search
    - upsert: Insert or update vectors
    - delete: Delete vectors
    - fetch: Retrieve vectors by ID
    - update: Update vector metadata
    - describe_index_stats: Get index statistics
    """

    __slots__ = (
        "_index_class",
        "_original_query",
        "_original_upsert",
        "_original_delete",
        "_original_fetch",
        "_original_update",
        "_original_describe_index_stats",
    )

    def instrumentation_dependencies(self) -> Collection[str]:
        return _instruments

    def _instrument(self, **kwargs: Any) -> None:
        if not (tracer_provider := kwargs.get("tracer_provider")):
            tracer_provider = trace_api.get_tracer_provider()

        # The FI tracer applies the TraceConfig (hide settings, error-detail
        # handling, PII redaction) to every attribute, event and status. The
        # wrappers also receive the config so they can omit the
        # Pinecone-specific inputs and outputs that the shared mask does not
        # know about.
        config = kwargs.get("config") or TraceConfig()
        tracer = FITracer(
            trace_api.get_tracer(__name__, __version__, tracer_provider),
            config=config,
        )

        pinecone = import_module(_MODULE)

        # SDK 7 removed the top-level Index re-export; its factory still
        # returns pinecone.db_data.Index. Wrap that class, not the factory.
        index_class = getattr(pinecone, "Index", None)
        if index_class is None:
            from pinecone.db_data import Index
            index_class = Index
        self._index_class = index_class

        # Store original methods
        self._original_query = index_class.query
        self._original_upsert = index_class.upsert
        self._original_delete = index_class.delete
        self._original_fetch = index_class.fetch
        self._original_update = index_class.update
        self._original_describe_index_stats = index_class.describe_index_stats

        # Wrap methods
        wrap_function_wrapper(
            module=index_class,
            name="query",
            wrapper=QueryWrapper(tracer=tracer, config=config),
        )
        wrap_function_wrapper(
            module=index_class,
            name="upsert",
            wrapper=UpsertWrapper(tracer=tracer, config=config),
        )
        wrap_function_wrapper(
            module=index_class,
            name="delete",
            wrapper=DeleteWrapper(tracer=tracer, config=config),
        )
        wrap_function_wrapper(
            module=index_class,
            name="fetch",
            wrapper=FetchWrapper(tracer=tracer, config=config),
        )
        wrap_function_wrapper(
            module=index_class,
            name="update",
            wrapper=UpdateWrapper(tracer=tracer, config=config),
        )
        wrap_function_wrapper(
            module=index_class,
            name="describe_index_stats",
            wrapper=DescribeIndexStatsWrapper(tracer=tracer, config=config),
        )

        logger.debug("Pinecone instrumentation enabled")

    def _uninstrument(self, **kwargs: Any) -> None:
        index_class = self._index_class

        # Restore original methods
        index_class.query = self._original_query
        index_class.upsert = self._original_upsert
        index_class.delete = self._original_delete
        index_class.fetch = self._original_fetch
        index_class.update = self._original_update
        index_class.describe_index_stats = self._original_describe_index_stats

        logger.debug("Pinecone instrumentation disabled")


__all__ = ["PineconeInstrumentor", "__version__"]
