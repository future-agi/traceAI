import logging
from abc import ABC
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Tuple

import opentelemetry.context as context_api
from fi_instrumentation import get_attributes_from_context, safe_json_dumps
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry import trace as trace_api
from opentelemetry.trace import INVALID_SPAN
from opentelemetry.util.types import AttributeValue

from traceai_minimax._request_attributes_extractor import (
    _ChatCompletionRequestAttributesExtractor,
)
from traceai_minimax._response_attributes_extractor import (
    _ChatCompletionResponseAttributesExtractor,
    _StreamingChatCompletionResponseExtractor,
)
from traceai_minimax._stream import _AsyncStream, _Stream, _StreamState
from traceai_minimax._utils import (
    _finish_tracing,
    _is_raw_response,
    _readable_attributes,
    _reusable_messages,
    _to_dict,
    is_minimax_client,
    shared_openai_is_active,
)
from traceai_minimax._with_span import _WithSpan

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _WithTracer(ABC):
    """Base class for wrappers that need a tracer."""

    def __init__(self, tracer: trace_api.Tracer, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tracer = tracer

    @contextmanager
    def _start_as_current_span(
        self,
        span_name: str,
        attributes: Iterable[Tuple[str, AttributeValue]],
        context_attributes: Iterable[Tuple[str, AttributeValue]],
        extra_attributes: Iterable[Tuple[str, AttributeValue]],
    ) -> Iterator[_WithSpan]:
        try:
            span = self._tracer.start_span(
                name=span_name, attributes=_readable_attributes(extra_attributes)
            )
        except Exception:
            span = INVALID_SPAN
        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            yield _WithSpan(
                span=span,
                context_attributes=_readable_attributes(context_attributes),
                extra_attributes=_readable_attributes(attributes),
            )


class _ChatCompletionWrapper(_WithTracer):
    """Wrapper for MiniMax chat completions (via OpenAI client)."""

    def __init__(self, *args: Any, config: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._config = config
        self._request_extractor = _ChatCompletionRequestAttributesExtractor(config)
        self._response_extractor = _ChatCompletionResponseAttributesExtractor(config)

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if shared_openai_is_active() or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)

        # Check if this is a MiniMax client
        # Get the parent client from the completions instance
        client = getattr(instance, "_client", None)
        if client is None:
            # Try to get from chat.completions structure
            chat = getattr(instance, "_parent", None) or getattr(instance, "chat", None)
            if chat:
                client = getattr(chat, "_client", None)

        if not is_minimax_client(client) and not is_minimax_client(instance):
            return wrapped(*args, **kwargs)

        kwargs = _reusable_messages(kwargs)
        request_parameters = dict(kwargs)
        is_streaming = request_parameters.get("stream", False)

        span_name = "minimax.chat.completions"

        with self._start_as_current_span(
            span_name=span_name,
            attributes=self._request_extractor.get_attributes_from_request(request_parameters),
            context_attributes=get_attributes_from_context(),
            extra_attributes=self._request_extractor.get_extra_attributes_from_request(request_parameters),
        ) as span:
            try:
                response = wrapped(*args, **kwargs)
            except BaseException as exception:
                span.record_exception(exception)
                status = trace_api.Status(
                    status_code=trace_api.StatusCode.ERROR,
                    description=f"{type(exception).__name__}: {exception}",
                )
                span.finish_tracing(status=status)
                raise

            if _is_raw_response(response):
                # It holds the client's request options, and only the application may read its body.
                span.finish_tracing(status=trace_api.Status(status_code=trace_api.StatusCode.OK))
                return response

            if is_streaming:
                extractor = _StreamingChatCompletionResponseExtractor(self._config)
                return _Stream(response, _StreamState(span, extractor, request_parameters))

            try:
                response_dict = _to_dict(response)
                _finish_tracing(
                    status=trace_api.Status(status_code=trace_api.StatusCode.OK),
                    with_span=span,
                    attributes=self._response_extractor.get_attributes(response_dict),
                    extra_attributes=self._response_extractor.get_extra_attributes(
                        response_dict, request_parameters
                    ),
                )
            except Exception:
                logger.exception("Failed to finalize response")
                span.finish_tracing()
            return response


class _AsyncChatCompletionWrapper(_WithTracer):
    """Async wrapper for MiniMax chat completions."""

    def __init__(self, *args: Any, config: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._config = config
        self._request_extractor = _ChatCompletionRequestAttributesExtractor(config)
        self._response_extractor = _ChatCompletionResponseAttributesExtractor(config)

    async def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if shared_openai_is_active() or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return await wrapped(*args, **kwargs)

        # Check if this is a MiniMax client
        client = getattr(instance, "_client", None)
        if client is None:
            chat = getattr(instance, "_parent", None) or getattr(instance, "chat", None)
            if chat:
                client = getattr(chat, "_client", None)

        if not is_minimax_client(client) and not is_minimax_client(instance):
            return await wrapped(*args, **kwargs)

        kwargs = _reusable_messages(kwargs)
        request_parameters = dict(kwargs)
        is_streaming = request_parameters.get("stream", False)

        span_name = "minimax.chat.completions"

        with self._start_as_current_span(
            span_name=span_name,
            attributes=self._request_extractor.get_attributes_from_request(request_parameters),
            context_attributes=get_attributes_from_context(),
            extra_attributes=self._request_extractor.get_extra_attributes_from_request(request_parameters),
        ) as span:
            try:
                response = await wrapped(*args, **kwargs)
            except BaseException as exception:
                span.record_exception(exception)
                status = trace_api.Status(
                    status_code=trace_api.StatusCode.ERROR,
                    description=f"{type(exception).__name__}: {exception}",
                )
                span.finish_tracing(status=status)
                raise

            if _is_raw_response(response):
                # It holds the client's request options, and only the application may read its body.
                span.finish_tracing(status=trace_api.Status(status_code=trace_api.StatusCode.OK))
                return response

            if is_streaming:
                extractor = _StreamingChatCompletionResponseExtractor(self._config)
                return _AsyncStream(response, _StreamState(span, extractor, request_parameters))

            try:
                response_dict = _to_dict(response)
                _finish_tracing(
                    status=trace_api.Status(status_code=trace_api.StatusCode.OK),
                    with_span=span,
                    attributes=self._response_extractor.get_attributes(response_dict),
                    extra_attributes=self._response_extractor.get_extra_attributes(
                        response_dict, request_parameters
                    ),
                )
            except Exception:
                logger.exception("Failed to finalize response")
                span.finish_tracing()
            return response
