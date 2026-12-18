"""Wrapper classes for vLLM instrumentation."""

import logging
import sys
from abc import ABC
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple

from fi_instrumentation import TraceConfig, safe_json_dumps
from fi_instrumentation.fi_types import (
    FiSpanKindValues,
    ImageAttributes,
    MessageAttributes,
    MessageContentAttributes,
    SpanAttributes,
)
from opentelemetry import trace as trace_api
from opentelemetry.trace import INVALID_SPAN, Span, Status, StatusCode
from opentelemetry.util.types import AttributeValue
from wrapt import ObjectProxy

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


def _shared_instrumentor_enabled() -> bool:
    """Defer to the shared request-level instrumentor while it is enabled.

    Inspect live state, not installation order. Do not import the optional
    package: legacy users can keep OpenAI 1.0, below the shared package's floor.
    This mirrors the Fireworks compatibility route.
    """
    module = sys.modules.get("traceai_openai")
    instrumentor = getattr(module, "OpenAIInstrumentor", None)
    return bool(instrumentor and instrumentor().is_instrumented_by_opentelemetry)


class _WithTracer(ABC):
    """Base class for wrappers that need a tracer."""

    def __init__(
        self,
        tracer: trace_api.Tracer,
        vllm_base_urls: List[str],
        *args: Any,
        config: Optional[TraceConfig] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._tracer = tracer
        self._vllm_base_urls = vllm_base_urls
        if config is None:
            tracer_config = getattr(tracer, "_self_config", None)
            config = tracer_config if isinstance(tracer_config, TraceConfig) else TraceConfig()
        self._config = config

    def _is_vllm_client(self, instance: Any) -> bool:
        """Check if the client instance is configured for vLLM."""
        try:
            if hasattr(instance, "_client"):
                client = instance._client
                if hasattr(client, "base_url"):
                    base_url = str(client.base_url)
                    for vllm_url in self._vllm_base_urls:
                        if vllm_url in base_url:
                            return True
        except Exception:
            pass
        return False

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


def _get_field(value: Any, name: str) -> Any:
    """Read both SDK models and unmodeled extensions (dicts on older SDKs)."""
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


def _get_usage_attributes(usage: Any) -> Dict[str, AttributeValue]:
    attributes: Dict[str, AttributeValue] = {}
    for field, key in (
        ("prompt_tokens", SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS),
        ("completion_tokens", SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS),
        ("total_tokens", SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS),
    ):
        count = _get_field(usage, field)
        # Token counts are non-negative integers, not booleans or numeric strings.
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            attributes[key] = count
    return attributes


def _get_input_attributes(
    model: str,
    messages: list,
    *,
    hide_invocation_parameters: bool = False,
    **kwargs: Any,
) -> Dict[str, AttributeValue]:
    """Extract input attributes from request parameters."""
    attributes: Dict[str, AttributeValue] = {
        SpanAttributes.GEN_AI_SPAN_KIND: FiSpanKindValues.LLM.value,
        SpanAttributes.GEN_AI_PROVIDER_NAME: "vllm",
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
    # vLLM specific parameters
    if "best_of" in kwargs and kwargs["best_of"] is not None:
        invocation_params["best_of"] = kwargs["best_of"]
    if "use_beam_search" in kwargs and kwargs["use_beam_search"] is not None:
        invocation_params["use_beam_search"] = kwargs["use_beam_search"]

    if invocation_params:
        attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS] = safe_json_dumps(invocation_params)

    # Add input messages
    for i, message in enumerate(messages):
        prefix = f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.{i}"
        role = _get_field(message, "role")
        if isinstance(role, str):
            attributes[f"{prefix}.{MessageAttributes.MESSAGE_ROLE}"] = role
        content = _get_field(message, "content")
        if isinstance(content, str) or content is None:
            attributes[f"{prefix}.{MessageAttributes.MESSAGE_CONTENT}"] = content or ""
        elif isinstance(content, (list, tuple)):
            # Never stringify multimodal parts into a text attribute: that hides
            # image URLs from FITracer's image-specific privacy boundary. Keep
            # typed copies only; the SDK receives the original message unchanged.
            for j, part in enumerate(content):
                part_prefix = f"{prefix}.{MessageAttributes.MESSAGE_CONTENTS}.{j}"
                part_type = _get_field(part, "type")
                if part_type == "text":
                    text = _get_field(part, "text")
                    if isinstance(text, str):
                        attributes[f"{part_prefix}.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}"] = "text"
                        attributes[f"{part_prefix}.{MessageContentAttributes.MESSAGE_CONTENT_TEXT}"] = text
                elif part_type == "image_url":
                    url = _get_field(_get_field(part, "image_url"), "url")
                    if isinstance(url, str):
                        attributes[f"{part_prefix}.{MessageContentAttributes.MESSAGE_CONTENT_TYPE}"] = "image"
                        attributes[f"{part_prefix}.{MessageContentAttributes.MESSAGE_CONTENT_IMAGE}.{ImageAttributes.IMAGE_URL}"] = url

    # Project semantic fields only. Transport options (headers, query, body,
    # timeout and future SDK kwargs) must never enter telemetry. The original
    # kwargs are still passed unchanged to the SDK.
    raw_input: Dict[str, Any] = {"model": model, "messages": messages}
    if not hide_invocation_parameters:
        raw_input.update(invocation_params)
        for key in ("tools", "tool_choice", "response_format", "max_completion_tokens", "n", "seed"):
            if key in kwargs and kwargs[key] is not None:
                raw_input[key] = kwargs[key]
    attributes[SpanAttributes.INPUT_VALUE] = safe_json_dumps(raw_input)

    return attributes


# Response-side fields that may be recorded while input settings are on. Request echoes (prompt text and token ids,
# prompt fragments) are left out rather than stripped by name.
_RESPONSE_FIELDS = ("id", "object", "created", "model", "usage", "system_fingerprint", "service_tier")
_CHOICE_FIELDS = ("index", "finish_reason", "text")
_MESSAGE_FIELDS = ("role", "content", "tool_calls", "function_call", "refusal", "reasoning_content")


def _input_hidden(config: Any) -> bool:
    return bool(config is not None and (config.hide_inputs or config.hide_input_messages or config.hide_input_text or config.hide_input_images))


def _response_side(dumped: Any) -> Any:
    """The response fields that carry generated content, usage and identity only."""
    if not isinstance(dumped, Mapping):
        return dumped
    out = {k: dumped[k] for k in _RESPONSE_FIELDS if k in dumped}
    choices = dumped.get("choices")
    if isinstance(choices, list):
        kept = []
        for choice in choices:
            if not isinstance(choice, Mapping):
                continue
            item = {k: choice[k] for k in _CHOICE_FIELDS if k in choice}
            for part in ("message", "delta"):
                value = choice.get(part)
                if isinstance(value, Mapping):
                    item[part] = {k: value[k] for k in _MESSAGE_FIELDS if k in value}
            raw = choice.get("raw_output")
            if isinstance(raw, Mapping) and "completion" in raw:
                item["raw_output"] = {"completion": raw["completion"]}
            kept.append(item)
        out["choices"] = kept
    return out


def _get_output_attributes(response: Any, hide_input: bool = False) -> Dict[str, AttributeValue]:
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
    attributes.update(_get_usage_attributes(_get_field(response, "usage")))

    # Add raw output. Only serialize response models: other objects, such as
    # with_raw_response wrappers, hold the client and its request headers.
    try:
        if hasattr(response, "model_dump"):
            dumped = response.model_dump()
            attributes[SpanAttributes.OUTPUT_VALUE] = safe_json_dumps(_response_side(dumped) if hide_input else dumped)
    except Exception:
        pass

    return attributes


def _get_stream_output_attributes(
    chunks: list,
    full_content: str,
    hide_input: bool = False,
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

        attributes.update(_get_usage_attributes(_get_field(last_chunk, "usage")))

    # Add raw output
    try:
        attributes[SpanAttributes.OUTPUT_VALUE] = safe_json_dumps([
            (_response_side(c.model_dump()) if hide_input else c.model_dump()) if hasattr(c, "model_dump") else str(c)
            for c in chunks
        ])
    except Exception:
        pass

    return attributes


class _CompletionsWrapper(_WithTracer):
    """Wrapper for synchronous chat completions."""

    def __call__(
        self,
        wrapped: Any,
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Dict[str, Any],
    ) -> Any:
        # Check if this is a vLLM client
        if _shared_instrumentor_enabled() or not self._is_vllm_client(instance):
            return wrapped(*args, **kwargs)

        # Extract parameters
        model = kwargs.get("model", args[0] if args else "unknown")
        messages = kwargs.get("messages", args[1] if len(args) > 1 else [])
        if isinstance(messages, Iterable) and not isinstance(
            messages, (list, tuple, str, bytes)
        ):
            messages = list(messages)
            if "messages" in kwargs:
                kwargs = {**kwargs, "messages": messages}
            elif len(args) > 1:
                args = (args[0], messages, *args[2:])
        stream = kwargs.get("stream", False)

        # Get input attributes - exclude model, messages, stream from kwargs
        extra_kwargs = {k: v for k, v in kwargs.items() if k not in ("model", "messages", "stream")}
        input_attrs = _get_input_attributes(
            model,
            messages,
            hide_invocation_parameters=self._config.hide_llm_invocation_parameters,
            **extra_kwargs,
        )

        with self._start_span("vLLM Chat Completions", input_attrs) as span:
            try:
                response = wrapped(*args, **kwargs)

                if stream and hasattr(response, "__next__"):
                    return _Stream(response, span)

                # Non-streaming response
                output_attrs = _get_output_attributes(response, _input_hidden(getattr(span, "_self_config", None)))
                span.set_attributes(output_attrs)
                span.set_status(Status(StatusCode.OK))
                span.end()
                return response

            except BaseException as e:
                span.record_exception(e)
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.end()
                raise


class _AsyncCompletionsWrapper(_WithTracer):
    """Wrapper for asynchronous chat completions."""

    async def __call__(
        self,
        wrapped: Any,
        instance: Any,
        args: Tuple[Any, ...],
        kwargs: Dict[str, Any],
    ) -> Any:
        # Check if this is a vLLM client
        if _shared_instrumentor_enabled() or not self._is_vllm_client(instance):
            return await wrapped(*args, **kwargs)

        # Extract parameters
        model = kwargs.get("model", args[0] if args else "unknown")
        messages = kwargs.get("messages", args[1] if len(args) > 1 else [])
        if isinstance(messages, Iterable) and not isinstance(
            messages, (list, tuple, str, bytes)
        ):
            messages = list(messages)
            if "messages" in kwargs:
                kwargs = {**kwargs, "messages": messages}
            elif len(args) > 1:
                args = (args[0], messages, *args[2:])
        stream = kwargs.get("stream", False)

        # Get input attributes - exclude model, messages, stream from kwargs
        extra_kwargs = {k: v for k, v in kwargs.items() if k not in ("model", "messages", "stream")}
        input_attrs = _get_input_attributes(
            model,
            messages,
            hide_invocation_parameters=self._config.hide_llm_invocation_parameters,
            **extra_kwargs,
        )

        with self._start_span("vLLM Chat Completions", input_attrs) as span:
            try:
                response = await wrapped(*args, **kwargs)

                if stream and hasattr(response, "__anext__"):
                    return _AsyncStream(response, span)

                # Non-streaming response
                output_attrs = _get_output_attributes(response, _input_hidden(getattr(span, "_self_config", None)))
                span.set_attributes(output_attrs)
                span.set_status(Status(StatusCode.OK))
                span.end()
                return response

            except BaseException as e:
                span.record_exception(e)
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.end()
                raise


class _StreamState(ObjectProxy):
    """Observe the caller's stream without replacing its SDK interfaces."""

    def __init__(self, stream: Any, span: Span) -> None:
        super().__init__(stream)
        self._self_span = span
        self._self_finished = False
        self._self_chunks = []
        self._self_content = []
        self._self_iterator = None

    def __del__(self) -> None:
        try:
            self._finish()
        except Exception:
            pass

    def _observe(self, chunk: Any) -> Any:
        if not self._self_finished:
            self._self_chunks.append(chunk)
            if getattr(chunk, "choices", None):
                content = getattr(getattr(chunk.choices[0], "delta", None), "content", None)
                if content:
                    self._self_content.append(content)
        return chunk

    def _finish(self, error: Optional[BaseException] = None) -> None:
        if self._self_finished:
            return
        self._self_finished = True
        span = self._self_span
        try:
            span.set_attributes(_get_stream_output_attributes(
                self._self_chunks, "".join(self._self_content),
                _input_hidden(getattr(span, "_self_config", None)),
            ))
            if error is not None:
                # FITracer applies error-detail privacy to both surfaces.
                span.record_exception(error)
                span.set_status(Status(StatusCode.ERROR, str(error)))
            else:
                span.set_status(Status(StatusCode.OK))
        except Exception:
            logger.warning("Failed to collect vLLM stream telemetry")
        finally:
            self._self_chunks.clear()
            self._self_content.clear()
            span.end()


class _Stream(_StreamState):
    def __iter__(self) -> Any:
        return self

    def __next__(self) -> Any:
        try:
            if self._self_iterator is None:
                self._self_iterator = iter(self.__wrapped__)
            with trace_api.use_span(self._self_span, end_on_exit=False,
                                    record_exception=False, set_status_on_exception=False):
                chunk = next(self._self_iterator)
        except StopIteration:
            self._finish()
            raise
        except BaseException as error:
            self._finish(error)
            raise
        return self._observe(chunk)

    def __enter__(self) -> Any:
        try:
            enter = getattr(self.__wrapped__, "__enter__", None)
            if enter is not None:
                enter()
        except BaseException as error:
            self._finish(error)
            raise
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> Any:
        try:
            exit_stream = getattr(self.__wrapped__, "__exit__", None)
            if exit_stream is not None:
                return exit_stream(exc_type, exc_value, traceback)
            return self.__wrapped__.response.close()
        except BaseException as error:
            self._finish(error)
            raise
        finally:
            self._finish(exc_value)

    def close(self) -> Any:
        try:
            # OpenAI 1.0 exposes only response.close(), not Stream.close().
            close = getattr(self.__wrapped__, "close", None) or self.__wrapped__.response.close
            return close()
        except BaseException as error:
            self._finish(error)
            raise
        finally:
            self._finish()


class _AsyncStream(_StreamState):
    def __aiter__(self) -> Any:
        return self

    async def __anext__(self) -> Any:
        try:
            if self._self_iterator is None:
                self._self_iterator = self.__wrapped__.__aiter__()
            with trace_api.use_span(self._self_span, end_on_exit=False,
                                    record_exception=False, set_status_on_exception=False):
                chunk = await self._self_iterator.__anext__()
        except StopAsyncIteration:
            self._finish()
            raise
        except BaseException as error:
            self._finish(error)
            raise
        return self._observe(chunk)

    async def __aenter__(self) -> Any:
        try:
            enter = getattr(self.__wrapped__, "__aenter__", None)
            if enter is not None:
                await enter()
        except BaseException as error:
            self._finish(error)
            raise
        return self

    async def __aexit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> Any:
        try:
            exit_stream = getattr(self.__wrapped__, "__aexit__", None)
            if exit_stream is not None:
                return await exit_stream(exc_type, exc_value, traceback)
            return await self.__wrapped__.response.aclose()
        except BaseException as error:
            self._finish(error)
            raise
        finally:
            self._finish(exc_value)

    async def close(self) -> Any:
        error: Optional[BaseException] = sys.exc_info()[1]
        try:
            close = getattr(self.__wrapped__, "close", None) or self.__wrapped__.response.aclose
            return await close()
        except BaseException as exc:
            error = exc
            raise
        finally:
            self._finish(error)

    async def aclose(self) -> Any:
        # ObjectProxy otherwise delegates the bound SDK alias past our close().
        return await self.close()
