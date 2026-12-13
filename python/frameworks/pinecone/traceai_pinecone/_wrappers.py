"""
Pinecone method wrappers for OpenTelemetry instrumentation.

The shared TraceConfig mask only knows the common semantic-convention keys, so
these wrappers decide themselves which Pinecone-specific attributes are
recorded:

* Values supplied by the caller for a single call (the namespace, metadata
  filters and the vector id given to ``update``) are inputs and are omitted
  when any of ``hide_inputs``, ``hide_input_text``, ``hide_input_messages``
  or ``hide_input_images`` is on.
* Values returned by Pinecone (matched vector ids and their scores) are
  outputs and are omitted when any of ``hide_outputs``, ``hide_output_text``
  or ``hide_output_messages`` is on.

Counts, dimensions, flags, the index name and the index host are kept.
"""

import json
import logging
from typing import Any, Callable, Optional

from fi_instrumentation.instrumentation import TraceConfig
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode, Tracer

from traceai_pinecone._attributes import (
    VectorDBAttributes as Attrs,
    get_common_attributes,
    safe_json_dumps,
)

logger = logging.getLogger(__name__)


class BaseWrapper:
    """Base wrapper class for Pinecone operations."""

    def __init__(self, tracer: Tracer, config: Optional[TraceConfig] = None):
        self._tracer = tracer
        self._config = config or TraceConfig()

    @property
    def _capture_inputs(self) -> bool:
        """Whether caller-supplied values may be recorded.

        Same rule as the marqo and elasticsearch instrumentors: any input hide
        setting omits them, because a metadata filter is free-form JSON from
        the caller and can hold text.
        """
        config = self._config
        return not (
            config.hide_inputs
            or config.hide_input_text
            or config.hide_input_messages
            or config.hide_input_images
        )

    @property
    def _capture_outputs(self) -> bool:
        """Whether values returned by Pinecone may be recorded.

        Same rule as the marqo and elasticsearch instrumentors.
        """
        config = self._config
        return not (
            config.hide_outputs
            or config.hide_output_text
            or config.hide_output_messages
        )

    def _get_index_name(self, instance: Any) -> Optional[str]:
        """Extract index name from Pinecone Index instance."""
        try:
            # Pinecone v3+ stores index name in _config or as attribute
            if hasattr(instance, "_config"):
                return getattr(instance._config, "index_name", None)
            if hasattr(instance, "name"):
                return instance.name
            if hasattr(instance, "_index_name"):
                return instance._index_name
            # Try to get from host
            if hasattr(instance, "_config") and hasattr(instance._config, "host"):
                host = instance._config.host
                # Extract index name from host like "index-name-xxx.svc.pinecone.io"
                if host:
                    return host.split(".")[0].rsplit("-", 1)[0]
        except Exception:
            pass
        return "unknown"

    def _get_index_host(self, instance: Any) -> Optional[str]:
        """Extract index host from Pinecone Index instance."""
        try:
            if hasattr(instance, "_config") and hasattr(instance._config, "host"):
                return instance._config.host
        except Exception:
            pass
        return None


class QueryWrapper(BaseWrapper):
    """Wrapper for Pinecone Index.query() method."""

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: tuple,
        kwargs: dict,
    ) -> Any:
        index_name = self._get_index_name(instance)
        namespace = kwargs.get("namespace", "")
        top_k = kwargs.get("top_k", 10)
        include_metadata = kwargs.get("include_metadata", False)
        include_values = kwargs.get("include_values", False)
        filter_dict = kwargs.get("filter")

        span_name = "pinecone query"

        attributes = get_common_attributes("pinecone", "query", index_name)
        attributes.update({
            Attrs.QUERY_TOP_K: top_k,
            Attrs.QUERY_INCLUDE_METADATA: include_metadata,
            Attrs.QUERY_INCLUDE_VECTORS: include_values,
        })

        if self._capture_inputs:
            attributes[Attrs.NAMESPACE] = namespace or ""
            if filter_dict:
                attributes[Attrs.QUERY_FILTER] = safe_json_dumps(filter_dict)

        host = self._get_index_host(instance)
        if host:
            attributes[Attrs.INDEX_HOST] = host

        with self._tracer.start_as_current_span(
            span_name,
            kind=SpanKind.CLIENT,
            attributes=attributes,
        ) as span:
            try:
                result = wrapped(*args, **kwargs)

                # Extract results info
                if result and hasattr(result, "matches"):
                    matches = result.matches
                    span.set_attribute(Attrs.RESULTS_COUNT, len(matches))

                    # Get top scores and ids (returned values: outputs)
                    if matches and self._capture_outputs:
                        scores = [m.score for m in matches[:10] if hasattr(m, "score")]
                        if scores:
                            span.set_attribute(Attrs.RESULTS_SCORES, safe_json_dumps(scores))

                        # Get result IDs
                        ids = [m.id for m in matches[:10] if hasattr(m, "id")]
                        if ids:
                            span.set_attribute(Attrs.RESULTS_IDS, safe_json_dumps(ids))

                span.set_status(Status(StatusCode.OK))
                return result

            except Exception as e:
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise


class UpsertWrapper(BaseWrapper):
    """Wrapper for Pinecone Index.upsert() method."""

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: tuple,
        kwargs: dict,
    ) -> Any:
        index_name = self._get_index_name(instance)
        namespace = kwargs.get("namespace", "")

        # Get vectors from args or kwargs
        vectors = args[0] if args else kwargs.get("vectors", [])
        vector_count = len(vectors) if vectors else 0

        # Try to get vector dimensions
        dimensions = None
        if vectors and len(vectors) > 0:
            first_vector = vectors[0]
            if isinstance(first_vector, dict) and "values" in first_vector:
                dimensions = len(first_vector["values"])
            elif hasattr(first_vector, "values"):
                dimensions = len(first_vector.values)

        span_name = "pinecone upsert"

        attributes = get_common_attributes("pinecone", "upsert", index_name)
        attributes[Attrs.UPSERT_COUNT] = vector_count

        if self._capture_inputs:
            attributes[Attrs.NAMESPACE] = namespace or ""

        if dimensions:
            attributes[Attrs.UPSERT_DIMENSIONS] = dimensions

        host = self._get_index_host(instance)
        if host:
            attributes[Attrs.INDEX_HOST] = host

        with self._tracer.start_as_current_span(
            span_name,
            kind=SpanKind.CLIENT,
            attributes=attributes,
        ) as span:
            try:
                result = wrapped(*args, **kwargs)

                # Extract upserted count from response
                if result and hasattr(result, "upserted_count"):
                    span.set_attribute("db.vector.upserted_count", result.upserted_count)

                span.set_status(Status(StatusCode.OK))
                return result

            except Exception as e:
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise


class DeleteWrapper(BaseWrapper):
    """Wrapper for Pinecone Index.delete() method."""

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: tuple,
        kwargs: dict,
    ) -> Any:
        index_name = self._get_index_name(instance)
        namespace = kwargs.get("namespace", "")
        ids = kwargs.get("ids", [])
        delete_all = kwargs.get("delete_all", False)
        filter_dict = kwargs.get("filter")

        span_name = "pinecone delete"

        attributes = get_common_attributes("pinecone", "delete", index_name)
        attributes[Attrs.DELETE_ALL] = delete_all

        if ids:
            attributes[Attrs.DELETE_COUNT] = len(ids)

        if self._capture_inputs:
            attributes[Attrs.NAMESPACE] = namespace or ""
            if filter_dict:
                attributes[Attrs.QUERY_FILTER] = safe_json_dumps(filter_dict)

        host = self._get_index_host(instance)
        if host:
            attributes[Attrs.INDEX_HOST] = host

        with self._tracer.start_as_current_span(
            span_name,
            kind=SpanKind.CLIENT,
            attributes=attributes,
        ) as span:
            try:
                result = wrapped(*args, **kwargs)
                span.set_status(Status(StatusCode.OK))
                return result

            except Exception as e:
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise


class FetchWrapper(BaseWrapper):
    """Wrapper for Pinecone Index.fetch() method."""

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: tuple,
        kwargs: dict,
    ) -> Any:
        index_name = self._get_index_name(instance)
        namespace = kwargs.get("namespace", "")
        ids = args[0] if args else kwargs.get("ids", [])

        span_name = "pinecone fetch"

        attributes = get_common_attributes("pinecone", "fetch", index_name)

        if self._capture_inputs:
            attributes[Attrs.NAMESPACE] = namespace or ""

        if ids:
            attributes["db.vector.fetch.ids_count"] = len(ids)

        host = self._get_index_host(instance)
        if host:
            attributes[Attrs.INDEX_HOST] = host

        with self._tracer.start_as_current_span(
            span_name,
            kind=SpanKind.CLIENT,
            attributes=attributes,
        ) as span:
            try:
                result = wrapped(*args, **kwargs)

                # Extract fetched count
                if result and hasattr(result, "vectors"):
                    span.set_attribute(Attrs.RESULTS_COUNT, len(result.vectors))

                span.set_status(Status(StatusCode.OK))
                return result

            except Exception as e:
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise


class UpdateWrapper(BaseWrapper):
    """Wrapper for Pinecone Index.update() method."""

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: tuple,
        kwargs: dict,
    ) -> Any:
        index_name = self._get_index_name(instance)
        namespace = kwargs.get("namespace", "")
        vector_id = args[0] if args else kwargs.get("id", "")
        set_metadata = kwargs.get("set_metadata")
        values = kwargs.get("values")

        span_name = "pinecone update"

        attributes = get_common_attributes("pinecone", "update", index_name)

        # The vector id is chosen by the caller, so it is an input.
        if self._capture_inputs:
            attributes[Attrs.NAMESPACE] = namespace or ""
            attributes["db.vector.update.id"] = str(vector_id)

        if set_metadata:
            attributes["db.vector.update.has_metadata"] = True

        if values:
            attributes["db.vector.update.has_values"] = True
            attributes[Attrs.UPSERT_DIMENSIONS] = len(values)

        host = self._get_index_host(instance)
        if host:
            attributes[Attrs.INDEX_HOST] = host

        with self._tracer.start_as_current_span(
            span_name,
            kind=SpanKind.CLIENT,
            attributes=attributes,
        ) as span:
            try:
                result = wrapped(*args, **kwargs)
                span.set_status(Status(StatusCode.OK))
                return result

            except Exception as e:
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise


class DescribeIndexStatsWrapper(BaseWrapper):
    """Wrapper for Pinecone Index.describe_index_stats() method."""

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: tuple,
        kwargs: dict,
    ) -> Any:
        index_name = self._get_index_name(instance)
        filter_dict = kwargs.get("filter")

        span_name = "pinecone describe_index_stats"

        attributes = get_common_attributes("pinecone", "describe_index_stats", index_name)

        if filter_dict and self._capture_inputs:
            attributes[Attrs.QUERY_FILTER] = safe_json_dumps(filter_dict)

        host = self._get_index_host(instance)
        if host:
            attributes[Attrs.INDEX_HOST] = host

        with self._tracer.start_as_current_span(
            span_name,
            kind=SpanKind.CLIENT,
            attributes=attributes,
        ) as span:
            try:
                result = wrapped(*args, **kwargs)

                # Extract stats
                if result:
                    if hasattr(result, "total_vector_count"):
                        span.set_attribute("db.vector.stats.total_count", result.total_vector_count)
                    if hasattr(result, "dimension"):
                        span.set_attribute(Attrs.INDEX_DIMENSIONS, result.dimension)
                    if hasattr(result, "namespaces"):
                        span.set_attribute("db.vector.stats.namespace_count", len(result.namespaces))

                span.set_status(Status(StatusCode.OK))
                return result

            except Exception as e:
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise
