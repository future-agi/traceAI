import logging
from importlib import import_module
from typing import Any, Collection

from fi_instrumentation import FITracer
from fi_instrumentation.instrumentation._protect_wrapper import GuardrailProtectWrapper
from fi_instrumentation.instrumentation.config import TraceConfig
from opentelemetry import trace as trace_api
from opentelemetry.instrumentation.instrumentor import (
    BaseInstrumentor,
)  # type: ignore[attr-defined]
from traceai_anthropic._native import _NativeTracing
from traceai_anthropic._wrappers import (
    _AsyncCompletionsWrapper,
    _AsyncMessagesWrapper,
    _CompletionsWrapper,
    _MessageStreamHelperWrapper,
    _MessagesCountTokensWrapper,
    _MessagesWrapper,
)
from traceai_anthropic.version import __version__
from wrapt import wrap_function_wrapper

logger = logging.getLogger(__name__)

_instruments = ("anthropic >= 0.30.0",)


def _attachment_manager(kwargs: Any) -> Any:
    """The shared manager passed as ``attachments`` (or auto's ``attachment_manager``), if it can admit.

    A missing, disabled or pre-attachments core leaves tracing exactly as before.
    """
    manager = kwargs.get("attachments")
    if manager is None:
        manager = kwargs.get("attachment_manager")
    if manager is None:
        return None
    try:
        from fi_instrumentation.attachments.media_capture import active
    except ImportError:
        return None
    return manager if active(manager) else None


class AnthropicInstrumentor(BaseInstrumentor):  # type: ignore[misc]
    """An instrumentor for the Anthropic framework."""

    __slots__ = (
        "_original_completions_create",
        "_original_async_completions_create",
        "_original_messages_create",
        "_original_messages_count_tokens",
        "_original_async_messages_create",
        "_original_beta_messages_create",
        "_original_beta_messages_count_tokens",
        "_original_async_beta_messages_create",
        "_original_protect",
        "_original_helpers",
        "_native_tracing",
        "_instruments",
        "_tracer",
    )

    def instrumentation_dependencies(self) -> Collection[str]:
        return _instruments

    def _instrument(self, **kwargs: Any) -> None:
        from anthropic.resources.messages import AsyncMessages, Messages

        try:
            # anthropic>=1.0 removed the legacy Completions API (`/v1/complete`)
            # entirely - see anthropic-sdk-python's MIGRATION.md, "Removed: the
            # legacy Text Completions API". Messages is unaffected, so degrade to
            # instrumenting only Messages instead of failing to instrument anything.
            from anthropic.resources.completions import AsyncCompletions, Completions
        except ImportError:
            AsyncCompletions = Completions = None
        try:
            from fi.evals import Protect
        except ImportError:
            logger.debug("Optional fi.evals.Protect is unavailable; Protect calls will not be traced.")
            Protect = None

        # When the SDK's own spans (anthropic>=1.14) would reach the same provider,
        # the instrumentor keeps its Messages spans and turns the SDK's off per call;
        # see _native.py.
        native_tracing = _NativeTracing(kwargs.get("tracer_provider"))
        native_tracing.install()
        self._native_tracing = native_tracing
        if not (tracer_provider := kwargs.get("tracer_provider")):
            tracer_provider = trace_api.get_tracer_provider()
        if not (config := kwargs.get("config")):
            config = TraceConfig()
        else:
            assert isinstance(config, TraceConfig)

        self._tracer = FITracer(
            trace_api.get_tracer(__name__, __version__, tracer_provider),
            config=config,
        )
        attachments = _attachment_manager(kwargs)

        if Completions is not None:
            self._original_completions_create = Completions.create
            wrap_function_wrapper(
                "anthropic.resources.completions",
                "Completions.create",
                _CompletionsWrapper(tracer=self._tracer, config=config),
            )
        else:
            self._original_completions_create = None

        if AsyncCompletions is not None:
            self._original_async_completions_create = AsyncCompletions.create
            wrap_function_wrapper(
                "anthropic.resources.completions",
                "AsyncCompletions.create",
                _AsyncCompletionsWrapper(tracer=self._tracer, config=config),
            )
        else:
            self._original_async_completions_create = None

        self._original_messages_create = Messages.create
        wrap_function_wrapper(
            "anthropic.resources.messages",
            "Messages.create",
            _MessagesWrapper(
                tracer=self._tracer,
                native_tracing=native_tracing,
                attachments=attachments,
                config=config,
            ),
        )

        self._original_async_messages_create = AsyncMessages.create
        wrap_function_wrapper(
            "anthropic.resources.messages",
            "AsyncMessages.create",
            _AsyncMessagesWrapper(
                tracer=self._tracer,
                native_tracing=native_tracing,
                attachments=attachments,
                config=config,
            ),
        )

        try:
            from anthropic.resources.beta.messages import (
                AsyncMessages as AsyncBetaMessages,
                Messages as BetaMessages,
            )
        except ImportError:
            BetaMessages = AsyncBetaMessages = None

        if BetaMessages is not None:
            self._original_beta_messages_create = BetaMessages.create
            wrap_function_wrapper(
                "anthropic.resources.beta.messages",
                "Messages.create",
                _MessagesWrapper(
                    tracer=self._tracer,
                    native_tracing=native_tracing,
                    attachments=attachments,
                    config=config,
                ),
            )
            if hasattr(BetaMessages, "count_tokens"):
                self._original_beta_messages_count_tokens = BetaMessages.count_tokens
                wrap_function_wrapper(
                    "anthropic.resources.beta.messages",
                    "Messages.count_tokens",
                    _MessagesCountTokensWrapper(tracer=self._tracer, native_tracing=native_tracing, config=config),
                )
            else:
                self._original_beta_messages_count_tokens = None
        else:
            self._original_beta_messages_create = None
            self._original_beta_messages_count_tokens = None

        if AsyncBetaMessages is not None:
            self._original_async_beta_messages_create = AsyncBetaMessages.create
            wrap_function_wrapper(
                "anthropic.resources.beta.messages",
                "AsyncMessages.create",
                _AsyncMessagesWrapper(
                    tracer=self._tracer,
                    native_tracing=native_tracing,
                    attachments=attachments,
                    config=config,
                ),
            )
        else:
            self._original_async_beta_messages_create = None

        self._original_messages_count_tokens = Messages.count_tokens
        wrap_function_wrapper(
            "anthropic.resources.messages",
            "Messages.count_tokens",
            _MessagesCountTokensWrapper(
                tracer=self._tracer, native_tracing=native_tracing, config=config
            ),
        )

        self._original_helpers = []
        for module_name in ("anthropic.resources.messages", "anthropic.resources.beta.messages"):
            try:
                module = import_module(module_name)
            except ImportError:
                continue
            for class_name, method, wrapper in (
                ("Messages", "stream", _MessageStreamHelperWrapper),
                ("AsyncMessages", "stream", _MessageStreamHelperWrapper),
                ("Messages", "parse", _MessagesWrapper),
                ("AsyncMessages", "parse", _AsyncMessagesWrapper),
            ):
                resource = getattr(module, class_name)
                original = vars(resource).get(method)
                if original is None:  # this SDK version does not have the helper
                    continue
                self._original_helpers.append((resource, method, original))
                wrap_function_wrapper(
                    module_name,
                    f"{class_name}.{method}",
                    wrapper(
                        tracer=self._tracer,
                        native_tracing=native_tracing,
                        attachments=attachments,
                        config=config,
                    ),
                )

        if Protect is not None:
            self._original_protect = Protect.protect
            wrap_function_wrapper(
                "fi.evals",
                "Protect.protect",
                GuardrailProtectWrapper(tracer=self._tracer),
            )
        else:
            self._original_protect = None

    def _uninstrument(self, **kwargs: Any) -> None:
        from anthropic.resources.messages import AsyncMessages, Messages

        try:
            from anthropic.resources.completions import AsyncCompletions, Completions
        except ImportError:
            AsyncCompletions = Completions = None
        try:
            from fi.evals import Protect
        except ImportError:
            logger.debug("Optional fi.evals.Protect is unavailable; Protect calls will not be traced.")
            Protect = None

        if Completions is not None and self._original_completions_create is not None:
            Completions.create = self._original_completions_create  # type: ignore[method-assign]
        if (
            AsyncCompletions is not None
            and self._original_async_completions_create is not None
        ):
            AsyncCompletions.create = self._original_async_completions_create  # type: ignore[method-assign]

        if self._original_messages_create is not None:
            Messages.create = self._original_messages_create  # type: ignore[method-assign]
        if self._original_messages_count_tokens is not None:
            Messages.count_tokens = self._original_messages_count_tokens  # type: ignore[method-assign]
        if self._original_async_messages_create is not None:
            AsyncMessages.create = self._original_async_messages_create  # type: ignore[method-assign]
        try:
            from anthropic.resources.beta.messages import (
                AsyncMessages as AsyncBetaMessages,
                Messages as BetaMessages,
            )
        except ImportError:
            BetaMessages = AsyncBetaMessages = None
        if BetaMessages is not None and getattr(self, "_original_beta_messages_create", None) is not None:
            BetaMessages.create = self._original_beta_messages_create  # type: ignore[method-assign]
        if BetaMessages is not None and getattr(self, "_original_beta_messages_count_tokens", None) is not None:
            BetaMessages.count_tokens = self._original_beta_messages_count_tokens  # type: ignore[method-assign]
        if AsyncBetaMessages is not None and getattr(self, "_original_async_beta_messages_create", None) is not None:
            AsyncBetaMessages.create = self._original_async_beta_messages_create  # type: ignore[method-assign]

        for resource, method, original in getattr(self, "_original_helpers", ()):
            setattr(resource, method, original)
        self._original_helpers = []

        if self._original_protect is not None:
            Protect.protect = self._original_protect

        native_tracing = getattr(self, "_native_tracing", None)
        if native_tracing is not None:
            native_tracing.uninstall()
            self._native_tracing = None


_ATTACHMENT_EXPORTS = (
    "capture_anthropic_attachments",
    "project_anthropic_media",
    "anthropic_attachment_capabilities",
)


def __getattr__(name: str) -> Any:
    # Lazy: these need a fi-instrumentation-otel release with attachments.
    if name in _ATTACHMENT_EXPORTS:
        from traceai_anthropic import _attachments

        return getattr(_attachments, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
