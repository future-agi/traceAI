import inspect
import logging
from abc import ABC
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, Iterator, Mapping, Tuple

import opentelemetry.context as context_api
from fi_instrumentation import TraceConfig, get_attributes_from_context
from opentelemetry import trace as trace_api
from opentelemetry.trace import INVALID_SPAN
from opentelemetry.util.types import AttributeValue

from traceai_deepseek._raw_response import _RawResponse
from traceai_deepseek._request_attributes_extractor import (
    _ChatCompletionRequestAttributesExtractor,
)
from traceai_deepseek._response_attributes_extractor import (
    _ChatCompletionResponseAttributesExtractor,
    _StreamingChatCompletionResponseExtractor,
)
from traceai_deepseek._stream import _AsyncStream, _Stream, _StreamState
from traceai_deepseek._utils import (
    _finish_tracing,
    _readable_attributes,
    _reusable_messages,
    _to_dict,
    is_deepseek_client,
    shared_openai_is_active,
)
from traceai_deepseek._with_span import _WithSpan

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _WithTracer(ABC):
    """Base class for wrappers that need a tracer."""

    def __init__(self, tracer: trace_api.Tracer, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tracer = tracer
        # Use the exact FITracer config: explicit options override environment values.
        config = getattr(tracer, "_self_config", None)
        self._config = config if isinstance(config, TraceConfig) else TraceConfig()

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

    def _finalize_response(
        self, span: _WithSpan, response: Any, parameters: Dict[str, Any],
        asynchronous: bool,
    ) -> Any:
        if span.is_finished:
            return response
        try:
            # Detect raw containers before inspecting/serializing/wrapping them.
            # Their parse API may be sync even on AsyncOpenAI (including 1.0).
            if callable(getattr(response, "parse", None)):
                raw = _RawResponse(
                    response,
                    lambda parsed: self._finalize_response(span, parsed, parameters, asynchronous),
                    span,
                    asynchronous,
                )
                # with_raw_response buffers ordinary completions. Finish even
                # for header-only callers, but never read a lazy response body
                # or consume a stream on the application's behalf.
                if (
                    not parameters.get("stream", False)
                    and not inspect.iscoroutinefunction(response.parse)
                    and getattr(getattr(response, "http_response", None), "is_stream_consumed", False)
                ):
                    try:
                        raw.parse()
                    except Exception:
                        # The proxy records the error; preserve the SDK contract
                        # that a parse failure is raised only when callers parse.
                        pass
                return raw
            if parameters.get("stream", False):
                stream_type = _AsyncStream if asynchronous else _Stream
                return stream_type(response, _StreamState(
                    span, _StreamingChatCompletionResponseExtractor(config=self._config), parameters,
                ))
        except BaseException as error:
            span.record_exception(error)
            span.finish_tracing(status=trace_api.Status(
                trace_api.StatusCode.ERROR, f"{type(error).__name__}: {error}"
            ))
            raise

        try:
            response_dict = _to_dict(response)
            _finish_tracing(
                status=trace_api.Status(status_code=trace_api.StatusCode.OK),
                with_span=span,
                attributes=self._response_extractor.get_attributes(response_dict),
                extra_attributes=self._response_extractor.get_extra_attributes(response_dict, parameters),
            )
        except Exception:
            logger.exception("Failed to finalize response")
            span.finish_tracing()
        return response


class _ChatCompletionWrapper(_WithTracer):
    """Wrapper for DeepSeek chat completions (via OpenAI client)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._request_extractor = _ChatCompletionRequestAttributesExtractor(config=self._config)
        self._response_extractor = _ChatCompletionResponseAttributesExtractor(config=self._config)

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if shared_openai_is_active() or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)

        # Check if this is a DeepSeek client
        # Get the parent client from the completions instance
        client = getattr(instance, "_client", None)
        if client is None:
            # Try to get from chat.completions structure
            chat = getattr(instance, "_parent", None) or getattr(instance, "chat", None)
            if chat:
                client = getattr(chat, "_client", None)

        if not is_deepseek_client(client) and not is_deepseek_client(instance):
            return wrapped(*args, **kwargs)

        kwargs = _reusable_messages(kwargs)
        request_parameters = dict(kwargs)

        span_name = "deepseek.chat.completions"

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

            return self._finalize_response(span, response, request_parameters, asynchronous=False)


class _AsyncChatCompletionWrapper(_WithTracer):
    """Async wrapper for DeepSeek chat completions."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._request_extractor = _ChatCompletionRequestAttributesExtractor(config=self._config)
        self._response_extractor = _ChatCompletionResponseAttributesExtractor(config=self._config)

    async def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if shared_openai_is_active() or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return await wrapped(*args, **kwargs)

        # Check if this is a DeepSeek client
        client = getattr(instance, "_client", None)
        if client is None:
            chat = getattr(instance, "_parent", None) or getattr(instance, "chat", None)
            if chat:
                client = getattr(chat, "_client", None)

        if not is_deepseek_client(client) and not is_deepseek_client(instance):
            return await wrapped(*args, **kwargs)

        kwargs = _reusable_messages(kwargs)
        request_parameters = dict(kwargs)

        span_name = "deepseek.chat.completions"

        with self._start_as_current_span(
            span_name=span_name,
            attributes=self._request_extractor.get_attributes_from_request(request_parameters),
            context_attributes=get_attributes_from_context(),
            extra_attributes=self._request_extractor.get_extra_attributes_from_request(request_parameters),
        ) as span:
            try:
                response = await wrapped(*args, **kwargs)
            # Cancellation can arrive before a stream/response takes ownership.
            except BaseException as exception:
                span.record_exception(exception)
                status = trace_api.Status(
                    status_code=trace_api.StatusCode.ERROR,
                    description=f"{type(exception).__name__}: {exception}",
                )
                span.finish_tracing(status=status)
                raise

            return self._finalize_response(span, response, request_parameters, asynchronous=True)
