"""Turns on every installed traceAI integration and reports what each one did."""

import ast
import atexit
import importlib
import importlib.machinery
import logging
import os
import re
import sys
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace
from functools import wraps
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

import wrapt
from opentelemetry import context as context_api
from opentelemetry import trace as trace_api
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider
from opentelemetry.sdk.trace.sampling import (
    Decision, ParentBased, Sampler, SamplingResult, TraceIdRatioBased, _get_from_env_or_default,
)
from opentelemetry.trace import Link, Status

from fi_instrumentation.instrumentation import pii_redaction
from fi_instrumentation.instrumentation.config import (
    as_trace_config, error_details_are_hidden, error_texts_are_hidden, given_settings, keys_are_replaced, stricter,
    without_key_step,
)
from fi_instrumentation.auto import _privacy, _registry
from fi_instrumentation.auto._config import AutoConfig, ConfigError, file_trace_config, resolve, settings_left_out
from fi_instrumentation.auto._registry import INSTRUMENTOR, MANUAL, PLUGIN, SERVICE, SETUP, Integration
from fi_instrumentation.instrumentation._export_settings import ContentSettings, carry_settings, lacks, settings_of
from fi_instrumentation.instrumentation._id_marker import redact_secrets_in_identifier

logger = logging.getLogger("fi_instrumentation.auto")

INSTRUMENTED = "instrumented"
PENDING = "pending"
NOT_INSTALLED = "not_installed"
MISSING_INSTRUMENTOR = "missing_instrumentor"
DISABLED = "disabled"
STATUS_MANUAL = "manual"
FAILED = "failed"


@dataclass
class IntegrationStatus:
    name: str
    status: str
    category: str
    package: str
    detail: str = ""

    def as_dict(self) -> Dict[str, str]:
        return {"name": self.name, "status": self.status, "category": self.category,
                "package": self.package, "detail": self.detail}


class _State:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.init_lock = threading.RLock()
        self.provider: Any = None
        self.trace_config: Any = None
        self.settings: Optional[AutoConfig] = None
        self.statuses: Dict[str, IntegrationStatus] = {}
        self.hooked: set = set()
        self.enabling: set = set()
        self.owned_provider = False
        self.overlays: Dict[Any, Any] = {}
        self.cleanups: Dict[str, Any] = {}
        self.initialized = False
        self.stopped = False
        # Set (to the report detail) when web servers must stay off: their request spans would
        # reach a Future AGI export the agent cannot filter.
        self.web_off = ""
        # The privacy settings that code gave to the agent; ``trace_config`` has those of the environment too.
        self.given: Any = None
        # The warnings about privacy settings that were given and do not hold; each is written once.
        self.reported: set = set()


_state = _State()


def module_available(dotted: str) -> bool:
    """True when ``dotted`` can be imported, without importing it or its parents."""
    if dotted in sys.modules:
        return True
    parts = dotted.split(".")
    try:
        spec = importlib.machinery.PathFinder.find_spec(parts[0])
    except (ImportError, ValueError):
        return False
    for part in parts[1:]:
        if spec is None or not spec.submodule_search_locations:
            return False
        try:
            spec = importlib.machinery.PathFinder.find_spec(part, list(spec.submodule_search_locations))
        except (ImportError, ValueError):
            return False
    return spec is not None


def _declared_in_source(module: str, name: str, owner: Optional[str] = None) -> bool:
    """True when ``name`` is assigned the literal True at the top level of ``module``, or of its class ``owner``.

    The package is never imported or executed: a loaded module is asked directly, an unloaded one is located
    on the path and its source parsed. Only a real assignment statement counts (text in a docstring, a comment
    or a function body does not). A package without readable source declares nothing.
    """
    loaded = sys.modules.get(module)
    if loaded is not None:
        holder = getattr(loaded, owner, None) if owner else loaded
        return getattr(holder, name, None) is True
    try:
        spec = importlib.machinery.PathFinder.find_spec(module)
        origin = getattr(spec, "origin", None)
        if not origin or not origin.endswith(".py"):
            return False
        with open(origin, "rb") as handle:
            tree = ast.parse(handle.read())
    except Exception:  # best-effort read: any failure means the marker is not declared
        return False
    body: List[Any] = tree.body
    if owner:
        classes = [node for node in body if isinstance(node, ast.ClassDef) and node.name == owner]
        body = classes[0].body if classes else []
    for node in body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        value = getattr(node, "value", None)
        if (isinstance(value, ast.Constant) and value.value is True
                and any(isinstance(target, ast.Name) and target.id == name for target in targets)):
            return True
    return False


def provider_defers_to_shared_openai(integration: Integration) -> bool:
    """Whether the installed provider package, and the installed traceai-openai it defers to, support deferral.

    The core turns an OpenAI-compatible provider on by default only then; with any other version mix the
    provider keeps its previous (off) state, so a call is never traced twice. Without traceai-openai there is
    no shared instrumentor to defer to and so nothing to double-trace: the provider's marker is enough.
    """
    if not _declared_in_source(integration.module, "DEFERS_TO_SHARED_OPENAI"):
        return False
    if not module_available("traceai_openai"):
        return True
    return all(_declared_in_source("traceai_openai", capability, "OpenAIInstrumentor")
               for capability in integration.needs_openai)


def _effective_default(integration: Integration) -> Tuple[bool, str]:
    """The default-on state and report note of an integration for the versions installed here."""
    if integration.shared_openai and integration.default and not provider_defers_to_shared_openai(integration):
        return False, integration.skew_note
    return integration.default, integration.note


def _enable(integration: Integration, provider: Any, config: Any) -> Tuple[IntegrationStatus, Any]:
    """Install against a configuration snapshot; retain cleanup only for our own patches."""
    base = IntegrationStatus(integration.name, INSTRUMENTED, integration.category, integration.package)
    cleanup = None
    try:
        module = importlib.import_module(integration.module)
        if integration.kind == INSTRUMENTOR:
            instrumentor = getattr(module, integration.entry)()
            if getattr(instrumentor, "is_instrumented_by_opentelemetry", False):
                base.detail = "already instrumented"
                return base, None
            kwargs: Dict[str, Any] = {"tracer_provider": provider}
            if integration.module.startswith("traceai_"):
                kwargs["config"] = config
            instrumentor.instrument(**kwargs)
            if not getattr(instrumentor, "is_instrumented_by_opentelemetry", True):
                base.status = FAILED
                base.detail = _dependency_conflict(instrumentor) or "instrument() did not complete"
            else:
                cleanup = instrumentor.uninstrument
                if "config" in kwargs:
                    _watch_settings(instrumentor)
        else:
            base.detail, cleanup = _setup_integration(integration, module, provider, config)
    except Exception as error:
        base.status = FAILED
        base.detail = f"{type(error).__name__}: {error}"
        logger.warning("traceAI: could not enable %s: %s", integration.name, error)
    return base, cleanup


def _watch_settings(instrumentor: Any) -> None:
    """An ``instrument(config=...)`` of the application does nothing after the agent's own; say so when it hides more.

    An instrumentor class has one instance for the whole process, so the application calls the method set here.
    """
    original = instrumentor.instrument

    @wraps(original)
    def instrument(*args: Any, **kwargs: Any) -> Any:
        config = kwargs.get("config")
        if config is not None and getattr(instrumentor, "is_instrumented_by_opentelemetry", False):
            try:
                lost = lacks(_state.trace_config, as_trace_config(config))
            except ValueError:
                lost = True
            if lost:
                _report("traceAI: the privacy settings given to %s().instrument() are not used, because tracing had "
                        "started and this integration was on; give them to init(trace_config=...)",
                        type(instrumentor).__name__)
        return original(*args, **kwargs)

    try:
        instrumentor.instrument = instrument
    except AttributeError:
        logger.debug("traceAI: could not watch the settings of %s", type(instrumentor).__name__)


def _exporter_slots(processors: Any) -> List[Tuple[Any, str, Any]]:
    slots = []
    for processor in processors:
        processor = getattr(processor, "_delegate", processor)
        batch = getattr(processor, "_batch_processor", None)
        if batch is not None and hasattr(batch, "_exporter"):
            slots.append((batch, "_exporter", batch._exporter))
        elif hasattr(processor, "span_exporter"):
            slots.append((processor, "span_exporter", processor.span_exporter))
    return slots


class _SetupLock:
    """Reentrant setup view of the SDK lock, shared with app processor additions."""

    def __init__(self, lock: Any) -> None:
        self.lock = lock or threading.RLock()
        self.owner: Any = None
        self.depth = 0

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        owner = threading.get_ident()
        if self.owner != owner and not self.lock.acquire(*args, **kwargs):
            return False
        self.owner, self.depth = owner, self.depth + 1
        return True

    def release(self) -> None:
        if self.owner != threading.get_ident():
            raise RuntimeError("cannot release unowned setup lock")
        self.depth -= 1
        if not self.depth:
            self.owner = None
            self.lock.release()

    def __enter__(self) -> Any:
        self.acquire()
        return self

    def __exit__(self, *args: Any) -> None:
        self.release()


class _SetupChain:
    """Observe explicit setup writes, never infer ownership from global snapshots."""

    def __init__(self, active: Any, added: list) -> None:
        self.active, self.added = active, added
        self.observed = tuple(active._span_processors)
        self._lock = _SetupLock(getattr(active, "_lock", None))

    def __getattr__(self, key: str) -> Any:
        return getattr(self.active, key)

    @property
    def _span_processors(self) -> tuple:
        self.observed = tuple(self.active._span_processors)
        return self.observed

    @_span_processors.setter
    def _span_processors(self, value: tuple) -> None:
        with self._lock:
            before = tuple(self.active._span_processors)
            self.added.extend(p for p in value if not any(p is old for old in before))
            # Legacy adapters prepend using a previously-read tuple without the SDK
            # lock. Preserve concurrent additions they could not have observed.
            unseen = tuple(p for p in before if not any(p is old for old in self.observed)
                           and not any(p is new for new in value))
            self.active._span_processors = tuple(value) + unseen


class _SetupProvider(wrapt.ObjectProxy):
    """The provider as a setup adapter sees it: processor additions are recorded for cleanup."""

    def __init__(self, provider: Any, chain: Any) -> None:
        super().__init__(provider)
        self._self_chain = chain

    @property
    def _active_span_processor(self) -> Any:
        return self._self_chain


def _setup_integration(integration: Integration, module: Any, provider: Any, config: Any) -> Tuple[str, Any]:
    """Retain setup handles and undo only processor/exporter changes this setup made."""
    active = getattr(provider, "_active_span_processor", None)
    before = tuple(getattr(active, "_span_processors", ()))
    slots = _exporter_slots(before)
    added: list = []
    owner = threading.get_ident()
    observing = True
    original_add = getattr(active, "add_span_processor", None)
    original_slot = vars(active).get("add_span_processor") if active is not None else None

    def add(processor: Any) -> Any:
        result = original_add(processor)
        if observing and threading.get_ident() == owner:
            added.append(processor)
        return result

    # This also observes legacy adapters that get the actual provider globally.
    # Other threads still call the original method, without becoming ours.
    if original_add is not None:
        active.add_span_processor = add
    failure = None
    result = ""
    try:
        setup_provider = _SetupProvider(provider, _SetupChain(active, added)) if active is not None else provider
        result = _registry.SETUPS[integration.entry](module, setup_provider, config)
    except Exception as error:
        failure = error
    finally:
        observing = False
        if original_add is not None and vars(active).get("add_span_processor") is add:
            if original_slot is None:
                del active.add_span_processor
            else:
                active.add_span_processor = original_slot
    # Legacy mapping adapters may replace an exporter; put the original back on cleanup.
    replacements = [(slot_owner, key, old, getattr(slot_owner, key)) for slot_owner, key, old in slots
                    if getattr(slot_owner, key) is not old]
    callback = getattr(result, "cleanup", None)

    def cleanup() -> None:
        if callback is not None:
            callback()
        # Upstream has no public remove_span_processor. Preserve app processors
        # installed later and never invoke arbitrary shutdown code under its lock.
        def detach(blocking: bool = False) -> bool:
            lock = getattr(active, "_lock", None)
            if lock is not None and not lock.acquire(blocking=blocking):
                return False
            try:
                current = tuple(getattr(active, "_span_processors", ()))
                removed = [p for p in current if any(p is ours for ours in added)]
                if removed:
                    active._span_processors = tuple(p for p in current if not any(p is r for r in removed))
            finally:
                if lock is not None:
                    lock.release()
            for processor in removed:
                _bounded_call(processor.shutdown, 1, threading.Lock())
            return True

        if added and not detach():
            _bounded_call(lambda: detach(blocking=True), 1, threading.Lock())
        for slot_owner, key, old, replacement in replacements:
            if getattr(slot_owner, key) is replacement:
                setattr(slot_owner, key, old)
                _bounded_call(replacement.shutdown, 1, threading.Lock())

    if failure is not None:
        cleanup()
        raise failure
    return str(result), cleanup


def _dependency_conflict(instrumentor: Any) -> Optional[str]:
    try:
        from opentelemetry.instrumentation.dependencies import get_dependency_conflicts

        conflict = get_dependency_conflicts(instrumentor.instrumentation_dependencies())
        return f"unsupported library version: {conflict}" if conflict else None
    except Exception:
        return None


def _cleanup(callback: Any, name: str) -> None:
    if callback is not None:
        try:
            callback()
        except Exception:
            logger.debug("traceAI: could not disable %s", name, exc_info=True)


def _run_cleanups(cleanups: Dict[str, Any]) -> None:
    """Undo integrations in the reverse of the order they were installed.

    Providers that wrap the same method each restore the callable they captured, so only the most recent
    wrapper can safely be removed first.
    """
    for name, callback in reversed(list(cleanups.items())):
        _cleanup(callback, name)


def _on_import(integration: Integration) -> None:
    """A hooked library was imported. Plan an integration again if it was not ready at startup."""
    state = _state
    with state.lock:
        current = state.statuses.get(integration.name)
        if (not state.stopped and current is not None and state.settings is not None
                and current.status in (NOT_INSTALLED, MISSING_INSTRUMENTOR)):
            # Its library, or its traceAI package, became importable after startup.
            status, action, _ = _plan(integration, state.settings, lazy=False)
            state.statuses[integration.name] = status
            if action != "now":
                return
    _reconcile(integration)


def _reconcile(integration: Integration) -> None:
    """Install each selected integration once; later calls are strictly additive."""
    state = _state
    with state.lock:
        current = state.statuses.get(integration.name)
        if (state.stopped or current is None or current.status != PENDING
                or integration.name in state.enabling):
            return
        state.enabling.add(integration.name)
        provider, config = state.provider, state.trace_config
    try:
        result, cleanup = _enable(integration, provider, config)
        with state.lock:
            stopped = state.stopped
            if stopped:
                result.status, result.detail = DISABLED, "agent shut down"
            elif cleanup is not None:
                state.cleanups[integration.name] = cleanup
            if result.status == INSTRUMENTED:
                # The Future AGI route carries the spans of integrations that are on, whether the
                # agent or the application turned them on; request roots still need an AI span.
                for overlay in state.overlays.values():
                    overlay.admit(integration)
            state.statuses[integration.name] = result
        # Shutdown either owns the published callback or the installer owns it, never both.
        if stopped:
            _cleanup(cleanup, integration.name)
    finally:
        with state.lock:
            state.enabling.discard(integration.name)


def _plan(integration: Integration, settings: AutoConfig, lazy: bool) -> Tuple[IntegrationStatus, Optional[str], List[str]]:
    """Decide what to do with an integration without doing it.

    Returns the status to report, the action (``"now"``, ``"hook"`` or None) and the
    import targets to act on.
    """
    status = IntegrationStatus(integration.name, NOT_INSTALLED, integration.category, integration.package)
    installed = [t for t in integration.targets if module_available(t)]
    default, note = _effective_default(integration)
    web_off = _state.web_off if integration.category == "web" else ""
    # A library or traceAI package that is not importable yet can still arrive (a later-sorting
    # .pth file, a sys.path change): wait for the library's first import and plan it again then.
    later = (not web_off and integration.kind in (INSTRUMENTOR, SETUP)
             and settings.is_selected(integration.name, default))
    if not installed:
        return status, ("hook" if later else None), list(integration.targets)
    if not settings.is_selected(integration.name, default):
        status.status = DISABLED
        status.detail = note or "disabled by configuration"
        return status, None, installed
    if web_off:
        status.status, status.detail = DISABLED, web_off
        return status, None, installed
    if integration.kind in (MANUAL, SERVICE):
        status.status, status.detail = STATUS_MANUAL, integration.note
        return status, None, installed
    if not module_available(integration.module):
        status.status = MISSING_INSTRUMENTOR
        status.detail = f"not traced yet: pip install {integration.package}"
        return status, ("hook" if later else None), installed
    if integration.kind == PLUGIN:
        status.status, status.detail = INSTRUMENTED, integration.note
        return status, None, installed
    status.status, status.detail = PENDING, f"enables when {installed[0]} is imported"
    if not lazy or any(t in sys.modules for t in installed):
        return status, "now", installed
    return status, "hook", installed


def auto_instrument(
    *,
    tracer_provider: Any = None,
    config: Any = None,
    instrumentations: Optional[Iterable[str]] = None,
    disabled_instrumentations: Optional[Iterable[str]] = None,
    lazy: bool = True,
    settings: Optional[AutoConfig] = None,
) -> Dict[str, str]:
    """Enable every installed traceAI integration.

    Additive: later calls never disable, replace or reconfigure active integrations.
    Integrations whose library is installed but not yet imported are enabled on first
    import (``pending``), so unused libraries cost nothing.

    Args:
        tracer_provider: Provider to trace with. Defaults to the global provider. On a Future AGI
            provider the application registered, the same AI-only, masked filter is put in front
            of its Future AGI export as ``init()`` puts there, and web servers stay off when that
            export cannot be filtered.
        config: ``TraceConfig`` for masking, or a dict of its settings. Defaults to one read from the environment
            and ``futureagi.toml``.
        instrumentations: Only enable these integrations (names from ``report()``).
        disabled_instrumentations: Never enable these.
        lazy: Wait for the first import instead of importing libraries now.

    Returns:
        Integration name mapped to its status, as in ``report()``.
    """
    from fi_instrumentation import TraceConfig

    named = config if settings is None else None
    overrides: Dict[str, Any] = {}
    if instrumentations is not None:
        overrides["instrumentations"] = list(instrumentations)
    if disabled_instrumentations is not None:
        overrides["disabled_instrumentations"] = list(disabled_instrumentations)
    if settings is None:
        settings = resolve(overrides, trace_config=config)
        config = settings.trace_config
    elif overrides:
        # An explicit configuration is the base, not permission to reread the
        # environment and discard its exclusions or credentials.
        from fi_instrumentation.auto._config import _as_list

        values = {key: _as_list(value) for key, value in overrides.items()}
        settings = replace(settings, **values,
                           sources={**settings.sources, **{key: "argument" for key in overrides}})
    actions: List[Tuple[Integration, Optional[str], List[str]]] = []
    with _state.lock:
        if _state.stopped:
            return {name: s.status for name, s in _state.statuses.items()}
        if _state.provider is None:
            _state.provider = tracer_provider or trace_api.get_tracer_provider()
            _state.trace_config = config if config is not None else settings.trace_config or TraceConfig()
            _state.settings = settings
            # The Future AGI keys and credential-named environment values are redacted in
            # everything sent to Future AGI. After init() they are registered already.
            _privacy.seed_known_secrets(settings.api_key, settings.secret_key)
            # Called on its own, this filters a Future AGI provider the application registered as
            # init() does, before any web server is planned. After init() it finds the work done.
            _filter_registered_export(_state.provider, _state.trace_config)
            if named is not None:
                _add_given(config)
                _report_left_out(named, _state.trace_config, None)
        elif named is not None:
            _hold_settings(config=config)
        for integration in _registry.ALL:
            current = _state.statuses.get(integration.name)
            if current is not None and current.status in (INSTRUMENTED, PENDING):
                continue
            status, action, installed = _plan(integration, settings, lazy)
            _state.statuses[integration.name] = status
            if status.status == STATUS_MANUAL and integration.scopes:
                # The application sets this one up itself: its setup line passes the package's exporter
                # to register(), and that exporter converts the library's spans. They go only to it.
                for overlay in _state.overlays.values():
                    if overlay.borrowed and _from_package(overlay.span_exporter, integration.module):
                        overlay.admit(integration)
            actions.append((integration, action, installed))

    for integration, action, targets in actions:
        if action == "now":
            _reconcile(integration)
        elif action == "hook" and integration.name not in _state.hooked:
            _state.hooked.add(integration.name)
            for target in targets:
                wrapt.register_post_import_hook(lambda _module, i=integration: _on_import(i), target)
    with _state.lock:
        return {name: s.status for name, s in _state.statuses.items()}


def plan(settings: Optional[AutoConfig] = None) -> List[IntegrationStatus]:
    """What ``init()`` would enable in this environment, without enabling or importing anything."""
    settings = settings or resolve()
    statuses = [_plan(i, settings, lazy=True)[0] for i in _registry.ALL]
    return sorted(statuses, key=lambda s: (s.category, s.name))


def report() -> List[IntegrationStatus]:
    """The status the agent holds for every integration. Statuses change as the app imports libraries."""
    with _state.lock:
        return sorted(_state.statuses.values(), key=lambda s: (s.category, s.name))


def format_report(statuses: Optional[List[IntegrationStatus]] = None, include_absent: bool = False) -> str:
    statuses = report() if statuses is None else statuses
    rows = [s for s in statuses if include_absent or s.status != NOT_INSTALLED]
    if not rows:
        return "traceAI: no supported libraries found in this environment."
    width = max(len(s.name) for s in rows)
    lines = ["traceAI integrations:"]
    for s in rows:
        detail = f"  {s.detail}" if s.detail else ""
        lines.append(f"  {s.name.ljust(width)}  {s.status:<20}{detail}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Provider setup
# ---------------------------------------------------------------------------


#: Instrumentation scopes whose spans are AI spans by construction: traceAI packages and the core.
AI_SCOPES = ("traceai", "fi_instrumentation")
#: Attributes that mark a span from any scope as an AI span, such as a manual FITracer span.
AI_SPAN_KINDS = ("gen_ai.span.kind", "fi.span.kind")
# Traces with an AI span whose request root span has not ended yet. Bounded: a trace whose root
# never ends must not hold memory, and a root that ends after eviction is simply not sent.
_AI_TRACES_LIMIT = 4096


def _masked(attributes: Mapping[str, Any], config: Any) -> Dict[str, Any]:
    """The TraceConfig hide settings applied to every attribute, as FITracer applies them."""
    masked = {}
    for key, value in attributes.items():
        value = config.mask(key, value)
        if value is not None:
            masked[key] = value
    return masked


def _replace_keys(copy: ReadableSpan) -> None:
    """Replace every key that the secret redaction knows in the checked copy of a span, which only the agent holds."""
    def replaced(attributes: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        return {key: pii_redaction.redact_secrets_in_value(value, None, pii_redaction.replace_keys_in_string)
                for key, value in (attributes or {}).items()}

    if copy.status.description is not None:
        copy._status = Status(copy.status.status_code, pii_redaction.replace_keys_in_string(copy.status.description))
    copy._attributes = replaced(copy.attributes)
    copy._events = [Event(event.name, replaced(event.attributes), timestamp=event.timestamp) for event in copy.events]
    copy._links = [Link(link.context, replaced(link.attributes)) for link in copy.links]


# The OpenTelemetry event a recorded exception becomes; its message and stack trace are error details.
_EXCEPTION_EVENT = "exception"
# Request details a web server span records that can carry credentials or personal data: the query
# string and fragment of its URL, and captured request and response headers.
_REQUEST_URL_KEYS = ("http.target", "http.url", "url.full")
_REQUEST_DETAIL_KEYS = ("url.query", "url.fragment")
_HEADER_PREFIXES = ("http.request.header.", "http.response.header.")


def _without_request_details(attributes: Mapping[str, Any]) -> Dict[str, Any]:
    """A web server span's attributes without URL query strings and fragments or captured headers."""
    kept = {}
    for key, value in attributes.items():
        if key in _REQUEST_DETAIL_KEYS or key.startswith(_HEADER_PREFIXES):
            continue
        if key in _REQUEST_URL_KEYS and isinstance(value, str):
            value = value.split("#", 1)[0].split("?", 1)[0]
        kept[key] = value
    return kept


def _scope_name(span: ReadableSpan) -> str:
    return (getattr(getattr(span, "instrumentation_scope", None), "name", None) or "").lower()


def _value_limits(provider: Any) -> Tuple[Optional[int], Optional[int]]:
    """A provider's attribute value length limits: for span attributes, then for event and link
    attributes (OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT and OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT, or its
    SpanLimits). None where it has no limit, or does not show one; a provider that does not show
    them is named in one debug line, since a value it cuts is then not checked as cut text."""
    limits = getattr(provider, "_span_limits", None)
    missing = object()
    unread: List[str] = []

    def limit(name: str) -> Optional[int]:
        # A field that is missing, or neither a length nor None (no limit), is not read.
        value = getattr(limits, name, missing)
        if type(value) is int and value >= 0:
            return value
        if value is not None:
            unread.append(name)
        return None

    found = limit("max_span_attribute_length"), limit("max_attribute_length")
    if unread:
        logger.debug("traceAI: the attribute value length limits of this %s could not be read, so values it "
                     "cuts are not checked as cut text for Future AGI", type(provider).__name__)
    return found


def _shown_exporter(processor: Any) -> Any:
    """The exporter a processor sends to, where integrations look for it.

    That is ``span_exporter``, or a batch processor's ``_batch_processor._exporter``; None when the
    processor shows neither.
    """
    exporter = getattr(processor, "span_exporter", None)
    if exporter is None:
        exporter = getattr(getattr(processor, "_batch_processor", None), "_exporter", None)
    return exporter


def _with_more_settings(settings_for: Callable[[Any], Any], config: Any) -> Callable[[Any], Any]:
    """``settings_for`` of a route, with ``config`` on top of what it says for a span."""
    made: Dict[int, Tuple[Any, Any]] = {}

    def settings(span: Any) -> Any:
        first = settings_for(span)
        known = made.get(id(first))
        if known is None or known[0] is not first:
            if len(made) >= 16:
                made.clear()
            known = made[id(first)] = (first, stricter(first, config))
        return known[1]

    return settings


class _ResourceOverlayProcessor(SpanProcessor):
    """The agent's Future AGI export route on a tracer provider.

    Future AGI receives AI spans only: spans from traceAI instrumentation scopes, spans from any
    scope that carry an AI span kind, and the library spans of integrations that are on (the agent
    or the application turned them on), plus the request root span of such a web server when that
    request led to an AI span. Every other span the provider ends goes to the application's own processors and
    exporters only. The copy sent to Future AGI is mapped by the integrations' mappers, loses the
    query strings and captured headers of a web server span, has the agent's TraceConfig applied to
    its attributes, events and links (with hidden error details, it also loses its exception events
    and error description), then the shared privacy catalog applied to everything it carries
    (``_privacy``) and, on a provider the application configured, is tagged with the
    project resource Future AGI needs for routing. The application's
    processors see the original spans. On the provider the agent created, the route wraps that
    provider's exporter, and the agent closes it at shutdown. On a Future AGI provider the
    application registered, it wraps that provider's Future AGI export processor in place
    (``borrowed``): the agent never closes it, and the provider's own shutdown does. A borrowed
    route tells that processor when an AI span starts, so the processor can still end and export
    the AI spans that are open when the provider shuts down.
    """

    def __init__(self, delegate: SpanProcessor, resource: Optional[Resource] = None,
                 sample_rate: float = 1.0, config: Any = None,
                 value_limits: Tuple[Optional[int], Optional[int]] = (None, None),
                 metadata_sampler: Optional["_RatioMetadataSampler"] = None) -> None:
        self._traceai_route = True
        self.borrowed = False
        self._delegate = delegate
        self._resource = resource
        self._config = config
        # Keys are replaced last: their marker would change what the catalog reads in an address, or
        # take a part out of a known secret. Made once, because the content settings are kept for it.
        self._without_keys = without_key_step(config) if config is not None else None
        self._content_settings: Optional[ContentSettings] = None
        # Only the sampler we installed on our own provider can restore export metadata.
        self._metadata_sampler = metadata_sampler
        # The provider's attribute value length limits: for span attributes, then for event and link
        # attributes. A text the provider cut to its limit is checked as cut text.
        self._value_limits = value_limits
        # Ratio sampling decides by trace id, so a trace is kept or dropped as a whole.
        self._ratio = TraceIdRatioBased(sample_rate) if sample_rate < 1.0 else None
        self.mappers: list = []
        self.span_mappers: list = []
        # An integration whose mapper applied the settings says how they apply to its spans here.
        self.settings_for: Optional[Callable[[Any], Any]] = None
        self.scopes: Tuple[str, ...] = AI_SCOPES
        self.server_scopes: Tuple[str, ...] = ()
        self._ai_traces: "OrderedDict[int, None]" = OrderedDict()
        self._ai_traces_lock = threading.Lock()
        # The session id traceAI's context helpers set where each open span started. Bounded like
        # _ai_traces: a span that never ends must not hold memory.
        self._sessions: "OrderedDict[Tuple[int, int], str]" = OrderedDict()
        self._sessions_lock = threading.Lock()
        self._warned = False
        self.enabled = True
        self._operation = threading.Lock()
        self._shutdown_operation = threading.Lock()
        self._closed = False
        self._merged: Tuple[Any, Any] = (None, None)
        # The provider's processors when they were last looked at, and whether this route was the only Future AGI export.
        self._only_export: Tuple[Any, bool] = (None, False)

    def add_settings(self, config: Any) -> None:
        """Hide what ``config`` hides as well, on every span that ends from now on."""
        if self._config is None:
            both = config
        else:
            both = stricter(self._config, config)
            if both is self._config:
                return
        if self.settings_for is not None:
            self.settings_for = _with_more_settings(self.settings_for, without_key_step(config))
        self._without_keys, self._config = without_key_step(both), both

    def replaces_keys(self, processors: Tuple[Any, ...]) -> bool:
        """Whether the tracers of the provider leave the replacement of keys to this route: it replaces them, and none
        of the provider's other ``processors`` sends the same spans to Future AGI past it."""
        if not self.enabled or self._config is None or not keys_are_replaced(self._config):
            return False
        seen, only = self._only_export
        if seen is not processors:
            only = not any(processor is not self and _is_future_agi_exporter(_shown_exporter(processor))
                           for processor in processors)
            self._only_export = (processors, only)
        return only

    @property
    def span_exporter(self) -> Any:
        """The Future AGI exporter behind this route.

        Integrations look for the exporters already on a provider (``span_exporter``, or a batch
        processor's ``_batch_processor._exporter``) to avoid adding a second one for the same
        destination, and some replace one with a mapping exporter.
        """
        return _shown_exporter(self._delegate)

    @span_exporter.setter
    def span_exporter(self, exporter: Any) -> None:
        batch = getattr(self._delegate, "_batch_processor", None)
        if batch is not None and hasattr(batch, "_exporter"):
            batch._exporter = exporter
        else:
            self._delegate.span_exporter = exporter

    def admit(self, integration: Integration) -> None:
        """Carry the spans of an integration that is on: its scopes, or its request roots."""
        scopes = tuple(scope.lower() for scope in integration.scopes)
        if integration.category == "web":
            self.server_scopes += tuple(scope for scope in scopes if scope not in self.server_scopes)
        else:
            self.scopes += tuple(scope for scope in scopes if scope not in self.scopes)

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        self._note_session(span, parent_context)
        # A route the agent closes does not pass this on: a processor that tracks open spans would
        # end the application's still-running spans when the agent shuts the route down. A borrowed
        # route closes only with its provider. Its delegate, the provider's own Future AGI export,
        # tracks the AI spans among them, and ends and exports those still open at that shutdown.
        if self.borrowed and self._is_ai_span(span):
            self._delegate.on_start(span, parent_context=parent_context)

    def _note_session(self, span: Any, parent_context: Any) -> None:
        """Remember the session id traceAI's context helpers set in the context the span starts in.

        Never raises into the application's start_span.
        """
        try:
            value = context_api.get_value(_privacy.SESSION_ID, parent_context)
            if type(value) is not str or not value:
                return
            context = span.context
            with self._sessions_lock:
                self._sessions[(context.trace_id, context.span_id)] = value
                while len(self._sessions) > _AI_TRACES_LIMIT:
                    self._sessions.popitem(last=False)
        except Exception:
            logger.debug("traceAI: could not note the session of a span", exc_info=True)

    def _ended_session(self, span: ReadableSpan) -> Optional[str]:
        """The session id noted when the span started, if any; the note goes with the span."""
        if not self._sessions:
            return None
        try:
            context = span.context
            with self._sessions_lock:
                return self._sessions.pop((context.trace_id, context.span_id), None)
        except Exception:
            return None

    def _keeps(self, span: ReadableSpan) -> bool:
        if self._ratio is None:
            return True
        return self._ratio.should_sample(None, span.context.trace_id, span.name).decision.is_sampled()

    def _is_ai_span(self, span: ReadableSpan) -> bool:
        """A span from a traceAI or admitted scope, or one marked with an AI span kind."""
        attributes = span.attributes or {}
        return _scope_name(span).startswith(self.scopes) or any(key in attributes for key in AI_SPAN_KINDS)

    def _forwards(self, span: ReadableSpan) -> bool:
        """Whether a span is an AI span, or the request root of a trace that had one."""
        name = _scope_name(span)
        trace_id = span.context.trace_id
        if self._is_ai_span(span):
            with self._ai_traces_lock:
                self._ai_traces[trace_id] = None
                self._ai_traces.move_to_end(trace_id)
                while len(self._ai_traces) > _AI_TRACES_LIMIT:
                    self._ai_traces.popitem(last=False)
            return True
        if not self.server_scopes or not name.startswith(self.server_scopes):
            return False
        if span.kind != trace_api.SpanKind.SERVER or (span.parent is not None and not span.parent.is_remote):
            return False
        # A request's spans end before its root, so an AI call in it has been seen by now.
        with self._ai_traces_lock:
            if trace_id not in self._ai_traces:
                return False
            del self._ai_traces[trace_id]
            return True

    def _routed_resource(self, resource: Any) -> Resource:
        source, merged = self._merged
        if source is not resource:
            attributes = {**dict(getattr(resource, "attributes", None) or {}), **dict(self._resource.attributes)}
            merged = Resource(attributes, getattr(resource, "schema_url", None))
            self._merged = (resource, merged)
        return merged

    def _future_agi_copy(self, span: ReadableSpan, session: Optional[str] = None) -> Optional[ReadableSpan]:
        """The detached copy Future AGI receives; ``session`` is the session id noted at its start."""
        for span_mapper in self.span_mappers:
            span = span_mapper(span)
            if span is None:
                return None
        attributes = dict(span.attributes or {})
        for mapper in self.mappers:
            attributes = mapper(attributes)
        if self.server_scopes and _scope_name(span).startswith(self.server_scopes):
            attributes = _without_request_details(attributes)
        if self._metadata_sampler is not None:
            rate = self._metadata_sampler.sampled_ratio(span.context)
            if rate is not None:
                # SDK limits may evict the attribute. Restore only on this detached export copy;
                # the numeric value still goes through the usual masking and privacy sanitizer.
                attributes["fi.sampling.ratio"] = rate
        events, links, status = list(span.events), list(span.links), span.status
        config = self._without_keys if self.settings_for is None else self.settings_for(span)
        if config is not None and error_details_are_hidden(config):
            # The status keeps its ERROR code; the exception events and the description go.
            events = [event for event in events if event.name != _EXCEPTION_EVENT]
        # Decided before the hide settings change a value's length: a text as long as the provider's
        # value length limit may have been cut by it.
        span_limit, other_limit = self._value_limits
        cut = _privacy.CutKeys(_privacy.cut_keys(attributes, span_limit),
                               tuple(_privacy.cut_keys(event.attributes, other_limit) for event in events),
                               tuple(_privacy.cut_keys(link.attributes, other_limit) for link in links))
        if config is not None:
            settings = self._content_settings
            if settings is None or settings.config is not config:
                settings = self._content_settings = ContentSettings(config)
            if settings.hides:
                # Content under the names the library itself uses, before the shared names below.
                scope, writer = getattr(span.instrumentation_scope, "name", None) or "", settings.writer(span)
                attributes = settings.attributes(scope, attributes, writer)
                events = [settings.event(scope, event, writer) for event in events]
            attributes = _masked(attributes, config)
            if error_texts_are_hidden(config):
                if status.description is not None:
                    status = Status(status.status_code)
            elif status.description is not None:
                # The same value-level redaction as attributes (image cap, PII), as FiSpan applies.
                status = Status(status.status_code, config.redact_value(status.description))
            events = [Event(event.name, _masked(event.attributes or {}, config), timestamp=event.timestamp)
                      for event in events]
            links = [Link(link.context, _masked(link.attributes or {}, config)) for link in links]
        if self._config is not None and keys_are_replaced(self._config):
            # Before the catalog, so that a hand-written setup writes the same marker. It stands for the whole id.
            for name in (_privacy.SESSION_ID, *_privacy._IDENTIFIERS):
                if name in attributes:
                    attributes[name] = redact_secrets_in_identifier(attributes[name])
        # A new span: the application's processors keep their own view of the original.
        resource = self._routed_resource(span.resource) if self._resource is not None else span.resource
        copy = ReadableSpan(
            name=span.name, context=span.context, parent=span.parent, resource=resource,
            attributes=attributes, events=events, links=links, kind=span.kind, status=status,
            start_time=span.start_time, end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )
        # session.id is credential-like by name, but it groups sessions. It keeps its value (still
        # checked for media, URLs, known secrets and credential shapes) on spans from traceAI and
        # integration scopes, and wherever it is the value the context helpers set when the span
        # started, or its marker. Anywhere else the name rule applies.
        value = attributes.get(_privacy.SESSION_ID)
        exempt = value if type(value) is str and (
            _scope_name(span).startswith(self.scopes)
            or value in (session, redact_secrets_in_identifier(session))) else None
        copy = _privacy.sanitize_span(copy, session_id=exempt, cut=cut)
        if copy is not None:
            # The provider's own settings hold in its exporter, which finds them from the span.
            carry_settings(span, copy)
        return copy

    def on_end(self, span: ReadableSpan) -> None:
        session = self._ended_session(span)
        if not self.enabled or not self._keeps(span):
            return
        try:
            if not self._forwards(span):
                return
            routed = self._future_agi_copy(span, session)
            if routed is not None and self._config is not None and keys_are_replaced(self._config):
                _replace_keys(routed)
        except Exception as error:
            # Never fail the application's span.end(); a copy that cannot be prepared is not sent.
            if not self._warned:
                self._warned = True
                logger.warning("traceAI: a span could not be prepared for Future AGI and was not sent (%s)",
                               type(error).__name__)
            logger.debug("traceAI: Future AGI copy failed", exc_info=True)
            routed = None
        if routed is not None:
            self._delegate.on_end(routed)
        elif self.borrowed:
            # The delegate may have tracked this AI span when it started; it will not see it end.
            getattr(self._delegate, "_active_spans", {}).pop(span.context.span_id, None)

    def _detach_shutdown(self) -> Optional[Tuple[Any, Any]]:
        """Detach the one owned route; never shut down application processors."""
        if not self.borrowed:
            self.enabled = False
        if self._closed:
            return None
        self._closed = True
        delegate, operation = self._delegate, self._operation

        def stop() -> None:
            with operation:
                try:
                    # A borrowed route closes with its provider. Its delegate ends the AI spans that
                    # are still open, and they pass through this route on their way to it.
                    delegate.shutdown()
                finally:
                    self.enabled = False

        return stop, self._shutdown_operation

    def shutdown(self) -> None:
        task = self._detach_shutdown()
        if task is not None:
            _bounded_call(task[0], 5000, task[1])

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        if self._closed:
            # A closed route holds nothing, and must not end a provider-wide flush of the others.
            return True
        delegate = self._delegate
        return _bounded_call(lambda: delegate.force_flush(timeout_millis), timeout_millis, self._operation)


def _exporter(settings: AutoConfig, kwargs: Mapping[str, Any]) -> Any:
    """The Future AGI exporter for the resolved keys and base URL."""
    from fi_instrumentation.otel import (
        GRPCSpanExporter,
        HTTPSpanExporter,
        Transport,
        _normalized_endpoint,
        _pin_grpc_headers,
        _pin_http_headers,
    )

    headers = {str(k).lower(): v for k, v in (kwargs.get("headers") or {}).items()}
    # Explicit credential headers win, as they do for register().
    if not any(name in headers for name in ("authorization", "x-api-key", "x-secret-key")):
        headers.update({"x-api-key": settings.api_key, "x-secret-key": settings.secret_key})
    transport = kwargs.get("transport", Transport.HTTP)
    if transport == Transport.GRPC:
        addresses = (settings.base_url, getattr(settings, "collector_base_url", None))
        exporter = GRPCSpanExporter(headers=headers, timeout=kwargs.get("timeout"), _fi_addresses=addresses)
        if not exporter._fi_off:
            _pin_grpc_headers(exporter, headers)
        return exporter
    if transport != Transport.HTTP:
        raise ValueError(f"Invalid transport: {transport}")
    _, endpoint = _normalized_endpoint((getattr(settings, "collector_base_url", None) or getattr(settings, "traces_url", None) or settings.base_url))
    # The request size limit goes to the exporter built here, as register() passes it to the one it builds; the
    # constructor validates it the same way and falls back to FI_OTLP_HTTP_MAX_REQUEST_BYTES, then 15 MiB.
    exporter = HTTPSpanExporter(endpoint=endpoint, headers=headers, timeout=kwargs.get("timeout"),
                                max_request_bytes=kwargs.get("max_request_bytes"))
    # The configured base URL is Future AGI, wherever it is hosted.
    _pin_http_headers(exporter, headers)
    return exporter


def _fi_resource(settings: AutoConfig, project_type: Any, kwargs: Mapping[str, Any]) -> Resource:
    """The resource ``register()`` would set, for spans exported through another provider."""
    import json
    import uuid

    from fi_instrumentation.otel import (
        EVAL_TAGS, METADATA, PROJECT_NAME, PROJECT_TYPE, PROJECT_VERSION_ID, PROJECT_VERSION_NAME,
        SEMANTIC_CONVENTION, SemanticConvention,
    )
    from fi_instrumentation.settings import get_env_project_name, get_env_project_version_name

    return Resource(attributes={
        PROJECT_NAME: settings.project_name or get_env_project_name(),
        PROJECT_TYPE: project_type.value,
        PROJECT_VERSION_NAME: settings.project_version_name or get_env_project_version_name(),
        PROJECT_VERSION_ID: str(uuid.uuid4()),
        EVAL_TAGS: json.dumps([]),
        METADATA: json.dumps(kwargs.get("metadata") or {}),
        SEMANTIC_CONVENTION: SemanticConvention(kwargs.get("semantic_convention", SemanticConvention.FI)).value,
    })


_WEB_OFF = "off: the agent cannot filter the Future AGI export of the provider the application registered"


def _keep_web_servers_off() -> None:
    """Every request would become a span that the application's Future AGI export sends unfiltered."""
    if _state.web_off:
        return
    _state.web_off = _WEB_OFF
    logger.warning("traceAI: web server integrations are off: the agent cannot put its AI-only filter in front of "
                   "the Future AGI export of the provider the application registered, so request spans would "
                   "reach Future AGI unfiltered")


def _from_package(exporter: Any, package: str) -> bool:
    """Whether an exporter's class comes from ``package``, matched by module name."""
    module = getattr(type(exporter), "__module__", None) or ""
    return module == package or module.startswith(package + ".")


def _is_future_agi_exporter(exporter: Any) -> bool:
    """A fi_instrumentation HTTP or gRPC exporter, or a traceAI integration's wrapper around one.

    An integration that converts its library's spans in an exporter wrapper, such as a manual one,
    keeps the exporter it wraps as ``exporter``.
    """
    from fi_instrumentation.otel import GRPCSpanExporter, HTTPSpanExporter

    future_agi = (HTTPSpanExporter, GRPCSpanExporter)
    if isinstance(exporter, future_agi):
        return True
    return isinstance(getattr(exporter, "exporter", None), future_agi) and any(
        _from_package(exporter, integration.module) for integration in _registry.ALL
        if integration.module.startswith("traceai_"))


def _exports_elsewhere(provider: Any) -> bool:
    """Whether a provider's first processor sends to an exporter that is not a Future AGI exporter.

    ``register(span_exporter=...)`` puts any exporter there, such as a console exporter or an OTLP
    exporter for the application's own collector.
    """
    processors = tuple(getattr(getattr(provider, "_active_span_processor", None), "_span_processors", ()))
    exporter = _shown_exporter(processors[0]) if processors else None
    return exporter is not None and not _is_future_agi_exporter(exporter)


def _check_text(text: str) -> str:
    """A text that holds a key, as the export check of the agent leaves it, while the agent sends spans on. Settings and
    integrations that replace keys in a text themselves read it before the route does."""
    if not any(route.enabled for route in tuple(_state.overlays.values())):
        return text
    return _privacy.check_text(text)


def _add_route(provider: Any, route: _ResourceOverlayProcessor) -> None:
    """Note the route of a provider. The tracers of that provider then leave the replacement of keys to it."""
    pii_redaction.check_texts_with_keys_first(_check_text)
    _state.overlays[provider] = route
    active = getattr(provider, "_active_span_processor", None)
    if active is not None:
        active._traceai_key_route = route


def _route_registered_provider(provider: Any, config: Any) -> Optional[_ResourceOverlayProcessor]:
    """Put the route in front of the Future AGI export of a provider the application registered.

    That export is the first processor, the one ``register()`` adds or the provider's default, as
    on the provider the agent creates. Returns None when the first processor is something else, or
    does not send to a Future AGI exporter.
    """
    from fi_instrumentation.otel import BatchSpanProcessor, SimpleSpanProcessor

    active = getattr(provider, "_active_span_processor", None)
    if active is None:
        return None
    with getattr(active, "_lock", None) or threading.Lock():
        processors = tuple(getattr(active, "_span_processors", ()))
        if (not processors or not isinstance(processors[0], (SimpleSpanProcessor, BatchSpanProcessor))
                or not _is_future_agi_exporter(_shown_exporter(processors[0]))):
            return None
        route = _ResourceOverlayProcessor(processors[0], config=config, value_limits=_value_limits(provider))
        route.borrowed = True
        active._span_processors = (route,) + processors[1:]
    _add_route(provider, route)
    return route


def _filter_registered_export(provider: Any, config: Any) -> bool:
    """Filter the Future AGI export of a Future AGI provider the application registered.

    Puts the route in front of that export once; when it cannot, web server integrations stay off.
    Returns False when there is no such export to filter: the provider is not a fi_instrumentation
    provider, or its first processor sends to an exporter that is not a Future AGI exporter, which
    the agent leaves as it is.
    """
    from fi_instrumentation.otel import TracerProvider as FiTracerProvider

    if not isinstance(provider, FiTracerProvider) or _exports_elsewhere(provider):
        return False
    if provider not in _state.overlays and _route_registered_provider(provider, config) is None:
        _keep_web_servers_off()
    return True


def _parse_sampling_ratio(state: Optional[trace_api.TraceState]) -> Optional[float]:
    """Read only a finite fractional keep probability from our W3C vendor entry."""
    value = state.get("fi", "") if state is not None else ""
    if not re.fullmatch(r"r:(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        return None
    rate = float(value[2:])
    # Also rejects overflow, underflow and non-finite values.
    return rate if 0.0 < rate < 1.0 else None


class _RatioMetadataSampler(Sampler):
    """Add trace-wide keep probability without changing the selected head sampler's decisions.

    Only _head_sampler's selections reach this wrapper, never an application/custom sampler.
    """

    def __init__(self, sampler: Sampler) -> None:
        self._sampler = sampler
        self._parent_based = isinstance(sampler, ParentBased)
        # The SDK exposes the ratio's rate, but ParentBased keeps its root delegate private.
        root = sampler._root if self._parent_based else sampler
        self._rate = root.rate if isinstance(root, TraceIdRatioBased) and 0.0 < root.rate < 1.0 else None

    def sampled_ratio(self, context: Optional[trace_api.SpanContext]) -> Optional[float]:
        """Recover locally decided or parent-inherited metadata only for sampled spans."""
        if (not self._parent_based and self._rate is None) or context is None or not context.trace_flags.sampled:
            return None
        return _parse_sampling_ratio(context.trace_state)

    def should_sample(self, parent_context, trace_id, name, kind=None, attributes=None,
                      links=None, trace_state=None) -> SamplingResult:
        result = self._sampler.should_sample(
            parent_context, trace_id, name, kind, attributes, links, trace_state,
        )
        if result.decision is not Decision.RECORD_AND_SAMPLE:
            return result

        rate = self._rate
        state = result.trace_state
        parent = trace_api.get_current_span(parent_context).get_span_context()
        if self._parent_based and parent.is_valid:
            # Inherit a sampled parent's ratio regardless of our local root rate.
            # Never substitute our configured rate for an absent/invalid parent entry.
            rate = _parse_sampling_ratio(parent.trace_state) if parent.trace_flags.sampled else None
            if rate is None:
                return result
        else:
            if rate is None:
                return result
            # repr(float) is Python's shortest round-trippable decimal representation.
            # Keep vendor ordering; at W3C's 32-entry limit only the rightmost entry expires.
            entries = [(key, value) for key, value in (state or trace_api.TraceState()).items() if key != "fi"]
            state = trace_api.TraceState([("fi", "r:" + repr(float(rate))), *entries[:31]])

        # First in means first evicted under SDK attribute limits: user attributes (especially
        # the AI kind used for routing) retain their normal priority. Override stale caller values.
        attributes = {"fi.sampling.ratio": float(rate), **result.attributes}
        attributes["fi.sampling.ratio"] = float(rate)
        return SamplingResult(result.decision, attributes, state)

    def get_description(self) -> str:
        return self._sampler.get_description()


def _head_sampler(settings: AutoConfig) -> Sampler:
    """Select a sampler only for a provider the agent creates."""
    default = ParentBased(TraceIdRatioBased(settings.sample_rate))
    # resolve() records arguments, FI_SAMPLE_RATE and config-file rates, including an explicit 1.0.
    if settings.sources.get("sample_rate", "default") != "default":
        return default
    name = os.environ.get("OTEL_TRACES_SAMPLER")
    if name is None:
        return default
    name = name.lower()  # Match the SDK's case handling; whitespace is not stripped.
    try:
        if name not in ("always_on", "always_off", "traceidratio", "parentbased_always_on",
                        "parentbased_always_off", "parentbased_traceidratio"):
            raise ValueError
        # The SDK warns and substitutes a ratio for malformed text, but can raise for an
        # out-of-range ratio. Validate first so every invalid setting gets one warning and
        # the same parent-based fallback, without logging environment values.
        if name in ("traceidratio", "parentbased_traceidratio"):
            rate = float(os.environ.get("OTEL_TRACES_SAMPLER_ARG", "1.0"))
            if not 0.0 <= rate <= 1.0:
                raise ValueError
        return _get_from_env_or_default()
    except ValueError:
        logger.warning("traceAI: invalid or unsupported OTEL_TRACES_SAMPLER/OTEL_TRACES_SAMPLER_ARG; "
                       "using ParentBased(TraceIdRatioBased(1.0))")
        return default


def _build_provider(settings: AutoConfig, register_kwargs: Mapping[str, Any],
                    supplied: Any = None) -> Tuple[Any, bool]:
    """The provider to trace with, and whether the agent created (and so owns) it."""
    from fi_instrumentation import register
    from fi_instrumentation.fi_types import ProjectType
    from fi_instrumentation.instrumentation._configured_keys import zero_code_start
    from fi_instrumentation.otel import BatchSpanProcessor, SimpleSpanProcessor
    from fi_instrumentation.otel import TracerProvider as FiTracerProvider

    project_type = ProjectType.OBSERVE if settings.project_type == "observe" else ProjectType.EXPERIMENT
    kwargs = dict(register_kwargs)
    existing = supplied if supplied is not None else trace_api.get_tracer_provider()
    if not kwargs.get("span_exporter") and _filter_registered_export(existing, settings.trace_config):
        # A Future AGI provider already exports to Future AGI: the same AI-only, masked route is now
        # in front of that export instead of a second export, or web servers stay off when it cannot
        # be. One whose export goes elsewhere is handled below like any provider the app configured.
        logger.info("traceAI: using the Future AGI provider the application registered")
        return existing, False
    if supplied is not None and not isinstance(supplied, SdkTracerProvider):
        # Not an SDK provider, so there is no processor chain to join: trace with it as given.
        return supplied, False
    selected = kwargs.get("span_exporter")
    if selected is None:
        if settings.destination == "omega":
            if settings.has_omega_destination:
                from fi_instrumentation.auto._omega import create_omega_exporter
                selected = create_omega_exporter(settings, kwargs)
        elif settings.has_credentials:
            selected = _exporter(settings, kwargs)
    if isinstance(existing, SdkTracerProvider) and (supplied is not None or kwargs.get("set_global_tracer_provider", True)):
        # The application configured OpenTelemetry: keep its sampler and exporters, and add
        # one Future AGI route next to them.
        if isinstance(existing, FiTracerProvider) and not _exports_elsewhere(existing):
            # The agent exports through the exporter it was given; the provider's own Future AGI
            # export stays as the application set it up, without the filter.
            _keep_web_servers_off()
        if selected is None:
            return existing, False
        options = {k: kwargs[k] for k in ("max_queue_size", "schedule_delay_millis",
                   "max_export_batch_size", "export_timeout_millis") if k in kwargs}
        processor = (BatchSpanProcessor(span_exporter=selected, **options) if kwargs.get("batch", True)
                     else SimpleSpanProcessor(span_exporter=selected))
        overlay = _ResourceOverlayProcessor(processor, _fi_resource(settings, project_type, kwargs),
                                            settings.sample_rate, config=settings.trace_config,
                                            value_limits=_value_limits(existing))
        existing.add_span_processor(overlay)
        _add_route(existing, overlay)
        return existing, False

    kwargs["span_exporter"] = selected
    metadata_sampler = None
    if kwargs.get("sampler") is None:
        metadata_sampler = _RatioMetadataSampler(_head_sampler(settings))
        kwargs["sampler"] = metadata_sampler
    kwargs.setdefault("set_global_tracer_provider", True)
    kwargs.setdefault("project_name", settings.project_name)
    kwargs.setdefault("project_type", project_type)
    kwargs.setdefault("project_version_name",
                      settings.project_version_name if project_type == ProjectType.EXPERIMENT else None)
    kwargs.setdefault("verbose", False)
    with zero_code_start():
        provider = register(**kwargs)
    active = provider._active_span_processor
    processors = tuple(active._span_processors)
    overlay = _ResourceOverlayProcessor(processors[0], config=settings.trace_config,
                                        value_limits=_value_limits(provider), metadata_sampler=metadata_sampler)
    active._span_processors = (overlay,) + processors[1:]
    _add_route(provider, overlay)
    # The agent flushes and closes its route at exit itself, bounded, and only once.
    atexit.unregister(provider.shutdown)
    handler = getattr(provider, "_atexit_handler", None)
    if handler is not None:
        atexit.unregister(handler)
        provider._atexit_handler = None
    return provider, True


_warned_credentials = False
_sigterm_chained = False
_lifecycle_lock = threading.Lock()
_shutdown_lock = threading.Lock()
_exit_hook_registered = False


def _bounded_call(function: Any, timeout_millis: int, lock: Any = None) -> bool:
    """OTel processors may ignore timeouts. Never wait on their export lock in a handler.

    A single daemon operation per lock bounds both waiting and abandoned worker count.
    """
    lock = lock if lock is not None else _lifecycle_lock
    if timeout_millis <= 0 or not lock.acquire(blocking=False):
        return False
    completed = threading.Event()
    result = [False]

    def run() -> None:
        try:
            result[0] = function() is not False
        except Exception:
            logger.debug("traceAI lifecycle operation failed", exc_info=True)
        finally:
            lock.release()
            completed.set()

    try:
        threading.Thread(target=run, name="traceai-flush", daemon=True).start()
    except RuntimeError as error:
        if "shutdown" not in str(error):
            lock.release()
            return False
        # Python 3.12+ refuses new threads once the interpreter is exiting (atexit), so the
        # exit flush runs inline, bounded by the processors' own timeouts as register()'s is.
        run()
        return result[0]
    except Exception:
        lock.release()
        return False
    return completed.wait(timeout_millis / 1000.0) and result[0]


def _flush_on_sigterm(provider: Any, timeout_millis: int = 5000) -> None:
    """Flush on SIGTERM, then do whatever SIGTERM did before.

    Servers such as uvicorn handle SIGTERM, shut down, restore the previous handler and raise
    the signal again, so the process dies by the signal and ``atexit`` never runs. Chaining in
    front of the existing handler keeps the last batch of spans without changing how the
    process exits.
    """
    global _sigterm_chained
    import signal

    if _sigterm_chained or threading.current_thread() is not threading.main_thread():
        return
    try:
        previous = signal.getsignal(signal.SIGTERM)
    except (ValueError, AttributeError):
        return

    def handler(signum: int, frame: Any) -> None:
        try:
            target = _state.provider or provider
            _bounded_call(lambda: target.force_flush(timeout_millis), timeout_millis)
        except Exception:
            pass
        if callable(previous):
            previous(signum, frame)
        elif previous != signal.SIG_IGN:
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)

    try:
        signal.signal(signal.SIGTERM, handler)
        _sigterm_chained = True
    except (ValueError, OSError):
        pass


def _report(text: str, *values: Any) -> None:
    """Warn once about privacy settings that were given and do not hold. Names settings, never what they hide."""
    if (text, values) not in _state.reported and len(_state.reported) < 32:
        _state.reported.add((text, values))
        logger.warning(text, *values)


def _add_given(config: Any) -> None:
    """Remember privacy settings that code gave to the agent, apart from those of the environment and the config file."""
    try:
        _state.given = config if _state.given is None else stricter(_state.given, config)
    except ValueError:  # too many settings objects, which was reported
        pass


def _hold_settings(**arguments: Any) -> None:
    """Privacy settings from a call after the start (``config``, ``trace_config``, ``config_file``) hold as well.

    What they hide is hidden on every span that ends from now on, and nothing that is hidden becomes readable.
    The call itself never fails for them, as without them.
    """
    state = _state
    if state.provider is None:
        return  # tracing is off
    for argument, value in arguments.items():
        if value is None:
            continue
        try:
            given = file_trace_config(value) if argument == "config_file" else as_trace_config(value, argument)
            with state.lock:
                before = state.trace_config
                state.trace_config = given if before is None else stricter(before, given)
                for traced, route in tuple(state.overlays.items()):
                    route.add_settings(given)
                    uploads = getattr(getattr(traced, "attachment_manager", None), "policy", None)
                    if uploads is not None:
                        uploads.trace_config = stricter(uploads.trace_config, given)
        except Exception as error:
            reason = str(error) if isinstance(error, ValueError) else type(error).__name__
            _report("traceAI: tracing had started, and the privacy settings of a later call are not used: %s", reason)
            continue
        if state.trace_config is not before and not state.overlays:
            _report("traceAI: tracing had started, and the privacy settings of a later call reach only the "
                    "integrations that start after it: the agent has no export of its own on this provider")
        else:
            _add_given(given)
            _report_out_of_reach(state.provider, state.trace_config)
        ignored = sorted(name for name in given_settings(given) if argument != "config_file"
                         and getattr(given, name, None) is False and getattr(state.trace_config, name, False) is True)
        if ignored:
            _report("traceAI: tracing had started with %s on; a later call cannot turn it off", ", ".join(ignored))


def _report_left_out(config: Any, used: Any, config_file: Optional[str]) -> None:
    """Settings in code replace the privacy settings of the config file: name the ones that are lost with them."""
    path, names = settings_left_out(config, used, config_file)
    if names:
        _report("traceAI: %s is on in %s, but config=, given in code, replaces the privacy settings of the file. "
                "Set it in the TraceConfig too, or to False there if it should be off", ", ".join(names), path)


def _exports_past_the_agent(provider: Any) -> bool:
    """Whether a processor of ``provider`` sends to Future AGI without a route of the agent in front of it."""
    processors = tuple(getattr(getattr(provider, "_active_span_processor", None), "_span_processors", ()))
    return any(_is_future_agi_exporter(_shown_exporter(processor)) for processor in processors
               if not getattr(processor, "_traceai_route", False))


def _report_own_exports(providers: Iterable[Any]) -> None:
    if _state.given is not None and any(lacks(settings_of(provider), _state.given) for provider in providers):
        _report("traceAI: the application's own export to Future AGI does not use the privacy settings given to init(); "
                "give them to register(trace_config=...), or set the FI_HIDE_* variables")


def _report_out_of_reach(provider: Any, config: Any) -> None:
    """Say so when spans reach Future AGI, next to the agent's route, without privacy settings that code gave."""
    from fi_instrumentation.otel import get_registered_tracer_providers

    others = [other for other in get_registered_tracer_providers() if other is not provider]
    if _state.given is not None:
        _report_own_exports([other for other in others if _exports_past_the_agent(other)]
                            + [provider] * (bool(_state.web_off) or _exports_past_the_agent(provider)))
        if not isinstance(provider, SdkTracerProvider):
            _report("traceAI: the privacy settings given to init() hold for the spans of the automatic instrumentation "
                    "only: the tracer provider is not one of the OpenTelemetry SDK, so the agent cannot filter its export")
    for other in others:
        wanted = settings_of(other)
        if wanted is not None and lacks(config, wanted):
            _report("traceAI: the privacy settings given to register() hold for its own provider only, and the automatic "
                    "instrumentation uses another one; give them to init(trace_config=...) too")


def settings_of_register(provider: Any, config: Any) -> bool:
    """``register()`` made ``provider``, with the settings ``config`` or None, while the agent runs. False when it does not.

    A start from outside (``fi-instrument``, ``FI_AUTO_INSTRUMENT``) comes before any line of the application, so
    these settings hold for the agent too. After ``init()`` the application has two setups with settings of their own.
    """
    if _state.provider is None or _state.stopped:
        return False
    if config is None:
        pass
    elif getattr(sys.modules.get("fi_instrumentation.auto._bootstrap"), "_started", False):
        _hold_settings(trace_config=config)
    elif lacks(_state.trace_config, config):
        _report("traceAI: the privacy settings given to register() hold for its own provider only, and the automatic "
                "instrumentation uses another one; give them to init(trace_config=...) too")
    if _exports_past_the_agent(provider):
        _report_own_exports([provider])
    return True


def _once(function: Any) -> Any:
    @wraps(function)
    def initialize(*args: Any, **kwargs: Any) -> Any:
        with _state.init_lock:
            if _state.initialized:
                logger.info("traceAI: already initialized; returning the existing provider")
                _hold_settings(**{name: kwargs.get(name) for name in ("config", "trace_config", "config_file")})
                return _state.provider
            return function(*args, **kwargs)
    return initialize


@_once
def init(
    *,
    destination: Optional[str] = None,
    omega_endpoint: Optional[str] = None,
    omega_token: Optional[str] = None,
    omega_token_header: Optional[str] = None,
    project_name: Optional[str] = None,
    project_type: Optional[str] = None,
    project_version_name: Optional[str] = None,
    api_key: Optional[str] = None,
    secret_key: Optional[str] = None,
    base_url: Optional[str] = None,
    traces_url: Optional[str] = None,
    instrumentations: Optional[Iterable[str]] = None,
    disabled_instrumentations: Optional[Iterable[str]] = None,
    sample_rate: Optional[float] = None,
    debug: Optional[bool] = None,
    tracer_provider: Any = None,
    config: Any = None,
    config_file: Optional[str] = None,
    lazy: bool = True,
    **register_kwargs: Any,
) -> Any:
    """Trace everything in one line: set up export to Future AGI (or Omega) and enable every installed integration.

    ``fi_instrumentation.init()`` reads ``FI_API_KEY``/``FI_SECRET_KEY`` (or ``OMEGA_OTLP_ENDPOINT``/
    ``OMEGA_OTLP_TOKEN`` when ``destination="omega"``) and the rest of its settings once, from
    arguments, then the environment, then ``futureagi.toml``. It defaults to an ``observe`` project,
    enables every installed traceAI integration when its library is first imported, leaves the
    application's signal handlers alone, and flushes spans at exit. Other keyword arguments are passed
    to ``register()``. Only the first call in a process configures anything; later calls return the
    same provider, and only the privacy settings they give (``config``, ``trace_config``, ``config_file``)
    are added: what they hide is hidden from then on.

    ``config`` replaces the privacy settings of ``futureagi.toml``. ``trace_config`` hides what it says in
    addition to them, to ``config`` and to the settings of the environment, whoever made the provider.

    Returns the tracer provider, or None when tracing is off (``OTEL_SDK_DISABLED=true``, or
    no destination credentials and no ``span_exporter``/``tracer_provider``).

    Raises:
        ConfigError: an argument, variable or config-file value is invalid.
    """
    global _warned_credentials, _exit_hook_registered
    overrides = {
        "destination": destination, "omega_endpoint": omega_endpoint,
        "omega_token": omega_token, "omega_token_header": omega_token_header,
        "project_name": project_name, "project_type": project_type, "api_key": api_key,
        "secret_key": secret_key, "base_url": base_url, "traces_url": traces_url, "sample_rate": sample_rate, "debug": debug,
        "project_version_name": project_version_name,
        "instrumentations": list(instrumentations) if instrumentations is not None else None,
        "disabled_instrumentations": list(disabled_instrumentations) if disabled_instrumentations is not None else None,
    }
    settings = resolve(overrides, config_file=config_file, trace_config=config)
    if settings.sdk_disabled:
        logger.info("traceAI: OTEL_SDK_DISABLED is set; tracing is off")
        _state.initialized = True
        return None
    if tracer_provider is None and not settings.has_export_route and "span_exporter" not in register_kwargs:
        if not _warned_credentials:
            _warned_credentials = True
            # An incomplete pair, or a config file that turned export off, was already reported
            # with its reason: warn once in all.
            if settings.destination == "omega":
                if not settings.export_off:
                    logger.warning("traceAI: OMEGA_OTLP_ENDPOINT and OMEGA_OTLP_TOKEN are required when destination='omega'; tracing is off")
            elif not settings.incomplete_key_pair and not settings.export_off:
                logger.warning("traceAI: FI_API_KEY and FI_SECRET_KEY are not set; tracing is off")
        _state.initialized = True
        return None
    if settings.destination == "omega" and settings.has_omega_destination and "span_exporter" not in register_kwargs:
        from fi_instrumentation.auto._omega import validate_omega_settings
        validate_omega_settings(settings)
    # Before any span can reach the destination: its keys/tokens and credential-named environment values.
    _privacy.seed_known_secrets(settings.api_key, settings.secret_key, settings.omega_token)
    trace_config = register_kwargs.get("trace_config")
    if trace_config is not None:
        try:
            trace_config = register_kwargs["trace_config"] = as_trace_config(trace_config, "trace_config")
            settings.trace_config = stricter(settings.trace_config, trace_config)
        except ValueError as error:
            raise ConfigError(str(error)) from None
    if config is not None:
        _report_left_out(config, settings.trace_config, config_file)
    provider, owned = _build_provider(settings, register_kwargs, tracer_provider)
    if _state.provider is not None:
        # auto_instrument() came first: what it set up takes these settings as well.
        _hold_settings(config=config, trace_config=trace_config)
    for given in (config, trace_config):
        if given is not None:
            _add_given(as_trace_config(given))
    _report_out_of_reach(provider, settings.trace_config)
    _state.owned_provider = owned
    _state.initialized = True
    if not _exit_hook_registered:
        atexit.register(shutdown)
        _exit_hook_registered = True
    if hasattr(provider, "force_flush"):
        _flush_on_sigterm(provider)
    auto_instrument(tracer_provider=provider, config=settings.trace_config, settings=settings, lazy=lazy)
    if settings.debug:
        logger.warning("%s", format_report())
    return provider


def flush(timeout_millis: int = 30000) -> bool:
    """Export buffered spans now. Call before a short-lived process (a Lambda, a job) exits."""
    provider = _state.provider
    if provider is not None and hasattr(provider, "force_flush"):
        return _bounded_call(lambda: provider.force_flush(timeout_millis), timeout_millis)
    return True


def shutdown(timeout_millis: int = 5000) -> None:
    """Close the agent once, bounded by the deadline. Restart requires a new process."""
    state = _state
    if state.stopped:
        return
    state.stopped = True
    if timeout_millis <= 0:
        # No time for teardown, but the agent is stopped: close every Future AGI route it added
        # now (a flag write, never a wait). Patches stay until the process exits.
        for overlay in list(state.overlays.values()):
            if not overlay.borrowed:
                overlay.enabled = False

    def stop() -> None:
        with state.lock:
            cleanups, state.cleanups = state.cleanups, {}
            # A route in front of the application's own Future AGI export keeps filtering it; the
            # application's provider closes it.
            overlays = [overlay for overlay in state.overlays.values() if not overlay.borrowed]
            for entry in state.statuses.values():
                if entry.status in (PENDING, INSTRUMENTED):
                    entry.status, entry.detail = DISABLED, "agent shut down; restart requires a new process"
        _run_cleanups(cleanups)
        with _lifecycle_lock:
            for overlay in overlays:
                overlay.shutdown()
            if state.owned_provider and state.provider is not None:
                # The agent created this provider, so it also flushes and closes the processors the
                # application or an integration added to it, as register()'s exit hook would.
                state.owned_provider = False
                state.provider.shutdown()

    _bounded_call(stop, timeout_millis, _shutdown_lock)


def _after_fork() -> None:
    """No worker threads survive fork, so none of their mutexes may survive it."""
    global _lifecycle_lock, _shutdown_lock
    _lifecycle_lock = threading.Lock()
    _shutdown_lock = threading.Lock()
    _state.lock = threading.RLock()
    _state.init_lock = threading.RLock()
    _state.enabling.clear()
    for overlay in _state.overlays.values():
        overlay._operation = threading.Lock()
        overlay._shutdown_operation = threading.Lock()
        overlay._ai_traces_lock = threading.Lock()
        overlay._sessions_lock = threading.Lock()
        processor = overlay._delegate
        if hasattr(processor, "_shutdown_lock"):
            processor._shutdown_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)
