import json
from abc import ABC
from contextlib import contextmanager
from copy import copy, deepcopy
from enum import Enum
from inspect import getattr_static, iscoroutinefunction, signature
from logging import getLogger
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Collection,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Tuple,
)

import opentelemetry.context as context_api
from fi_instrumentation import (
    FITracer,
    TraceConfig,
    get_attributes_from_context,
    safe_json_dumps,
)
from fi_instrumentation.fi_types import (
    DocumentAttributes,
    EmbeddingAttributes,
    FiMimeTypeValues,
    FiSpanKindValues,
    MessageAttributes,
    SpanAttributes,
)
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor  # type: ignore
from opentelemetry.trace import StatusCode
from opentelemetry.util.types import AttributeValue
from traceai_dspy._call_keys import error_texts, remember_keys
from traceai_dspy._privacy import (
    capture_attributes, generation_parameters, lm_inputs, payload,
)
from traceai_dspy.package import _instruments
from traceai_dspy.version import __version__
from wrapt import (
    BoundFunctionWrapper,  # type: check this import
    FunctionWrapper,
)

if TYPE_CHECKING:
    from dspy import LM

logger = getLogger(__name__)



class DSPyInstrumentor(BaseInstrumentor):  # type: ignore
    """
    Fi Instrumentor for DSPy
    """

    def instrumentation_dependencies(self) -> Collection[str]:
        return _instruments

    def _instrument(self, **kwargs: Any) -> None:
        if not (tracer_provider := kwargs.get("tracer_provider")):
            tracer_provider = trace_api.get_tracer_provider()
        if not (config := kwargs.get("config")):
            config = TraceConfig()
        else:
            assert isinstance(config, TraceConfig)
        self._config = config
        self._tracer = FITracer(
            trace_api.get_tracer(__name__, __version__, tracer_provider),
            config=config,
        )

        import dspy

        self._patches = []
        self._wrappers = []
        self._callback = None
        try:
            self._install(dspy)
        except BaseException:
            self._uninstrument()
            raise

    def _install(self, dspy: Any) -> None:
        try:
            from dspy.utils.callback import BaseCallback  # noqa: F401
        except ModuleNotFoundError as exc:
            if exc.name != "dspy.utils.callback":
                raise
            # Early 2.5 releases predate callbacks. Keep their public API working.
            self._patch(dspy.LM, "__call__", _LMCallWrapper)
            self._patch(dspy.Module, "__call__", _ModuleForwardWrapper)
            self._patch(dspy.Predict, "forward", _PredictForwardWrapper)
            for cls in dspy.Predict.__subclasses__():
                if "forward" in cls.__dict__:
                    self._patch(cls, "forward", _PredictForwardWrapper)
            self._patch(dspy.Retrieve, "forward", _RetrieverForwardWrapper)
            self._patch(dspy.Adapter, "__call__", _AdapterCallWrapper)
        else:
            from traceai_dspy._callback import _DSPyCallback
            from traceai_dspy._context import (
                _SubclassGuard,
                callback_classes,
                callback_roots,
            )
            from traceai_dspy._registry import register

            callback = _DSPyCallback(self._tracer, self._config)
            self._callback = callback
            self._patches.extend(register(callback))

            # Callbacks remain the sole span producers. Lexical guards restore
            # OTel context after DSPy's FIFO teardown of all user callbacks.
            for cls in callback_classes():
                self._patch_callback_class(cls)
            for cls in callback_roots():
                method = "__init_subclass__"
                original = getattr_static(cls, method)
                handler = _SubclassGuard(original, self._patch_callback_class)
                patched = classmethod(handler)
                self._wrappers.append(handler)
                self._patches.append(
                    (cls, method, original, patched, method in cls.__dict__)
                )
                setattr(cls, method, patched)
            # Direct dspy.Retrieve.forward(...) calls bypass Module.__call__
            # and therefore do not invoke DSPy callbacks. Wrap forward with a
            # dedup guard so __call__ stays single-span while direct forward is traced.
            self._patch(
                dspy.Retrieve, "forward", _RetrieverForwardWrapper, callback=callback
            )
            self._patch_native_engine()

        # DSPy does not emit callbacks for these two components. Only these
        # supplemental patches produce spans on callback-capable releases.
        self._patch(getattr(dspy, "ColBERTv2", None), "__call__", _RetrieverModelCallWrapper)
        self._patch(getattr(dspy, "Embedder", None), "__call__", _EmbedderCallWrapper)
        self._patch(getattr(dspy, "Embedder", None), "acall", _AsyncEmbedderCallWrapper)

    def _patch_native_engine(self) -> None:
        """Read the token usage of the requests DSPy sends without LiteLLM."""
        from traceai_dspy import _usage

        for cls in _usage.native_engine_classes():
            is_async = iscoroutinefunction(cls.complete)
            self._patch(
                cls,
                "complete",
                _usage.AsyncCompleteWrapper if is_async else _usage.CompleteWrapper,
            )
            self._patch(
                cls,
                "stream",
                _usage.AsyncStreamWrapper if is_async else _usage.StreamWrapper,
            )

    def _patch_callback_class(self, cls: type) -> None:
        from traceai_dspy._context import callback_methods

        for method, wrapper in callback_methods(cls):
            self._patch(cls, method, wrapper)

    def _patch(
        self, cls: Any, method: str, wrapper: Any, **wrapper_kwargs: Any
    ) -> None:
        if cls is None or not hasattr(cls, method):
            return
        original = getattr(cls, method)
        owned = method in cls.__dict__
        handler = wrapper(self._tracer, config=self._config, **wrapper_kwargs)
        self._wrappers.append(handler)
        patched = CopyableFunctionWrapper(original, handler)
        setattr(cls, method, patched)
        self._patches.append((cls, method, original, patched, owned))

    def _uninstrument(self, **kwargs: Any) -> None:
        if callback := getattr(self, "_callback", None):
            from traceai_dspy._registry import unregister

            # Captured callback lists (e.g. streamify / dspy.context) may outlive
            # registration. Disable new starts; in-flight calls still finish.
            callback.disable()
            unregister(callback)
            self._callback = None
        for wrapper in getattr(self, "_wrappers", []):
            wrapper._enabled = False
        self._wrappers = []
        for cls, method, original, patched, owned in reversed(getattr(self, "_patches", [])):
            # Never overwrite an instrumentor installed after us.
            if cls.__dict__.get(method) is patched:
                if owned:
                    setattr(cls, method, original)
                else:
                    delattr(cls, method)
        self._patches = []


class CopyableBoundFunctionWrapper(BoundFunctionWrapper):  # type: ignore
    """
    A bound function wrapper that can be copied and deep-copied. When used to
    wrap a class method, this allows the entire class to be copied and
    deep-copied.

    For reference, see
    https://github.com/GrahamDumpleton/wrapt/issues/86#issuecomment-426161271
    and
    https://wrapt.readthedocs.io/en/master/wrappers.html#custom-function-wrappers
    """

    def __copy__(self) -> "CopyableBoundFunctionWrapper":
        return CopyableBoundFunctionWrapper(
            copy(self.__wrapped__), self._self_instance, self._self_wrapper
        )

    def __deepcopy__(self, memo: Dict[Any, Any]) -> "CopyableBoundFunctionWrapper":
        return CopyableBoundFunctionWrapper(
            deepcopy(self.__wrapped__, memo), self._self_instance, self._self_wrapper
        )


class CopyableFunctionWrapper(FunctionWrapper):  # type: ignore
    """
    A function wrapper that can be copied and deep-copied. When used to wrap a
    class method, this allows the entire class to be copied and deep-copied.

    For reference, see
    https://github.com/GrahamDumpleton/wrapt/issues/86#issuecomment-426161271
    and
    https://wrapt.readthedocs.io/en/master/wrappers.html#custom-function-wrappers
    """

    __bound_function_wrapper__ = CopyableBoundFunctionWrapper

    def __copy__(self) -> "CopyableFunctionWrapper":
        return CopyableFunctionWrapper(copy(self.__wrapped__), self._self_wrapper)

    def __deepcopy__(self, memo: Dict[Any, Any]) -> "CopyableFunctionWrapper":
        return CopyableFunctionWrapper(
            deepcopy(self.__wrapped__, memo), self._self_wrapper
        )


class _WithTracer(ABC):
    """
    Base class for wrappers that need a tracer. Acts as a trait for the wrappers
    """

    def __init__(
        self, tracer: trace_api.Tracer, *args: Any,
        config: Optional[TraceConfig] = None, **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._tracer = tracer
        self._config = config if config is not None else TraceConfig()
        self._enabled = True

    def _attributes(self, attributes: Iterable[Tuple[str, Any]]) -> Dict[str, Any]:
        return capture_attributes(dict(attributes), self._config)

    def _suppressed(self) -> bool:
        return not self._enabled or bool(
            context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY)
        )

    @contextmanager
    def _start_span(self, name: str, attributes: Dict[str, Any]) -> Iterator[trace_api.Span]:
        """``start_as_current_span``, with the error text of ``_record_error``."""
        with self._tracer.start_as_current_span(
            name, attributes=attributes, record_exception=False, set_status_on_exception=False
        ) as span:
            try:
                yield span
            except Exception as exception:
                _record_error(span, exception, self._config)
                raise


class _LMCallWrapper(_WithTracer):
    """
    Wrapper for __call__ method on dspy.LM
    """

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: "LM",
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if self._enabled:
            remember_keys(getattr(instance, "kwargs", None), kwargs)
        if self._suppressed():
            return wrapped(*args, **kwargs)
        span_name = instance.__class__.__name__ + ".__call__"
        attributes: Dict[str, AttributeValue] = {GEN_AI_SPAN_KIND: LLM}
        try:
            arguments = lm_inputs(
                _bind_arguments(wrapped, *args, **kwargs),
                hide_parameters=self._config.hide_llm_invocation_parameters,
            )
            messages = arguments.get("messages")
            prompts = arguments.get("prompt")
            attributes.update(
                self._attributes(
                    _flatten(
                        {
                            **dict(_input_value_and_mime_type(messages)),
                            **dict(_eval_input(messages)),
                            **dict(_llm_prompt(prompts)),
                            **dict(_raw_input(arguments)),
                            **dict(_llm_model_name(instance)),
                            **dict(_llm_invocation_parameters(instance, arguments)),
                            **dict(_llm_input_messages(arguments)),
                            **dict(get_attributes_from_context()),
                        }
                    )
                )
            )
        except Exception:
            # Attribute extraction must not prevent the application model call.
            # Do not include payloads or exception details in this diagnostic.
            logger.warning("Failed to extract model input attributes")
        with self._start_span(
            span_name,
            attributes=attributes,
        ) as span:
            response = wrapped(*args, **kwargs)
            span.set_status(StatusCode.OK)
            span.set_attributes(
                self._attributes(
                    _flatten(
                        {
                            **dict(_raw_output(response)),
                            **dict(_output_value_and_mime_type(response)),
                            **dict(_llm_output_messages(response)),
                        }
                    )
                )
            )
        return response


class _PredictForwardWrapper(_WithTracer):
    """
    A wrapper for the Predict class to have a chain span for each prediction
    """

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if not self._enabled or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        from dspy import Predict

        # At this time, subclasses of Predict override the base class' forward
        # method and invoke the parent class' forward method from within the
        # overridden method. The forward method for both Predict and its
        # subclasses have been instrumented. To avoid creating duplicate spans
        # for a single invocation, we don't create a span for the base class'
        # forward method if the instance belongs to a proper subclass of Predict
        # with an overridden forward method.
        cls = instance.__class__
        is_instance_of_predict_subclass = isinstance(instance, Predict) and cls is not Predict
        has_overridden_forward_method = getattr(cls, "forward", None) is not getattr(
            Predict, "forward", None
        )
        wrapped_method_is_base_class_forward_method = (
            wrapped.__qualname__ == Predict.forward.__qualname__
        )
        if (
            is_instance_of_predict_subclass
            and has_overridden_forward_method
            and wrapped_method_is_base_class_forward_method
        ):
            return wrapped(*args, **kwargs)

        signature = kwargs.get("signature", instance.signature)
        span_name = _get_predict_span_name(instance)
        arguments = _bind_arguments(wrapped, *args, **kwargs)

        with self._start_span(
            span_name,
            attributes=self._attributes(
                _flatten(
                    {
                        GEN_AI_SPAN_KIND: CHAIN,
                        INPUT_VALUE: _get_input_value(
                            wrapped,
                            *args,
                            **kwargs,
                        ),
                        INPUT_MIME_TYPE: JSON,
                        **dict(_raw_input(arguments)),
                    }
                )
            ),
        ) as span:
            span.set_attributes(dict(get_attributes_from_context()))
            prediction = wrapped(*args, **kwargs)
            span.set_attributes(
                self._attributes(
                    _flatten(
                        {
                            OUTPUT_VALUE: safe_json_dumps(
                                self._prediction_to_output_dict(prediction, signature)
                            ),
                            OUTPUT_MIME_TYPE: JSON,
                            **dict(_raw_output(prediction)),
                        }
                    )
                )
            )
            span.set_status(StatusCode.OK)
        return prediction

    def _prediction_to_output_dict(
        self, prediction: Any, signature: Any
    ) -> Dict[str, Any]:
        """
        Parse the prediction to get output fields
        """
        output = {}
        for output_field_name in signature.output_fields:
            if (prediction_value := prediction.get(output_field_name)) is not None:
                output[output_field_name] = prediction_value
        return output


class _ModuleForwardWrapper(_WithTracer):
    """
    Instruments the __call__ method of dspy.Module. DSPy end users define custom
    subclasses of Module implementing a forward method, loosely resembling the
    ergonomics of torch.nn.Module. The __call__ method of dspy.Module invokes
    the forward method of the user-defined subclass.
    """

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if not self._enabled or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        span_name = instance.__class__.__name__ + ".forward"
        arguments = _bind_arguments(wrapped, *args, **kwargs)
        with self._start_span(
            span_name,
            attributes=self._attributes(
                _flatten(
                    {
                        GEN_AI_SPAN_KIND: CHAIN,
                        **dict(_raw_input(arguments)),
                        # At this time, dspy.Module does not have an abstract forward
                        # method, but assumes that user-defined subclasses implement the
                        # forward method.
                        **(
                            {
                                INPUT_VALUE: _get_input_value(
                                    forward_method, *args, **kwargs
                                )
                            }
                            if (
                                forward_method := getattr(instance, "forward", None)
                            )
                            else {}
                        ),
                        INPUT_MIME_TYPE: JSON,
                    }
                )
            ),
        ) as span:
            span.set_attributes(dict(get_attributes_from_context()))
            prediction = wrapped(*args, **kwargs)
            span.set_attributes(
                self._attributes(
                    _flatten(
                        {
                            OUTPUT_VALUE: safe_json_dumps(
                                prediction, cls=DSPyJSONEncoder
                            ),
                            OUTPUT_MIME_TYPE: JSON,
                            **dict(_raw_output(prediction)),
                        }
                    )
                )
            )
            span.set_status(StatusCode.OK)
        return prediction


class _RetrieverForwardWrapper(_WithTracer):
    """
    Instruments the forward method of dspy.Retrieve, which is a wrapper around
    retriever models such as ColBERTv2. At this time, Retrieve does not contain
    any additional information that cannot be gleaned from the underlying
    retriever model sub-span. It is, however, a user-facing concept, so we have
    decided to instrument it.
    """

    def __init__(
        self,
        tracer: trace_api.Tracer,
        *args: Any,
        config: Optional[TraceConfig] = None,
        callback: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(tracer, *args, config=config, **kwargs)
        self._callback = callback

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if (
            not self._enabled
            or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY)
            or (self._callback is not None and self._callback.has_active_call(instance))
        ):
            return wrapped(*args, **kwargs)
        span_name = instance.__class__.__name__ + ".forward"
        arguments = _bind_arguments(wrapped, *args, **kwargs)
        with self._start_span(
            span_name,
            attributes=self._attributes(
                _flatten(
                    {
                        GEN_AI_SPAN_KIND: RETRIEVER.value,
                        INPUT_VALUE: _get_input_value(wrapped, *args, **kwargs),
                        INPUT_MIME_TYPE: JSON,
                        # The bound arguments carry the query: not recorded while an input setting is on.
                        **({} if _hides_input(self._config) else dict(_raw_output(arguments))),
                    }
                )
            ),
        ) as span:
            span.set_attributes(dict(get_attributes_from_context()))
            prediction = wrapped(*args, **kwargs)
            span.set_attributes(
                self._attributes(
                    _flatten(
                        {
                            RETRIEVAL_DOCUMENTS: _documents(prediction),
                            **dict(_raw_output(prediction)),
                        }
                    )
                )
            )
            span.set_status(StatusCode.OK)
        return prediction


def _documents(results: Any) -> List[Dict[str, Any]]:
    """The documents of a retriever, which answers with records, with texts or with predictions."""
    documents: List[Dict[str, Any]] = []
    for result in results if isinstance(results, (list, tuple)) else [results]:
        if isinstance(result, str):
            documents.append({DocumentAttributes.DOCUMENT_CONTENT: result})
        elif isinstance(result, Mapping):
            documents.append(
                {
                    DocumentAttributes.DOCUMENT_ID: result.get("pid"),
                    DocumentAttributes.DOCUMENT_CONTENT: result.get("text"),
                    DocumentAttributes.DOCUMENT_SCORE: result.get("score"),
                }
            )
        elif hasattr(result, "get"):
            documents.extend(
                {DocumentAttributes.DOCUMENT_CONTENT: passage}
                for passage in result.get("passages", None) or []
            )
    return documents


class _RetrieverModelCallWrapper(_WithTracer):
    """
    Instruments the __call__ method of retriever models such as ColBERTv2.
    """

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if not self._enabled or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        class_name = instance.__class__.__name__
        span_name = class_name + ".__call__"
        arguments = _bind_arguments(wrapped, *args, **kwargs)
        with self._start_span(
            span_name,
            attributes=self._attributes(
                _flatten(
                    {
                        GEN_AI_SPAN_KIND: RETRIEVER.value,
                        INPUT_VALUE: (_get_input_value(wrapped, *args, **kwargs)),
                        INPUT_MIME_TYPE: JSON,
                        **dict(_raw_input(arguments)),
                    }
                )
            ),
        ) as span:
            span.set_attributes(dict(get_attributes_from_context()))
            retrieved_documents = wrapped(*args, **kwargs)
            span.set_attributes(
                self._attributes(
                    _flatten(
                        {
                            RETRIEVAL_DOCUMENTS: _documents(retrieved_documents),
                            **dict(_raw_output(retrieved_documents)),
                        }
                    )
                )
            )
            span.set_status(StatusCode.OK)
        return retrieved_documents


class _AdapterCallWrapper(_WithTracer):
    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Tuple[type, Any],
        kwargs: Mapping[str, Any],
    ) -> Any:
        if not self._enabled or context_api.get_value(context_api._SUPPRESS_INSTRUMENTATION_KEY):
            return wrapped(*args, **kwargs)
        arguments = _bind_arguments(wrapped, *args, **kwargs)
        span_name = instance.__class__.__name__ + ".__call__"
        with self._start_span(
            span_name,
            attributes=self._attributes(
                _flatten(
                    {
                        GEN_AI_SPAN_KIND: CHAIN,
                        **dict(_input_value_and_mime_type(arguments)),
                        **dict(_raw_input(arguments)),
                        **dict(get_attributes_from_context()),
                    }
                )
            ),
        ) as span:
            response = wrapped(*args, **kwargs)
            span.set_status(StatusCode.OK)
            span.set_attributes(
                self._attributes(
                    _flatten(
                        {
                            **dict(_output_value_and_mime_type(response)),
                        }
                    )
                )
            )
        return response


def _record_error(
    span: trace_api.Span, exception: BaseException, config: TraceConfig
) -> None:
    """Fail the span as start_as_current_span does; FITracer applies hide_error_details."""
    attributes = None
    try:
        description = f"{type(exception).__name__}: {exception}"
        if texts := error_texts(exception, config):
            description, stacktrace = texts
            attributes = {"exception.message": description, "exception.stacktrace": stacktrace}
            # For a status with a stack trace in it FITracer takes the message of the exception
            # itself, where the key still is.
            description = description.split("Traceback (most recent call last)")[0].rstrip()
    except Exception:
        description = type(exception).__name__
    try:
        span.record_exception(exception, attributes=attributes)
    finally:
        span.set_status(StatusCode.ERROR, description)


class _EmbedderCallWrapper(_WithTracer):
    """Supplement DSPy's callback-free embedding API, sharing sync/async policy."""

    @contextmanager
    def _span(self, wrapped, instance, args, kwargs, operation):
        arguments = _bind_arguments(wrapped, *args, **kwargs)
        input_texts = arguments.get("inputs", arguments.get("texts", args[0] if args else []))
        if isinstance(input_texts, str):
            input_texts = [input_texts]
        with self._tracer.start_as_current_span(
            f"{instance.__class__.__name__}.{operation}",
            attributes=self._attributes(_flatten({
                GEN_AI_SPAN_KIND: EMBEDDING,
                INPUT_MIME_TYPE: JSON,
                **dict(_raw_input(arguments)),
                **dict(_embedder_model_name(instance)),
                **dict(get_attributes_from_context()),
                **dict(_get_embedding_input(input_texts)),
            })),
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                yield span
            except BaseException as exception:
                # asyncio.CancelledError is not an Exception on supported Python.
                _record_error(span, exception, self._config)
                raise
            else:
                span.set_status(StatusCode.OK)

    def _not_traced(self, instance, kwargs):
        if self._enabled:
            # Also of a call that is not traced: a step around it can fail with it.
            remember_keys(getattr(instance, "default_kwargs", None), kwargs)
        return self._suppressed()

    def _finish(self, span, response):
        if not self._config.hide_embedding_vectors:
            span.set_attributes(self._attributes(_get_embedding_output(response)))

    def __call__(self, wrapped, instance, args, kwargs):
        if self._not_traced(instance, kwargs):
            return wrapped(*args, **kwargs)
        with self._span(wrapped, instance, args, kwargs, "__call__") as span:
            response = wrapped(*args, **kwargs)
            self._finish(span, response)
        return response


class _AsyncEmbedderCallWrapper(_EmbedderCallWrapper):
    async def __call__(self, wrapped, instance, args, kwargs):
        if self._not_traced(instance, kwargs):
            return await wrapped(*args, **kwargs)
        # Enter in the awaiting task, not when the coroutine is constructed.
        with self._span(wrapped, instance, args, kwargs, "acall") as span:
            response = await wrapped(*args, **kwargs)
            self._finish(span, response)
        return response


class DSPyJSONEncoder(json.JSONEncoder):
    """
    Provides support for non-JSON-serializable objects in DSPy.
    """

    def default(self, o: Any) -> Any:
        try:
            return super().default(o)
        except TypeError:
            from dspy.primitives.example import Example

            if hasattr(o, "_asdict"):
                # convert namedtuples to dictionaries
                return o._asdict()
            if isinstance(o, Example):
                # handles Prediction objects and other sub-classes of Example
                return getattr(o, "_store", {})
            return repr(o)


class SafeJSONEncoder(json.JSONEncoder):
    """
    Safely encodes non-JSON-serializable objects.
    """

    def default(self, o: Any) -> Any:
        try:
            return super().default(o)
        except TypeError:
            if hasattr(o, "dict") and callable(
                o.dict
            ):  # pydantic v1 models, e.g., from Cohere
                return o.dict()
            return repr(o)


def _get_input_value(method: Callable[..., Any], *args: Any, **kwargs: Any) -> str:
    """
    Parses a method call's inputs into a JSON string. Ensures a consistent
    output regardless of whether the those inputs are passed as positional or
    keyword arguments.
    """

    # For typical class methods, the corresponding instance of inspect.Signature
    # does not include the self parameter. However, the inspect.Signature
    # instance for __call__ does include the self parameter.
    method_signature = signature(method)
    first_parameter_name = next(iter(method_signature.parameters), None)
    signature_contains_self_parameter = first_parameter_name in ["self"]
    bound_arguments = method_signature.bind(
        *(
            [
                None
            ]  # the value bound to the method's self argument is discarded below, so pass None
            if signature_contains_self_parameter
            else []  # no self parameter, so no need to pass a value
        ),
        *args,
        **kwargs,
    )
    return payload(
        {
            **{
                argument_name: argument_value
                for argument_name, argument_value in bound_arguments.arguments.items()
                if argument_name not in ["self", "kwargs"]
            },
            **bound_arguments.arguments.get("kwargs", {}),
        },
        DSPyJSONEncoder,
    )


def _get_predict_span_name(instance: Any) -> str:
    """
    Gets the name for the Predict span, which are the composition of a Predict
    class or subclass and a user-defined signature. An example name would be
    "Predict(UserDefinedSignature).forward".
    """
    class_name = str(instance.__class__.__name__)
    if (signature := getattr(instance, "signature", None)) and (
        signature_name := _get_signature_name(signature)
    ):
        return f"{class_name}({signature_name}).forward"
    return f"{class_name}.forward"


def _get_signature_name(signature: Any) -> Optional[str]:
    """
    A best-effort attempt to get the name of a signature.
    """
    if (
        # At the time of this writing, the __name__ attribute on signatures does
        # not return the user-defined class name, but __qualname__ does.
        qual_name := getattr(signature, "__qualname__", None)
    ) is None:
        return None
    return str(qual_name.split(".")[-1])


def _flatten(mapping: Mapping[str, Any]) -> Iterator[Tuple[str, AttributeValue]]:
    for key, value in mapping.items():
        if value is None:
            continue
        if isinstance(value, Mapping):
            for sub_key, sub_value in _flatten(value):
                yield f"{key}.{sub_key}", sub_value
        elif isinstance(value, List) and any(
            isinstance(item, Mapping) for item in value
        ):
            for index, sub_mapping in enumerate(value):
                for sub_key, sub_value in _flatten(sub_mapping):
                    yield f"{key}.{index}.{sub_key}", sub_value
        else:
            if isinstance(value, Enum):
                value = value.value
            yield key, value


def _input_value_and_mime_type(
    arguments: Mapping[str, Any]
) -> Iterator[Tuple[str, Any]]:
    yield INPUT_MIME_TYPE, JSON
    yield INPUT_VALUE, payload(arguments, DSPyJSONEncoder)


def _llm_prompt(prompts: Any) -> Iterator[Tuple[str, Any]]:
    if prompts:
        yield GEN_AI_PROMPTS, safe_json_dumps(prompts)


def _eval_input(messages: list) -> Iterator[Tuple[str, Any]]:
    if not messages:
        return
    eval_input = []
    for message in messages:
        if isinstance(message, dict) and "content" in message:
            content = message["content"]
            eval_input.append(
                content if isinstance(content, str) else safe_json_dumps(content)
            )

    yield INPUT_VALUE, safe_json_dumps("\n".join(eval_input))


def _hides_input(config: TraceConfig) -> bool:
    return any(
        getattr(config, name, False)
        for name in ("hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images")
    )


def _convert_to_dict(obj: Any) -> Any:
    """
    Recursively converts objects to dicts if they have a to_dict method or __dict__ attribute.
    Handles nested lists and dictionaries.
    """
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return obj.to_dict()
    elif hasattr(obj, "__dict__"):
        return obj.__dict__
    elif isinstance(obj, dict):
        return {key: _convert_to_dict(value) for key, value in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [_convert_to_dict(item) for item in obj]
    return obj


def _raw_input(raw_input: Any) -> Iterator[Tuple[str, Any]]:
    if raw_input:
        yield INPUT_VALUE, payload(raw_input, DSPyJSONEncoder)


def _raw_output(raw_output: Any) -> Iterator[Tuple[str, Any]]:
    if raw_output:
        yield OUTPUT_VALUE, payload(raw_output, DSPyJSONEncoder)


def _output_value_and_mime_type(response: Any) -> Iterator[Tuple[str, Any]]:
    yield OUTPUT_VALUE, payload(response, DSPyJSONEncoder)
    yield OUTPUT_MIME_TYPE, JSON


def _llm_model_name(lm: "LM") -> Iterator[Tuple[str, Any]]:
    model_name = getattr(lm, "model", None) or getattr(lm, "model_name", None)
    if isinstance(model_name, str):
        yield GEN_AI_REQUEST_MODEL, model_name


def _llm_input_messages(arguments: Mapping[str, Any]) -> Iterator[Tuple[str, Any]]:
    if isinstance(prompt := arguments.get("prompt"), str):
        yield f"{GEN_AI_INPUT_MESSAGES}.0.{MESSAGE_ROLE}", "user"
        yield f"{GEN_AI_INPUT_MESSAGES}.0.{MESSAGE_CONTENT}", prompt
    elif isinstance(messages := arguments.get("messages"), list):
        for i, message in enumerate(messages):
            if not isinstance(message, dict):
                continue
            if (role := message.get("role", None)) is not None:
                yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_ROLE}", role
            if (content := message.get("content", None)) is not None:
                yield f"{GEN_AI_INPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}", content


def _llm_output_messages(response: Any) -> Iterator[Tuple[str, Any]]:
    if isinstance(response, Iterable):
        for i, message in enumerate(response):
            if isinstance(message, str):
                yield f"{GEN_AI_OUTPUT_MESSAGES}.{i}.{MESSAGE_ROLE}", "assistant"
                yield f"{GEN_AI_OUTPUT_MESSAGES}.{i}.{MESSAGE_CONTENT}", message


def _llm_invocation_parameters(
    lm: "LM", arguments: Mapping[str, Any]
) -> Iterator[Tuple[str, Any]]:
    lm_kwargs = _ if isinstance(_ := getattr(lm, "kwargs", {}), dict) else {}
    kwargs = _ if isinstance(_ := arguments.get("kwargs"), dict) else {}
    yield GEN_AI_REQUEST_PARAMETERS, payload(generation_parameters(lm_kwargs | kwargs), DSPyJSONEncoder)


def _bind_arguments(
    method: Callable[..., Any], *args: Any, **kwargs: Any
) -> Dict[str, Any]:
    method_signature = signature(method)
    bound_args = method_signature.bind(*args, **kwargs)
    bound_args.apply_defaults()
    return bound_args.arguments


def _get_embedding_input(inputs: list) -> Iterator[Tuple[str, Any]]:
    for index, embedding_text in enumerate(inputs):
        yield f"{EMBEDDING_EMBEDDINGS}.{index}.{EMBEDDING_TEXT}", embedding_text


def _get_embedding_output(response: list) -> Iterator[Tuple[str, Any]]:
    if getattr(response, "ndim", None) == 1:
        response = [response]
    output = []
    for index, embedding in enumerate(response):
        embedding_vector = embedding.tolist()
        yield f"{EMBEDDING_EMBEDDINGS}.{index}.{EMBEDDING_VECTOR}", embedding_vector
        output.append(embedding_vector)

    yield EMBEDDING_EMBEDDINGS, safe_json_dumps(output)
    yield OUTPUT_MIME_TYPE, JSON
    yield OUTPUT_VALUE, safe_json_dumps(safe_json_dumps(output))

    raw_output = {"embeddings": output}
    yield OUTPUT_VALUE, safe_json_dumps(raw_output)


def _embedder_model_name(embedder: Any) -> Iterator[Tuple[str, Any]]:
    if isinstance(model_name := getattr(embedder, "model", None), str):
        yield SpanAttributes.EMBEDDING_MODEL_NAME, model_name


JSON = FiMimeTypeValues.JSON.value
TEXT = FiMimeTypeValues.TEXT.value
LLM = FiSpanKindValues.LLM.value
EMBEDDING = FiSpanKindValues.EMBEDDING.value
GEN_AI_SPAN_KIND = SpanAttributes.GEN_AI_SPAN_KIND
RETRIEVER = FiSpanKindValues.RETRIEVER
CHAIN = FiSpanKindValues.CHAIN.value
INPUT_VALUE = SpanAttributes.INPUT_VALUE
INPUT_MIME_TYPE = SpanAttributes.INPUT_MIME_TYPE
OUTPUT_VALUE = SpanAttributes.OUTPUT_VALUE
OUTPUT_MIME_TYPE = SpanAttributes.OUTPUT_MIME_TYPE
GEN_AI_REQUEST_PARAMETERS = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
GEN_AI_INPUT_MESSAGES = SpanAttributes.GEN_AI_INPUT_MESSAGES
GEN_AI_OUTPUT_MESSAGES = SpanAttributes.GEN_AI_OUTPUT_MESSAGES
GEN_AI_REQUEST_MODEL = SpanAttributes.GEN_AI_REQUEST_MODEL
GEN_AI_PROMPTS = SpanAttributes.GEN_AI_PROMPTS
RETRIEVAL_DOCUMENTS = SpanAttributes.RETRIEVAL_DOCUMENTS
MESSAGE_CONTENT = MessageAttributes.MESSAGE_CONTENT
MESSAGE_ROLE = MessageAttributes.MESSAGE_ROLE
EMBEDDING_EMBEDDINGS = SpanAttributes.EMBEDDING_EMBEDDINGS
EMBEDDING_TEXT = EmbeddingAttributes.EMBEDDING_TEXT
EMBEDDING_VECTOR = EmbeddingAttributes.EMBEDDING_VECTOR
