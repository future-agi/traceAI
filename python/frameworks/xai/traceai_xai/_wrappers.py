"""Wrapper classes for xAI (Grok) instrumentation."""

import logging
import sys
from abc import ABC
from contextlib import contextmanager
from typing import Any, Dict, Iterable, Iterator, Mapping, Tuple

from fi_instrumentation import safe_json_dumps
from fi_instrumentation.fi_types import FiSpanKindValues, SpanAttributes, MessageAttributes
from opentelemetry import trace as trace_api
from opentelemetry.trace import INVALID_SPAN, Span, Status, StatusCode
from opentelemetry.util.types import AttributeValue
from traceai_xai._stream import _AsyncStream, _Stream, _StreamState

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# xAI-specific base URL for detection
XAI_BASE_URL = "api.x.ai"


class _WithTracer(ABC):
    """Base class for wrappers that need a tracer."""

    def __init__(self, tracer: trace_api.Tracer, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tracer = tracer

    @contextmanager
    def _start_span(
        self,
        span_name: str,
        attributes: Dict[str, AttributeValue],
    ) -> Iterator[Span]:
        """Start a span with the given name and attributes."""
        try:
            span = self._tracer.start_span(name=span_name, attributes=attributes)
        except Exception:
            span = INVALID_SPAN

        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            yield span


def _shared_instrumentor_enabled() -> bool:
    """Let the request-level instrumentor own spans when both routes are enabled.

    Inspect live state on each call (do not import the optional package), so
    either enable/disable order works and OpenAI 1.0 users are unaffected.
    """
    module = sys.modules.get("traceai_openai")
    instrumentor = getattr(module, "OpenAIInstrumentor", None)
    return bool(
        instrumentor
        and getattr(instrumentor, "_supports_deepseek_extensions", False)
        and instrumentor().is_instrumented_by_opentelemetry
    )


def _is_xai_client(instance: Any) -> bool:
    """Check if the client instance is configured for xAI."""
    try:
        if hasattr(instance, "_client"):
            client = instance._client
            if hasattr(client, "base_url"):
                base_url = str(client.base_url)
                return XAI_BASE_URL in base_url
    except Exception:
        pass
    return False


def _get_input_attributes(
    model: str,
    messages: list,
    **kwargs: Any,
) -> Dict[str, AttributeValue]:
    """Extract input attributes from request parameters."""
    attributes: Dict[str, AttributeValue] = {
        SpanAttributes.GEN_AI_SPAN_KIND: FiSpanKindValues.LLM.value,
        SpanAttributes.GEN_AI_PROVIDER_NAME: "xai",
        SpanAttributes.GEN_AI_PROVIDER_NAME: "xai",
        SpanAttributes.GEN_AI_REQUEST_MODEL: model,
    }

    # Add invocation parameters
    invocation_params = {}
    if "max_tokens" in kwargs and kwargs["max_tokens"] is not None:
        invocation_params["max_tokens"] = kwargs["max_tokens"]
    if "temperature" in kwargs and kwargs["temperature"] is not None:
        invocation_params["temperature"] = kwargs["temperature"]
    if "top_p" in kwargs and kwargs["top_p"] is not None:
        invocation_params["top_p"] = kwargs["top_p"]
    if "stop" in kwargs and kwargs["stop"] is not None:
        invocation_params["stop"] = kwargs["stop"]
    if "frequency_penalty" in kwargs and kwargs["frequency_penalty"] is not None:
        invocation_params["frequency_penalty"] = kwargs["frequency_penalty"]
    if "presence_penalty" in kwargs and kwargs["presence_penalty"] is not None:
        invocation_params["presence_penalty"] = kwargs["presence_penalty"]

    if invocation_params:
        attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS] = safe_json_dumps(invocation_params)

    # Add input messages
    for i, message in enumerate(messages):
        prefix = f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{i}"
        if isinstance(message, dict):
            if "role" in message:
                attributes[f"{prefix}.{MessageAttributes.MESSAGE_ROLE}"] = message["role"]
            if "content" in message:
                attributes[f"{prefix}.{MessageAttributes.MESSAGE_CONTENT}"] = str(message["content"]) if message["content"] else ""
        else:
            # Handle message objects
            if hasattr(message, "role"):
                attributes[f"{prefix}.{MessageAttributes.MESSAGE_ROLE}"] = message.role
            if hasattr(message, "content"):
                attributes[f"{prefix}.{MessageAttributes.MESSAGE_CONTENT}"] = str(message.content) if message.content else ""

    # Add raw input
    raw_input = {"model": model, "messages": messages}
    raw_input.update({k: v for k, v in kwargs.items() if v is not None})
    attributes[SpanAttributes.INPUT_VALUE] = safe_json_dumps(raw_input)

    return attributes


def _reusable_messages(arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    """The same arguments, with a one-time iterable of messages as a list that tracing and the SDK can both read."""
    messages = arguments.get("messages")
    if isinstance(messages, Iterable) and not isinstance(messages, (list, tuple, str, Mapping)):
        return {**arguments, "messages": list(messages)}
    return arguments


def _read_input_attributes(args: Tuple[Any, ...], kwargs: Mapping[str, Any]) -> Dict[str, AttributeValue]:
    """The input attributes, or the basic ones when the input cannot be read: tracing never makes the call fail."""
    model = kwargs.get("model", args[0] if args else "unknown")
    messages = kwargs.get("messages", args[1] if len(args) > 1 else [])
    extra_kwargs = {k: v for k, v in kwargs.items() if k not in ("model", "messages", "stream")}
    try:
        return _get_input_attributes(model, messages or [], **extra_kwargs)
    except Exception as error:
        logger.warning("Could not record the xAI request (%s)", type(error).__name__)
        return {
            SpanAttributes.GEN_AI_SPAN_KIND: FiSpanKindValues.LLM.value,
            SpanAttributes.GEN_AI_PROVIDER_NAME: "xai",
            SpanAttributes.GEN_AI_REQUEST_MODEL: str(model),
        }


def _get_output_attributes(response: Any) -> Dict[str, AttributeValue]:
    """Extract output attributes from response."""
    attributes: Dict[str, AttributeValue] = {}

    # Get model from response
    if hasattr(response, "model"):
        attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] = response.model

    # Get choices/messages
    if hasattr(response, "choices") and response.choices:
        choice = response.choices[0]
        prefix = f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0"

        if hasattr(choice, "message"):
            message = choice.message
            if hasattr(message, "role"):
                attributes[f"{prefix}.{MessageAttributes.MESSAGE_ROLE}"] = message.role
            if hasattr(message, "content") and message.content:
                attributes[f"{prefix}.{MessageAttributes.MESSAGE_CONTENT}"] = message.content
                attributes[SpanAttributes.OUTPUT_VALUE] = message.content

    # Get usage metrics
    if hasattr(response, "usage") and response.usage:
        usage = response.usage
        if hasattr(usage, "prompt_tokens"):
            attributes[SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS] = usage.prompt_tokens
        if hasattr(usage, "completion_tokens"):
            attributes[SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS] = usage.completion_tokens
        if hasattr(usage, "total_tokens"):
            attributes[SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS] = usage.total_tokens

    # Add raw output
    try:
        if hasattr(response, "model_dump"):
            attributes[SpanAttributes.OUTPUT_VALUE] = safe_json_dumps(response.model_dump())
        elif hasattr(response, "__dict__"):
            attributes[SpanAttributes.OUTPUT_VALUE] = safe_json_dumps(response.__dict__)
    except Exception:
        pass

    return attributes


def _get_stream_output_attributes(
    chunks: list,
    full_content: str,
) -> Dict[str, AttributeValue]:
    """Extract output attributes from streaming response chunks."""
    attributes: Dict[str, AttributeValue] = {
        SpanAttributes.OUTPUT_VALUE: full_content,
        f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_ROLE}": "assistant",
        f"{SpanAttributes.GEN_AI_OUTPUT_MESSAGES}.0.{MessageAttributes.MESSAGE_CONTENT}": full_content,
    }

    # Get info from last chunk
    if chunks:
        last_chunk = chunks[-1]
        if hasattr(last_chunk, "model"):
            attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] = last_chunk.model

        if hasattr(last_chunk, "usage") and last_chunk.usage:
            usage = last_chunk.usage
            if hasattr(usage, "prompt_tokens"):
                attributes[SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS] = usage.prompt_tokens
            if hasattr(usage, "completion_tokens"):
                attributes[SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS] = usage.completion_tokens
            if hasattr(usage, "total_tokens"):
                attributes[SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS] = usage.total_tokens

    # Add raw output
    try:
        attributes[SpanAttributes.OUTPUT_VALUE] = safe_json_dumps([
            c.model_dump() if hasattr(c, "model_dump") else str(c) for c in chunks
        ])
    except Exception:
        pass

    return attributes


def _finish_with_error(span: Span, error: BaseException) -> None:
    span.record_exception(error)
    span.set_status(Status(StatusCode.ERROR, str(error)))
    span.end()


def _is_raw_response(response: Any) -> bool:
    """Whether this is the container that `with_raw_response` and `with_streaming_response` return."""
    return callable(getattr(type(response), "parse", None))


def _finish_with_response(span: Span, response: Any) -> None:
    try:
        # A raw response holds the client's request options, and only the application may read its body.
        if not _is_raw_response(response):
            span.set_attributes(_get_output_attributes(response))
    except Exception:
        logger.exception("Failed to record the xAI response")
    span.set_status(Status(StatusCode.OK))
    span.end()


class _CompletionsWrapper(_WithTracer):
    """Wrapper for synchronous chat completions."""

    def __call__(
        self,
        wrapped: Any,
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Dict[str, Any],
    ) -> Any:
        # Check if this is an xAI client
        if _shared_instrumentor_enabled() or not _is_xai_client(instance):
            return wrapped(*args, **kwargs)

        kwargs = _reusable_messages(kwargs)
        stream = kwargs.get("stream", False)

        with self._start_span("xAI Chat Completions", _read_input_attributes(args, kwargs)) as span:
            try:
                response = wrapped(*args, **kwargs)
            except BaseException as e:
                _finish_with_error(span, e)
                raise
            if stream and not _is_raw_response(response):
                return _Stream(response, _StreamState(span, _get_stream_output_attributes))
            _finish_with_response(span, response)
            return response


class _AsyncCompletionsWrapper(_WithTracer):
    """Wrapper for asynchronous chat completions."""

    async def __call__(
        self,
        wrapped: Any,
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Dict[str, Any],
    ) -> Any:
        # Check if this is an xAI client
        if _shared_instrumentor_enabled() or not _is_xai_client(instance):
            return await wrapped(*args, **kwargs)

        kwargs = _reusable_messages(kwargs)
        stream = kwargs.get("stream", False)

        with self._start_span("xAI Chat Completions", _read_input_attributes(args, kwargs)) as span:
            try:
                response = await wrapped(*args, **kwargs)
            except BaseException as e:
                _finish_with_error(span, e)
                raise
            if stream and not _is_raw_response(response):
                return _AsyncStream(response, _StreamState(span, _get_stream_output_attributes))
            _finish_with_response(span, response)
            return response
