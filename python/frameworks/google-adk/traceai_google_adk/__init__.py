"""Google ADK's native OpenTelemetry spans, enriched for Future AGI."""

import logging
import os
import sys
import threading
from types import ModuleType
from typing import Any, Collection

from opentelemetry import trace
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor  # type: ignore[attr-defined]

from fi_instrumentation import TraceConfig
from traceai_google_adk._native import (
    _ADK_CAPTURE_CONTENT_ENV,
    _CAPTURE_CONTENT_ENV,
    NativeTracer,
    _adk_schema_is_semconv_aligned,
    _is_unknown_content_value,
    _value_for_events_only,
    wrap_maybe_log_completion_details,
    wrap_trace_tool_call,
)
from traceai_google_adk.version import __version__

logger = logging.getLogger(__name__)


def _bindings(target: Any) -> list[tuple[ModuleType, str]]:
    """Find already-imported aliases of an ADK telemetry object, by identity.

    New ADK modules import the adapted tracer and telemetry helpers from
    telemetry; no import hook or version-dependent list of execution internals
    is needed.
    """
    return [
        (module, key)
        for name, module in tuple(sys.modules.items())
        if name.startswith("google.adk.") and isinstance(module, ModuleType)
        for key, value in tuple(vars(module).items())
        if value is target
    ]


def _records_content(config: TraceConfig, provider: Any) -> bool:
    """Whether the settings here and those given to register() let content through."""
    given = getattr(provider, "trace_config", None)
    return not any(
        getattr(settings, "hide_inputs", False)
        and getattr(settings, "hide_outputs", False)
        for settings in (config, given)
    )


def _enabled_by_agent() -> bool:
    """Whether init(), auto_instrument() or fi-instrument is making this call."""
    manager = sys.modules.get("fi_instrumentation.auto._manager")
    state = getattr(manager, "_state", None)
    return "google_adk" in getattr(state, "enabling", ())


def _config_is_chosen(kwargs: dict[str, Any], provider: Any) -> bool:
    """Whether the application or futureagi.toml says what the config hides. init()
    and fi-instrument always pass a config, also one with the defaults only."""
    if not _enabled_by_agent():
        if kwargs.get("config") is not None:
            return True
        # The provider of init() sends with the settings that init() has.
        manager = sys.modules.get("fi_instrumentation.auto._manager")
        if getattr(getattr(manager, "_state", None), "provider", None) is not provider:
            return False
    settings = sys.modules["fi_instrumentation.auto._manager"]._state.settings
    return any(name.startswith("hide_") for name in getattr(settings, "sources", ()))


def _content_is_configured(provider: Any) -> bool:
    """Whether a setting of FI, ADK or OpenTelemetry says what to record."""
    if any(name.startswith("FI_HIDE_") for name in os.environ):
        return True
    if _CAPTURE_CONTENT_ENV in os.environ or _ADK_CAPTURE_CONTENT_ENV in os.environ:
        return True
    settings = getattr(provider, "trace_config", None)
    return bool(
        getattr(settings, "hide_inputs", False)
        or getattr(settings, "hide_outputs", False)
    )


class GoogleADKInstrumentor(BaseInstrumentor):
    """Route native ADK spans to an OTel provider with FI mapping and privacy.

    Configure once at application startup, before running agents. This does not
    wrap Runner, agents, model calls, or tools, mutate process environment
    variables, or configure logs/metrics. Do not combine with another ADK
    instrumentor. Omitted config uses TraceConfig(), which captures content by
    default and respects FI_HIDE_* environment variables; pass an explicit
    TraceConfig to override.
    """

    def instrumentation_dependencies(self) -> Collection[str]:
        return ("google-adk >= 1.2.1",)

    _importing_adk = 0  # the calls that import ADK now
    _importing_lock = threading.Lock()

    def _instrument(self, **kwargs: Any) -> None:
        # Under init() and fi-instrument, the first import of ADK makes a call of
        # its own, inside this one. The settings of this one hold in the end.
        with self._importing_lock:
            nested = self._importing_adk > 0
            self._importing_adk += 1
        try:
            from google.adk import telemetry
            from google.adk.agents import BaseAgent, base_agent
            from google.adk.runners import Runner
        finally:
            with self._importing_lock:
                self._importing_adk -= 1

        if any(
            hasattr(method, "__wrapped__")
            for method in (Runner.run_async, BaseAgent.run_async)
        ):
            raise RuntimeError(
                "Remove other Google ADK instrumentors before enabling traceAI"
            )
        config = kwargs.get("config")
        if config is None:
            config = TraceConfig()
        if not isinstance(config, TraceConfig):
            raise TypeError("config must be a TraceConfig")
        sources = [telemetry.tracer]
        # Older ADK creates a separate agent tracer instead of importing the
        # shared telemetry tracer. Preserve each original object independently.
        agent_tracer = vars(base_agent).get("tracer")
        if agent_tracer is not None and all(agent_tracer is not t for t in sources):
            sources.append(agent_tracer)
        provider = kwargs.get("tracer_provider") or trace.get_tracer_provider()
        # init() and fi-instrument write no warning of their own at a healthy start.
        level = logging.INFO if _enabled_by_agent() else logging.WARNING
        value = _value_for_events_only()
        if nested:
            pass  # the outer call logs the line
        elif value is not None and _records_content(config, provider):
            logger.log(
                level,
                "%s=%s covers the log events of Google ADK only, so the spans have no "
                "prompts, answers or tool data. SPAN_AND_EVENT, or no value, records "
                "them on the spans.",
                _CAPTURE_CONTENT_ENV,
                value,
            )
        elif _is_unknown_content_value() and _records_content(config, provider):
            logger.log(
                level,
                "The value of %s is not known. It is read as NO_CONTENT, so the spans "
                "have no prompts, answers or tool data.",
                _CAPTURE_CONTENT_ENV,
            )
        elif not (
            _config_is_chosen(kwargs, provider) or _content_is_configured(provider)
        ):
            # ADK's current schema has the content only through this package, so
            # init() and fi-instrument say it too: it is new there.
            if _adk_schema_is_semconv_aligned():
                level = logging.WARNING
            logger.log(
                level,
                "Google ADK prompts, answers and tool data are recorded unless your "
                "settings hide them. FI_HIDE_INPUTS=true and FI_HIDE_OUTPUTS=true "
                "switch it off.",
            )
        plans: list[tuple[Any, Any, list[tuple[ModuleType, str]]]] = []
        for original in sources:
            if not isinstance(original, trace.Tracer):
                raise RuntimeError(
                    "Google ADK does not expose its native OpenTelemetry tracer"
                )
            adapter = NativeTracer(
                provider.get_tracer(__name__, __version__),
                config,
                opt_outs_hide_errors=kwargs.get("config") is None,
            )
            bindings = _bindings(original)
            if not bindings:
                raise RuntimeError("Google ADK native tracer bindings were not found")
            plans.append((original, adapter, bindings))

        tracing_module = sys.modules.get("google.adk.telemetry.tracing")
        if isinstance(tracing_module, ModuleType):
            original_trace_tool_call = getattr(tracing_module, "trace_tool_call", None)
            if callable(original_trace_tool_call):
                tool_bindings = _bindings(original_trace_tool_call)
                if tool_bindings:
                    plans.append(
                        (
                            original_trace_tool_call,
                            wrap_trace_tool_call(
                                original_trace_tool_call, tracing_module
                            ),
                            tool_bindings,
                        )
                    )
            experimental_module = sys.modules.get(
                "google.adk.telemetry._experimental_semconv"
            )
            details_owner = (
                experimental_module
                if isinstance(experimental_module, ModuleType)
                else tracing_module
            )
            original_completion_logger = getattr(
                details_owner, "maybe_log_completion_details", None
            )
            if callable(original_completion_logger):
                completion_bindings = _bindings(original_completion_logger)
                if completion_bindings:
                    plans.append(
                        (
                            original_completion_logger,
                            wrap_maybe_log_completion_details(
                                original_completion_logger, details_owner
                            ),
                            completion_bindings,
                        )
                    )

        changed: list[tuple[ModuleType, str, Any, Any]] = []
        try:
            for original, replacement, bindings in plans:
                for module, name in bindings:
                    changed.append((module, name, original, replacement))
                    setattr(module, name, replacement)
        except BaseException:
            for module, name, original, replacement in reversed(changed):
                if vars(module).get(name) is replacement:
                    setattr(module, name, original)
            raise
        self._tracers = [(original, replacement) for original, replacement, _ in plans]

    def _uninstrument(self, **kwargs: Any) -> None:
        # Include aliases imported after setup. Leave another owner's later
        # replacement alone, and never shut down the caller's provider.
        for original, replacement in self._tracers:
            for module, name in _bindings(replacement):
                setattr(module, name, original)
