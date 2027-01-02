import atexit
import collections
import contextlib
import inspect
import ipaddress
import json
import logging
import numbers
import os
import re
import socket
import sys
import threading
import time
import uuid
import warnings
import weakref
from decimal import Decimal
from enum import Enum
from itertools import count
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple, Type, Union
from urllib.parse import ParseResult, unquote, urlparse, urlsplit

if TYPE_CHECKING:
    from fi_instrumentation.attachments import AttachmentConfig
    from fi_instrumentation.instrumentation.config import TraceConfig

import requests
from fi_instrumentation.fi_types import (
    EvalName,
    EvalTag,
    ProjectType,
    prepare_eval_tags,
)
from fi_instrumentation.instrumentation.constants import (
    DEFAULT_MAX_ACTIVE_SPANS_TRACKED,
    FI_MAX_ACTIVE_SPANS_TRACKED,
)
from fi_instrumentation.settings import (
    UuidIdGenerator,
    get_env_collector_endpoint,
    get_env_fi_auth_header,
    get_env_grpc_collector_endpoint,
    get_env_project_name,
    get_env_project_version_name,
)

try:
    from fi_instrumentation.instrumentation._configured_keys import remember_configured_keys
except ImportError:
    # Older fi_instrumentation modules beside this one, as below.
    def remember_configured_keys() -> None:
        return None

try:
    from fi_instrumentation.settings import get_env_traces_endpoint
except ImportError:
    # An older fi_instrumentation.settings beside this module (the published-core
    # compatibility checks import this file next to a released package).
    def get_env_traces_endpoint() -> Optional[str]:
        traces = (os.getenv("FI_TRACES_URL") or "").strip()
        return traces or get_env_collector_endpoint()

try:
    from fi_instrumentation.settings import grpc_endpoint_beside, grpc_off_message, other_host
except ImportError:
    # An older settings module, as above: it always names an endpoint.
    def grpc_endpoint_beside(*addresses: Optional[str]) -> Optional[str]:
        return get_env_grpc_collector_endpoint()

    def other_host(*addresses: Optional[str]) -> Optional[str]:
        return None

    def grpc_off_message(host: str) -> str:
        return "gRPC export is off"

try:
    from fi_instrumentation.instrumentation._id_marker import remember_send_keys
except ImportError:
    # Older fi_instrumentation modules beside this one, as above.
    def remember_send_keys(secret_key: Any, api_key: Any) -> None:
        return None

from jsonschema import ValidationError
from opentelemetry import trace as trace_api
from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
    OTLPSpanExporter as _HTTPSpanExporter,
)
from opentelemetry.sdk.resources import OTELResourceDetector, Resource
from opentelemetry.sdk.trace import SpanLimits, SpanProcessor
from opentelemetry.sdk.trace import TracerProvider as _TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor as _BatchSpanProcessor
from opentelemetry.sdk.trace.export import SimpleSpanProcessor as _SimpleSpanProcessor
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import Sampler
from opentelemetry.trace import Status, StatusCode

try:
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
        OTLPSpanExporter as _GRPCSpanExporter,
    )

    _GRPC_INSTALLED = True
except ImportError:
    _GRPCSpanExporter = object
    _GRPC_INSTALLED = False

try:
    from fi_instrumentation.instrumentation._export_settings import (
        apply_settings,
        bind_settings,
        carry_bound_settings,
    )
except ImportError:
    # An older fi_instrumentation.instrumentation beside this module, as above.
    def apply_settings(spans: Any) -> Any:
        return spans

    def bind_settings(resource: Any, config: Any, given: bool) -> None:
        return None

    def carry_bound_settings(source: Any, target: Any) -> None:
        return None

logger = logging.getLogger(__name__)

PROJECT_NAME = "project_name"
PROJECT_TYPE = "project_type"
PROJECT_VERSION_NAME = "project_version_name"
PROJECT_VERSION_ID = "project_version_id"
EVAL_TAGS = "eval_tags"
METADATA = "metadata"

CONTENT_TYPE = "Content-Type"
AUTHORIZATION = "authorization"


class Transport(str, Enum):
    GRPC = "grpc"
    HTTP = "http"


class SemanticConvention(str, Enum):
    """
    Semantic convention selector recorded on the provider's resource.

    This describes the convention emitted by the application or framework; it
    does not rewrite, rename, or add span attributes.
    - FI: Future AGI native convention (default)
    - OTEL_GENAI: OpenTelemetry GenAI SIG convention
    - OPENINFERENCE: OpenInference convention
    - OPENLLMETRY: OpenLLMetry convention
    """
    FI = "fi"
    OTEL_GENAI = "otel_genai"
    OPENINFERENCE = "openinference"
    OPENLLMETRY = "openllmetry"


SEMANTIC_CONVENTION = "semantic_convention"


# Neither membership nor registration order keeps a provider alive. WeakSet
# iteration is unordered, so retain a weak sequence index for SDK selection.
_registered_tracer_providers: weakref.WeakSet[_TracerProvider] = weakref.WeakSet()
_provider_registration_order: weakref.WeakKeyDictionary[_TracerProvider, int] = (
    weakref.WeakKeyDictionary()
)
_provider_registration_sequence = count()
_provider_registry_lock = threading.RLock()
_skills_processor_lock = threading.RLock()
_skills_processor_failure_logged = False


def get_registered_tracer_providers() -> Tuple[_TracerProvider, ...]:
    """Snapshot providers returned by register(), oldest to newest (latest last).

    Only live providers are included, including non-global providers. The registry itself holds only weak
    references; callers should not retain this snapshot longer than necessary.
    Providers constructed directly, without register(), are not discoverable here.
    """
    with _provider_registry_lock:
        return tuple(sorted(
            _registered_tracer_providers,
            key=lambda provider: _provider_registration_order[provider],
        ))


def is_tracer_provider_shutdown(provider: object) -> bool:
    """Whether this traceAI provider has entered shutdown, even if still global."""
    with _provider_registry_lock:
        return isinstance(provider, TracerProvider) and provider._shutdown_started


def _install_skills_processor(provider: _TracerProvider) -> None:
    """Optionally use the SDK's processor, without making it a dependency.

    The marker is shared with fi.telemetry's lazy self-installation. Install only
    after register() has replaced the default exporter processor.
    """
    global _skills_processor_failure_logged
    with _skills_processor_lock:
        if getattr(provider, "_futureagi_skills_processor", None):
            return
        try:
            from fi.telemetry._otel import mode
            from fi.telemetry.processor import (
                INSTALL_LOCK,
                FutureAGISkillsSpanProcessor,
            )

            # Share the SDK's lock as well as its marker, including when its
            # lazy installer races this explicit opt-in. Programmatic mode wins
            # over the environment; load_only/off must not install a processor.
            with INSTALL_LOCK:
                if mode() == "on" and not getattr(provider, "_futureagi_skills_processor", None):
                    processor = FutureAGISkillsSpanProcessor()
                    provider.add_span_processor(processor)
                    provider._futureagi_skills_processor = processor
        except Exception:
            # Older or absent SDKs, and bridge failures, must not break tracing.
            # Do not log exception text: it may contain application data.
            if not _skills_processor_failure_logged:
                logger.debug("Optional Future AGI skills processor unavailable")
                _skills_processor_failure_logged = True


def register(
    *,
    project_name: Optional[str] = None,
    project_type: Optional[ProjectType] = ProjectType.EXPERIMENT,
    project_version_name: Optional[str] = None,
    eval_tags: Optional[List[EvalTag]] = None,
    metadata: Optional[Dict[str, Any]] = None,
    batch: bool = True,
    set_global_tracer_provider: bool = False,
    headers: Optional[Dict[str, str]] = None,
    verbose: bool = True,
    transport: Transport = Transport.HTTP,
    semantic_convention: SemanticConvention = SemanticConvention.FI,
    max_queue_size: Optional[int] = None,
    schedule_delay_millis: Optional[float] = None,
    max_export_batch_size: Optional[int] = None,
    export_timeout_millis: Optional[float] = None,
    span_exporter: Optional[SpanExporter] = None,
    timeout: Optional[float] = None,
    sampler: Optional[Sampler] = None,
    span_limits: Optional[SpanLimits] = None,
    attachment_config: Optional["AttachmentConfig"] = None,
    trace_config: Optional["TraceConfig"] = None,
    skills_processor: bool = False,
    max_request_bytes: Optional[int] = None,
) -> _TracerProvider:
    """Configure and return a Future AGI `TracerProvider`.

    Span processors added later with `add_span_processor` run next to the Future AGI
    exporter, not in place of it. To export somewhere else instead, pass `span_exporter`.

    All tuning args below default to `None`, meaning the corresponding OpenTelemetry
    environment variable / upstream default applies (no behavior change when unset);
    `max_request_bytes` falls back to `FI_OTLP_HTTP_MAX_REQUEST_BYTES`, then 15 MiB.

    Args:
        project_name, project_type, project_version_name, eval_tags, metadata:
            Future AGI project/eval configuration. Eval tags are checked with Future AGI
            here and when an `EvalTag` is made; `FI_SETUP_TIMEOUT` (seconds, default 60)
            limits how long each request waits for a connection, and then for the answer.
        batch (bool): Use `BatchSpanProcessor` (default) vs `SimpleSpanProcessor`.
        set_global_tracer_provider (bool): Register as the global OTel provider.
        headers (dict): Extra headers sent to the collector.
        verbose (bool): Print configuration details to stderr.
        transport (Transport): HTTP (default) or gRPC.
        semantic_convention (SemanticConvention): Resource selector describing the
            emitted convention; does not convert span attributes.

        Batch processor tuning (ignored unless `batch=True`):
        max_queue_size (int): Max spans buffered before overflow drops
            (`OTEL_BSP_MAX_QUEUE_SIZE`, upstream default 2048).
        schedule_delay_millis (float): Delay between exports, in **milliseconds**.
        max_export_batch_size (int): Max spans per export batch (upstream default 512).
        export_timeout_millis (float): Batch export timeout, in **milliseconds**.

        Exporter tuning (used only when `span_exporter` is not provided):
        span_exporter (SpanExporter): Pre-built exporter; bypasses the default one
            (and `timeout` and `max_request_bytes` below; `timeout` is still checked).
            A caller-supplied exporter is used as given, with no wrapper added. One that
            is itself an `HTTPSpanExporter`, or wraps one (e.g.
            `StrandsSpanExporter(HTTPSpanExporter())`), splits batches with its own limit
            and may drop oversize spans; only exporters that are not `HTTPSpanExporter`
            (gRPC or other classes) are unchanged.
        timeout (float): Per-export timeout, in **seconds** (note: seconds here vs
            milliseconds for the batch params above). A number, also as text such as
            `"5"`. For a value that is not a number of seconds, 0 or more, the default is
            used, with one warning. The longest limit is 1000000000. `init()` reads it the same way, for every destination.
        max_request_bytes (int): Largest uncompressed OTLP/HTTP request body, in bytes,
            the default HTTP exporter sends. A larger batch is split at span boundaries.
            Overrides `FI_OTLP_HTTP_MAX_REQUEST_BYTES`; default 15 MiB. Not used by gRPC.

        Provider tuning:
        sampler (Sampler): Head sampler (e.g. `TraceIdRatioBased`) to shed volume.
        span_limits (SpanLimits): Caps on attributes/events/links per span.
        skills_processor (bool): Opt in to installing fi.telemetry's runtime
            attribute processor when the optional Future AGI SDK is available.
            Defaults to False; it leaves the exporter and service.name unchanged.

    The returned provider is discoverable through get_registered_tracer_providers()
    even when it is not global. That registry does not keep providers alive.
    """

    # The exporter checks it again; a caller's own exporter does not, so a bad value is reported here.
    _check_export_timeout(timeout)
    remember_configured_keys()

    eval_tags = eval_tags or []
    metadata = metadata or {}
    if trace_config is not None:
        from fi_instrumentation.instrumentation.config import as_trace_config

        trace_config = as_trace_config(trace_config, "trace_config")

    if eval_tags:
        for tag in eval_tags:
            if isinstance(tag.eval_name, EvalName):
                tag.eval_name = tag.eval_name.value
        eval_tags = prepare_eval_tags(eval_tags)

    if project_type == ProjectType.OBSERVE:
        if eval_tags:
            raise ValidationError("Eval tags are not allowed for project type OBSERVE")
        if project_version_name:
            raise ValidationError(
                "Project Version Name not allowed for project type OBSERVE"
            )

    project_name = project_name or get_env_project_name()
    project_version_name = project_version_name or get_env_project_version_name()
    project_version_id = str(uuid.uuid4())

    custom_eval_names = [tag["custom_eval_name"] for tag in eval_tags]

    # Check for duplicate custom eval names
    if len(custom_eval_names) != len(set(custom_eval_names)):
        raise ValidationError("Duplicate custom eval names are not allowed")

    custom_eval_exists = check_custom_eval_config_exists(
        project_name=project_name,
        project_type=project_type.value,
        eval_tags=eval_tags,
    )

    if custom_eval_exists:
        raise ValidationError(
            "Custom eval configuration already exists for this project"
        )

    resource_attributes = {
        PROJECT_NAME: project_name,
        PROJECT_TYPE: project_type.value,
        PROJECT_VERSION_NAME: project_version_name,
        PROJECT_VERSION_ID: project_version_id,
        EVAL_TAGS: json.dumps(eval_tags),
        METADATA: json.dumps(metadata),
        SEMANTIC_CONVENTION: semantic_convention.value,
    }

    resource = OTELResourceDetector().detect().merge(Resource(attributes=resource_attributes))

    # Only forward provider tuning when set, so unset -> upstream env/default.
    provider_kwargs: Dict[str, Any] = {}
    if sampler is not None:
        provider_kwargs["sampler"] = sampler
    if span_limits is not None:
        provider_kwargs["span_limits"] = span_limits

    tracer_provider = TracerProvider(
        resource=resource, verbose=False, id_generator=UuidIdGenerator(),
        transport=transport, _fi_temporary_default=True, **provider_kwargs,
    )
    span_processor: SpanProcessor
    if batch:
        span_processor = BatchSpanProcessor(
            span_exporter=span_exporter,
            headers=headers,
            transport=transport,
            max_queue_size=max_queue_size,
            schedule_delay_millis=schedule_delay_millis,
            max_export_batch_size=max_export_batch_size,
            export_timeout_millis=export_timeout_millis,
            timeout=timeout,
            max_request_bytes=max_request_bytes,
        )
    else:
        batch_only = {
            "max_queue_size": max_queue_size,
            "schedule_delay_millis": schedule_delay_millis,
            "max_export_batch_size": max_export_batch_size,
            "export_timeout_millis": export_timeout_millis,
        }
        ignored = [name for name, value in batch_only.items() if value is not None]
        if ignored:
            warnings.warn(
                f"batch=False: ignoring batch-only tuning {ignored}; "
                "these apply only to BatchSpanProcessor.",
                stacklevel=2,
            )
        span_processor = SimpleSpanProcessor(
            span_exporter=span_exporter,
            headers=headers,
            transport=transport,
            timeout=timeout,
            max_request_bytes=max_request_bytes,
        )
    # Replaces the default the provider added on construction. This processor is not marked as a
    # default: a later add_span_processor() call adds next to it, as in upstream OpenTelemetry.
    tracer_provider.add_span_processor(span_processor)

    # Attachment control-plane configuration is independent of OTLP. OFF returns
    # the null object: no transport, thread, timer, fork hook or bootstrap request.
    from fi_instrumentation.attachments import AttachmentConfig, AttachmentSpanProcessor, create_attachment_manager
    from fi_instrumentation.instrumentation.config import TraceConfig

    tracer_provider.trace_config = trace_config or TraceConfig()
    bind_settings(tracer_provider.resource, tracer_provider.trace_config, given=trace_config is not None)
    attachment_config = attachment_config or AttachmentConfig()
    tracer_provider.attachment_manager = create_attachment_manager(
        config=attachment_config, trace_config=tracer_provider.trace_config,
        project_name=project_name, project_type=project_type.value,
        headers=_with_fi_auth_headers(headers) if attachment_config.enabled else None,
    )
    if tracer_provider.attachment_manager.status().state != "disabled":
        tracer_provider.add_span_processor(AttachmentSpanProcessor(tracer_provider.attachment_manager))

    if skills_processor:
        _install_skills_processor(tracer_provider)

    if set_global_tracer_provider:
        trace_api.set_tracer_provider(tracer_provider)
        global_provider_msg = (
            "|  \n"
            "|  `register` has set this TracerProvider as the global OpenTelemetry default.\n"
            "|  To disable this behavior, call `register` with "
            "`set_global_tracer_provider=False`.\n"
        )
    else:
        global_provider_msg = ""
    _reach_of_settings(tracer_provider, trace_config, set_global_tracer_provider)

    tracer_provider.setup_signal_handlers()

    details = tracer_provider._tracing_details()
    if verbose:
        print(f"{details}" f"{global_provider_msg}", file=sys.stderr)

    with _provider_registry_lock:
        # The global setter may already have exposed this object to shutdown.
        if not tracer_provider._shutdown_started:
            _provider_registration_order[tracer_provider] = next(_provider_registration_sequence)
            _registered_tracer_providers.add(tracer_provider)
    return tracer_provider


def _sends_to_future_agi(provider: Any) -> bool:
    """Whether a processor of ``provider`` exports to Future AGI, itself or in the exporter it wraps."""
    for processor in getattr(getattr(provider, "_active_span_processor", None), "_span_processors", ()):
        exporter = getattr(processor, "span_exporter", None)
        if exporter is None:
            exporter = getattr(getattr(processor, "_batch_processor", None), "_exporter", None)
        if any(isinstance(sent_by, (HTTPSpanExporter, GRPCSpanExporter))
               for sent_by in (exporter, getattr(exporter, "exporter", None))):
            return True
    return False


def _reach_of_settings(provider: Any, trace_config: Any, asked_for_global: bool) -> None:
    """``register(trace_config=...)`` holds for ``provider``; say so when tracing goes through another one.

    Without settings of its own ``provider`` can lack those that code gave to the zero-code agent.
    """
    from fi_instrumentation.instrumentation._configured_keys import _zero_code_start
    from fi_instrumentation.instrumentation._export_settings import lacks, settings_of

    if _zero_code_start.get():
        return  # the agent's own call
    # Not loaded for this: without it, or while another thread still loads it, the zero-code agent does not run.
    ask_agent = getattr(sys.modules.get("fi_instrumentation.auto._manager"), "settings_of_register", None)
    if ask_agent is not None and ask_agent(provider, trace_config):
        return
    first = trace_api.get_tracer_provider()
    if (trace_config is not None and asked_for_global and first is not provider and _sends_to_future_agi(first)
            and lacks(settings_of(first), trace_config)):
        logger.warning(
            "register(): the global tracer provider was set before and stays. trace_config holds for the spans of "
            "the provider that this call returns, not for those of the global one."
        )


class TracerProvider(_TracerProvider):
    """
    An extension of `opentelemetry.sdk.trace.TracerProvider` with Future AGI aware defaults.

    Extended keyword arguments are documented in the `Args` section. For further documentation, see
    the OpenTelemetry documentation at https://opentelemetry.io/docs/specs/otel/trace/sdk/.

    On construction a default `SimpleSpanProcessor` is added, exporting over `transport`.
    The collector endpoint is inferred from `transport` and the `FI_TRACES_URL` (else `FI_BASE_URL`)/`FI_GRPC_URL`
    environment variables. The first `add_span_processor` call replaces the default; later calls
    add processors next to it. The provider `register()` returns has no such default: processors
    added to it run next to its exporter. In addition to the arguments below, all upstream
    `opentelemetry.sdk.trace.TracerProvider` keyword arguments (`sampler`, `resource`,
    `span_limits`, `id_generator`, ...) are accepted and forwarded.

    Args:
        transport (Transport): Transport (HTTP or gRPC) used for the default exporter.
        verbose (bool): If True, configuration details will be printed to stderr.
    """

    def __init__(
        self,
        *args: Any,
        verbose: bool = True,
        transport: Transport = Transport.HTTP,
        **kwargs: Any,
    ):
        self._shutdown_started = False
        temporary = kwargs.pop("_fi_temporary_default", False)
        if "shutdown_on_exit" not in kwargs:
            kwargs["shutdown_on_exit"] = True

        sig = _get_class_signature(_TracerProvider)
        bound_args = sig.bind_partial(*args, **kwargs)
        bound_args.apply_defaults()
        if bound_args.arguments.get("resource") is None:
            bound_args.arguments["resource"] = Resource.create(
                {
                    PROJECT_NAME: get_env_project_name(),
                    PROJECT_TYPE: ProjectType.EXPERIMENT.value,
                    PROJECT_VERSION_NAME: get_env_project_version_name(),
                }
            )
        super().__init__(*bound_args.args, **bound_args.kwargs)

        self._default_processor = False


        if transport == Transport.HTTP:
            endpoint = get_env_traces_endpoint()
            parsed_url, endpoint = _normalized_endpoint(endpoint)
            exporter: SpanExporter = HTTPSpanExporter(endpoint=endpoint)
        elif transport == Transport.GRPC:
            if not _GRPC_INSTALLED:
                raise RuntimeError(
                    "gRPC transport is not available. "
                    'Please install the gRPC dependencies with: pip install "fi-instrumentation-otel[grpc]"'
                )
            endpoint = get_env_grpc_collector_endpoint()
            exporter: SpanExporter = GRPCSpanExporter(endpoint=endpoint, **({"_fi_temporary": True} if temporary else {}))
        else:
            raise ValueError(f"Invalid transport: {transport}")

        self.add_span_processor(SimpleSpanProcessor(span_exporter=exporter))
        self._default_processor = True
        if verbose:
            print(self._tracing_details(), file=sys.stderr)

    def add_span_processor(self, *args: Any, **kwargs: Any) -> None:
        """
        Registers a new `SpanProcessor` for this `TracerProvider`.

        On a `TracerProvider` constructed directly, the first call replaces the default
        `SimpleSpanProcessor` added on construction. Any other processor is kept, including the
        one `register()` adds: the new processor runs next to it, as in upstream OpenTelemetry.
        """

        if self._default_processor:
            self._active_span_processor.shutdown()
            self._active_span_processor._span_processors = tuple()
            self._default_processor = False
        return super().add_span_processor(*args, **kwargs)

    def _handle_fork(self) -> None:
        """Read what belongs to the process again, in the child of a fork. OpenTelemetry 1.44 and newer call this.

        They read it in a thread pool. The lock of all thread pools can still be taken at this moment, and the child
        would wait for ever. So the detectors run here, one after the other. Nothing may load the thread pools for
        this earlier either: gevent and eventlet have to patch the program first.
        """
        from opentelemetry.sdk.resources import _build_resource_detectors

        self._tracers_lock = threading.Lock()
        resource = Resource.get_empty()
        for detector in _build_resource_detectors():
            if not detector.is_process_dependent():
                continue
            try:
                resource = resource.merge(detector.detect())
            except Exception:
                logger.warning("Resource detector %s failed after a fork", type(detector).__name__, exc_info=True)
        self._update_resource(resource)

    def _update_resource(self, resource: Resource) -> None:
        """OpenTelemetry puts a new resource in the place of the old one. The settings of register() are kept on it."""
        before = self._resource
        try:
            super()._update_resource(resource)
        finally:
            carry_bound_settings(before, self._resource)

    def _tracing_details(self) -> str:
        project = self.resource.attributes.get(PROJECT_NAME)
        project_type = self.resource.attributes.get(PROJECT_TYPE)
        project_version_name = self.resource.attributes.get(PROJECT_VERSION_NAME)
        eval_tags = self.resource.attributes.get(EVAL_TAGS)

        processor_name: Optional[str] = None
        endpoint: Optional[str] = None
        transport: Optional[str] = None
        headers: Optional[Union[Dict[str, str], str]] = None

        if self._active_span_processor:
            if processors := self._active_span_processor._span_processors:
                if len(processors) == 1:
                    span_processor = self._active_span_processor._span_processors[0]
                    if exporter := getattr(span_processor, "span_exporter", None):
                        processor_name = span_processor.__class__.__name__
                        endpoint = getattr(exporter, "_endpoint", None)
                        transport = _exporter_transport(exporter)
                        headers = _printable_headers(getattr(exporter, "_headers", {}) or {})
                else:
                    processor_name = "Multiple Span Processors"
                    endpoint = "Multiple Span Exporters"
                    transport = "Multiple Span Exporters"
                    headers = "Multiple Span Exporters"

        if os.name == "nt":
            details_header = "OpenTelemetry Tracing Details"
        else:
            details_header = "🔭 OpenTelemetry Tracing Details 🔭"

        configuration_msg = "|  Using a default SpanProcessor. `add_span_processor` will overwrite this default.\n"

        details_msg = (
            f"{details_header}\n"
            f"|  FI Project: {project}\n"
            f"|  FI Project Type: {project_type}\n"
            f"|  FI Project Version Name: {project_version_name}\n"
            f"|  Span Processor: {processor_name}\n"
            f"|  Collector Endpoint: {endpoint}\n"
            f"|  Transport: {transport}\n"
            f"|  Transport Headers: {headers}\n"
            f"|  Eval Tags: {eval_tags}\n"
            "|  \n"
            f"{configuration_msg if self._default_processor else ''}"
        )
        return details_msg

    def shutdown(self) -> None:
        """Override shutdown to force flush first"""
        # Stop advertising this destination before a slow flush or shutdown.
        # A strong reference held by the application does not imply liveness.
        with _provider_registry_lock:
            self._shutdown_started = True
            _registered_tracer_providers.discard(self)
            _provider_registration_order.pop(self, None)
        # Force flush to ensure all processors export their spans
        if hasattr(self, "force_flush"):
            try:
                self.force_flush(timeout_millis=5000)
            except Exception as e:
                print(f"Error during force flush: {e}", file=sys.stderr)

        # Call the parent shutdown method
        super().shutdown()

    def setup_signal_handlers(self):
        """Register normal-exit cleanup without changing application signal policy.

        Applications that handle termination signals can explicitly flush or
        shut down their provider in their own handler. Default SIGTERM does not
        run Python's atexit handlers.
        """
        atexit.register(self.shutdown)
        return self


def _auto_set_ok_status(span: Any) -> None:
    """
    Auto-set OK status on spans that have UNSET status and no error events.

    Called in SpanProcessor.on_end() before the span is exported. At this point
    the span is no longer recording so we set _status directly.
    """
    if not hasattr(span, "status"):
        return
    if span.status.status_code != StatusCode.UNSET:
        return
    has_error = any(
        event.name in ("exception", "error")
        for event in (getattr(span, "events", None) or [])
    )
    if not has_error:
        span._status = Status(StatusCode.OK)


def _build_default_exporter(
    transport: Transport,
    headers: Optional[Dict[str, str]],
    timeout: Optional[float],
    max_request_bytes: Optional[int] = None,
) -> SpanExporter:
    """Build the default OTLP exporter for `transport` (endpoint from env).

    `max_request_bytes` applies to the HTTP exporter only; gRPC exports are not split by size.
    """
    if transport == Transport.HTTP:
        _, endpoint = _normalized_endpoint(get_env_traces_endpoint())
        return HTTPSpanExporter(
            endpoint=endpoint, headers=headers, timeout=timeout, max_request_bytes=max_request_bytes
        )
    if transport == Transport.GRPC:
        endpoint = get_env_grpc_collector_endpoint()
        return GRPCSpanExporter(endpoint=endpoint, headers=headers, timeout=timeout)
    raise ValueError(f"Invalid transport: {transport}")


class SimpleSpanProcessor(_SimpleSpanProcessor):
    """
    Simple SpanProcessor implementation.

    SimpleSpanProcessor is an implementation of `SpanProcessor` that passes ended spans directly to
    the configured `SpanExporter`.

    Args:
        span_exporter (SpanExporter, optional): The `SpanExporter` to which ended spans will be
            passed. If not provided, a default OTLP exporter is created for `transport`; its
            collector endpoint is taken from the `FI_TRACES_URL` (else `FI_BASE_URL`)/`FI_GRPC_URL` environment
            variables.
        headers (dict, optional): Optional headers to include in the request to the collector.
            If not provided, the `FI_API_KEY` and `FI_SECRET_KEY`
            environment variable will be used.
        transport (Transport, optional): Transport (HTTP or gRPC) used for the default exporter.
        timeout (float, optional): Per-export timeout in seconds for the default exporter.
        max_request_bytes (int, optional): Largest uncompressed request body of the default
            HTTP exporter (see `HTTPSpanExporter`). Not used by gRPC or a `span_exporter` you pass.
    """

    def __init__(
        self,
        span_exporter: Optional[SpanExporter] = None,
        headers: Optional[Dict[str, str]] = None,
        transport: Transport = Transport.HTTP,
        timeout: Optional[float] = None,
        max_request_bytes: Optional[int] = None,
    ):
        self._active_spans = {}
        self._shutdown_lock = threading.Lock()

        if span_exporter is None:
            span_exporter = _build_default_exporter(transport, headers, timeout, max_request_bytes)

        super().__init__(span_exporter)

    def on_start(self, span: Any, parent_context: Optional[Any] = None) -> None:
        """Track span when it starts"""
        if hasattr(span, "context") and hasattr(span.context, "span_id"):
            raw_limit = os.getenv(FI_MAX_ACTIVE_SPANS_TRACKED, DEFAULT_MAX_ACTIVE_SPANS_TRACKED)
            try:
                max_active_spans_tracked = max(0, int(raw_limit))
            except (ValueError, TypeError):
                max_active_spans_tracked = int(DEFAULT_MAX_ACTIVE_SPANS_TRACKED)
            if len(self._active_spans) >= max_active_spans_tracked:
                return
            self._active_spans[span.context.span_id] = span

        super().on_start(span, parent_context)

    def on_end(self, span: Any) -> None:
        """Auto-set OK status for UNSET spans and remove from tracking."""
        _auto_set_ok_status(span)
        self.stop_tracking(span)
        super().on_end(span)

    def stop_tracking(self, span: Any) -> None:
        """Release a span that ended, so shutdown() does not report it as still open."""
        if hasattr(span, "context") and hasattr(span.context, "span_id"):
            self._active_spans.pop(span.context.span_id, None)

    def shutdown(self) -> None:
        """Override shutdown to ensure all active spans get exported"""
        try:
            with self._shutdown_lock:
                if self._active_spans:
                    logger.warning("Ending %d active spans during shutdown", len(self._active_spans))
                    active_spans = list(self._active_spans.values())

                    for span in active_spans:
                        if hasattr(span, "is_recording") and span.is_recording():
                            try:
                                span.set_attribute("gen_ai.span.leaked", True)
                                span.end()
                            except Exception:
                                pass

                    self._active_spans.clear()
        finally:
            super().shutdown()


class BatchSpanProcessor(_BatchSpanProcessor):
    """
    Batch SpanProcessor implementation.

    `BatchSpanProcessor` is an implementation of `SpanProcessor` that batches ended spans and
    pushes them to the configured `SpanExporter`.

    `BatchSpanProcessor` is configurable with the following environment variables which correspond
    to constructor parameters:

    - :envvar:`OTEL_BSP_SCHEDULE_DELAY`
    - :envvar:`OTEL_BSP_MAX_QUEUE_SIZE`
    - :envvar:`OTEL_BSP_MAX_EXPORT_BATCH_SIZE`
    - :envvar:`OTEL_BSP_EXPORT_TIMEOUT`

    Args:
        span_exporter (SpanExporter, optional): The `SpanExporter` to which ended spans will be
            passed. If not provided, a default OTLP exporter is created for `transport`; its
            collector endpoint is taken from the `FI_TRACES_URL` (else `FI_BASE_URL`)/`FI_GRPC_URL` environment
            variables.
        headers (dict, optional): Optional headers to include in the request to the collector.
            If not provided, the `FI_API_KEY` and `FI_SECRET_KEY`
            environment variable will be used.
        transport (Transport, optional): Transport (HTTP or gRPC) used for the default exporter.
        max_queue_size (int, optional): The maximum queue size.
        schedule_delay_millis (float, optional): The delay between two consecutive exports in
            milliseconds.
        max_export_batch_size (int, optional): The maximum batch size.
        export_timeout_millis (float, optional): The batch export timeout in milliseconds.
        timeout (float, optional): Per-export timeout in seconds for the default exporter.
        max_request_bytes (int, optional): Largest uncompressed request body of the default
            HTTP exporter (see `HTTPSpanExporter`). Not used by gRPC or a `span_exporter` you pass.
    """

    def __init__(
        self,
        span_exporter: Optional[SpanExporter] = None,
        headers: Optional[Dict[str, str]] = None,
        transport: Transport = Transport.HTTP,
        max_queue_size: Optional[int] = None,
        schedule_delay_millis: Optional[float] = None,
        max_export_batch_size: Optional[int] = None,
        export_timeout_millis: Optional[float] = None,
        timeout: Optional[float] = None,
        max_request_bytes: Optional[int] = None,
    ):
        if span_exporter is None:
            span_exporter = _build_default_exporter(transport, headers, timeout, max_request_bytes)

        super().__init__(
            span_exporter,
            max_queue_size=max_queue_size,
            schedule_delay_millis=schedule_delay_millis,
            max_export_batch_size=max_export_batch_size,
            export_timeout_millis=export_timeout_millis,
        )

    def on_end(self, span: Any) -> None:
        """Auto-set OK status for UNSET spans before batching."""
        _auto_set_ok_status(span)
        super().on_end(span)


_CREDENTIAL_HEADERS = (AUTHORIZATION, "x-api-key", "x-secret-key")
_FI_KEY_HEADER_NAMES = ("x-api-key", "x-secret-key")


def _is_blank(value: Any) -> bool:
    """None, or a str/bytes value that is empty after stripping whitespace."""
    if value is None:
        return True
    if isinstance(value, (bytes, bytearray)):
        return not bytes(value).strip()
    return not str(value).strip()


def _with_fi_auth_headers(headers: Any, add_env_keys: bool = True) -> Dict[str, Any]:
    """Lower-case explicit headers and add the FI_API_KEY/FI_SECRET_KEY pair once.

    The environment pair is added only when ``add_env_keys`` is true, which the
    exporters set for a Future AGI endpoint; a collector the user chose does not
    receive the Future AGI keys.

    Explicit credentials win: the environment pair is added only when no
    Authorization, X-Api-Key or X-Secret-Key header was passed. A credential
    header with an empty value is dropped rather than treated as a credential,
    so an empty Authorization no longer hides valid environment keys. Keys are
    lower-cased on both sides, so the request carries no case-variant
    duplicates such as ``x-api-key`` and ``X-Api-Key``.
    """
    pairs = () if not headers else (headers.items() if isinstance(headers, Mapping) else headers)
    merged: Dict[str, Any] = {}
    for key, value in pairs:
        name = (key.decode() if isinstance(key, bytes) else str(key)).lower()
        # Skip a blank credential before collapsing case variants, so an empty
        # duplicate cannot erase an explicit one and pull in the env pair.
        if name in _CREDENTIAL_HEADERS and _is_blank(value):
            continue
        merged[name] = value
    if add_env_keys and not any(name in merged for name in _CREDENTIAL_HEADERS):
        auth_header = get_env_fi_auth_header()
        if auth_header:
            merged.update({k.lower(): v for k, v in auth_header.items()})
    remember_send_keys(merged.get("x-secret-key"), merged.get("x-api-key"))
    return merged


_AMBIENT_HEADER_ENV_VARS = ("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS")
_MISSING = object()


def _ambient_headers() -> dict[str, str]:
    """Headers named by the OTLP environment variables, keyed by lower-case name.

    Upstream OpenTelemetry exporters read these when they are built (and, from
    1.4x, merge them under the headers passed in). They are meant for the
    collector the user configured, which is not necessarily Future AGI.
    """
    found: dict[str, str] = {}
    for var in reversed(_AMBIENT_HEADER_ENV_VARS):
        raw = os.environ.get(var)
        if raw:
            found.update({k.lower(): v for k, v in _parse_env_headers_quietly(raw).items()})
    return found


class _DropRecords(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return False


_PARSER_LOG_LOCK = threading.Lock()


def _parse_env_headers_quietly(raw: str) -> Mapping[str, str]:
    """``opentelemetry.util.re.parse_env_headers`` (liberal) without its log records: for a pair it cannot read it logs the whole
    environment value, and the value can hold a key."""
    from opentelemetry.util.re import parse_env_headers

    parser_log = logging.getLogger("opentelemetry.util.re")
    silence = _DropRecords()
    with _PARSER_LOG_LOCK:
        parser_log.addFilter(silence)
        try:
            return parse_env_headers(raw, liberal=True)
        finally:
            parser_log.removeFilter(silence)


def _folds_to_key_header(name: str) -> bool:
    """Whether ``name`` is a Future AGI key header once case is dropped and ``_`` is read as ``-`` (servers that fold them)."""
    return name.strip().lower().replace("_", "-") in _FI_KEY_HEADER_NAMES


def _materialize_headers(headers: Any, lower: bool = False) -> dict[str, Any] | None:
    """The caller's headers read once into a dict (None when there are none).

    Accepts a mapping, a sequence or one-shot iterator of pairs, or the comma-separated
    ``name=value`` string gRPC exporters take. With ``lower`` the names are lower-cased, as
    gRPC requires; values are untouched, and entries whose value is None are left out.
    """
    if headers is None:
        return None
    if isinstance(headers, str):
        from opentelemetry.util.re import parse_env_headers

        pairs: Any = parse_env_headers(headers, liberal=True).items()
    else:
        pairs = headers.items() if isinstance(headers, Mapping) else headers
    result: dict[str, Any] = {}
    given: dict[str, str] = {}  # lower-case name -> the name as it appears in result
    for key, value in pairs:
        if value is None:
            continue
        name = key.decode() if isinstance(key, bytes) else str(key)
        folded = name.lower()
        if folded in given:
            # Names that differ only in case are one header: a blank duplicate does not replace a value
            # that was given, and a given value replaces an earlier blank one.
            if _is_blank(value):
                continue
            del result[given[folded]]
        result[folded if lower else name] = value
        given[folded] = folded if lower else name
    return result or None


def _caller_headers(headers: Any) -> dict[str, Any]:
    """The headers a caller passed to an exporter, keyed by lower-case name.

    Read by the same rules as ``_materialize_headers``: names that differ only in case are one header,
    a blank duplicate does not replace a given value, and a value of None is left out.
    """
    return _materialize_headers(headers, lower=True) or {}


class UnsupportedFutureAGIEndpointError(ValueError):
    """Future AGI credentials are refused for an endpoint, a channel or a client.

    ``code`` names the reason: ``disputed_authority``, ``empty_authority``, ``insecure_futureagi_http``,
    ``insecure_futureagi_grpc``, ``insecure_self_hosted_target``, ``proxied``, ``unverified_endpoint`` or
    ``key_header_in_environment``. The message names no value and ends with its code, as ``(code <code>)``.
    """

    def __init__(self, message: str, code: str | None = None):
        if code and f"(code {code})" not in message:
            message = f"{message} (code {code})"
        super().__init__(message)
        self.code = code


# About 31 years. Sockets and gRPC count in nanoseconds and fail on a wait that ends more than some 290 years away or after 2262.
_MOST_SECONDS = 1_000_000_000


def _seconds(value: Any) -> int | float | None:
    """``value`` as a builtin int (for a ``numbers.Integral``) or float, the types a socket timeout takes, or None.

    A number is any ``numbers.Real`` other than bool (int, float, ``fractions.Fraction``, numpy integer and
    floating types), a ``decimal.Decimal``, or a text that ``float`` reads, such as ``"5"`` or ``" 2.5 "``.
    One above ``_MOST_SECONDS`` is read as ``_MOST_SECONDS``. One below 0, infinity and nan are None.
    """
    if isinstance(value, bool) or not isinstance(value, (numbers.Real, Decimal, str)):
        return None
    try:
        number = float(value)
    except OverflowError:  # a whole number or a fraction that is too large for a float
        return _MOST_SECONDS if value > 0 else None
    except (TypeError, ValueError):
        return None
    if not 0 <= number < float("inf"):  # also for nan
        return None
    if number > _MOST_SECONDS:
        return _MOST_SECONDS
    return int(value) if isinstance(value, numbers.Integral) else number


_bad_timeout_warned = False


def _check_export_timeout(timeout: Any) -> Optional[Union[int, float]]:
    """Return an exporter timeout as a builtin int or float, or None for the default.

    None and a blank text are the default: OpenTelemetry then reads ``OTEL_EXPORTER_OTLP_TIMEOUT``. 0 is passed on: over
    gRPC, and over HTTP with OpenTelemetry 1.29.0, it is the default too, but the newest releases use it as given over HTTP.
    Any other value that is not a usable number of seconds (see ``_seconds``) uses the default, with one warning per
    process that names no value, because OpenTelemetry would keep such a value and then fail every export.
    """
    global _bad_timeout_warned
    if timeout is None or (isinstance(timeout, str) and not timeout.strip()):
        return None
    seconds = _seconds(timeout)
    if seconds is None and not _bad_timeout_warned:
        _bad_timeout_warned = True
        logger.warning(
            "The exporter timeout is not a number of seconds, 0 or more, so the default is used: "
            "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT or OTEL_EXPORTER_OTLP_TIMEOUT, else 10 seconds."
        )
    return seconds


_HOST_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
_PLAIN_GRPC_TARGET = re.compile(r"([A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::([0-9]{1,5}))?")


def _normalize_host(host: str | None) -> str | None:
    """A host name in one comparable form, or None when it is not a plain ASCII DNS name or address.

    Lower case, one trailing dot removed, labels of letters, digits and hyphens only. A name
    that does not normalise matches nothing.
    """
    if not host or not host.isascii():
        return None
    host = host.lower().removesuffix(".")
    if host.startswith("[") and host.endswith("]"):
        return host if re.fullmatch(r"\[[0-9a-f:.]+\]", host) else None
    labels = host.split(".")
    return host if host and all(_HOST_LABEL.fullmatch(label) for label in labels) else None


_DOT_FORMS = "\u3002\uff0e\uff61"


def _host_forms(token: str) -> set[str]:
    """The spellings of one host token a client may resolve: unescaped, width-folded, dots unified, ``xn--`` labels decoded."""
    import unicodedata

    forms: set[str] = set()
    for variant in {token, unquote(token), unicodedata.normalize("NFKC", token), unicodedata.normalize("NFKC", unquote(token))}:
        text = variant.lower()
        for dot in _DOT_FORMS:
            text = text.replace(dot, ".")
        text = text.rstrip(".")
        forms.add(text)
        decoded = []
        for label in text.split("."):
            if label.startswith("xn--"):
                try:
                    label = unicodedata.normalize("NFKC", label[4:].encode("ascii").decode("punycode")).lower()
                except (UnicodeError, ValueError):
                    pass
            decoded.append(label)
        forms.add(".".join(decoded))
    return forms


def _names_future_agi_host(endpoint: str, grpc: bool = False) -> bool:
    """True when the host of ``endpoint``, in any escaping, width or ``xn--`` spelling, is futureagi.com or a subdomain.

    Only the host is read: an HTTP URL's authority, or the whole gRPC target (its grammar can place the host after a
    prefix). A path, a query, a fragment or a longer name such as ``myfutureagi.corp`` does not count.
    """
    if grpc:
        text = endpoint
    else:
        rest = endpoint.split("//", 1)[1] if "//" in endpoint else endpoint
        text = re.split(r"[/?#]", rest, maxsplit=1)[0]
    candidates = {text}
    unescaped = text
    for _ in range(3):
        unescaped = unquote(unescaped)
        candidates.add(unescaped)
    for candidate in candidates:
        for token in re.split(r"[@\\:/?#,\s]+", candidate):
            if token and any(_is_futureagi_host(form) for form in _host_forms(token)):
                return True
    return False


def _http_origin(endpoint: str | None) -> tuple[str, str, int] | None:
    """(scheme, host, port) of an http(s) URL on which urlsplit and urllib3 agree, else None.

    The URL carries no userinfo, no backslash and no percent-escape in its authority; the port is
    explicit or the scheme's default.
    """
    if not endpoint or "\\" in endpoint or any(ord(c) < 33 or ord(c) == 127 for c in endpoint):
        return None
    try:
        import urllib3.util

        split = urlsplit(endpoint)
        parsed = urllib3.util.parse_url(endpoint)
        scheme = split.scheme.lower()
        if scheme not in ("http", "https") or "@" in split.netloc or "%" in split.netloc or parsed.auth:
            return None
        name = split.hostname
        host = _normalize_host(f"[{name}]" if name and ":" in name else name)
        if host is None or host != _normalize_host(parsed.host):
            return None
        if split.port != parsed.port:
            return None
        return scheme, host, split.port or (80 if scheme == "http" else 443)
    except (ValueError, ImportError):  # an endpoint the parsers cannot read matches nothing
        return None


def _grpc_target(endpoint: str | None) -> tuple[str, str, int] | None:
    """(scheme, host, port) of the exact target grpc receives, or None unless it is a plain host[:port].

    The exporters pass ``urlparse(endpoint).netloc`` to grpc when there is one, so that is the string read
    here; a target-grammar prefix (dns:, ipv4:, unix:, xds: ...), userinfo or a backslash is not plain.
    """
    if not endpoint:
        return None
    try:
        parsed = urlsplit(endpoint)
    except ValueError:
        return None
    target = parsed.netloc or endpoint
    scheme = parsed.scheme.lower() if parsed.netloc else ""
    match = _PLAIN_GRPC_TARGET.fullmatch(target)
    if match is None:
        return None
    host = _normalize_host(match.group(1))
    if host is None:
        return None
    return scheme, host, int(match.group(2)) if match.group(2) else 443


def _known_future_agi_origins(grpc: bool) -> set[tuple[str, int]]:
    """The (host, port) pairs the Future AGI environment and defaults name.

    For gRPC the port of a host is the one ``FI_GRPC_URL`` names for it, otherwise 443; an endpoint argument and
    ``FI_GRPC_URL`` are held to the same rule.
    """
    known: set[tuple[str, int]] = set()
    if grpc:
        named = _grpc_target(get_env_grpc_collector_endpoint())
        if named:
            known.add((named[1], named[2]))
        if not named or named[1] != "grpc.futureagi.com":
            known.add(("grpc.futureagi.com", 443))
    else:
        candidates = [get_env_traces_endpoint(), get_env_collector_endpoint(), "https://api.futureagi.com"]
        for url in candidates:
            origin = _http_origin(url)
            if origin:
                known.add((origin[1], origin[2]))
    return known


def _is_futureagi_host(host: str) -> bool:
    """True for futureagi.com and its subdomains; one trailing dot is read as absent."""
    host = host.lower().removesuffix(".")
    return host == "futureagi.com" or host.endswith(".futureagi.com")


_CREDENTIAL_ESCAPES = ("%5c", "%40")


def _authority_text(endpoint: str) -> str:
    """The authority of a URL or target as written: the text after ``//`` up to ``/``, ``?`` or ``#``, else the leading
    token of a bare ``host:port``."""
    rest = endpoint.split("//", 1)[1] if "//" in endpoint else endpoint
    return re.split(r"[/?#]", rest, maxsplit=1)[0]


def _is_disputed(endpoint: str) -> bool:
    """True when parsers can read the authority of ``endpoint`` differently, so no parser's reading is trusted.

    That is the case for whitespace or control characters, a backslash or ``@`` (userinfo, or text that follows an
    ``@``) or an escaped backslash or ``@`` in the endpoint, an empty authority that a path follows (the host is not
    re-read from the path), and a host that ``urlsplit``, ``urllib3`` and the written text read differently.
    """
    if any(ord(c) < 33 or ord(c) == 127 for c in endpoint) or "\\" in endpoint or "@" in endpoint:
        return True
    lowered = endpoint.lower()
    if any(escape in lowered for escape in _CREDENTIAL_ESCAPES):
        return True
    if "//" in endpoint and not _authority_text(endpoint) and endpoint.split("//", 1)[1].strip("/"):
        return True
    if "//" in endpoint:
        try:
            import urllib3.util

            hosts = {
                host.lower().strip("[]").removesuffix(".")
                for host in (urlsplit(endpoint).hostname or "", urllib3.util.parse_url(endpoint).host or "", _written_host(endpoint) or "")
            }
        except Exception:  # a parser that cannot read the endpoint disagrees with the others
            return True
        if len(hosts) > 1:
            return True
    return False


def _is_env_named(endpoint: str) -> bool:
    """True when the authority of ``endpoint`` is the authority of ``FI_BASE_URL``, ``FI_TRACES_URL`` or ``FI_GRPC_URL``."""
    wanted = _authority_text(endpoint)
    return any(
        value and _authority_text(value) == wanted
        for value in (get_env_traces_endpoint(), get_env_collector_endpoint(), get_env_grpc_collector_endpoint())
    )


def _future_agi_decision(endpoint: str | None, grpc: bool = False, named: bool = False) -> str:
    """``"fi"`` for a Future AGI endpoint, ``"refuse"`` for one that names Future AGI but cannot be
    verified, ``"other"`` for a collector of the user's own.

    ``endpoint`` is the URL (HTTP) or the target an exporter received or resolved (gRPC; either
    spelling). It is Future AGI only when it is a plain target on exact host and port the Future AGI
    environment or defaults name. A Future AGI HTTP host is reached over https only; a gRPC target of any
    scheme is bound and uses TLS (see ``_force_tls_for_future_agi``). An endpoint whose authority parsers can read
    differently (see ``_is_disputed``) is refused when it names Future AGI or is the one the environment names
    (``named``), whichever parser reads it.
    """
    if not endpoint:
        return "other"
    if (_is_disputed(endpoint) or _has_empty_authority(endpoint)) and (
        _names_future_agi_host(endpoint, True) or named or _is_env_named(endpoint)
    ):
        return "refuse"
    if grpc:
        target = _grpc_target(endpoint)
        host = target[1] if target else None
        origin = (target[1], target[2]) if target else None
        plain_http = False
    else:
        parsed = _http_origin(endpoint)
        host = parsed[1] if parsed else None
        origin = (parsed[1], parsed[2]) if parsed else None
        plain_http = bool(parsed and parsed[0] == "http")
    if origin is not None and origin in _known_future_agi_origins(grpc):
        # A futureagi.com HTTP host is reached over https; a self-hosted base the environment names may use http.
        return "refuse" if plain_http and _is_futureagi_host(host or "") else "fi"
    if _names_future_agi_host(endpoint, grpc) or (host is not None and _is_futureagi_host(host)):
        return "refuse"
    return "other"


def _is_future_agi_endpoint(endpoint: str | None, grpc: bool | None = None) -> bool:
    """True when ``endpoint`` is a Future AGI endpoint (see _future_agi_decision).

    Without ``grpc`` the endpoint may be either kind: a URL or a plain host:port target.
    """
    if grpc is None:
        return _future_agi_decision(endpoint, False) == "fi" or _future_agi_decision(endpoint, True) == "fi"
    return _future_agi_decision(endpoint, grpc) == "fi"


def _fi_keys_configured(caller_headers: Any = None) -> bool:
    """True when Future AGI credentials would be sent: from the environment or the caller's headers."""
    if get_env_fi_auth_header():
        return True
    final = {**_ambient_headers(), **_caller_headers(caller_headers)}
    return any(name in _CREDENTIAL_HEADERS and not _is_blank(value) for name, value in final.items())


def _has_empty_authority(endpoint: str) -> bool:
    """True when the authority of ``endpoint`` names no host: empty, or only a port (``https:///x``, ``http://:4318/x``)."""
    return re.fullmatch(r"(:[0-9]*)?", _authority_text(endpoint)) is not None


def _refusal_code(endpoint: str, grpc: bool) -> str:
    """The code of the refusal of an endpoint that names Future AGI, or the endpoint the environment names, but cannot be
    verified."""
    if _has_empty_authority(endpoint):
        return "empty_authority"
    if _is_disputed(endpoint):
        return "disputed_authority"
    if not grpc:
        origin = _http_origin(endpoint)
        if origin is not None and origin[0] == "http" and _is_futureagi_host(origin[1]):
            return "insecure_futureagi_http"
    return "unverified_endpoint"


_REFUSAL_MESSAGES = {
    "empty_authority": "The exporter endpoint names no host, so the Future AGI credentials are not sent to it. Set FI_BASE_URL "
    "(or the endpoint option) to a URL with a host, or remove the credentials.",
    "disputed_authority": "The exporter endpoint has an authority that parsers read differently, so the Future AGI credentials are "
    "not sent to it. Set FI_BASE_URL (or the endpoint option) to a URL without userinfo, backslash or `@`, or remove the "
    "credentials.",
    "insecure_futureagi_http": "A Future AGI host is reached over https only, so the Future AGI credentials are not sent to it "
    "over http. Set FI_BASE_URL (or the endpoint option) to an https Future AGI URL, or remove the credentials.",
    "unverified_endpoint": "The exporter endpoint names Future AGI but cannot be verified as a Future AGI endpoint, so "
    "the Future AGI credentials are not sent to it. Set FI_BASE_URL (or the endpoint option) to a plain https Future AGI URL "
    "with no userinfo and the default port, or remove the credentials.",
}


def _check_future_agi_endpoint(endpoint: str | None, grpc: bool, caller_headers: Any = None, named: bool = False) -> str:
    """The decision for ``endpoint``; raises when it names Future AGI and credentials are set. The credentials are the
    final outgoing set: the environment keys, the caller's headers and the OpenTelemetry environment headers."""
    decision = _future_agi_decision(endpoint, grpc, named)
    if decision == "refuse" and _fi_keys_configured(caller_headers):
        code = _refusal_code(endpoint or "", grpc)
        raise UnsupportedFutureAGIEndpointError(_REFUSAL_MESSAGES[code], code)
    return decision


def _guard_future_agi_request(
    url: str, named: bool = False, allow: bool = False, session: Any = None, base: str | None = None, from_env: bool = False
) -> bool:
    """True when Future AGI keys may be attached to an HTTP request to ``url``.

    The endpoint rules of the exporters apply before any request: a Future AGI host reached over http, or in a form that
    cannot be verified, raises UnsupportedFutureAGIEndpointError (which names FI_BASE_URL) when Future AGI credentials are
    set. ``named`` marks a URL the user configured as their Future AGI base, which is then treated as self-hosted when
    it is not a futureagi.com host. A plain http base is allowed to loopback and, by default, to a private host; any
    other host is refused unless it is opted in (see ``_authorize_plain_text``).
    """
    # The base as written is checked first (``from_env``: it is the one the environment names), then the request URL.
    _check_future_agi_endpoint(base or url, False, named=named or from_env)
    decision = _check_future_agi_endpoint(url, False)
    if decision == "other" and named and _http_origin(url) is not None:
        decision = "fi"
    if decision != "fi":
        return False
    _authorize_http_endpoint(url, allow, session)
    return True


_SUPPORTED_OTLP_EXPORTERS = "1.29.0 to 1.45.x"


class UnsupportedOTLPExporterError(RuntimeError):
    """An exporter bound for Future AGI whose headers this release cannot set.

    The message ends with its code, ``(code unsupported_otlp_exporter)``.
    """

    code = "unsupported_otlp_exporter"


def _unsupported_exporter(exporter: Any, package: str) -> UnsupportedOTLPExporterError:
    """The error for an exporter bound for Future AGI whose headers cannot be pinned.

    The message names the exporter class, the package version and the supported
    versions, and no header or environment value.
    """
    try:
        from importlib.metadata import version

        installed = version(package)
    except Exception:  # pragma: no cover - metadata unavailable
        installed = "unknown version"
    return UnsupportedOTLPExporterError(
        f"Cannot send traces to Future AGI with {type(exporter).__name__} from {package} {installed}: "
        "its header handling is not one this release can set, so headers from "
        "OTEL_EXPORTER_OTLP_HEADERS cannot be kept out of its requests. "
        f"Supported versions are {_SUPPORTED_OTLP_EXPORTERS}. (code {UnsupportedOTLPExporterError.code})"
    )


_RETRY_FIELDS = (
    "total", "connect", "read", "redirect", "status", "other", "allowed_methods", "status_forcelist", "backoff_factor",
    "backoff_max", "backoff_jitter", "raise_on_redirect", "raise_on_status", "respect_retry_after_header",
    "remove_headers_on_redirect",
)


def _unreadable_adapter() -> UnsupportedFutureAGIEndpointError:
    return UnsupportedFutureAGIEndpointError(
        "The requests session the exporter sends with cannot be inspected (an adapter's max_retries is not an integer or "
        "urllib3.util.Retry itself), so Future AGI keys are not sent over a plain channel with it. Use https, or mount "
        "requests.adapters.HTTPAdapter with max_retries set to an integer or to urllib3.util.Retry.",
        "proxied",
    )


def _retries_are_plain(retries: Any) -> bool:
    """True when ``max_retries`` of an adapter is an ``int`` or exactly ``urllib3.util.Retry``: a subclass can run its own code
    (and choose the pool) on the send path."""
    from urllib3.util import Retry

    return type(retries) in (int, Retry)


def _plain_retry_value(name: str, value: Any) -> Any:
    """The value of one ``Retry`` field as a plain value, or raise ``proxied``: numbers, flags and ``None`` as they are, and the
    method, status and header collections as a frozenset of plain values."""
    if name in ("allowed_methods", "status_forcelist", "remove_headers_on_redirect"):
        if value is None or value is False:
            return value
        if isinstance(value, (set, frozenset, list, tuple)):
            items = list(value)
            kind = int if name == "status_forcelist" else str
            if all(type(item) is kind for item in items):
                return frozenset(items)
        raise _unreadable_adapter()
    if value is None or type(value) in (bool, int, float):
        return value
    raise _unreadable_adapter()


def _plain_retries(retries: Any) -> Any:
    """``max_retries`` of an adapter as an ``int``, or as a new ``urllib3.util.Retry`` with the values the caller's has. Anything
    else (a ``Retry`` subclass included) raises ``proxied``."""
    import inspect

    from urllib3.util import Retry

    if not _retries_are_plain(retries):
        raise _unreadable_adapter()
    if type(retries) is int:
        return retries
    held = getattr(retries, "__dict__", None)
    if not isinstance(held, dict):
        raise _unreadable_adapter()
    accepted = inspect.signature(Retry.__init__).parameters
    settings = {name: _plain_retry_value(name, held[name]) for name in _RETRY_FIELDS if name in held and name in accepted}
    return Retry(**settings)


def _plain_size(value: Any, default: int) -> int:
    return value if type(value) is int and value > 0 else default


def _copy_adapter(adapter: Any, plain: bool = False) -> Any:
    """A new adapter with the settings of ``adapter`` and pools of its own, so closing one does not close the other's.

    With ``plain`` the copy is a new ``requests.adapters.HTTPAdapter`` made from plain settings only: the pool sizes and blocking,
    and ``max_retries`` as an ``int`` or exactly ``urllib3.util.Retry`` (see ``_plain_retries``). Nothing the caller's adapter holds
    on the instance reaches it, and a ``Retry`` subclass is refused.

    Otherwise an ``HTTPAdapter`` is copied as it is (a subclass keeps what it holds, such as an ssl context) and its pools are built
    again by its own ``init_poolmanager``; any other adapter is built from the same settings."""
    settings_of = {
        "pool_connections": getattr(adapter, "_pool_connections", 10),
        "pool_maxsize": getattr(adapter, "_pool_maxsize", 10),
        "max_retries": getattr(adapter, "max_retries", 0),
        "pool_block": getattr(adapter, "_pool_block", False),
    }
    if plain:
        return requests.adapters.HTTPAdapter(
            pool_connections=_plain_size(settings_of["pool_connections"], 10),
            pool_maxsize=_plain_size(settings_of["pool_maxsize"], 10),
            max_retries=_plain_retries(settings_of["max_retries"]),
            pool_block=settings_of["pool_block"] is True,
        )
    if isinstance(adapter, requests.adapters.HTTPAdapter):
        try:
            # Not ``copy.copy``: an HTTPAdapter's pickling state drops what a subclass holds.
            fresh = object.__new__(type(adapter))
            fresh.__dict__.update(adapter.__dict__)
            fresh.proxy_manager = {}
            fresh.init_poolmanager(settings_of["pool_connections"], settings_of["pool_maxsize"], block=settings_of["pool_block"])
            return fresh
        except Exception:  # an adapter class whose pools cannot be rebuilt this way
            logger.debug("adapter copy fell back to a new adapter of the same settings", exc_info=True)
    try:
        return type(adapter)(**settings_of)
    except (TypeError, ValueError):  # an adapter class with its own constructor
        return requests.adapters.HTTPAdapter(**settings_of)


def _copy_cookies(jar: Any) -> Any:
    """A copy of a session's cookie jar: a ``RequestsCookieJar`` copies itself, any other jar (the standard library's
    ``http.cookiejar.CookieJar``) is read cookie by cookie into a ``RequestsCookieJar``."""
    import copy as copy_module

    try:
        return jar.copy()
    except AttributeError:
        fresh = requests.cookies.RequestsCookieJar()
        for cookie in jar:
            fresh.set_cookie(copy_module.copy(cookie))
        return fresh


def _copy_session(session: requests.Session, hooks: bool = True, plain: bool = False) -> requests.Session:
    """A new session with the caller's settings and adapters, whose headers can be changed freely.

    The copy is an instance of the caller's session class when that class can be created without arguments, and a
    ``requests.Session`` otherwise. With ``plain`` it is always ``requests.Session`` itself, so no method of a caller's subclass
    runs on it.
    """
    if plain:
        copy = requests.Session()
    else:
        try:
            copy = type(session)()
        except (TypeError, ValueError, AttributeError):  # a subclass that needs arguments
            copy = requests.Session()
    copy.headers = session.headers.copy()
    copy.auth = session.auth
    copy.proxies = dict(session.proxies)
    copy.hooks = {name: list(held) if hooks else [] for name, held in session.hooks.items()}
    copy.params = session.params
    copy.stream = session.stream
    copy.verify = session.verify
    copy.cert = session.cert
    copy.max_redirects = session.max_redirects
    copy.trust_env = session.trust_env
    copy.cookies = _copy_cookies(session.cookies)
    # Fresh adapters with the same settings: closing the exporter closes these, not the caller's connection pools.
    copy.adapters = type(session.adapters)()
    for prefix, adapter in session.adapters.items():
        copy.adapters[prefix] = _copy_adapter(adapter, plain)
    return copy


def _pin_http_headers(
    exporter: Any, sdk_headers: Mapping[str, Any], caller_headers: Any = None, caller_session: Any = None
) -> None:
    """Make an HTTP exporter send the OTLP defaults plus exactly ``sdk_headers``.

    OpenTelemetry 1.29 sends from ``exporter._session.headers`` (and
    ``exporter._headers``); both take environment headers only when no headers
    are passed. From 1.4x the sent headers live in ``exporter._client._headers``
    and always include the environment headers. Both are rewritten here, so the
    environment is not read again at export time and ``os.environ`` is untouched.
    An exporter with neither layout raises UnsupportedOTLPExporterError, so it
    cannot send.
    """
    try:
        from opentelemetry.exporter.otlp.proto.http import _OTLP_HTTP_HEADERS
    except ImportError:  # pragma: no cover - layout of an unknown release
        _OTLP_HTTP_HEADERS = {}
    defaults = {k.lower(): v for k, v in _OTLP_HTTP_HEADERS.items()}
    sdk = {str(k).lower(): v for k, v in sdk_headers.items()}
    # Headers the exporter took from the environment or from the caller, which the SDK headers replace.
    ambient = {**_ambient_headers(), **_caller_headers(caller_headers)}

    pinned_any = False
    if caller_session is not None and getattr(exporter, "_session", None) is caller_session:
        # The Future AGI headers go on a copy: the caller's own session is left as the caller built it.
        exporter._session = _copy_session(caller_session)
    client = getattr(exporter, "_client", None)
    current = getattr(client, "_headers", None)
    if isinstance(current, dict):
        pinned_any = True
        pinned = dict(defaults)
        # The client adds Content-Encoding for the compression in use; it is not an environment header.
        for key, value in current.items():
            if key.lower() == "content-encoding" and "content-encoding" not in ambient:
                pinned["content-encoding"] = value
        pinned.update(sdk)
        current.clear()
        current.update(pinned)

    session = getattr(exporter, "_session", None)
    session_headers = getattr(session, "headers", None)
    if session_headers is not None and isinstance(getattr(exporter, "_headers", None), dict):
        pinned_any = True
        for name, value in ambient.items():
            if name not in sdk and session_headers.get(name) == value:
                del session_headers[name]
                if name in defaults:
                    session_headers[name] = defaults[name]
        session_headers.update(sdk)
        exporter._headers = dict(sdk)
    if not pinned_any:
        raise _unsupported_exporter(exporter, "opentelemetry-exporter-otlp-proto-http")


def _pin_grpc_headers(exporter: Any, sdk_headers: Mapping[str, Any], caller_headers: Any = None) -> None:
    """Make a gRPC exporter send its metadata from exactly ``sdk_headers``.

    The metadata is ``exporter._headers`` in 1.29 and 1.4x. Both take environment
    headers whenever no headers are passed, so the pairs that came from the
    environment are removed and the SDK's are set. ``None`` means no metadata;
    any other layout raises UnsupportedOTLPExporterError, so it cannot send.
    """
    sdk = {str(k).lower(): v for k, v in sdk_headers.items()}
    current = getattr(exporter, "_headers", _MISSING)
    if current is None:
        exporter._headers = tuple(sdk.items()) or None
        return
    if not isinstance(current, (tuple, list)):
        raise _unsupported_exporter(exporter, "opentelemetry-exporter-otlp-proto-grpc")
    ambient = {**_ambient_headers(), **_caller_headers(caller_headers)}
    kept = [
        (k, v)
        for k, v in current
        if str(k).lower() not in sdk and not (str(k).lower() in ambient and ambient[str(k).lower()] == v)
    ]
    exporter._headers = tuple(kept) + tuple(sdk.items())


def _written_host(endpoint: str | None) -> str | None:
    """The host of a URL or gRPC target as written, lower-cased and without brackets, before any normalisation.

    One trailing dot stays on the host, and forms a parser rewrites (``127.1``, ``0x7f.0.0.1``, ``2130706433``) stay as
    written. Every loopback and private-host decision reads this host.
    """
    if not endpoint:
        return None
    try:
        split = urlsplit(endpoint)
        text = split.netloc if split.netloc else endpoint
        text = text.rsplit("@", 1)[-1]
        if text.startswith("["):
            return text[1 : text.index("]")].lower() if "]" in text else None
        return text.split(":", 1)[0].lower() or None
    except ValueError:
        return None


_LOOPBACK_FORMS = ("localhost", "127.0.0.1", "::1")


def _is_loopback_host(host: str | None) -> bool:
    """True only for the literal forms ``localhost``, ``127.0.0.1`` and ``::1`` (``[::1]``), as written.

    A form a parser rewrites into loopback (``127.1``, ``0x7f.0.0.1``, ``2130706433``), a trailing dot
    (``127.0.0.1.``, ``localhost.``) and a name that merely ends in ``.localhost`` are not loopback: they are judged
    like any other self-hosted host (see ``_is_private_host``).
    """
    return bool(host) and host.strip("[]").lower() in _LOOPBACK_FORMS


_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
_PRIVATE_SUFFIXES = (".svc.cluster.local", ".internal", ".home.arpa")
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")
# gRPC reads these as resolver schemes (``dns:host``, ``xds:name``), not as a host, so none of them is a private name.
_RESOLVER_SCHEME_LABELS = frozenset({"dns", "unix", "unix-abstract", "xds", "google-c2p", "ipv4", "ipv6", "vsock"})


def _is_name_label(label: str) -> bool:
    return len(label) <= 63 and _HOST_LABEL.fullmatch(label) is not None


def _is_private_host(host: str | None) -> bool:
    """True when ``host``, as written, is a private host, judged without DNS resolution.

    A private host is a literal address in ``10.0.0.0/8``, ``172.16.0.0/12``, ``192.168.0.0/16`` or ``fc00::/7``;
    a single-label ASCII name of at most 63 characters matching ``[a-z0-9]([a-z0-9-]*[a-z0-9])?`` and not all digits
    or ``0x[0-9a-f]*``; a name of valid labels ending in ``.svc.cluster.local``, ``.internal`` or ``.home.arpa`` with at
    least one label before the suffix; or exactly three valid labels ending in ``.svc``.

    A trailing dot, ``.local``, link-local or CGNAT address, any other literal IP, numeric shorthand, a two-label
    ``name.svc``, IPv4-mapped IPv6 and other multi-label names are not private.
    """
    if not host:
        return False
    host = host.lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host or not host.isascii() or host.endswith(".") or "%" in host or _is_futureagi_host(host):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        return any(address.version == network.version and address in network for network in _PRIVATE_NETWORKS)
    labels = host.split(".")
    if not all(_is_name_label(label) for label in labels):
        return False
    if len(labels) == 1:
        return _NUMERIC_LABEL.fullmatch(host) is None and host not in _RESOLVER_SCHEME_LABELS
    if len(labels) == 3 and labels[2] == "svc":
        return True
    return any(host.endswith(suffix) and len(host) > len(suffix) for suffix in _PRIVATE_SUFFIXES)


def _plain_text_requested(target: tuple[str, str, int], insecure: Any) -> bool:
    """True when the settings ask for a plain gRPC channel to ``target``, in the order the exporter reads them:
    the ``insecure`` argument, ``OTEL_EXPORTER_OTLP_TRACES_INSECURE``, ``OTEL_EXPORTER_OTLP_INSECURE``, then an
    ``http`` scheme. An ``https`` scheme is TLS."""
    if target[0] == "https":
        return False
    if insecure is not None:
        return bool(insecure)
    for name in ("OTEL_EXPORTER_OTLP_TRACES_INSECURE", "OTEL_EXPORTER_OTLP_INSECURE"):
        value = os.environ.get(name)
        if value is not None:
            return value.lower() == "true"
    return target[0] == "http"


def _force_tls_for_future_agi(endpoint: str | None, insecure: Any, allow: bool = False) -> bool:
    """True when a gRPC exporter for this Future AGI target is built with TLS.

    A futureagi.com target is reached over TLS only: a plain channel asked for by the ``insecure`` argument, by
    ``OTEL_EXPORTER_OTLP_TRACES_INSECURE`` or ``OTEL_EXPORTER_OTLP_INSECURE``, or by an ``http`` scheme raises
    UnsupportedFutureAGIEndpointError (``insecure_futureagi_grpc``). Loopback keeps the configured channel. Any other
    host uses TLS unless the settings ask for plain text, which is allowed to a private host by default and to any other
    host with the opt-in (see ``_authorize_plain_text``); when allowed, the configured plain channel is kept.
    """
    target = _grpc_target(endpoint)
    if target is None or _is_loopback_host(_written_host(endpoint)):
        return False
    if not _is_futureagi_host(target[1]):
        if _plain_text_requested(target, insecure):
            _authorize_plain_text(_written_host(endpoint) or target[1], target[2], allow, grpc=True)
            return False
        return True
    if _plain_text_requested(target, insecure):
        raise UnsupportedFutureAGIEndpointError(
            "A Future AGI gRPC endpoint is reached over TLS only, so a plain channel cannot be asked for it (the insecure "
            "argument, OTEL_EXPORTER_OTLP_INSECURE, OTEL_EXPORTER_OTLP_TRACES_INSECURE or an http scheme). Use TLS, or set "
            "FI_GRPC_URL to your own collector.",
            "insecure_futureagi_grpc",
        )
    return True


_PLAIN_TEXT_WARNED: set[str] = set()
_ALLOW_INSECURE_HTTP = "FI_ALLOW_INSECURE_HTTP"


_SESSION_ROUTING = ("request", "send", "prepare_request", "get_adapter", "merge_environment_settings", "rebuild_proxies")
_ADAPTER_ROUTING = ("send", "get_connection", "get_connection_with_tls_context", "proxy_manager_for", "init_poolmanager")


def _pinned(owner: Any, names: tuple[str, ...]) -> dict[str, Any]:
    return {name: getattr(owner, name, None) for name in names}


# The routing functions of ``requests`` as they were when this package was imported. A class patched afterwards (a test double, an
# instrumentation) differs from these, and one patched before shows a function that does not belong to ``requests``.
_PINNED_SESSION = _pinned(requests.Session, _SESSION_ROUTING)
_PINNED_ADAPTER = _pinned(requests.adapters.HTTPAdapter, _ADAPTER_ROUTING)


def _is_requests_function(function: Any) -> bool:
    return getattr(function, "__module__", "").startswith("requests.")


def _routing_is_stock(owner: Any, pinned: Mapping[str, Any], names: tuple[str, ...], allowed: Mapping[str, Any] | None = None) -> bool:
    """True when ``owner``'s class keeps the routing functions ``requests`` had when this package was imported, and no instance
    attribute of ``owner`` replaces one of them (a patched ``send`` on the object itself is not the library's). ``allowed`` names
    instance attributes this package set itself, by identity."""
    instance = getattr(owner, "__dict__", None)
    allowed = allowed or {}
    if not isinstance(instance, dict) or any(name in instance and instance[name] is not allowed.get(name) for name in names):
        return False
    for name in names:
        function = getattr(type(owner), name, None)
        if function is not pinned.get(name) or (function is not None and not _is_requests_function(function)):
            return False
    return True


def _auth_is_stock(auth: Any) -> bool:
    """True when a session's ``auth`` is unset, a ``(user, password)`` tuple or one of the authentication handlers of
    ``requests``. Any other callable can rewrite the request, URL included, so it cannot be inspected."""
    from requests import auth as requests_auth

    if auth is None:
        return True
    if type(auth) is tuple:
        return len(auth) == 2
    return type(auth) in (requests_auth.HTTPBasicAuth, requests_auth.HTTPProxyAuth, requests_auth.HTTPDigestAuth)


def _session_is_stock(session: Any, allowed: Mapping[str, Any] | None = None) -> bool:
    """True when ``session`` and its adapters keep the routing functions of ``requests`` and the session has no hook, so its proxies
    can be read and nothing runs on a request or a response besides ``requests``."""
    from requests.adapters import HTTPAdapter

    if not isinstance(session, requests.Session) or not _routing_is_stock(session, _PINNED_SESSION, _SESSION_ROUTING, allowed):
        return False
    if not _auth_is_stock(getattr(session, "auth", None)):
        return False
    hooks = getattr(session, "hooks", None)
    # A dict of exactly that type, read by its keys: a subclass can show less than it holds.
    if type(hooks) is not dict or any(dict.__getitem__(hooks, key) for key in list(dict.keys(hooks))):
        return False
    adapters = getattr(session, "adapters", None)
    # The container is a dict or an OrderedDict (what ``requests`` uses), read by direct iteration: a subclass can show less than it
    # holds. Each adapter is judged by exact type: a subclass of HTTPAdapter can choose the connection it uses (a pool key, a dial,
    # an ssl context).
    return type(adapters) in (dict, collections.OrderedDict) and all(
        type(adapter) is HTTPAdapter
        and _retries_are_plain(getattr(adapter, "max_retries", None))
        and _routing_is_stock(adapter, _PINNED_ADAPTER, _ADAPTER_ROUTING)
        for adapter in dict.values(adapters)
    )


def _client_may_proxy(session: Any, host: str, port: int) -> bool:
    """True when a ``requests`` session the caller passed may send a plain request to ``host:port`` through a proxy.

    That is the case when its own ``proxies`` name one, when ``trust_env`` is on and ``requests`` (or the standard library,
    ``urllib.request.proxy_bypass_environment``) routes the request through an environment proxy, and whenever the session
    cannot be inspected: a session class or an adapter that replaces a routing method counts as proxied.
    """
    import urllib.request

    from requests.utils import get_environ_proxies, select_proxy

    if not _session_is_stock(session):
        return True
    if any((getattr(session, "proxies", None) or {}).values()):
        return True
    if not getattr(session, "trust_env", True):
        return False
    url = f"http://[{host}]:{port}/" if ":" in host else f"http://{host}:{port}/"
    try:
        if select_proxy(url, get_environ_proxies(url)) is not None:
            return True
        proxies = urllib.request.getproxies_environment()
        return bool((proxies.get("http") or proxies.get("all")) and not urllib.request.proxy_bypass_environment(f"{host}:{port}"))
    except Exception:  # an environment that cannot be read counts as proxied
        return True


_PRIVATE_HOSTS_TEXT = (
    "an address in 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 or fc00::/7, written as a canonical address (four "
    "decimal octets without leading zeros, or an IPv6 literal; another spelling of an address is refused); a single-label ASCII name of at most 63 "
    "characters matching [a-z0-9]([a-z0-9-]*[a-z0-9])? that is not all digits or 0x[0-9a-f]*; a multi-label name with "
    "valid labels ending in .svc.cluster.local, .internal or .home.arpa, with at least one label before the suffix; or "
    "exactly three valid labels ending in .svc (<service>.<namespace>.svc)"
)


def _plain_text_origin(host: str, port: int, grpc: bool) -> str:
    """The origin of a plain channel for a log line: scheme, host as written (IPv6 in brackets) and port."""
    host = host.strip("[]").lower()
    shown = f"[{host}]" if ":" in host else host
    return f"{'grpc' if grpc else 'http'}://{shown}:{port}"


def _is_switched_on(option: Any) -> bool:
    """True for True, 1 and the texts ``true``, ``1``, ``yes`` and ``on`` (any case, spaces around ignored), else False."""
    if isinstance(option, str):
        return option.strip().lower() in ("true", "1", "yes", "on")
    return bool(option == 1)


def _authorize_plain_text(host: str, port: int, allow: bool = False, session: Any = None, grpc: bool = False) -> None:
    """Allow Future AGI keys on a plain channel to ``host:port``, or raise UnsupportedFutureAGIEndpointError.

    The host is judged as written, with no DNS lookup, in this order:

    - a futureagi.com host is refused (``insecure_futureagi_http``, or ``insecure_futureagi_grpc`` for gRPC);
    - literal loopback (``localhost``, ``127.0.0.1``, ``::1``) is allowed with no setting;
    - the ``allow_insecure_http`` option (see ``_is_switched_on``), or ``FI_ALLOW_INSECURE_HTTP=1`` (exactly ``1``), allows
      any other host;
    - ``FI_ALLOW_INSECURE_HTTP=0`` (exactly ``0``) allows loopback only;
    - a private host (see ``_is_private_host``) is allowed by default;
    - any other host is refused (``insecure_self_hosted_target``).

    Another value of ``FI_ALLOW_INSECURE_HTTP`` (``true``, `` 1``, empty) is read as unset. The option outranks the
    environment, so ``allow_insecure_http=True`` allows a host under ``FI_ALLOW_INSECURE_HTTP=0`` too.

    A ``requests`` session the caller passed that may use a proxy, or cannot be inspected, is refused (``proxied``); a
    transport this package builds for a plain channel has proxies off (see ``_without_proxies``). The first allowed channel
    to a host other than loopback logs one warning per process that names the origin (scheme, host and port) and why it was
    allowed, and no userinfo, path, query, header value or key.
    """
    if _is_futureagi_host(host):
        code = "insecure_futureagi_grpc" if grpc else "insecure_futureagi_http"
        raise UnsupportedFutureAGIEndpointError(
            "A Future AGI host is reached over TLS only, so the Future AGI credentials are not sent to it over a plain channel. "
            "Use the https (or TLS) Future AGI endpoint, or remove the credentials.",
            code,
        )
    loopback = _is_loopback_host(host)
    setting = os.environ.get(_ALLOW_INSECURE_HTTP)
    reason = None
    if not loopback:
        if _is_switched_on(allow) or setting == "1":
            reason = f"allowed by {_ALLOW_INSECURE_HTTP} / the option"
        elif setting == "0":
            raise UnsupportedFutureAGIEndpointError(
                f"{_ALLOW_INSECURE_HTTP}=0 allows loopback only (localhost, 127.0.0.1, ::1), so Future AGI keys are not sent "
                "over a plain channel (http://, or gRPC without TLS) to this host. Use https (or TLS), unset "
                f"{_ALLOW_INSECURE_HTTP} to allow private hosts as well, or set {_ALLOW_INSECURE_HTTP}=1 (or the "
                "allow_insecure_http option) to allow it for your own self-hosted collector.",
                "insecure_self_hosted_target",
            )
        elif _is_private_host(host):
            reason = f"a private host, allowed by default; set {_ALLOW_INSECURE_HTTP}=0 to refuse"
        else:
            raise UnsupportedFutureAGIEndpointError(
                "Future AGI keys are sent over a plain channel (http://, or gRPC without TLS) only to loopback (localhost, "
                f"127.0.0.1, ::1) and, by default, to a private host: {_PRIVATE_HOSTS_TEXT}. This host is not one of them. "
                f"Use https (or TLS), or set {_ALLOW_INSECURE_HTTP}=1 (or the allow_insecure_http option) to allow it for "
                f"your own self-hosted collector. {_ALLOW_INSECURE_HTTP}=0 allows loopback only.",
                "insecure_self_hosted_target",
            )
    if session is not None and _client_may_proxy(session, host, port):
        raise UnsupportedFutureAGIEndpointError(
            "The requests session passed to the exporter may send through a proxy, or cannot be inspected, so Future AGI keys "
            "are not sent over a plain channel with it. Use https, or do not pass a session: the exporter builds its own "
            "with proxies off.",
            "proxied",
        )
    if loopback or _PLAIN_TEXT_WARNED:
        return
    _PLAIN_TEXT_WARNED.add(f"{host}:{port}")
    logger.warning(
        "Future AGI keys are sent over a plain channel to %s: %s. Use https (or TLS) to send them over TLS.",
        _plain_text_origin(host, port, grpc),
        reason,
    )


def _authorize_http_endpoint(endpoint: str | None, allow: bool = False, session: Any = None) -> None:
    """The plain-channel rule for an HTTP endpoint that carries Future AGI keys (see ``_authorize_plain_text``)."""
    origin = _http_origin(endpoint)
    if origin is not None and origin[0] == "http":
        _authorize_plain_text(_written_host(endpoint) or origin[1], origin[2], allow, session)


_DECODE_LIMIT = 8


def _environment_names_a_key_header_by_an_encoded_delimiter() -> bool:
    """True when ``OTEL_EXPORTER_OTLP_HEADERS`` or ``OTEL_EXPORTER_OTLP_TRACES_HEADERS``, read as written and after URL decoding (up to eight
    times), has an entry whose name is a Future AGI key header. That covers a name joined to its value by an encoded
    ``=`` (``x-api-key%3D...``) and a pair carried inside another header's value (``a=b%2Cx-api-key%3D...``), which a consumer
    that decodes the text again reads as a key header."""
    from urllib.parse import unquote

    for var in _AMBIENT_HEADER_ENV_VARS:
        text = os.environ.get(var)
        # The text as written, then decoded until it stops changing (at most eight times).
        for _ in range(_DECODE_LIMIT + 1):
            if not text:
                break
            # A consumer that reads ``+`` as a space (form decoding) sees the same entries with the blanks around the name dropped.
            for view in (text, text.replace("+", " ")):
                for entry in view.replace(";", ",").split(","):
                    if _folds_to_key_header(entry.split("=", 1)[0]):
                        return True
            decoded = unquote(text)
            if decoded == text:
                break
            text = decoded
    return False


def _refuse_fi_header_names_in_environment() -> None:
    """Raise when ``OTEL_EXPORTER_OTLP_HEADERS`` or ``OTEL_EXPORTER_OTLP_TRACES_HEADERS`` carry a Future AGI key header name.

    Called for an exporter that does not send to Future AGI: OpenTelemetry sends those environment headers to the collector
    that exporter is configured for.
    """
    names = {name for name in _ambient_headers() if _folds_to_key_header(name)}
    if names or _environment_names_a_key_header_by_an_encoded_delimiter():
        raise UnsupportedFutureAGIEndpointError(
            "OTEL_EXPORTER_OTLP_HEADERS or OTEL_EXPORTER_OTLP_TRACES_HEADERS names a Future AGI key header (x-api-key or "
            "x-secret-key) while this exporter does not send to Future AGI, so OpenTelemetry would send it to that collector. "
            "Remove the header from the environment, or set it on the exporter you want to receive it.",
            "key_header_in_environment",
        )


class _RedirectRefused(requests.exceptions.RequestException):
    """A request that carries Future AGI keys was answered with a redirect, which is not followed."""


class _SenderRefused(requests.exceptions.RequestException):
    """The session that sends a request that carries Future AGI keys was changed after it was built."""


def _refuse_redirects(session: requests.Session, recheck: Any = None) -> Any:
    """Make ``session`` answer a redirect with ``_RedirectRefused`` instead of following it. Returns the function that does so.

    ``recheck`` is called immediately before each send; when it returns false nothing is sent and ``_SenderRefused`` is raised."""
    request = session.request

    def guarded(method: Any, url: Any, **kwargs: Any) -> Any:
        if recheck is not None and not recheck():
            raise _SenderRefused("The session that sends a request that carries Future AGI keys was changed after it was built.")
        kwargs["allow_redirects"] = False
        response = request(method, url, **kwargs)
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 300 <= status < 400:
            response.close()
            raise _RedirectRefused("A request that carries Future AGI keys was answered with a redirect, which is not followed.")
        return response

    session.request = guarded  # type: ignore[method-assign]
    return guarded


def _without_proxies(session: requests.Session) -> None:
    """Turn the proxies of a ``requests`` session this package built off: the environment is not read."""
    session.trust_env = False
    session.proxies = {}


def _requests_session_of(exporter: Any) -> Any:
    """The ``requests`` session an OTLP HTTP exporter sends with: ``_session`` or, from 1.4x, the transport's."""
    session = getattr(exporter, "_session", None)
    if session is None:
        session = getattr(getattr(getattr(exporter, "_client", None), "_transport", None), "_session", None)
    return session if isinstance(session, requests.Session) else None


def _isolated_session(session: requests.Session) -> requests.Session:
    """The session a plain channel that carries Future AGI keys sends with: ``requests.Session`` itself (a method of a caller's
    subclass is not used to send) holding a copy of the settings of ``session`` that were inspected, with its own adapters (settings
    and TLS configuration kept), no proxies, no environment, and no hooks."""
    isolated = _copy_session(session, hooks=False, plain=True)
    _without_proxies(isolated)
    return isolated


def _sender_is_sound(sender: Any, guard: Any = None) -> bool:
    """True when the session that sends a plain request that carries keys is still what ``_isolated_session`` made: it keeps the
    routing functions of ``requests`` (``guard`` is the only function this package set on it), has no proxy, reads no environment
    and runs no hook."""
    allowed = {"request": guard} if guard is not None else None
    if guard is not None and getattr(sender, "__dict__", {}).get("request") is not guard:
        return False
    proxies = getattr(sender, "proxies", None)
    # Exactly requests.Session, and proxies held in a plain dict that holds nothing (a subclass can read as empty while it holds entries).
    return (
        type(sender) is requests.Session
        and _session_is_stock(sender, allowed)
        and sender.trust_env is False
        and type(proxies) is dict
        and dict.__len__(proxies) == 0
        and all(_adapter_holds_no_proxy(adapter) for adapter in dict.values(sender.adapters))
    )


def _adapter_holds_no_proxy(adapter: Any) -> bool:
    """True when a mounted adapter's pool manager is exactly ``urllib3.PoolManager`` and it holds no proxy manager."""
    import urllib3

    proxy_managers = getattr(adapter, "proxy_manager", None)
    return (
        type(getattr(adapter, "poolmanager", None)) is urllib3.PoolManager
        and type(proxy_managers) is dict
        and dict.__len__(proxy_managers) == 0
    )


def _install_session(exporter: Any, session: requests.Session) -> None:
    """Make an HTTP exporter send with ``session``: ``_session`` where the release has one (1.29), else the transport's."""
    if getattr(exporter, "_session", None) is not None:
        exporter._session = session
    else:
        exporter._client._transport._session = session


def _secure_http_transport(exporter: Any, plain: bool, caller_session: Any) -> None:
    """Set up the transport of an HTTP exporter that sends Future AGI keys: no redirects, and on a plain channel an isolated copy.

    On a plain channel the exporter sends with ``_isolated_session`` of the session it holds (the caller's, or the one the
    OpenTelemetry release built): what the caller does to their own session afterwards cannot reach the copy. The copy is judged
    again on every export (see ``HTTPSpanExporter.export``). On a channel with TLS a session the caller passed is left as built; on
    1.29 the exporter holds a copy of it, which is set up like a session of this package's own.
    """
    session = _requests_session_of(exporter)
    if session is None:
        if plain:
            raise _unsupported_exporter(exporter, "opentelemetry-exporter-otlp-proto-http")
        return
    if plain:
        if not _session_is_stock(session):
            # A session that cannot be inspected: a hook, a routing function replaced on a class or an object, or an auth that
            # rewrites the request (for example one the OpenTelemetry release loads itself).
            raise UnsupportedFutureAGIEndpointError(
                "The requests session the exporter sends with cannot be inspected (it has a hook, or a routing function of requests "
                "is replaced), so Future AGI keys are not sent over a plain channel with it. Use https, or do not pass such a "
                "session.",
                "proxied",
            )
        isolated = _isolated_session(session)
        guard = _refuse_redirects(isolated, lambda: _sender_is_sound(isolated, guard))
        _install_session(exporter, isolated)
        if session is not caller_session:
            with contextlib.suppress(Exception):
                session.close()
        exporter._fi_sender = (isolated, guard)
        return
    if session is caller_session:
        return
    _refuse_redirects(session)


_SETUP_TIMEOUT_ENV = "FI_SETUP_TIMEOUT"
_DEFAULT_SETUP_TIMEOUT = 60.0


def _setup_timeout() -> float:
    """Seconds an evaluation setup request waits for a connection, and then for the answer: ``FI_SETUP_TIMEOUT``, else 60."""
    raw = os.environ.get(_SETUP_TIMEOUT_ENV)
    if _is_blank(raw):
        return _DEFAULT_SETUP_TIMEOUT
    seconds = _positive_seconds(_seconds(raw))
    if seconds is None:
        logger.warning("%s must be a number of seconds above 0; using 60", _SETUP_TIMEOUT_ENV)
        return _DEFAULT_SETUP_TIMEOUT
    return seconds


def _setup_error_text(error: Exception) -> str:
    """The text of a failed evaluation setup request, with the setting to change when a wait ended it."""
    text = str(error)
    # Matched by text: requests reports an answer that stops halfway as a ConnectionError, not as a Timeout.
    if isinstance(error, requests.RequestException) and "timed out" in text:
        text += f". The limit is {_setup_timeout():g} seconds; set {_SETUP_TIMEOUT_ENV} to a higher number to wait longer."
    return text


def _post_with_keys(url: str, send_keys: bool, **kwargs: Any) -> Any:
    """``requests.post`` for a request of this package. One that carries Future AGI keys follows no redirect (a redirect
    raises ``_RedirectRefused``) and, on a plain channel, reads no proxy from the environment."""
    if "timeout" not in kwargs:
        kwargs["timeout"] = _setup_timeout()
    if not send_keys:
        return requests.post(url, **kwargs)
    if urlsplit(url).scheme.lower() == "http":
        with requests.Session() as session:
            _without_proxies(session)
            response = session.post(url, allow_redirects=False, **kwargs)
    else:
        response = requests.post(url, allow_redirects=False, **kwargs)
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and 300 <= status < 400:
        response.close()
        raise _RedirectRefused("A request that carries Future AGI keys was answered with a redirect, which is not followed.")
    return response


def _close_after_refusal(exporter: Any, base: Any) -> None:
    """Close what an exporter opened while it was being built, before its constructor raises."""
    steps = [lambda: base.shutdown(exporter)]
    for attribute in ("_channel", "_session"):
        held = getattr(exporter, attribute, None)
        if held is not None:
            steps.append(held.close)
    for step in steps:
        try:
            step()
        except (OSError, ValueError, AttributeError, RuntimeError):  # best effort; the refusal is what the caller needs
            logger.debug("exporter cleanup after a refusal failed", exc_info=True)


_PROXY_OPTIONS = ("grpc.enable_http_proxy", "grpc.http_proxy")


def _options_without_proxy(options: Any) -> tuple[Any, ...]:
    """The caller's gRPC channel options without proxy settings, plus the one that turns the proxy off."""
    kept = tuple(pair for pair in (options or ()) if not (isinstance(pair, (tuple, list)) and pair and pair[0] in _PROXY_OPTIONS))
    return kept + (("grpc.enable_http_proxy", 0),)


def _plain_channel_without_proxy(target: str, compression: Any) -> Any:
    """A plain gRPC channel to ``target`` that reads no proxy (for an exporter release whose constructor takes no channel
    options)."""
    import grpc

    if compression is None:
        try:
            from opentelemetry.exporter.otlp.proto.grpc.exporter import environ_to_compression

            compression = environ_to_compression("OTEL_EXPORTER_OTLP_TRACES_COMPRESSION") or environ_to_compression(
                "OTEL_EXPORTER_OTLP_COMPRESSION"
            )
        except Exception:  # no compression setting can be read: none is used
            compression = None
    return grpc.insecure_channel(target, options=list(_options_without_proxy(None)), compression=compression)


def _grpc_plain_requested(endpoint: str | None, insecure: Any) -> bool:
    """True when the settings ask for a plain channel to the gRPC endpoint (for any target spelling)."""
    target = _grpc_target(endpoint)
    try:
        scheme = target[0] if target else urlsplit(endpoint or "").scheme.lower()
    except ValueError:
        scheme = ""
    return _plain_text_requested((scheme, "", 0), insecure)


# The endpoint of an exporter that is off. A package that builds a new exporter from the endpoint of
# this one passes it on, and the new exporter is off as well. The start banner prints it as it is.
_GRPC_OFF_ENDPOINT = "none, gRPC export is off (set FI_GRPC_URL)"
_grpc_off_warned: set[str] = set()


def _warn_grpc_off(host: str) -> None:
    """One warning per host and process: a program can build several exporters."""
    if host not in _grpc_off_warned:
        _grpc_off_warned.add(host)
        logger.warning("%s", grpc_off_message(host))


class GRPCSpanExporter(_GRPCSpanExporter):
    """
    OTLP span exporter using gRPC.
    Args:
        endpoint (str, optional): OpenTelemetry Collector receiver endpoint. If omitted or None,
            `FI_GRPC_URL` is used, defaulting to the Future AGI gRPC endpoint. When `FI_GRPC_URL`
            is not set and `FI_BASE_URL` or `FI_TRACES_URL` names a host other than
            api.futureagi.com, the exporter logs one warning, opens no connection and exports nothing.
        headers: Headers to send when exporting. For a Future AGI endpoint, the
            `FI_API_KEY` and `FI_SECRET_KEY` environment variables are added when no
            credential header is given.
        allow_insecure_http (bool): Allow Future AGI keys over a plain channel to any self-hosted host, like
            ``FI_ALLOW_INSECURE_HTTP=1``; loopback and private hosts are allowed without it unless
            ``FI_ALLOW_INSECURE_HTTP=0``, which this option outranks. It does not apply to a Future AGI host. A plain
            channel this exporter builds reads no proxy (``grpc.enable_http_proxy`` is ``0``).
    """

    # True when no gRPC address is known for the configured host: nothing is sent.
    _fi_off = False

    def __init__(self, *args: Any, allow_insecure_http: bool = False, **kwargs: Any):
        # The addresses zero-code start resolved, which may come from its config file.
        addresses = kwargs.pop("_fi_addresses", None)
        # register() replaces the provider's default exporter at once, so that one has nothing to say.
        temporary = kwargs.pop("_fi_temporary", False)
        bound_args = _get_class_signature(_GRPCSpanExporter, "grpc").bind_partial(*args, **kwargs)
        if "timeout" in bound_args.arguments:
            bound_args.arguments["timeout"] = _check_export_timeout(bound_args.arguments["timeout"])
        # Read once; gRPC metadata names are lower case.
        caller_headers = _materialize_headers(bound_args.arguments.get("headers"), lower=True)
        if "headers" in bound_args.arguments:
            bound_args.arguments["headers"] = caller_headers

        endpoint = bound_args.arguments.get("endpoint")
        from_env = endpoint is None
        if from_env:
            if addresses is None:
                addresses = (os.getenv("FI_BASE_URL"), os.getenv("FI_TRACES_URL"))
                endpoint = get_env_grpc_collector_endpoint()
            else:
                endpoint = grpc_endpoint_beside(*addresses)
            if endpoint is None:
                endpoint = _GRPC_OFF_ENDPOINT
                if not temporary:
                    _warn_grpc_off(other_host(*addresses) or "")
            bound_args.arguments["endpoint"] = endpoint
        if endpoint == _GRPC_OFF_ENDPOINT:
            self._fi_off = True
            self._endpoint = _GRPC_OFF_ENDPOINT
            self._headers = ()
            return

        # Built once, with the caller's own arguments; the Future AGI headers are set afterwards,
        # and only when the exporter resolved a Future AGI endpoint.
        decision = _check_future_agi_endpoint(bound_args.arguments["endpoint"], True, caller_headers, named=from_env)
        forced = False
        plain_channel = False
        if decision == "fi":
            if _force_tls_for_future_agi(bound_args.arguments["endpoint"], bound_args.arguments.get("insecure"), allow_insecure_http):
                # TLS for a Future AGI target: the argument and both OTEL_EXPORTER_OTLP*_INSECURE variables are not read.
                bound_args.arguments["insecure"] = False
                forced = True
            else:
                plain_channel = _grpc_plain_requested(bound_args.arguments["endpoint"], bound_args.arguments.get("insecure"))
        else:
            _refuse_fi_header_names_in_environment()
        rebuild_channel = False
        if plain_channel:
            if "channel_options" in _get_class_signature(_GRPCSpanExporter, "grpc").parameters:
                bound_args.arguments["channel_options"] = _options_without_proxy(bound_args.arguments.get("channel_options"))
            else:
                rebuild_channel = True
        super().__init__(*bound_args.args, **bound_args.kwargs)
        try:
            if rebuild_channel:
                stub = getattr(self, "_stub", None)
                if stub is None:
                    raise _unsupported_exporter(self, "opentelemetry-exporter-otlp-proto-grpc")
                self._client = stub(_plain_channel_without_proxy(self._endpoint, bound_args.arguments.get("compression")))
            resolved = _check_future_agi_endpoint(getattr(self, "_endpoint", None), True, caller_headers)
            resolved_target = _grpc_target(getattr(self, "_endpoint", None))
            written = _written_host(getattr(self, "_endpoint", None))
            if resolved == "fi" and not forced and resolved_target and not _is_loopback_host(written) and _fi_keys_configured(caller_headers):
                if _is_futureagi_host(resolved_target[1]):
                    raise UnsupportedFutureAGIEndpointError(
                        "The exporter resolved a Future AGI endpoint that was not set up for TLS, so the Future AGI "
                        "credentials are not sent to it. Set FI_GRPC_URL to the Future AGI gRPC target, or remove the credentials.",
                        "insecure_futureagi_grpc",
                    )
                _authorize_plain_text(written or resolved_target[1], resolved_target[2], allow_insecure_http, grpc=True)
        except (UnsupportedFutureAGIEndpointError, UnsupportedOTLPExporterError):
            _close_after_refusal(self, _GRPCSpanExporter)
            raise
        if resolved == "fi":
            _pin_grpc_headers(self, _with_fi_auth_headers(caller_headers, add_env_keys=True), caller_headers)

    def export(self, spans: Any, *args: Any, **kwargs: Any) -> SpanExportResult:
        """Export ``spans``, with the hide settings applied to those a library wrote itself."""
        if self._fi_off:
            return SpanExportResult.FAILURE
        return super().export(apply_settings(spans), *args, **kwargs)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True if self._fi_off else super().force_flush(timeout_millis)

    def shutdown(self) -> None:
        """Clean up any resources before shutting down."""
        if self._fi_off:
            return
        try:
            if hasattr(self, "_session") and self._session:
                self._session.close()
        except Exception as e:
            logger.error("Error during gRPC exporter shutdown: %s", e)
        finally:
            super().shutdown()


# The collector refuses OTLP/HTTP bodies over 16 MiB after decompression; 15 MiB leaves headroom.
_DEFAULT_HTTP_MAX_REQUEST_BYTES = 15 * 1024 * 1024
_HTTP_MAX_REQUEST_BYTES_ENV = "FI_OTLP_HTTP_MAX_REQUEST_BYTES"
_DEFAULT_HTTP_MAX_SPLIT_DEPTH = 32
_span_encoder_warning_lock = threading.Lock()
_span_encoder_missing_warned = False
# One oversize-span warning per this many seconds per exporter, so SimpleSpanProcessor (one export per span) cannot
# flood the log; the drops in between are still counted and the next warning reports them.
_OVERSIZE_WARNING_INTERVAL_SECONDS = 60.0
# The split path reads the clock through this name so tests can drive the shared deadline without sleeping.
_monotonic = time.monotonic


def _http_max_request_bytes(explicit: Optional[int]) -> int:
    """The request limit: the keyword, else ``FI_OTLP_HTTP_MAX_REQUEST_BYTES``, else 15 MiB.

    A bad keyword raises, because the caller wrote it; a bad environment value is
    reported and the default is used, so a typo in a deployment does not stop tracing.
    """
    if explicit is not None:
        if type(explicit) is not int or explicit <= 0:
            raise ValueError("max_request_bytes must be a positive integer")
        return explicit
    raw = os.getenv(_HTTP_MAX_REQUEST_BYTES_ENV, "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value > 0:
            return value
        logger.warning("%s must be a positive integer; using 15 MiB", _HTTP_MAX_REQUEST_BYTES_ENV)
    return _DEFAULT_HTTP_MAX_REQUEST_BYTES


def _upstream_span_encoder() -> Any:
    """The function the installed OTLP/HTTP span exporter encodes a batch with, or None.

    Its ``export`` looks ``encode_spans`` up in its own module globals when it runs, so reading the
    same global here measures with the very function that builds the request body. If a release stops
    exposing it under that name, the result is None and batches are sent whole, as before this bound, with a
    warning once per process: any other encoder is not proven to build the body. Resolved on every export, so
    nothing fails at import time.
    """
    module = sys.modules.get(_HTTPSpanExporter.__module__)
    encoder = getattr(module, "encode_spans", None)
    return encoder if callable(encoder) else None


def _warn_span_encoder_missing() -> None:
    global _span_encoder_missing_warned
    with _span_encoder_warning_lock:
        if _span_encoder_missing_warned:
            return
        _span_encoder_missing_warned = True
    logger.warning(
        "The OTLP span encoder could not be loaded, so HTTP span batches are sent whole, without the %s size bound.",
        _HTTP_MAX_REQUEST_BYTES_ENV,
    )


def _upstream_export_takes_timeout() -> bool:
    """Whether the installed exporter's ``export`` accepts ``timeout_millis`` (read at call time)."""
    try:
        return "timeout_millis" in inspect.signature(_HTTPSpanExporter.export).parameters
    except (TypeError, ValueError):
        return False


def _positive_seconds(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def _encoded_size(encoder: Any, spans: Any) -> int:
    # ByteSize() is the length of the serialized request body, without building the bytes.
    return encoder(spans).ByteSize()


class HTTPSpanExporter(_HTTPSpanExporter):
    """
    OTLP span exporter using HTTP.

    For more information, see:
    - `opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter`

    Each export is measured before it is sent, with the encoder the OpenTelemetry exporter builds the
    request body with. A batch whose uncompressed protobuf body is within ``max_request_bytes`` is passed
    on unchanged, as one request. A larger batch is split at span boundaries, in span order, into requests
    that each fit; a span that does not fit on its own is dropped with a warning that holds only counts
    and sizes, and counted in ``oversize_spans_dropped``. The requests session is not touched. This applies
    wherever the exporter is used, including as an exporter you pass to ``register(span_exporter=...)`` or
    one a wrapper forwards to (e.g. ``StrandsSpanExporter(HTTPSpanExporter())``); only exporters that are not
    ``HTTPSpanExporter`` (gRPC or other classes) are unchanged.

    Args:
        endpoint (str, optional): OpenTelemetry Collector receiver endpoint. If omitted or None,
            the endpoint is derived from `FI_TRACES_URL`, else `FI_BASE_URL`, defaulting to the
            Future AGI HTTP endpoint.
        headers: Headers to send when exporting. For a Future AGI endpoint, the
            `FI_API_KEY` and `FI_SECRET_KEY` environment variables are added when no
            credential header is given.
        max_request_bytes (int, optional): Largest uncompressed protobuf request body, in bytes.
            Overrides `FI_OTLP_HTTP_MAX_REQUEST_BYTES`; default 15 MiB, below the collector's 16 MiB.
        allow_insecure_http (bool): Allow Future AGI keys over plain http to any self-hosted host, like
            ``FI_ALLOW_INSECURE_HTTP=1``; loopback and private hosts are allowed without it unless
            ``FI_ALLOW_INSECURE_HTTP=0``, which this option outranks. It does not apply to a Future AGI host. A plain
            channel with a session this exporter builds reads no proxy; a session you pass that may use a proxy,
            or cannot be inspected (a hook, a routing function of ``requests`` replaced on a class or the session), raises
            ``UnsupportedFutureAGIEndpointError`` (code ``proxied``). The exporter then sends with an isolated copy of it, made
            when the exporter is built: changes the caller makes to their own session afterwards do not reach the copy. The copy
            is judged on every export: a change to it makes that export send nothing and return a failure.
    """

    def __init__(
        self,
        *args: Any,
        allow_insecure_http: bool = False,
        max_request_bytes: Optional[int] = None,
        **kwargs: Any,
    ):
        # Validated before the upstream exporter builds a session, so a bad value leaves nothing open.
        self._fi_max_request_bytes = _http_max_request_bytes(max_request_bytes)
        self._fi_drop_lock = threading.Lock()
        self._fi_oversize_spans_dropped = 0
        # When the last oversize-span warning was logged (None: not yet), and the drops since then that it did not report.
        self._fi_drop_warned_at: Optional[float] = None
        self._fi_drops_unreported = 0
        self._fi_shut_down = False
        self._fi_last_status = threading.local()
        bound_args = _get_class_signature(_HTTPSpanExporter, "http").bind_partial(*args, **kwargs)
        timeout = _check_export_timeout(bound_args.arguments.get("timeout"))
        self._fi_timeout = timeout
        if "timeout" in bound_args.arguments:
            bound_args.arguments["timeout"] = timeout
        caller_headers = _materialize_headers(bound_args.arguments.get("headers"))
        if "headers" in bound_args.arguments:
            bound_args.arguments["headers"] = caller_headers

        if bound_args.arguments.get("endpoint") is None:
            # The environment's endpoint is checked as written, before the exporter's own rewrite of its path.
            _check_future_agi_endpoint(get_env_traces_endpoint(), False, caller_headers, named=True)
            _, endpoint = _normalized_endpoint(None)
            bound_args.arguments["endpoint"] = endpoint

        # Built once, with the caller's own arguments: nothing Future AGI specific reaches the
        # session or the headers a caller supplied until the resolved endpoint is known.
        if _check_future_agi_endpoint(bound_args.arguments["endpoint"], False, caller_headers) == "fi":
            _authorize_http_endpoint(bound_args.arguments["endpoint"], allow_insecure_http, bound_args.arguments.get("session"))
        else:
            _refuse_fi_header_names_in_environment()
        super().__init__(*bound_args.args, **bound_args.kwargs)
        try:
            resolved = _check_future_agi_endpoint(getattr(self, "_endpoint", None), False, caller_headers)
            if resolved == "fi":
                _pin_http_headers(
                    self,
                    _with_fi_auth_headers(caller_headers, add_env_keys=True),
                    caller_headers,
                    bound_args.arguments.get("session"),
                )
                origin = _http_origin(getattr(self, "_endpoint", None))
                plain = bool(origin and origin[0] == "http")
                _secure_http_transport(self, plain, bound_args.arguments.get("session"))
        except (UnsupportedFutureAGIEndpointError, UnsupportedOTLPExporterError):
            _close_after_refusal(self, _HTTPSpanExporter)
            raise
        client_obj = getattr(self, "_client", None)
        orig_client_export = getattr(client_obj, "export", None) if client_obj is not None else None
        if client_obj is not None and callable(orig_client_export):
            def _logged_client_export(*c_args: Any, **c_kwargs: Any) -> Any:
                res = orig_client_export(*c_args, **c_kwargs)
                status_code = getattr(res, "status_code", None)
                self._fi_record_status(status_code)
                if not getattr(res, "success", True):
                    self._fi_log_export_failure(
                        status_code,
                        str(getattr(res, "error", "") or ""),
                    )
                return res
            client_obj.export = _logged_client_export

    @property
    def oversize_spans_dropped(self) -> int:
        """Spans this exporter dropped because each one alone encodes to more than the request limit."""
        with self._fi_drop_lock:
            return self._fi_oversize_spans_dropped

    def export(self, spans: Any, *args: Any, **kwargs: Any) -> Any:
        """Export ``spans``. On a plain channel that carries Future AGI keys, the session that sends is judged first, as it is when
        the export runs: it must still be the isolated copy this exporter installed, with no proxy, no environment, no hook and the
        routing functions of ``requests``. Otherwise nothing is sent and the export fails with ``UnsupportedFutureAGIEndpointError``
        code ``proxied`` logged.

        A batch whose encoded body exceeds ``max_request_bytes`` is sent as several requests, in span order; see the class
        docstring. The first request that fails ends the export with ``FAILURE`` and the rest are not sent. The deadline is
        the exporter's timeout from the start of this call, and it is checked before every request: no request starts after
        it. When the installed release's ``export`` accepts ``timeout_millis``, each request receives what is left of it.
        Known limit: on releases whose export takes no per-call timeout, the one chunk in flight may run up to the upstream
        exporter's own timeout, plus its retries, past the deadline.

        After ``shutdown()`` every export returns ``FAILURE`` at once: nothing is measured, counted or sent."""
        # First, on every path: a batch handed over after shutdown is not encoded, counted as dropped or sent.
        if self._fi_is_shut_down():
            logger.warning("OTLP/HTTP exporter already shut down; the batch was not sent.")
            return SpanExportResult.FAILURE
        started = _monotonic()
        spans = apply_settings(spans)
        # Only a sized sequence can be measured and then sent; an iterator would be used up by measuring it.
        if not isinstance(spans, (list, tuple)) or not spans:
            return self._fi_export_request(spans, args, kwargs)
        encoder = _upstream_span_encoder()
        limit = self._fi_request_limit()
        if encoder is None:
            _warn_span_encoder_missing()
            result = self._fi_export_request(spans, args, kwargs)
            if result != SpanExportResult.SUCCESS and self._fi_last_export_status() == 413:
                return self._fi_handle_413_batch(None, spans, None, limit, started, args, kwargs)
            return result
        try:
            size = _encoded_size(encoder, spans)
        except Exception:
            # The exporter cannot encode this batch either; it reports that as it does without the size bound.
            return self._fi_export_request(spans, args, kwargs)
        if size <= limit:
            result = self._fi_export_request(spans, args, kwargs)
            if result != SpanExportResult.SUCCESS and self._fi_last_export_status() == 413:
                return self._fi_handle_413_batch(encoder, spans, size, limit, started, args, kwargs)
            return result
        return self._fi_export_split(encoder, spans, size, limit, started, args, kwargs)

    def _fi_status_state(self) -> threading.local:
        state = self.__dict__.get("_fi_last_status")
        if state is None:
            state = threading.local()
            self._fi_last_status = state
        return state

    def _fi_record_status(self, status_code: Optional[int]) -> None:
        self._fi_status_state().code = status_code

    def _fi_last_export_status(self) -> Optional[int]:
        return getattr(self._fi_status_state(), "code", None)

    def _fi_handle_413_batch(
        self,
        encoder: Any,
        spans: Any,
        size: Optional[int],
        limit: int,
        started: float,
        args: tuple,
        kwargs: Dict[str, Any],
    ) -> Any:
        total = len(spans)
        if total <= 1:
            single_size = size if size is not None else 0
            self._fi_record_oversize_drops([single_size], total, limit, collector_413=True)
            return SpanExportResult.FAILURE
        middle = total // 2
        logger.warning(
            "OTLP/HTTP collector returned HTTP 413 for batch of %d spans; splitting into %d and %d spans (depth 1/%d).",
            total,
            middle,
            total - middle,
            _DEFAULT_HTTP_MAX_SPLIT_DEPTH,
        )
        return self._fi_send_chunks(
            encoder,
            [list(spans[:middle]), list(spans[middle:])],
            total,
            limit,
            started,
            args,
            kwargs,
            initial_depth=1,
        )

    def _fi_request_limit(self) -> int:
        limit = self.__dict__.get("_fi_max_request_bytes") or _DEFAULT_HTTP_MAX_REQUEST_BYTES
        # A release with its own request-size check fails a body over that size, so a lower native limit wins.
        native = getattr(self, "_max_request_size", None)
        if type(native) is int and 0 < native < limit:
            limit = native
        return limit

    def _fi_export_budget(self, kwargs: Mapping[str, Any]) -> Optional[float]:
        """Seconds from the start of the export after which no request starts: the exporter's timeout, capped by a
        ``timeout_millis`` the caller passed. See ``export`` for the request in flight at that point.

        The timeout is read where the release keeps it (``_timeout`` on 1.29), else the ``timeout`` argument, else the
        OpenTelemetry environment variables and their 10 second default, the order the exporter resolves it in."""
        budget = _positive_seconds(getattr(self, "_timeout", None))
        if budget is None:
            budget = _positive_seconds(self.__dict__.get("_fi_timeout"))
        if budget is None:
            for name in ("OTEL_EXPORTER_OTLP_TRACES_TIMEOUT", "OTEL_EXPORTER_OTLP_TIMEOUT"):
                with contextlib.suppress(ValueError):
                    budget = _positive_seconds(float(os.environ.get(name, "")))
                if budget is not None:
                    break
            else:
                budget = 10.0
        given = _positive_seconds(kwargs.get("timeout_millis"))
        if given is not None:
            given /= 1000.0
            budget = given if budget is None else min(budget, given)
        return budget

    def _fi_is_shut_down(self) -> bool:
        return bool(self.__dict__.get("_fi_shut_down")) or getattr(self, "_shutdown", False) is True

    def _fi_record_oversize_drops(
        self,
        oversize: List[int],
        total: int,
        limit: int,
        *,
        collector_413: bool = False,
    ) -> None:
        if not oversize:
            return
        # Every drop is counted; only the warning is rate-limited.
        unreported = 0
        with self._fi_drop_lock:
            self._fi_oversize_spans_dropped += len(oversize)
            at = _monotonic()
            last = self._fi_drop_warned_at
            report = last is None or at - last >= _OVERSIZE_WARNING_INTERVAL_SECONDS
            if report:
                self._fi_drop_warned_at = at
                unreported, self._fi_drops_unreported = self._fi_drops_unreported, 0
            else:
                self._fi_drops_unreported += len(oversize)
        if not report:
            return
        if collector_413:
            logger.warning(
                "Dropped %d of %d spans after collector rejected single-span OTLP/HTTP request with HTTP 413 "
                "(largest %d bytes, %d bytes in total; %d more dropped since the last such warning, which is logged "
                "at most once a minute). Reduce span payload size or raise the collector request body limit.",
                len(oversize),
                total,
                max(oversize),
                sum(oversize),
                unreported,
            )
            return
        configured = self.__dict__.get("_fi_max_request_bytes") or _DEFAULT_HTTP_MAX_REQUEST_BYTES
        # _fi_request_limit only goes below the configured limit for the release's own request-size limit,
        # which our setting cannot raise, so the advice names that limit instead.
        if limit < configured:
            advice = (
                "This is the installed OpenTelemetry exporter's own request size limit (_max_request_size), "
                "which is lower than max_request_bytes."
            )
        else:
            advice = (
                f"Raise {_HTTP_MAX_REQUEST_BYTES_ENV} or register(max_request_bytes=...) if the collector "
                "accepts larger requests."
            )
        # Counts and sizes only: span names, attributes and content stay out of logs.
        logger.warning(
            "Dropped %d of %d spans whose OTLP/HTTP request alone would exceed %d bytes (largest %d bytes, %d bytes "
            "in total; %d more dropped since the last such warning, which is logged at most once a minute). %s",
            len(oversize),
            total,
            limit,
            max(oversize),
            sum(oversize),
            unreported,
            advice,
        )

    def _fi_export_split(
        self, encoder: Any, spans: Any, size: int, limit: int, started: float, args: tuple, kwargs: Dict[str, Any]
    ) -> Any:
        total = len(spans)
        try:
            sizes = [size] if total == 1 else [_encoded_size(encoder, [span]) for span in spans]
        except Exception:
            return self._fi_export_request(spans, args, kwargs)

        kept = [(span, n) for span, n in zip(spans, sizes) if n <= limit]
        oversize = [n for n in sizes if n > limit]
        if oversize:
            self._fi_record_oversize_drops(oversize, total, limit)

        # A request for one span repeats the resource and scope that a shared request holds once, so the sum of
        # single-span sizes bounds the size of their shared request from above; each chunk is still measured
        # before it is sent.
        chunks: List[List[Any]] = []
        current: List[Any] = []
        current_bytes = 0
        for span, n in kept:
            if current and current_bytes + n > limit:
                chunks.append(current)
                current, current_bytes = [], 0
            current.append(span)
            current_bytes += n
        if current:
            chunks.append(current)

        return self._fi_send_chunks(
            encoder,
            chunks,
            total,
            limit,
            started,
            args,
            kwargs,
            dropped_any=bool(oversize),
        )

    def _fi_send_chunks(
        self,
        encoder: Any,
        chunks: List[List[Any]],
        total: int,
        limit: int,
        started: float,
        args: tuple,
        kwargs: Dict[str, Any],
        *,
        dropped_any: bool = False,
        initial_depth: int = 0,
    ) -> Any:
        budget = self._fi_export_budget(kwargs)
        deadline = None if budget is None else started + budget
        pass_timeout = not args and _upstream_export_takes_timeout()
        total_kept = sum(len(chunk) for chunk in chunks)
        sent = 0
        pending = [(chunk, initial_depth) for chunk in reversed(chunks)]
        while pending:
            chunk, depth = pending.pop()
            if encoder is not None and len(chunk) > 1 and not self._fi_fits(encoder, chunk, limit):
                middle = len(chunk) // 2
                if 0 < middle < len(chunk) and depth < _DEFAULT_HTTP_MAX_SPLIT_DEPTH:
                    pending.append((chunk[middle:], depth + 1))
                    pending.append((chunk[:middle], depth + 1))
                    continue
            unsent = total_kept - sent
            if self._fi_is_shut_down():
                logger.warning("OTLP/HTTP export stopped at shutdown: %d of %d spans were not sent.", unsent, total)
                return SpanExportResult.FAILURE
            call_kwargs = kwargs
            if deadline is not None:
                remaining = deadline - _monotonic()
                if remaining <= 0:
                    logger.warning(
                        "OTLP/HTTP export ran out of its timeout: %d of %d spans were not sent.", unsent, total
                    )
                    return SpanExportResult.FAILURE
                if pass_timeout:
                    call_kwargs = dict(kwargs, timeout_millis=remaining * 1000.0)
            if self._fi_export_request(chunk, args, call_kwargs, contain=True) != SpanExportResult.SUCCESS:
                if self._fi_last_export_status() == 413:
                    if len(chunk) > 1 and depth < _DEFAULT_HTTP_MAX_SPLIT_DEPTH:
                        middle = len(chunk) // 2
                        if 0 < middle < len(chunk):
                            logger.warning(
                                "OTLP/HTTP collector returned HTTP 413 for batch of %d spans; splitting into %d and %d "
                                "spans (depth %d/%d).",
                                len(chunk),
                                middle,
                                len(chunk) - middle,
                                depth + 1,
                                _DEFAULT_HTTP_MAX_SPLIT_DEPTH,
                            )
                            pending.append((chunk[middle:], depth + 1))
                            pending.append((chunk[:middle], depth + 1))
                            continue
                    if len(chunk) == 1:
                        dropped_any = True
                        single_size = 0
                        if encoder is not None:
                            with contextlib.suppress(Exception):
                                single_size = _encoded_size(encoder, chunk)
                        self._fi_record_oversize_drops([single_size], total, limit, collector_413=True)
                        sent += 1
                        continue
                logger.warning(
                    "OTLP/HTTP export stopped after a request for %d spans failed: %d more of %d spans were not sent.",
                    len(chunk),
                    unsent - len(chunk),
                    total,
                )
                return SpanExportResult.FAILURE
            sent += len(chunk)
        return SpanExportResult.FAILURE if dropped_any else SpanExportResult.SUCCESS

    @staticmethod
    def _fi_fits(encoder: Any, chunk: List[Any], limit: int) -> bool:
        try:
            return _encoded_size(encoder, chunk) <= limit
        except Exception:
            # Every span in it was encoded on its own already; let the exporter report the failure when it sends.
            return True

    def _fi_log_export_failure(self, status_code: Optional[int], reason: str = "") -> None:
        endpoint = getattr(self, "_endpoint", "") or ""
        host = urlparse(endpoint).netloc or endpoint
        if status_code in (401, 403):
            logger.error(
                "Failed to export spans to %s (host %s): HTTP %s %s. "
                "Verify FI_API_KEY/FI_SECRET_KEY and check FI_BASE_URL / FI_TRACES_URL "
                "(unset endpoints default to https://api.futureagi.com).",
                endpoint,
                host,
                status_code,
                reason,
            )
        elif status_code is not None:
            logger.error(
                "Failed to export spans to %s: HTTP %s %s.",
                endpoint,
                status_code,
                reason,
            )
        else:
            logger.error(
                "Failed to export spans to %s%s.",
                endpoint,
                f": {reason}" if reason else "",
            )

    def _export(self, serialized_data: bytes, *args: Any, **kwargs: Any) -> Any:
        parent_export = getattr(super(), "_export", None)
        if callable(parent_export):
            resp = parent_export(serialized_data, *args, **kwargs)
            status_code = getattr(resp, "status_code", None) if resp is not None else None
            self._fi_record_status(status_code)
            if resp is not None and not getattr(resp, "ok", True):
                self._fi_log_export_failure(status_code, str(getattr(resp, "reason", "")))
            return resp
        client = getattr(self, "_client", None)
        if client is not None and callable(getattr(client, "export", None)):
            res = client.export(serialized_data)
            status_code = getattr(res, "status_code", None)
            self._fi_record_status(status_code)
            if not getattr(res, "success", True):
                self._fi_log_export_failure(status_code, str(getattr(res, "error", "") or ""))
            return res
        raise AttributeError("OTLPSpanExporter has neither _export nor _client.export")

    def _fi_export_request(self, spans: Any, args: tuple, kwargs: Mapping[str, Any], contain: bool = False) -> Any:
        """One upstream export: one request body, sent through the session the exporter holds."""
        self._fi_record_status(None)
        held = self.__dict__.get("_fi_sender")
        changed = (
            "Future AGI keys are not sent over a plain channel with a session that may send through a proxy, runs a hook or "
            "cannot be inspected (code proxied): the session this exporter sends with was changed after it was built."
        )
        if held is not None and (_requests_session_of(self) is not held[0] or not _sender_is_sound(*held)):
            logger.error(changed)
            return SpanExportResult.FAILURE
        try:
            return super().export(spans, *args, **kwargs)
        except _SenderRefused:
            logger.error(changed)
        except _RedirectRefused:
            logger.error("A request that carries Future AGI keys was answered with a redirect, which is not followed.")
        except Exception as error:
            if not contain:
                raise
            # Part of a split batch: fail it like a refused request. Exception text can carry request data; log its type.
            logger.error("An OTLP/HTTP request for %d spans failed (%s).", len(spans), type(error).__name__)
        return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        """Clean up any resources before shutting down."""
        # Set first: a split export running on another thread checks it before each request.
        self._fi_shut_down = True
        try:
            if hasattr(self, "_session") and self._session:
                self._session.close()
        except Exception as e:
            logger.error("Error during HTTP exporter shutdown: %s", e)
        finally:
            super().shutdown()


def _exporter_transport(exporter: SpanExporter) -> str:
    if isinstance(exporter, _HTTPSpanExporter):
        return "HTTP"
    if isinstance(exporter, _GRPCSpanExporter):
        return "gRPC"
    else:
        return exporter.__class__.__name__


def _printable_headers(
    headers: Union[List[Tuple[str, str]], Dict[str, str]]
) -> Dict[str, str]:
    if isinstance(headers, dict):
        return {key: "****" for key, _ in headers.items()}
    return {key: "****" for key, _ in headers}


def _construct_http_endpoint(parsed_endpoint: ParseResult) -> ParseResult:
    return parsed_endpoint._replace(path="/tracer/v1/traces")


def _normalized_endpoint(endpoint: Optional[str]) -> Tuple[ParseResult, str]:
    if endpoint is None:
        endpoint = get_env_traces_endpoint()

    parsed = urlparse(endpoint)
    parsed = _construct_http_endpoint(parsed)

    return parsed, parsed.geturl()


_EXPORTER_PACKAGES = {
    "http": "opentelemetry-exporter-otlp-proto-http",
    "grpc": "opentelemetry-exporter-otlp-proto-grpc",
}


def _installed_minor(kind: str) -> int | None:
    """The minor version of the installed exporter package (1.<minor>.x), if it can be read."""
    try:
        from importlib.metadata import PackageNotFoundError, version

        parts = version(_EXPORTER_PACKAGES[kind]).split(".")
        return int(parts[1]) if parts[0] == "1" else None
    except (PackageNotFoundError, ValueError, IndexError):  # pragma: no cover - metadata unavailable or unusual
        return None


def _documented_init_signature(kind: str) -> inspect.Signature:
    """The ``__init__`` parameters the OTLP span exporters document, without ``self``.

    Used when the class's ``__init__`` is wrapped by a bare ``(self, *args, **kwargs)``
    function, so its own signature names none of them. The positional order is the
    one of the installed release: ``channel_options`` follows ``compression`` from 1.35
    and ``retryable_error_codes`` follows it from 1.42 (gRPC). Parameters a release
    does not have pass through ``**kwargs`` unchanged.
    """
    P = inspect.Parameter
    minor = _installed_minor(kind)
    if kind == "http":
        names = [
            "endpoint",
            "certificate_file",
            "client_key_file",
            "client_certificate_file",
            "headers",
            "timeout",
            "compression",
            "session",
        ]
    else:
        names = ["endpoint", "insecure", "credentials", "headers", "timeout", "compression"]
        if minor is None or minor >= 35:
            names.append("channel_options")
        if minor is None or minor >= 42:
            names.append("retryable_error_codes")
    params = [P(n, P.POSITIONAL_OR_KEYWORD, default=None) for n in names]
    params.append(P("kwargs", P.VAR_KEYWORD))
    return inspect.Signature(params)


def _get_class_signature(fn: Type[Any], kind: str | None = None) -> inspect.Signature:
    """The signature callers of ``fn`` bind against, following any ``__wrapped__`` chain.

    When what remains is only ``*args``/``**kwargs`` (a wrapper that does not expose
    the function it wraps), ``kind`` ("http" or "grpc") selects the exporter's
    documented parameters instead.
    """
    sig = inspect.signature(fn, follow_wrapped=True)
    named = [
        p
        for p in sig.parameters.values()
        if p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]
    if kind is not None and not named:
        return _documented_init_signature(kind)
    return sig


def check_custom_eval_config_exists(
    project_name: str,
    eval_tags: list,
    project_type: str = ProjectType.EXPERIMENT.value,
    base_url: Optional[str] = None,
    allow_insecure_http: bool = False,
) -> bool:
    """
    Check if a custom eval config exists for a given project.
    """
    if not eval_tags:
        return False

    from_env = base_url is None
    if base_url is None:
        base_url = get_env_collector_endpoint()

    base_url = base_url.rstrip("/")
    url = f"{base_url}/tracer/custom-eval-config/check_exists/"
    send_keys = _guard_future_agi_request(url, allow=allow_insecure_http, base=base_url, from_env=from_env)

    try:
        headers = {
            CONTENT_TYPE: "application/json",
            **((get_env_fi_auth_header() or {}) if send_keys else {}),
        }

        response = _post_with_keys(
            url,
            send_keys,
            headers=headers,
            json={"project_name": project_name, "eval_tags": eval_tags, "project_type": project_type},
        )

        response.raise_for_status()
        return response.json().get("result", {}).get("exists", False)

    except Exception as e:
        print(f"Failed to check custom eval config: {_setup_error_text(e)}", file=sys.stderr)
        return False
