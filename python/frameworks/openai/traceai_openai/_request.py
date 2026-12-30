import logging
from abc import ABC
from contextlib import contextmanager
from inspect import iscoroutinefunction
from itertools import chain
from types import ModuleType
from typing import Any, Awaitable, Callable, Iterable, Iterator, Mapping, Optional, Tuple

from fi_instrumentation import REDACTED_VALUE, TraceConfig, get_attributes_from_context
from fi_instrumentation.fi_types import (
    FiSpanKindValues,
    SpanAttributes,
)
from openai import Omit
from openai._legacy_response import LegacyAPIResponse
from openai.types.create_embedding_response import CreateEmbeddingResponse
from opentelemetry import context as context_api
from opentelemetry import trace as trace_api
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.trace import INVALID_SPAN
from opentelemetry.util.types import AttributeValue
from traceai_openai._client_provider import _get_client_provider
from traceai_openai._deepseek import _DeepSeekChatAccumulator
from traceai_openai._providers import (
    CLOUDFLARE_ENDPOINTS,
    provider_from_cloudflare,
    provider_from_host,
)
from traceai_openai._privacy import redact, request_credentials, response_credentials, response_output, safe_request
from traceai_openai._request_context import capture_request_credentials
from traceai_openai._request_attributes_extractor import _RequestAttributesExtractor
from traceai_openai._response_accumulator import (
    _ChatCompletionAccumulator,
    _CompletionAccumulator,
    _ResponsesAccumulator,
    _TranscriptionAccumulator,
    _raw_response_status,
    _response_status,
)
from traceai_openai._response_attributes_extractor import _ResponseAttributesExtractor
from traceai_openai._span_io_handler import _embedding_summary, add_io_to_span_attributes
from traceai_openai._stream import (
    _AsyncRawResponse,
    _AsyncStream,
    _LegacyRawResponse,
    _RawResponse,
    _ResponseAccumulator,
    _Stream,
)
from traceai_openai._utils import (
    _as_input_attributes,
    _finish_tracing,
    _io_value_and_type,
    safe_json_dumps,
)
from traceai_openai._with_span import _WithSpan
from typing_extensions import TypeAlias

__all__ = (
    "_Request",
    "_AsyncRequest",
)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _WithTracer(ABC):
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
        secrets: Tuple[str, ...] = (),
        prepare: Optional[Callable[[Any], Tuple[Iterable[Tuple[str, AttributeValue]], Any]]] = None,
    ) -> Iterator[_WithSpan]:
        # Keep primary attributes so finalization can restore them after optional
        # details: OTel's bounded attribute map evicts the oldest entries.
        initial_attributes = {}
        try:
            initial_attributes = {key: redact(value, secrets) for key, value in attributes}
            span = self._tracer.start_span(name=span_name, attributes=initial_attributes)
        except Exception:
            logger.exception("Failed to start span")
            span = INVALID_SPAN
        if prepare is not None:
            # Attachment capture needs the emitted span, and admitted media must be
            # projected out of content attributes, so those are set after capture.
            try:
                deferred, extra_attributes = prepare(span)
                deferred = {key: redact(value, secrets) for key, value in deferred}
                if deferred:
                    span.set_attributes(deferred)
                initial_attributes.update(deferred)
            except Exception:
                logger.exception("Failed to set request attributes")
        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            yield _WithSpan(
                span=span,
                secrets=secrets,
                initial_attributes=initial_attributes,
                context_attributes=dict(context_attributes),
                extra_attributes=dict(extra_attributes),
            )


_RequestParameters: TypeAlias = Mapping[str, Any]


class _WithOpenAI(ABC):
    __slots__ = (
        "_openai",
        "_stream_types",
        "_request_attributes_extractor",
        "_response_attributes_extractor",
        "_response_accumulator_factories",
        "_config",
        "_attachments",
    )

    def __init__(
        self,
        openai: ModuleType,
        *args: Any,
        config: Optional[TraceConfig] = None,
        attachments: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._openai = openai
        self._config = config if config is not None else TraceConfig()
        # Provider-owned shared attachment manager, or None (no capture, no imports).
        self._attachments = attachments
        self._stream_types = (openai.Stream, openai.AsyncStream)
        self._request_attributes_extractor = _RequestAttributesExtractor(openai=openai)
        self._response_attributes_extractor = _ResponseAttributesExtractor(
            openai=openai, config=self._config
        )

        def responses_accumulator(request_parameters: _RequestParameters) -> Any:
            return _ResponsesAccumulator(
                request_parameters=request_parameters,
                chat_completion_type=openai.types.responses.response.Response,
                config=self._config,
                response_attributes_extractor=self._response_attributes_extractor,
            )

        self._response_accumulator_factories: Mapping[
            type, Callable[[_RequestParameters], _ResponseAccumulator]
        ] = {
            openai.types.Completion: lambda request_parameters: _CompletionAccumulator(
                request_parameters=request_parameters,
                completion_type=openai.types.Completion,
                response_attributes_extractor=self._response_attributes_extractor,
            ),
            openai.types.chat.ChatCompletion: lambda request_parameters: _ChatCompletionAccumulator(
                request_parameters=request_parameters,
                chat_completion_type=openai.types.chat.ChatCompletion,
                response_attributes_extractor=self._response_attributes_extractor,
            ),
            openai.types.responses.response.Response: responses_accumulator,
        }

    def _request_media(self, options: Any) -> Any:
        """Per-call attachment state for media routes; None leaves tracing unchanged."""
        if self._attachments is None:
            return None
        try:
            from traceai_openai._attachments import request_media

            return request_media(self._attachments, options, self._config)
        except Exception:
            logger.debug("Attachment capture unavailable", exc_info=True)
            return None

    def _span_arguments(
        self, instance: Any, cast_to: type, request_parameters: Mapping[str, Any], media: Any,
        holder: dict,
    ) -> dict:
        if media is None:
            return dict(
                attributes=chain(
                    self._get_attributes_from_instance(instance, request_parameters),
                    self._get_attributes_from_request(
                        cast_to=cast_to,
                        request_parameters=request_parameters,
                    ),
                ),
                extra_attributes=self._get_extra_attributes_from_request(
                    cast_to=cast_to,
                    request_parameters=request_parameters,
                ),
            )

        def prepare(span: Any) -> Tuple[Iterable[Tuple[str, AttributeValue]], Any]:
            projected = media.capture_input(span, request_parameters)
            holder["request_parameters"] = projected
            return (
                self._get_attributes_from_request(cast_to=cast_to, request_parameters=projected),
                self._get_extra_attributes_from_request(cast_to=cast_to, request_parameters=projected),
            )

        return dict(
            attributes=chain(
                self._get_attributes_from_instance(instance, request_parameters),
                ((SpanAttributes.GEN_AI_SPAN_KIND, self._get_span_kind(cast_to=cast_to)),),
            ),
            extra_attributes=(),
            prepare=prepare,
        )

    def _get_span_kind(self, cast_to: type) -> str:
        return (
            FiSpanKindValues.EMBEDDING.value
            if cast_to is self._openai.types.CreateEmbeddingResponse
            else FiSpanKindValues.LLM.value
        )

    def _provider_for_instance(self, instance: Any) -> str:
        # Explicit client attribution wins; never guess the vendor of a local server.
        provider = _get_client_provider(instance)
        if provider is not None:
            return provider
        base_url = getattr(instance, "base_url", None)
        return provider_from_host(getattr(base_url, "host", None))

    def _get_attributes_from_instance(
        self, instance: Any, request_parameters: Mapping[str, Any]
    ) -> Iterator[Tuple[str, AttributeValue]]:
        client_provider = _get_client_provider(instance)
        base_url = getattr(instance, "base_url", None)
        host = getattr(base_url, "host", None)
        host = host.lower().rstrip(".") if isinstance(host, str) else None
        if client_provider is None and host in CLOUDFLARE_ENDPOINTS:
            # Keep the gateway distinct from the inference provider. Never export
            # the full URL: its path/query/userinfo can contain IDs or credentials.
            yield SpanAttributes.SERVER_ADDRESS, host
            if (port := getattr(base_url, "port", None)) is not None:
                yield SpanAttributes.SERVER_PORT, port
            provider = provider_from_cloudflare(
                host=host,
                path=base_url.path,
                model=request_parameters.get("model"),
            )
            if provider is not None:
                yield SpanAttributes.GEN_AI_PROVIDER_NAME, provider
            return
        yield SpanAttributes.GEN_AI_PROVIDER_NAME, self._provider_for_instance(instance)
        try:
            # Host attribution alone does not make a plain OpenAI client Azure-specific.
            if not isinstance(instance, (self._openai.AzureOpenAI, self._openai.AsyncAzureOpenAI)):
                return
            attributes: dict[str, AttributeValue] = {}
            endpoint = instance.base_url
            if isinstance(endpoint.host, str) and endpoint.host:
                attributes[SpanAttributes.SERVER_ADDRESS] = endpoint.host.lower()
            if isinstance(endpoint.port, int):
                attributes[SpanAttributes.SERVER_PORT] = endpoint.port
            # Read only the version, never export the URL, headers or full query.
            api_version = instance.default_query.get("api-version")
            if isinstance(api_version, str) and api_version:
                attributes["azure.openai.api_version"] = api_version
            deployment = getattr(instance, "_azure_deployment", None)
            if not isinstance(deployment, str) or not deployment:
                deployment = request_parameters.get("model")
            if isinstance(deployment, str) and deployment:
                attributes["azure.openai.deployment"] = deployment
        except Exception:
            # Optional metadata must not disrupt the request or its existing span.
            return
        yield from attributes.items()

    def _get_attributes_from_request(
        self,
        cast_to: type,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        yield SpanAttributes.GEN_AI_SPAN_KIND, self._get_span_kind(cast_to=cast_to)
        extractor = getattr(self, "_response_attributes_extractor", None)
        if extractor is not None and extractor.is_transcription_type(cast_to):
            yield SpanAttributes.GEN_AI_OPERATION_NAME, "transcription"
        # Record the requested model up front so streamed and failed calls carry it;
        # a successful non-streamed response overwrites it with the served model.
        if isinstance(model := request_parameters.get("model"), str) and model:
            yield SpanAttributes.GEN_AI_REQUEST_MODEL, model
        try:
            if (
                cast_to is self._openai.types.chat.ChatCompletion
                and isinstance(messages := request_parameters.get("messages"), list)
                and not (
                    self._config.hide_inputs or self._config.hide_input_messages
                    or self._config.hide_input_text or self._config.hide_input_images
                )
            ):
                # Keep the complete conversation primary so indexed details cannot evict it.
                yield SpanAttributes.GEN_AI_INPUT_MESSAGES, safe_json_dumps(messages)
            yield from _as_input_attributes(
                _io_value_and_type(request_parameters),
            )
        except Exception:
            logger.exception(
                f"Failed to get input attributes from request parameters of "
                f"type {type(request_parameters)}"
            )

    def _get_extra_attributes_from_request(
        self,
        cast_to: type,
        request_parameters: Mapping[str, Any],
    ) -> Iterator[Tuple[str, AttributeValue]]:
        # Secondary attributes should be added after input and output to ensure
        # that input and output are not dropped if there are too many attributes.
        extractor = getattr(self, "_response_attributes_extractor", None)
        if extractor is not None and extractor.is_transcription_type(cast_to):
            # The prompt is already input.value. Older fi-core releases do not
            # mask invocation parameters with hide_inputs, so do not duplicate it.
            request_parameters = {
                key: value for key, value in request_parameters.items()
                if key not in ("prompt", "file")
            }
        try:
            for key, value in self._request_attributes_extractor.get_attributes_from_request(
                cast_to=cast_to,
                request_parameters=request_parameters,
            ):
                # Older supported core releases do not mask invocation parameters
                # with hide_inputs. extra_body may carry arbitrary private values.
                responses_mod = getattr(self._openai.types, "responses", None)
                responses_type = getattr(responses_mod, "Response", None)
                if (
                    self._config.hide_inputs
                    and responses_type is not None
                    and cast_to is responses_type
                    and key == SpanAttributes.GEN_AI_REQUEST_PARAMETERS
                ):
                    value = REDACTED_VALUE
                yield key, value
        except Exception:
            logger.exception(
                f"Failed to get extra attributes from request options of "
                f"type {type(request_parameters)}"
            )

    def _is_streaming(self, response: Any) -> bool:
        return isinstance(response, self._stream_types)

    def _is_async_stream(self, response: Any) -> bool:
        """Check if the response is an asynchronous stream."""
        return hasattr(response, "__aiter__") and callable(response.__aiter__)

    def _finalize_response(
        self,
        response: Any,
        with_span: _WithSpan,
        cast_to: type,
        request_parameters: Mapping[str, Any],
        instance: Any = None,
        request_options: Any = None,
        media: Any = None,
    ) -> Any:
        """
        Monkey-patch the response object to trace the stream, or finish tracing if the response is
        not a stream.
        """
        response_accumulator_factory = self._response_accumulator_factories.get(cast_to)
        accumulator_parameters = request_parameters
        if cast_to is self._openai.types.chat.ChatCompletion and request_options is not None:
            # Validate the on-wire choice count without expanding request metadata
            # or passing arbitrary extra_body fields into response extraction.
            _, effective_parameters = _parse_request_args(
                (cast_to, request_options), include_extra_body=True,
            )
            accumulator_parameters = {**request_parameters, "n": effective_parameters.get("n", 1)}
        response_accumulator = (
            response_accumulator_factory(accumulator_parameters)
            if response_accumulator_factory
            else None
        )

        provider = self._provider_for_instance(instance)
        extractor = self._response_attributes_extractor
        if provider == "deepseek":
            # Keep provider-specific extraction local to each request.
            extractor = _ResponseAttributesExtractor(self._openai, self._config, provider=provider)
            if cast_to is self._openai.types.chat.ChatCompletion:
                response_accumulator = _DeepSeekChatAccumulator(
                    request_parameters=accumulator_parameters,
                    chat_completion_type=cast_to,
                    response_attributes_extractor=extractor,
                )
            elif cast_to is self._openai.types.responses.response.Response:
                response_accumulator = _ResponsesAccumulator(
                    request_parameters=request_parameters,
                    chat_completion_type=cast_to,
                    response_attributes_extractor=extractor,
                    config=self._config,
                )

        if self._response_attributes_extractor.is_transcription_type(cast_to):
            response_accumulator = _TranscriptionAccumulator(
                request_parameters=request_parameters,
                response_attributes_extractor=self._response_attributes_extractor,
            )

        if media is not None and isinstance(response_accumulator, _ResponsesAccumulator):
            # Streamed Responses: only the terminal response.completed event the application consumed.
            response_accumulator.observe_media(media.capture_output, media.project_output)

        def on_parse(parsed: Any) -> Any:
            if self._is_streaming(parsed):
                stream_wrapper = _AsyncStream if self._is_async_stream(parsed) else _Stream
                return stream_wrapper(
                    stream=parsed,
                    with_span=with_span,
                    response_accumulator=response_accumulator,
                )
            if isinstance(parsed, CreateEmbeddingResponse):
                with_span.set_attribute(
                    SpanAttributes.EMBEDDING_EMBEDDINGS, self._raw_embeddings_json(parsed)
                )
            telemetry_output = attributes_response = parsed
            status = _response_status(parsed)
            if cast_to is CreateEmbeddingResponse and not isinstance(parsed, CreateEmbeddingResponse):
                # Endpoint policy must not depend on the application's parse type.
                # Keep only a vector-free summary for mappings; opaque parse values
                # cannot safely be exported. Do not reparse or mutate SDK results.
                telemetry_output = (
                    _embedding_summary(parsed.get("model"), parsed.get("data"))
                    if isinstance(parsed, Mapping) else None
                )
                attributes_response = telemetry_output
            if cast_to is self._openai.types.responses.response.Response:
                if isinstance(parsed, Mapping):
                    telemetry_output = response_output(parsed, self._config)
                elif not isinstance(parsed, self._openai.types.responses.response.Response):
                    # Explicit parse types (including str/bytes) may contain the
                    # entire envelope, with echoed instructions and tools. Omit
                    # opaque output rather than bypass the response allowlist;
                    # never parse again or change the application's return value.
                    telemetry_output = None
                if hasattr(response, "http_response"):
                    # Inspect only the already-consumed envelope, independently of
                    # parse(to=...) and post_parser. Never call SDK parse twice.
                    try:
                        body = response.http_response.json()
                    except Exception:
                        body = None
                    status = _raw_response_status(body)
            if media is not None:
                telemetry_output = self._media_output(media, parsed, telemetry_output)
            add_io_to_span_attributes(with_span, None, telemetry_output, config=self._config)
            _finish_tracing(
                status=status,
                with_span=with_span,
                has_attributes=_ResponseAttributes(
                    request_parameters=request_parameters,
                    response=attributes_response,
                    response_attributes_extractor=extractor,
                ),
            )
            return parsed

        if hasattr(response, "parse") and callable(response.parse):
            # Modern envelopes are deliberately lazy, even for non-SSE responses.
            # Do not call async parse from sync I/O/attribute extraction paths.
            if isinstance(response, LegacyAPIResponse):
                raw_wrapper = _LegacyRawResponse
            else:
                raw_wrapper = (
                    _AsyncRawResponse if iscoroutinefunction(response.parse) else _RawResponse
                )
            raw = raw_wrapper(response, with_span, response_accumulator, on_parse)
            if media is not None and media.route == "speech":
                raw._self_media = media
            if isinstance(response, LegacyAPIResponse):
                # Preserve eager legacy non-stream telemetry. Stream parse caches
                # remain SDK-owned, and every later explicit parse type is traced.
                try:
                    parsed = response.parse()
                except Exception:
                    # Optional eager telemetry must not change SDK behavior: callers
                    # still receive the envelope and may inspect malformed bodies.
                    logger.debug("Could not eagerly parse raw response for telemetry", exc_info=True)
                    if not getattr(response, "_is_sse_stream", False):
                        # This body is already buffered, and legacy callers need
                        # not parse or close the envelope. End once with an unknown
                        # outcome, without exporting an instrumentation exception.
                        with_span.finish_tracing(status=trace_api.Status(trace_api.StatusCode.UNSET))
                else:
                    raw._trace_parsed(parsed)
            return raw
        return on_parse(response)

    def _media_output(self, media: Any, parsed: Any, telemetry_output: Any) -> Any:
        """Capture output media; telemetry carries fi-attachment URIs only for admitted positions."""
        try:
            captured = media.capture_output(parsed)
            if captured and media.route == "responses" and telemetry_output is not None:
                body = response_output(telemetry_output, self._config)
                output_text = getattr(telemetry_output, "output_text", None)
                if output_text:
                    body = {"output_text": output_text, **body}
                return media.project_output(body)
        except Exception:
            logger.debug("Failed to capture response attachments", exc_info=True)
        return telemetry_output

    def _raw_embeddings_json(self, response: CreateEmbeddingResponse) -> str:
        """The raw embeddings response; vectors are replaced by their dimension
        count when FI_HIDE_EMBEDDING_VECTORS / hide_embedding_vectors is set."""
        raw = response.to_dict()
        if self._config.hide_embedding_vectors or self._config.hide_outputs:
            for item in raw.get("data") or []:
                if isinstance(item, dict) and "embedding" in item:
                    vector = item.pop("embedding")
                    if isinstance(vector, list):
                        item["dimensions"] = len(vector)
        return safe_json_dumps(raw)

    def response_to_dict(self, response: Any) -> Any:
        if hasattr(response, "to_dict") and callable(response.to_dict):
            return response.to_dict()
        elif isinstance(response, dict):
            return response
        elif hasattr(response, "__dict__"):
            return response.__dict__
        else:
            return str(response)


class _Request(_WithTracer, _WithOpenAI):
    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        try:
            cast_to, request_parameters = _parse_request_args(args)
            secrets = request_credentials(instance, args[1], request_parameters)
            request_parameters = safe_request(request_parameters)
            llm_tools = request_parameters.get("tools")
            span_name: str = cast_to.__name__.split(".")[-1]
            media = self._request_media(args[1])
        except Exception:
            logger.exception("Failed to parse request args")
            return wrapped(*args, **kwargs)

        holder: dict = {}
        try:
            span_cm = self._start_as_current_span(
                span_name=span_name,
                secrets=secrets,
                context_attributes=get_attributes_from_context(),
                **self._span_arguments(instance, cast_to, request_parameters, media, holder),
            )
        except Exception:
            logger.exception("Failed to initialize OpenAI tracing span; proceeding without tracing")
            return wrapped(*args, **kwargs)

        with span_cm as with_span:
            try:
                # Telemetry-only parameters: admitted media is replaced by fi-attachment URIs.
                request_parameters = holder.get("request_parameters", request_parameters)
                input_data = _input_data(request_parameters)
                # Add input data to span attributes before the request
                with_span.set_attribute(
                    SpanAttributes.GEN_AI_TOOL_DEFINITIONS, safe_json_dumps(llm_tools)
                )
                add_io_to_span_attributes(with_span, input_data, None)
            except Exception:
                logger.exception("Failed to set OpenAI request span attributes; proceeding with request")
            try:
                with capture_request_credentials(instance, with_span):
                    response = wrapped(*args, **kwargs)
                with_span.add_secrets(request_credentials(instance, None, {}))
                with_span.add_secrets(response_credentials(response))
            except BaseException as e:
                with_span.add_secrets(request_credentials(instance, getattr(e, "request", None), {}))
                status = trace_api.Status(
                    status_code=trace_api.StatusCode.ERROR,
                    description=f"{type(e).__name__}: {e}",
                )
                with_span.record_exception(e)
                with_span.finish_tracing(status=status)
                raise
            try:
                return self._finalize_response(
                    response=response,
                    with_span=with_span,
                    cast_to=cast_to,
                    request_parameters=request_parameters,
                    instance=instance,
                    request_options=args[1],
                    media=media,
                )
            except Exception:
                logger.exception("Failed to finalize OpenAI response span; returning raw response")
                with_span.finish_tracing()
                return response


class _AsyncRequest(_WithTracer, _WithOpenAI):
    async def __call__(
        self,
        wrapped: Callable[..., Awaitable[Any]],
        instance: Any,
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return await wrapped(*args, **kwargs)
        try:
            cast_to, request_parameters = _parse_request_args(args)
            secrets = request_credentials(instance, args[1], request_parameters)
            request_parameters = safe_request(request_parameters)
            llm_tools = request_parameters.get("tools")

            span_name: str = cast_to.__name__.split(".")[-1]
            media = self._request_media(args[1])
        except Exception:
            logger.exception("Failed to parse request args")
            return await wrapped(*args, **kwargs)
        holder: dict = {}
        try:
            span_cm = self._start_as_current_span(
                span_name=span_name,
                secrets=secrets,
                context_attributes=get_attributes_from_context(),
                **self._span_arguments(instance, cast_to, request_parameters, media, holder),
            )
        except Exception:
            logger.exception("Failed to initialize async OpenAI tracing span; proceeding without tracing")
            return await wrapped(*args, **kwargs)

        with span_cm as with_span:
            try:
                # Telemetry-only parameters: admitted media is replaced by fi-attachment URIs.
                request_parameters = holder.get("request_parameters", request_parameters)
                input_data = _input_data(request_parameters)
                # Add input data to span attributes before the request
                with_span.set_attribute(
                    SpanAttributes.GEN_AI_TOOL_DEFINITIONS, safe_json_dumps(llm_tools)
                )
                add_io_to_span_attributes(with_span, input_data, None)
            except Exception:
                logger.exception("Failed to set async OpenAI request span attributes; proceeding with request")
            try:
                with capture_request_credentials(instance, with_span):
                    response = await wrapped(*args, **kwargs)
                with_span.add_secrets(request_credentials(instance, None, {}))
                with_span.add_secrets(response_credentials(response))
            except BaseException as exception:
                with_span.add_secrets(request_credentials(
                    instance, getattr(exception, "request", None), {}
                ))
                with_span.record_exception(exception)
                status = trace_api.Status(
                    status_code=trace_api.StatusCode.ERROR,
                    # Follow the format in OTEL SDK for description, see:
                    # https://github.com/open-telemetry/opentelemetry-python/blob/2b9dcfc5d853d1c10176937a6bcaade54cda1a31/opentelemetry-api/src/opentelemetry/trace/__init__.py#L588  # noqa E501
                    description=f"{type(exception).__name__}: {exception}",
                )
                with_span.finish_tracing(status=status)
                raise
            try:
                response = self._finalize_response(
                    response=response,
                    with_span=with_span,
                    cast_to=cast_to,
                    request_parameters=request_parameters,
                    instance=instance,
                    request_options=args[1],
                    media=media,
                )
            except Exception:
                logger.exception(
                    f"Failed to finalize response of type {type(response)}"
                )
                with_span.finish_tracing()
        return response


def _input_data(request_parameters: Mapping[str, Any]) -> Any:
    return (
        request_parameters.get("messages")
        or request_parameters.get("prompt")
        or request_parameters.get("input")
    )


# The fields of a Responses extra_body that a span records: model names and settings.
# extra_body can hold anything, so content (input, instructions, tools, metadata), user
# identifiers and unknown fields stay out. The first five are Perplexity's ("preset" is the
# earlier name of "effort"): https://docs.perplexity.ai/api-reference/agent-post
_RECORDED_EXTRA_BODY_FIELDS = frozenset({
    "effort",
    "language_preference",
    "max_steps",
    "models",
    "preset",
    "background",
    "max_output_tokens",
    "max_tool_calls",
    "model",
    "parallel_tool_calls",
    "reasoning",
    "service_tier",
    "store",
    "stream",
    "temperature",
    "top_p",
    "truncation",
})


def _parse_request_args(
    args: Tuple[type, Any], *, include_extra_body: bool = False,
) -> Tuple[type, Mapping[str, Any]]:
    # We don't use `signature(request).bind()` because `request` could have been monkey-patched
    # (incorrectly) by others and the signature at runtime may not match the original.
    # The targeted signature of `request` is here:
    # https://github.com/openai/openai-python/blob/f1c7d714914e3321ca2e72839fe2d132a8646e7f/src/openai/_base_client.py#L846-L847  # noqa: E501
    cast_to: type = args[0]
    json_data = getattr(args[1], "json_data", None)
    extra_json = getattr(args[1], "extra_json", None)
    is_responses = False
    try:
        from openai.types.responses import Response

        is_responses = cast_to is Response
    except Exception:
        pass
    if (include_extra_body or is_responses) and isinstance(extra_json, Mapping):
        # Mirror the SDK's shallow extra_body merge without mutating its options.
        extra_overlay = (
            extra_json
            if include_extra_body
            else {
                key: value for key, value in extra_json.items()
                if key in _RECORDED_EXTRA_BODY_FIELDS
            }
        )
        if json_data is None:
            json_data = {
                key: value for key, value in extra_overlay.items()
                if not isinstance(value, Omit)
            }
        elif isinstance(json_data, Mapping):
            json_data = {
                key: value for key, value in {**json_data, **extra_overlay}.items()
                if not isinstance(value, Omit)
            }
    request_parameters: Mapping[str, Any] = json_data if isinstance(json_data, Mapping) else {}
    # The SDK applies extra_body after json_data. Honor a model override so a
    # dynamic Cloudflare route is never labelled from the superseded argument.
    if (
        not (include_extra_body or is_responses)
        and isinstance(extra_json, Mapping)
        and "model" in extra_json
    ):
        if isinstance(extra_json["model"], Omit):
            request_parameters = {
                key: value for key, value in request_parameters.items()
                if key != "model"
            }
        else:
            request_parameters = {**request_parameters, "model": extra_json["model"]}
    # FIXME: Because request parameters is just a Mapping, it can contain any value as long as it
    # serializes correctly in an HTTP request body. For example, Enum values may be present if a
    # third-party library puts them there. Enums can turn into their intended string values via
    # `json.dumps` when the final HTTP request body is serialized, but can pose problems when we
    # try to extract attributes. However, this round-trip seems expensive, so we opted to treat
    # only the Enums that we know about: e.g. message role sometimes can be an Enum, so we will
    # convert it only when it's encountered.
    # try:
    #     request_parameters = json.loads(json.dumps(request_parameters))
    # except Exception:
    #     pass
    return cast_to, request_parameters


class _ResponseAttributes:
    __slots__ = ("_response", "_request_parameters", "_response_attributes_extractor")

    def __init__(
        self,
        response: Any,
        request_parameters: Mapping[str, Any],
        response_attributes_extractor: _ResponseAttributesExtractor,
    ) -> None:
        self._request_parameters = request_parameters
        self._response = response
        self._response_attributes_extractor = response_attributes_extractor

    def get_attributes(self) -> Iterator[Tuple[str, AttributeValue]]:
        # Extract just the assistant's response content, not the full API response
        output_content = None
        response = self._response

        if hasattr(response, "choices") and response.choices:
            first_choice = response.choices[0]
            if hasattr(first_choice, "message"):
                message = first_choice.message
                if hasattr(message, "tool_calls") and message.tool_calls:
                    # Handle tool calls
                    tool_calls = [
                        f"Function: {tc.function.name}({tc.function.arguments})"
                        for tc in message.tool_calls
                        if tc.type == "function"
                    ]
                    output_content = " \n ".join(tool_calls)
                elif getattr(message, "content", None):
                    output_content = message.content
            elif hasattr(first_choice, "text"):
                output_content = first_choice.text

        if output_content:
            yield SpanAttributes.OUTPUT_VALUE, output_content

    def get_extra_attributes(self) -> Iterator[Tuple[str, AttributeValue]]:
        yield from self._response_attributes_extractor.get_attributes_from_response(
            response=self._response,
            request_parameters=self._request_parameters,
        )
