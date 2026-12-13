import logging
from typing import Any, Callable, Collection, Dict, List, Mapping, Optional, Tuple
from uuid import UUID, uuid4

import langchain_core
from fi_instrumentation import TraceConfig
from fi_instrumentation.instrumentation._protect_wrapper import GuardrailProtectWrapper
from langchain_core.callbacks import BaseCallbackManager
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables.config import var_child_runnable_config  # noqa F401
from opentelemetry import context as context_api
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor  # type: ignore
from opentelemetry.trace import Span
from traceai_langchain._tracer import FiTracer, _stream_attach_slot
from traceai_langchain.package import _instruments
from traceai_langchain.version import __version__
from wrapt import wrap_function_wrapper  # type: ignore

# LangGraph instrumentation exports
from traceai_langchain._langgraph import (
    LangGraphInstrumentor,
    LangGraphAttributes,
)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

__all__ = [
    "LangChainInstrumentor",
    "LangGraphInstrumentor",
    "LangGraphAttributes",
    "get_current_span",
    "get_ancestor_spans",
]

_MODULE = "langchain_core"


class LangChainInstrumentor(BaseInstrumentor):  # type: ignore
    """
    An instrumentor for LangChain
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

        try:
            from fi.evals import Protect
        except ImportError:
            logger.warning("Optional fi.evals.Protect is unavailable; Protect calls will not be traced.")
            Protect = None
        from fi_instrumentation.instrumentation._tracers import FITracer
        from traceai_langchain._tracer import FiTracer as LangChainFiTracer

        self.fi_tracer = FITracer(
            trace_api.get_tracer(__name__, __version__, tracer_provider),
            config=config,
        )
        self._tracer: Optional[LangChainFiTracer] = LangChainFiTracer(self.fi_tracer)
        self._original_callback_manager_init = BaseCallbackManager.__init__
        wrap_function_wrapper(
            module="langchain_core.callbacks",
            name="BaseCallbackManager.__init__",
            wrapper=_BaseCallbackManagerInit(self._tracer),
        )
        self._original_chat_generate_with_cache = BaseChatModel._generate_with_cache
        wrap_function_wrapper(
            module="langchain_core.language_models.chat_models",
            name="BaseChatModel._generate_with_cache",
            wrapper=_ChatModelGenerateWrapper(self._tracer),
        )
        self._original_chat_agenerate_with_cache = BaseChatModel._agenerate_with_cache
        wrap_function_wrapper(
            module="langchain_core.language_models.chat_models",
            name="BaseChatModel._agenerate_with_cache",
            wrapper=_ChatModelAsyncGenerateWrapper(self._tracer),
        )
        self._original_chat_stream = BaseChatModel.stream
        wrap_function_wrapper(
            module="langchain_core.language_models.chat_models",
            name="BaseChatModel.stream",
            wrapper=_ChatModelStreamWrapper(self._tracer),
        )
        self._original_chat_astream = BaseChatModel.astream
        wrap_function_wrapper(
            module="langchain_core.language_models.chat_models",
            name="BaseChatModel.astream",
            wrapper=_ChatModelAsyncStreamWrapper(self._tracer),
        )
        try:
            from langchain_core.language_models.llms import BaseLLM
        except ImportError:
            BaseLLM = None
        self._llm_class = BaseLLM
        if BaseLLM is not None and hasattr(BaseLLM, "_generate_helper"):
            self._original_llm_generate_helper = BaseLLM._generate_helper
            wrap_function_wrapper(
                module="langchain_core.language_models.llms",
                name="BaseLLM._generate_helper",
                wrapper=_LLMGenerateHelperWrapper(self._tracer),
            )
        else:
            self._original_llm_generate_helper = None
        if BaseLLM is not None and hasattr(BaseLLM, "_agenerate_helper"):
            self._original_llm_agenerate_helper = BaseLLM._agenerate_helper
            wrap_function_wrapper(
                module="langchain_core.language_models.llms",
                name="BaseLLM._agenerate_helper",
                wrapper=_LLMAsyncGenerateHelperWrapper(self._tracer),
            )
        else:
            self._original_llm_agenerate_helper = None
        self._protect_class = Protect
        if Protect is not None:
            self._original_protect = Protect.protect
            wrap_function_wrapper(
                module="fi.evals",
                name="Protect.protect",
                wrapper=GuardrailProtectWrapper(self._tracer),
            )
        else:
            self._original_protect = None

    def _uninstrument(self, **kwargs: Any) -> None:
        if getattr(self, "_original_callback_manager_init", None) is not None:
            langchain_core.callbacks.BaseCallbackManager.__init__ = self._original_callback_manager_init  # type: ignore
        self._original_callback_manager_init = None  # type: ignore
        if getattr(self, "_original_chat_generate_with_cache", None) is not None:
            BaseChatModel._generate_with_cache = self._original_chat_generate_with_cache  # type: ignore
        self._original_chat_generate_with_cache = None
        if getattr(self, "_original_chat_agenerate_with_cache", None) is not None:
            BaseChatModel._agenerate_with_cache = self._original_chat_agenerate_with_cache  # type: ignore
        self._original_chat_agenerate_with_cache = None
        if getattr(self, "_original_chat_stream", None) is not None:
            BaseChatModel.stream = self._original_chat_stream  # type: ignore
        self._original_chat_stream = None
        if getattr(self, "_original_chat_astream", None) is not None:
            BaseChatModel.astream = self._original_chat_astream  # type: ignore
        self._original_chat_astream = None
        llm_class = getattr(self, "_llm_class", None)
        if llm_class is not None:
            if getattr(self, "_original_llm_generate_helper", None) is not None:
                llm_class._generate_helper = self._original_llm_generate_helper  # type: ignore
            if getattr(self, "_original_llm_agenerate_helper", None) is not None:
                llm_class._agenerate_helper = self._original_llm_agenerate_helper  # type: ignore
        self._original_llm_generate_helper = None
        self._original_llm_agenerate_helper = None
        self._llm_class = None
        if getattr(self, "_protect_class", None) is not None:
            self._protect_class.protect = self._original_protect
        self._original_protect = None
        self._protect_class = None
        self._tracer = None
        self.fi_tracer = None

    def get_span(self, run_id: UUID) -> Optional[Span]:
        tracer = getattr(self, "_tracer", None)
        return tracer.get_span(run_id) if tracer else None

    def get_ancestors(self, run_id: UUID) -> List[Span]:
        ancestors: List[Span] = []
        tracer = self._tracer
        assert tracer

        run = tracer.run_map.get(str(run_id))
        if not run:
            return ancestors

        ancestor_run_id = run.parent_run_id  # start with the first ancestor

        while ancestor_run_id:
            span = self.get_span(ancestor_run_id)
            if span:
                ancestors.append(span)

            run = tracer.run_map.get(str(ancestor_run_id))
            if not run:
                break
            ancestor_run_id = run.parent_run_id
        return ancestors


class _BaseCallbackManagerInit:
    __slots__ = ("_tracer",)

    def __init__(self, tracer: "FiTracer"):
        self._tracer = tracer

    def __call__(
        self,
        wrapped: Callable[..., None],
        instance: "BaseCallbackManager",
        args: Any,
        kwargs: Any,
    ) -> None:
        wrapped(*args, **kwargs)
        for handler in instance.inheritable_handlers:
            # Handlers may be copied when new managers are created, so we
            # don't want to keep adding. E.g. see the following location.
            # https://github.com/langchain-ai/langchain/blob/5c2538b9f7fb64afed2a918b621d9d8681c7ae32/libs/core/langchain_core/callbacks/manager.py#L1876  # noqa: E501
            if isinstance(handler, type(self._tracer)):
                break
        else:
            instance.add_handler(self._tracer, True)


def _coerce_run_id(raw_id: Any) -> Optional[UUID]:
    if isinstance(raw_id, UUID):
        return raw_id
    if isinstance(raw_id, str):
        try:
            return UUID(raw_id)
        except ValueError:
            return None
    return None


def _extract_run_id_from_manager(args: Any, kwargs: Any) -> Optional[UUID]:
    run_manager = kwargs.get("run_manager")
    if run_manager is None and len(args) >= 3:
        run_manager = args[2]
    return _coerce_run_id(getattr(run_manager, "run_id", None))


def _extract_run_id_from_managers(args: Any, kwargs: Any) -> Optional[UUID]:
    run_managers = kwargs.get("run_managers")
    if run_managers is None and len(args) >= 3:
        run_managers = args[2]
    if isinstance(run_managers, list) and len(run_managers) == 1:
        return _coerce_run_id(getattr(run_managers[0], "run_id", None))
    return None


def _inject_stream_run_id(
    args: Tuple[Any, ...], kwargs: Dict[str, Any]
) -> Tuple[UUID, Tuple[Any, ...], Dict[str, Any]]:
    """Copy the call's config dict with a UUID run_id without mutating caller state."""
    if len(args) >= 2:
        cfg = dict(args[1]) if isinstance(args[1], Mapping) else {}
        run_id = _coerce_run_id(cfg.get("run_id")) or uuid4()
        cfg["run_id"] = run_id
        new_args = (*args[:1], cfg, *args[2:])
        return run_id, new_args, kwargs
    new_kwargs = dict(kwargs)
    raw_cfg = new_kwargs.get("config")
    cfg = dict(raw_cfg) if isinstance(raw_cfg, Mapping) else {}
    run_id = _coerce_run_id(cfg.get("run_id")) or uuid4()
    cfg["run_id"] = run_id
    new_kwargs["config"] = cfg
    return run_id, args, new_kwargs


class _ChatModelGenerateWrapper:
    """Make the active LLM span current while BaseChatModel._generate_with_cache runs."""

    __slots__ = ("_tracer",)

    def __init__(self, tracer: "FiTracer") -> None:
        self._tracer = tracer

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Any,
        kwargs: Any,
    ) -> Any:
        run_id = _extract_run_id_from_manager(args, kwargs)
        span = self._tracer.get_span(run_id) if run_id is not None else None
        if span is None:
            return wrapped(*args, **kwargs)
        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ):
            return wrapped(*args, **kwargs)


class _ChatModelAsyncGenerateWrapper:
    """Make the active LLM span current while BaseChatModel._agenerate_with_cache runs."""

    __slots__ = ("_tracer",)

    def __init__(self, tracer: "FiTracer") -> None:
        self._tracer = tracer

    async def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Any,
        kwargs: Any,
    ) -> Any:
        run_id = _extract_run_id_from_manager(args, kwargs)
        span = self._tracer.get_span(run_id) if run_id is not None else None
        if span is None:
            return await wrapped(*args, **kwargs)
        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ):
            return await wrapped(*args, **kwargs)


class _LLMGenerateHelperWrapper:
    """Make the active LLM span current while BaseLLM._generate_helper runs."""

    __slots__ = ("_tracer",)

    def __init__(self, tracer: "FiTracer") -> None:
        self._tracer = tracer

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Any,
        kwargs: Any,
    ) -> Any:
        run_id = _extract_run_id_from_managers(args, kwargs)
        span = self._tracer.get_span(run_id) if run_id is not None else None
        if span is None:
            return wrapped(*args, **kwargs)
        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ):
            return wrapped(*args, **kwargs)


class _LLMAsyncGenerateHelperWrapper:
    """Make the active LLM span current while BaseLLM._agenerate_helper runs."""

    __slots__ = ("_tracer",)

    def __init__(self, tracer: "FiTracer") -> None:
        self._tracer = tracer

    async def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Any,
        kwargs: Any,
    ) -> Any:
        run_id = _extract_run_id_from_managers(args, kwargs)
        span = self._tracer.get_span(run_id) if run_id is not None else None
        if span is None:
            return await wrapped(*args, **kwargs)
        with trace_api.use_span(
            span,
            end_on_exit=False,
            record_exception=False,
            set_status_on_exception=False,
        ):
            return await wrapped(*args, **kwargs)


class _ChatModelStreamWrapper:
    """Attach the LLM span around each sync stream step without leaking across yields."""

    __slots__ = ("_tracer",)

    def __init__(self, tracer: "FiTracer") -> None:
        self._tracer = tracer

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Any,
        kwargs: Any,
    ) -> Any:
        run_id, new_args, new_kwargs = _inject_stream_run_id(args, kwargs)
        gen = wrapped(*new_args, **new_kwargs)
        tracer = self._tracer

        def _iter():
            try:
                while True:
                    slot: List[Any] = [run_id, None]
                    slot_token = _stream_attach_slot.set(slot)
                    step_token = None
                    try:
                        span = tracer.get_span(run_id)
                        if span is not None:
                            step_token = context_api.attach(
                                trace_api.set_span_in_context(span)
                            )
                        chunk = next(gen)
                    finally:
                        if slot[1] is not None:
                            context_api.detach(slot[1])
                        if step_token is not None:
                            context_api.detach(step_token)
                        _stream_attach_slot.reset(slot_token)
                    yield chunk
            except StopIteration:
                return
            finally:
                close = getattr(gen, "close", None)
                if callable(close):
                    close()

        return _iter()


class _ChatModelAsyncStreamWrapper:
    """Attach the LLM span around each async stream step without leaking across yields."""

    __slots__ = ("_tracer",)

    def __init__(self, tracer: "FiTracer") -> None:
        self._tracer = tracer

    def __call__(
        self,
        wrapped: Callable[..., Any],
        instance: Any,
        args: Any,
        kwargs: Any,
    ) -> Any:
        run_id, new_args, new_kwargs = _inject_stream_run_id(args, kwargs)
        gen = wrapped(*new_args, **new_kwargs)
        tracer = self._tracer

        async def _aiter():
            try:
                while True:
                    slot: List[Any] = [run_id, None]
                    slot_token = _stream_attach_slot.set(slot)
                    step_token = None
                    try:
                        span = tracer.get_span(run_id)
                        if span is not None:
                            step_token = context_api.attach(
                                trace_api.set_span_in_context(span)
                            )
                        chunk = await gen.__anext__()
                    finally:
                        if slot[1] is not None:
                            context_api.detach(slot[1])
                        if step_token is not None:
                            context_api.detach(step_token)
                        _stream_attach_slot.reset(slot_token)
                    yield chunk
            except StopAsyncIteration:
                return
            finally:
                aclose = getattr(gen, "aclose", None)
                if callable(aclose):
                    await aclose()

        return _aiter()


def get_current_span() -> Optional[Span]:
    import langchain_core

    run_id: Optional[UUID] = None
    config = langchain_core.runnables.config.var_child_runnable_config.get()
    if not isinstance(config, dict):
        return None
    for v in config.values():
        if not isinstance(v, langchain_core.callbacks.BaseCallbackManager):
            continue
        if run_id := v.parent_run_id:
            break
    if not run_id:
        return None
    return LangChainInstrumentor().get_span(run_id)


def get_ancestor_spans() -> List[Span]:
    """
    Retrieve the ancestor spans for the current LangChain run.

    This function traverses the LangChain run tree from the current run's parent up to the root,
    collecting the spans associated with each ancestor run. The list is ordered from the immediate
    parent of the current run to the root of the run tree.
    """
    import langchain_core

    run_id: Optional[UUID] = None
    config = langchain_core.runnables.config.var_child_runnable_config.get()
    if not isinstance(config, dict):
        return None
    for v in config.values():
        if not isinstance(v, langchain_core.callbacks.BaseCallbackManager):
            continue
        if run_id := v.parent_run_id:
            break
    if not run_id:
        return []
    return LangChainInstrumentor().get_ancestors(run_id)
