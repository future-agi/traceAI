"""Enrich ADK-owned spans without replacing its execution or stream lifecycle."""

import copy
import inspect
import json
import os
import sys
from functools import wraps
from types import ModuleType
from typing import Any, Callable, Mapping, Sequence

import wrapt
from opentelemetry import trace
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY, Context, get_value
from opentelemetry.util.types import Attributes, AttributeValue

from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.fi_types import SpanAttributes as SA

# Do not export arbitrary ADK attributes: legacy payloads, state, and future
# experimental attributes can contain content outside TraceConfig's namespace.
_METADATA = frozenset(
    {
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "gen_ai.response.id",
        "gen_ai.response.finish_reasons",
        "gen_ai.agent.name",
        "gen_ai.agent.id",
        "gen_ai.tool.name",
        "gen_ai.tool.type",
        "gen_ai.tool.call.id",
        "gen_ai.request.temperature",
        "gen_ai.request.top_p",
        "gen_ai.request.top_k",
        "gen_ai.request.max_tokens",
        "gen_ai.span.kind",
        SA.SESSION_ID,
        SA.USER_ID,
        "error.type",
    }
)
_SESSION_SOURCE_KEYS = frozenset(
    {SA.GEN_AI_CONVERSATION_ID, "gcp.vertex.agent.session_id"}
)
_MAX_STACK_DEPTH = 32
_CAPTURE_CONTENT_ENV = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
_ADK_CAPTURE_CONTENT_ENV = "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"
_ADK_IGNORE_RUN_CONFIG_ENV = "ADK_TELEMETRY_IGNORE_RUN_CONFIG"
_SPAN_CONTENT_MODES = frozenset({"SPAN_ONLY", "SPAN_AND_EVENT"})
# "true" and "1" are the older spelling of EVENT_ONLY.
_EVENT_CONTENT_VALUES = frozenset({"EVENT_ONLY", "TRUE", "1"})
_FALSY_ENV_VALUES = frozenset({"0", "false", "no", "off"})
_TRUTHY_ENV_VALUES = frozenset({"1", "true"})
_CONTENT = {
    "gen_ai.input.messages": SA.GEN_AI_INPUT_MESSAGES,
    "gen_ai.output.messages": SA.GEN_AI_OUTPUT_MESSAGES,
    "gen_ai.system_instructions": SA.GEN_AI_SYSTEM_INSTRUCTIONS,
    "gen_ai.tool.call.arguments": SA.INPUT_VALUE,
    "gen_ai.tool.call.result": SA.OUTPUT_VALUE,
    "gcp.vertex.agent.tool_call_args": SA.INPUT_VALUE,
    "gcp.vertex.agent.tool_response": SA.OUTPUT_VALUE,
}
_USAGE = {
    "prompt_token_count": SA.GEN_AI_USAGE_INPUT_TOKENS,
    "candidates_token_count": SA.GEN_AI_USAGE_OUTPUT_TOKENS,
    "total_token_count": SA.GEN_AI_USAGE_TOTAL_TOKENS,
    "cached_content_token_count": SA.GEN_AI_USAGE_CACHE_READ_TOKENS,
    "thoughts_token_count": SA.GEN_AI_USAGE_OUTPUT_TOKENS_REASONING,
}


def _kind(name: str) -> str:
    operation = name.split(" ", 1)[0]
    if operation in {"call_llm", "generate_content", "chat", "inference"}:
        return "LLM"
    if operation == "execute_tool" and name not in {
        "execute_tool (merged)",
        "execute_tool (merged tools)",
    }:
        return "TOOL"
    if operation in {"invoke_agent", "agent_run"}:
        return "AGENT"
    return "CHAIN"


class _Attributes:
    def __init__(
        self, config: TraceConfig, *, opt_outs_hide_errors: bool = False
    ) -> None:
        # Whether an ADK or OpenTelemetry opt-out also keeps error texts off. A
        # config that the application gave decides about them itself.
        self.opt_outs_hide_errors = opt_outs_hide_errors
        # Aggregated native JSON cannot safely implement per-part masking.
        # Fine-grained hiding therefore conservatively hides that direction.
        self.hide_input = any(
            (
                config.hide_inputs,
                config.hide_input_messages,
                config.hide_input_text,
                config.hide_input_images,
            )
        )
        self.hide_output = any(
            (config.hide_outputs, config.hide_output_messages, config.hide_output_text)
        )
        self.hide_parameters = config.hide_llm_invocation_parameters

    @property
    def captures_content(self) -> bool:
        return not (self.hide_input and self.hide_output)

    def map(
        self,
        key: str,
        value: AttributeValue,
        *,
        suppress_content: bool = False,
    ) -> dict[str, AttributeValue]:
        if key in _SESSION_SOURCE_KEYS:
            if value == "":
                return {}
            return {SA.GEN_AI_CONVERSATION_ID: value, SA.SESSION_ID: value}
        if key in _METADATA:
            return {key: value}
        if key.startswith("gen_ai.usage.") and isinstance(value, (int, float)):
            return {key: value}
        if key in _CONTENT:
            target = _CONTENT[key]
            output = target in {SA.OUTPUT_VALUE, SA.GEN_AI_OUTPUT_MESSAGES}
            if suppress_content or (self.hide_output if output else self.hide_input):
                return {}
            mapped = {target: value}
            if target in {SA.GEN_AI_INPUT_MESSAGES, SA.GEN_AI_OUTPUT_MESSAGES}:
                mapped[SA.OUTPUT_VALUE if output else SA.INPUT_VALUE] = value
                mapped[SA.OUTPUT_MIME_TYPE if output else SA.INPUT_MIME_TYPE] = (
                    "application/json"
                )
            return mapped
        if key in {"gcp.vertex.agent.llm_request", "gcp.vertex.agent.llm_response"}:
            return self._legacy_payload(key, value, suppress_content=suppress_content)
        return {}

    def _legacy_payload(
        self,
        key: str,
        value: AttributeValue,
        *,
        suppress_content: bool = False,
    ) -> dict[str, AttributeValue]:
        if not isinstance(value, str):
            return {}
        try:
            data = json.loads(value)
        except ValueError:
            # Drop malformed native payloads, without logging private content.
            return {}
        if not isinstance(data, dict):
            return {}
        attrs: dict[str, AttributeValue] = {}
        hide_output = suppress_content or self.hide_output
        hide_input = suppress_content or self.hide_input
        if key.endswith("llm_response"):
            usage = data.get("usage_metadata")
            if isinstance(usage, dict):
                for source, target in _USAGE.items():
                    count = usage.get(source)
                    if isinstance(count, int) and not isinstance(count, bool):
                        attrs[target] = count
            if not hide_output and isinstance(data.get("content"), dict):
                content = json.dumps(data["content"])
                attrs.update(
                    {
                        SA.OUTPUT_VALUE: content,
                        SA.OUTPUT_MIME_TYPE: "application/json",
                        SA.GEN_AI_OUTPUT_MESSAGES: json.dumps([data["content"]]),
                    }
                )
        else:
            if isinstance(data.get("model"), str):
                attrs[SA.GEN_AI_REQUEST_MODEL] = data["model"]
            if not hide_input:
                # Never forward raw config: HTTP options can contain credentials.
                if isinstance(data.get("contents"), list):
                    content = json.dumps(data["contents"])
                    attrs.update(
                        {
                            SA.INPUT_VALUE: content,
                            SA.INPUT_MIME_TYPE: "application/json",
                            SA.GEN_AI_INPUT_MESSAGES: content,
                        }
                    )
                config = data.get("config")
                if isinstance(config, dict):
                    if "system_instruction" in config:
                        attrs[SA.GEN_AI_SYSTEM_INSTRUCTIONS] = json.dumps(
                            config["system_instruction"]
                        )
                    if not self.hide_parameters:
                        for source, target in (
                            ("temperature", "gen_ai.request.temperature"),
                            ("top_p", "gen_ai.request.top_p"),
                            ("max_output_tokens", "gen_ai.request.max_tokens"),
                        ):
                            if isinstance(config.get(source), (int, float)):
                                attrs[target] = config[source]
        return attrs

    def all(
        self,
        attributes: Mapping[str, AttributeValue] | None,
        *,
        suppress_content: bool = False,
    ) -> dict[str, AttributeValue]:
        result: dict[str, AttributeValue] = {}
        for key, value in (attributes or {}).items():
            result.update(self.map(key, value, suppress_content=suppress_content))
        if attributes and SA.SESSION_ID in attributes:
            result[SA.SESSION_ID] = attributes[SA.SESSION_ID]
        return result


def _adk_schema_is_semconv_aligned() -> bool:
    """Whether ADK writes its current span schema, without content by default. ADK
    2.4 to 2.12 can select it too, but still write the content of the legacy one."""
    version = sys.modules.get("google.adk.version")
    parts = str(getattr(version, "__version__", "")).split(".")[:2]
    if [int(part) for part in parts if part.isdigit()] < [2, 13]:
        return False
    module = sys.modules.get("google.adk.telemetry._schema_version")
    resolve = getattr(module, "resolve_schema_version", None)
    if not callable(resolve):
        return False
    aligned = getattr(module, "SCHEMA_VERSION_SEMCONV_ALIGNED", 2)
    return bool(resolve() >= aligned)


def _value_for_events_only() -> str | None:
    """The value that switches content on, but for ADK's log events only. None where
    it reaches the spans too, or where ADK's own setting keeps it off anyway."""
    value = os.environ.get(_CAPTURE_CONTENT_ENV, "").strip()
    if value.upper() not in _EVENT_CONTENT_VALUES:
        return None
    adk_setting = os.environ.get(_ADK_CAPTURE_CONTENT_ENV, "").strip().lower()
    if adk_setting in _FALSY_ENV_VALUES or not _adk_schema_is_semconv_aligned():
        return None
    return value


def _is_unknown_content_value() -> bool:
    """Whether the variable holds none of the values that ADK and OpenTelemetry
    know, as after a typing error. Such a value is read as "no content"."""
    value = os.environ.get(_CAPTURE_CONTENT_ENV, "").strip()
    known = _SPAN_CONTENT_MODES | _EVENT_CONTENT_VALUES | {"", "NO_CONTENT"}
    return value.upper() not in known and value.lower() not in _FALSY_ENV_VALUES


def _without_error_details(config: Any) -> Any:
    """The same settings as with hidden content: error texts stay out, unless
    hide_error_details or FI_HIDE_ERROR_DETAILS says otherwise."""
    if getattr(config, "_hide_error_details", None) is not None:
        return config
    hidden = copy.copy(config)
    object.__setattr__(hidden, "_hide_error_details", True)
    return hidden


def _is_span_content_opted_out(telemetry_config: Any = None) -> bool:
    """Return True when the user explicitly opted out of ADK span content."""
    ignore_env = os.environ.get(_ADK_IGNORE_RUN_CONFIG_ENV, "").strip().lower()
    ignore_per_request = (
        bool(getattr(telemetry_config, "_ignore_per_request", False))
        or ignore_env in _TRUTHY_ENV_VALUES
    )
    if not ignore_per_request and telemetry_config is not None:
        per_request_mode = getattr(telemetry_config, "capture_message_content", None)
        if per_request_mode is not None:
            mode_value = getattr(per_request_mode, "value", per_request_mode)
            return str(mode_value).strip().upper() not in _SPAN_CONTENT_MODES

    if _CAPTURE_CONTENT_ENV in os.environ:
        raw_mode = os.environ[_CAPTURE_CONTENT_ENV].strip().upper()
        if raw_mode not in _EVENT_CONTENT_VALUES:
            return raw_mode not in _SPAN_CONTENT_MODES
        # These switch content on for ADK's log events. ADK's current span schema
        # then has none; its legacy spans follow only ADK's own setting.
        if _adk_schema_is_semconv_aligned():
            return True

    raw_adk_setting = os.environ.get(_ADK_CAPTURE_CONTENT_ENV)
    if (
        raw_adk_setting is not None
        and raw_adk_setting.strip().lower() in _FALSY_ENV_VALUES
    ):
        return True

    return False


def _safe_json_serialize(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            default=lambda _: "<not serializable>",
        )
    except (TypeError, ValueError, OverflowError, RecursionError):
        return "<not serializable>"


def _safe_json_serialize_compact(value: Any) -> str:
    try:
        return json.dumps(
            value,
            separators=(",", ":"),
            ensure_ascii=False,
            default=lambda _: "<not serializable>",
        )
    except (TypeError, ValueError, OverflowError, RecursionError):
        return "<not serializable>"


def _adk_inference_scope(context: Context | None) -> Any:
    instrumentation = sys.modules.get("google.adk.telemetry._instrumentation")
    getter = getattr(instrumentation, "inference_scope", None)
    if not callable(getter):
        return None
    try:
        scope = getter(context)
        if scope is None and context is not None:
            scope = getter(None)
        return scope
    except Exception:
        return None


def _adk_telemetry_config(context: Context | None) -> Any:
    instrumentation = sys.modules.get("google.adk.telemetry._instrumentation")
    workflow_getter = getattr(instrumentation, "_workflow_scope", None)
    if callable(workflow_getter):
        try:
            scope = workflow_getter(context)
            if scope is None and context is not None:
                scope = workflow_getter(None)
            telemetry_config = getattr(scope, "telemetry_config", None)
            if telemetry_config is not None:
                return telemetry_config
        except Exception:
            pass
    return None


def _telemetry_config_from_invocation_context(
    invocation_context: Any,
    tracing_module: ModuleType | None = None,
) -> Any:
    if invocation_context is None:
        return None
    run_config = getattr(invocation_context, "run_config", None)
    telemetry_config = getattr(run_config, "telemetry", None)
    if telemetry_config is not None:
        return telemetry_config
    if tracing_module is not None:
        resolver = getattr(
            tracing_module, "_telemetry_config_from_invocation_context", None
        )
        if callable(resolver):
            try:
                return resolver(invocation_context)
            except Exception:
                return None
    return None


def _telemetry_config_from_object(value: Any) -> Any:
    if value is None:
        return None
    value_module = getattr(type(value), "__module__", "")
    if not value_module.startswith("google.adk."):
        return None
    if hasattr(value, "capture_message_content"):
        return value
    direct_telemetry = _slot_or_dict_attr(value, "telemetry")
    if direct_telemetry is not None and hasattr(
        direct_telemetry, "capture_message_content"
    ):
        return direct_telemetry
    run_config = _slot_or_dict_attr(value, "run_config")
    if run_config is not None:
        nested_telemetry = _slot_or_dict_attr(run_config, "telemetry")
        if nested_telemetry is not None and hasattr(
            nested_telemetry, "capture_message_content"
        ):
            return nested_telemetry
    return None


def _adk_telemetry_config_from_stack() -> Any:
    if "google.adk.telemetry.context" not in sys.modules:
        return None
    getframe = getattr(sys, "_getframe", None)
    if getframe is None:
        return None
    frame = getframe(1)
    try:
        depth = 0
        while frame is not None and depth < _MAX_STACK_DEPTH:
            depth += 1
            module_name = frame.f_globals.get("__name__", "")
            if isinstance(module_name, str) and module_name.startswith("google.adk."):
                for local_value in tuple(frame.f_locals.values()):
                    telemetry_config = _telemetry_config_from_object(local_value)
                    if telemetry_config is not None:
                        return telemetry_config
            frame = frame.f_back
    finally:
        frame = None
    return None


def _non_empty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _adk_session_class() -> type | None:
    for module_name in ("google.adk.sessions", "google.adk.sessions.session"):
        module = sys.modules.get(module_name)
        session_type = getattr(module, "Session", None) if module is not None else None
        if isinstance(session_type, type):
            return session_type
    return None


def _is_adk_session(value: Any, session_type: type | None) -> bool:
    if value is None:
        return False
    if session_type is not None and isinstance(value, session_type):
        return True
    value_module = getattr(type(value), "__module__", "")
    return (
        value_module.startswith("google.adk.sessions")
        and hasattr(value, "id")
        and hasattr(value, "user_id")
        and hasattr(value, "app_name")
    )


def _slot_or_dict_attr(target: Any, attribute_name: str) -> Any:
    target_dict = getattr(target, "__dict__", None)
    if isinstance(target_dict, dict) and attribute_name in target_dict:
        return target_dict[attribute_name]
    for base_class in type(target).__mro__:
        slots = base_class.__dict__.get("__slots__")
        if slots is None:
            continue
        has_slot = (
            slots == attribute_name
            if isinstance(slots, str)
            else attribute_name in slots
        )
        if has_slot:
            return getattr(target, attribute_name, None)
    return None


def _session_from_object(value: Any, session_type: type | None) -> Any:
    if _is_adk_session(value, session_type):
        return value
    value_module = getattr(type(value), "__module__", "")
    if not value_module.startswith("google.adk."):
        return None
    direct_session = _slot_or_dict_attr(value, "session")
    if _is_adk_session(direct_session, session_type):
        return direct_session
    for nested_key in ("_invocation_context", "invocation_context"):
        nested_context = _slot_or_dict_attr(value, nested_key)
        if nested_context is None:
            continue
        nested_session = _slot_or_dict_attr(nested_context, "session")
        if _is_adk_session(nested_session, session_type):
            return nested_session
    return None


def _adk_identity_from_stack(
    expected_session_id: str | None = None,
) -> tuple[str | None, str | None]:
    # ADK keeps session user_id off span attributes (log-only in 2.x) and
    # starts legacy root spans before attaching session_id. Inspect only active
    # google.adk frames on root span creation without wrapping Runner/BaseAgent.
    getframe = getattr(sys, "_getframe", None)
    if getframe is None:
        return None, None
    session_type = _adk_session_class()
    session_id = expected_session_id
    found_session_id: str | None = None
    user_id: str | None = None
    frame = getframe(1)
    try:
        depth = 0
        while frame is not None and depth < _MAX_STACK_DEPTH:
            depth += 1
            module_name = frame.f_globals.get("__name__", "")
            if isinstance(module_name, str) and module_name.startswith("google.adk."):
                frame_locals = frame.f_locals
                for local_value in tuple(frame_locals.values()):
                    session = _session_from_object(local_value, session_type)
                    if session is None:
                        continue
                    candidate_session_id = _non_empty_str(getattr(session, "id", None))
                    candidate_user_id = _non_empty_str(
                        getattr(session, "user_id", None)
                    )
                    if (
                        session_id is not None
                        and candidate_session_id is not None
                        and candidate_session_id != session_id
                    ):
                        continue
                    if found_session_id is None and candidate_session_id is not None:
                        found_session_id = candidate_session_id
                        if session_id is None:
                            session_id = candidate_session_id
                    if user_id is None and candidate_user_id is not None:
                        user_id = candidate_user_id
                    if session_id is not None and user_id is not None:
                        return found_session_id or session_id, user_id
                if module_name == "google.adk.telemetry" or module_name.startswith(
                    (
                        "google.adk.runners",
                        "google.adk.workflow.",
                        "google.adk.telemetry.",
                    )
                ):
                    candidate_session_id = _non_empty_str(
                        frame_locals.get("session_id")
                    )
                    candidate_user_id = _non_empty_str(frame_locals.get("user_id"))
                    if (
                        session_id is None
                        or candidate_session_id is None
                        or candidate_session_id == session_id
                    ):
                        if (
                            found_session_id is None
                            and candidate_session_id is not None
                        ):
                            found_session_id = candidate_session_id
                            if session_id is None:
                                session_id = candidate_session_id
                        if user_id is None and candidate_user_id is not None:
                            user_id = candidate_user_id
                        if session_id is not None and user_id is not None:
                            return found_session_id or session_id, user_id
            frame = frame.f_back
    finally:
        frame = None
    return found_session_id, user_id


def _parent_identity(
    parent: trace.Span,
) -> tuple[AttributeValue | None, AttributeValue | None]:
    if isinstance(parent, _NativeSpan):
        return parent._self_session_id, parent._self_user_id
    parent_attributes = getattr(parent, "attributes", None)
    if isinstance(parent_attributes, Mapping):
        session_id = parent_attributes.get(SA.SESSION_ID) or parent_attributes.get(
            SA.GEN_AI_CONVERSATION_ID
        )
        user_id = parent_attributes.get(SA.USER_ID)
        return session_id, user_id
    return None, None


class _NativeSpan(wrapt.ObjectProxy):
    def __init__(
        self,
        span: trace.Span,
        mapper: _Attributes,
        name: str,
        kind: str,
        *,
        session_id: AttributeValue | None = None,
        native_session_id: AttributeValue | None = None,
        user_id: AttributeValue | None = None,
        session_from_context: bool = False,
        user_from_context: bool = False,
        telemetry_config: Any = None,
        suppress_content: bool = False,
        inference_scope: Any = None,
        recorded_keys: set[str] | None = None,
    ) -> None:
        super().__init__(span)
        self._self_mapper = mapper
        self._self_name = name
        self._self_kind = kind
        self._self_session_id = session_id
        self._self_native_session_id = native_session_id
        self._self_user_id = user_id
        self._self_session_from_context = session_from_context
        self._self_user_from_context = user_from_context
        self._self_telemetry_config = telemetry_config
        self._self_suppress_content = False
        self._self_config = getattr(span, "_self_config", None)
        self._self_inference_scope = inference_scope
        self._self_recorded_keys: set[str] = (
            set(recorded_keys) if recorded_keys is not None else set()
        )
        self._suppress_content(suppress_content)

    def _suppress_content(self, opted_out: bool) -> None:
        """An ADK or OpenTelemetry opt-out keeps the content off this span and,
        without a config of the application, the texts of errors, which can quote it."""
        if opted_out == self._self_suppress_content:
            return
        self._self_suppress_content = opted_out
        if self._self_mapper.opt_outs_hide_errors and self._self_config is not None:
            self.__wrapped__._self_config = (
                _without_error_details(self._self_config)
                if opted_out
                else self._self_config
            )

    def _demote_model_container(self) -> None:
        # Legacy ADK may nest generate_content under call_llm. Keep its native
        # topology, but account for the model call and tokens only on the leaf.
        self._self_kind = "CHAIN"
        self.__wrapped__.set_attribute(SA.GEN_AI_SPAN_KIND, "CHAIN")

    def set_attribute(self, key: str, value: AttributeValue) -> None:
        self.set_attributes({key: value})

    def set_attributes(self, attributes: Mapping[str, AttributeValue]) -> None:
        mapped = self._self_mapper.all(
            attributes, suppress_content=self._self_suppress_content
        )
        if self._self_kind != "LLM":
            mapped = {
                key: value
                for key, value in mapped.items()
                if not key.startswith("gen_ai.usage.")
            }
        if SA.SESSION_ID in mapped and self._self_native_session_id is None:
            self._self_native_session_id = mapped[SA.SESSION_ID]
        if self._self_session_from_context:
            mapped.pop(SA.SESSION_ID, None)
            mapped.pop(SA.GEN_AI_CONVERSATION_ID, None)
        elif SA.SESSION_ID in mapped:
            self._self_session_id = mapped[SA.SESSION_ID]
        if self._self_user_from_context:
            mapped.pop(SA.USER_ID, None)
        elif SA.USER_ID in mapped:
            self._self_user_id = mapped[SA.USER_ID]
        self._self_recorded_keys.update(mapped)
        self.__wrapped__.set_attributes(mapped)

    def add_event(
        self, name: str, attributes: Attributes = None, timestamp: int | None = None
    ) -> None:
        # ADK's arbitrary events are not a second content channel. Exception
        # attributes/status still pass through FI's dedicated error redaction.
        if name == "exception":
            self.__wrapped__.add_event(
                name,
                attributes=self._exception_attributes(attributes),
                timestamp=timestamp,
            )

    def _exception_attributes(
        self, attributes: Attributes
    ) -> dict[str, AttributeValue]:
        mapped = self._self_mapper.all(
            attributes, suppress_content=self._self_suppress_content
        )
        mapped.update(
            {
                key: value
                for key, value in (attributes or {}).items()
                if key
                in {
                    "exception.type",
                    "exception.message",
                    "exception.stacktrace",
                    "exception.escaped",
                }
            }
        )
        return mapped

    def record_exception(
        self,
        exception: BaseException,
        attributes: Attributes = None,
        timestamp: int | None = None,
        escaped: bool = False,
    ) -> None:
        self.__wrapped__.record_exception(
            exception,
            attributes=self._exception_attributes(attributes),
            timestamp=timestamp,
            escaped=escaped,
        )

    def add_link(
        self, context: trace.SpanContext, attributes: Attributes = None
    ) -> None:
        self.__wrapped__.add_link(
            context,
            attributes=self._self_mapper.all(
                attributes, suppress_content=self._self_suppress_content
            ),
        )

    def end(self, end_time: int | None = None) -> None:
        try:
            self.__wrapped__.end(end_time)
        finally:
            self._self_inference_scope = None

    def __enter__(self) -> "_NativeSpan":
        return self

    def __exit__(self, *args: Any) -> Any:
        try:
            return self.__wrapped__.__exit__(*args)
        finally:
            self._self_inference_scope = None


def _extract_tool_response(function_response_event: Any) -> tuple[bool, Any]:
    content = getattr(function_response_event, "content", None)
    parts = getattr(content, "parts", None)
    if not parts:
        return False, None
    function_response = getattr(parts[0], "function_response", None)
    if function_response is None:
        return False, None
    response = getattr(function_response, "response", None)
    if response is None:
        return False, None
    if not isinstance(response, dict):
        return True, {"result": response}
    return True, response


def _serialize_tool_args(args: Any, tracing_module: ModuleType) -> str:
    serializer = getattr(tracing_module, "safe_json_serialize", None) or getattr(
        tracing_module, "_safe_json_serialize", None
    )
    if callable(serializer):
        serialized = serializer(args)
        if isinstance(serialized, str):
            return serialized
    return _safe_json_serialize(args)


def _serialize_tool_response(tool_response: Any, tracing_module: ModuleType) -> str:
    serializer = getattr(tracing_module, "_serialize_tool_response", None)
    if callable(serializer):
        serialized = serializer(tool_response)
        if isinstance(serialized, str):
            return serialized
    return _serialize_tool_args(tool_response, tracing_module)


def wrap_trace_tool_call(
    original: Callable[..., Any],
    tracing_module: ModuleType,
) -> Callable[..., Any]:
    """Capture tool call payloads on Future AGI spans without mutating os.environ."""
    signature = inspect.signature(original)

    @wraps(original)
    def wrapped(*call_args: Any, **call_kwargs: Any) -> Any:
        try:
            bound = signature.bind_partial(*call_args, **call_kwargs)
        except TypeError:
            return original(*call_args, **call_kwargs)

        target_span = bound.arguments.get("span") or trace.get_current_span()
        invocation_context = bound.arguments.get("invocation_context")
        telemetry_config = _telemetry_config_from_invocation_context(
            invocation_context, tracing_module
        )
        if telemetry_config is None and isinstance(target_span, _NativeSpan):
            telemetry_config = target_span._self_telemetry_config
        opted_out = _is_span_content_opted_out(telemetry_config)
        if isinstance(target_span, _NativeSpan):
            target_span._suppress_content(opted_out)

        result = original(*call_args, **call_kwargs)

        if (
            not isinstance(target_span, _NativeSpan)
            or not target_span.is_recording()
            or opted_out
            or not target_span._self_mapper.captures_content
        ):
            return result

        backfill: dict[str, AttributeValue] = {}
        if (
            not target_span._self_mapper.hide_input
            and SA.INPUT_VALUE not in target_span._self_recorded_keys
            and "args" in bound.arguments
            and bound.arguments["args"] is not None
        ):
            backfill["gen_ai.tool.call.arguments"] = _serialize_tool_args(
                bound.arguments["args"], tracing_module
            )
        if (
            not target_span._self_mapper.hide_output
            and SA.OUTPUT_VALUE not in target_span._self_recorded_keys
        ):
            has_response, normalized_response = _extract_tool_response(
                bound.arguments.get("function_response_event")
            )
            if has_response:
                backfill["gen_ai.tool.call.result"] = _serialize_tool_response(
                    normalized_response, tracing_module
                )
        if backfill:
            target_span.set_attributes(backfill)
        return result

    return wrapped


def _populate_details_from_inference_scope(
    details: dict[str, Any],
    scope: Any,
    experimental_module: ModuleType,
    *,
    include_input: bool,
    include_output: bool,
) -> None:
    if include_input:
        llm_request = getattr(scope, "llm_request", None)
        set_from_request = getattr(
            experimental_module,
            "set_operation_details_attributes_from_request",
            None,
        )
        if (
            llm_request is not None
            and callable(set_from_request)
            and not inspect.iscoroutinefunction(set_from_request)
        ):
            rebuilt_request: dict[str, Any] = {}
            try:
                set_from_request(rebuilt_request, llm_request)
            except Exception:
                rebuilt_request = {}
            for key in ("gen_ai.input.messages", "gen_ai.system_instructions"):
                if key in rebuilt_request and key not in details:
                    details[key] = rebuilt_request[key]

    if include_output:
        llm_responses = getattr(scope, "llm_responses", None)
        set_from_response = getattr(
            experimental_module,
            "set_operation_details_attributes_from_response",
            None,
        )
        if llm_responses and callable(set_from_response):
            rebuilt_response: dict[str, Any] = {}
            common_attributes: dict[str, Any] = {}
            is_reported_finish_reason = getattr(
                experimental_module, "is_reported_finish_reason", None
            )
            try:
                for llm_response in llm_responses:
                    set_from_response(llm_response, rebuilt_response, common_attributes)
                    finish_reason = getattr(llm_response, "finish_reason", None)
                    if (
                        callable(is_reported_finish_reason)
                        and is_reported_finish_reason(finish_reason)
                    ):
                        break
            except Exception:
                rebuilt_response = {}
            if (
                "gen_ai.output.messages" in rebuilt_response
                and "gen_ai.output.messages" not in details
            ):
                details["gen_ai.output.messages"] = rebuilt_response[
                    "gen_ai.output.messages"
                ]


def _serialize_experimental_value(
    value: Any,
    experimental_module: ModuleType,
) -> str:
    serializer = getattr(
        experimental_module, "_safe_json_serialize_no_whitespaces", None
    )
    if callable(serializer):
        serialized = serializer(value)
        if isinstance(serialized, str):
            return serialized
    return _safe_json_serialize_compact(value)


def wrap_maybe_log_completion_details(
    original: Callable[..., Any],
    experimental_module: ModuleType,
) -> Callable[..., Any]:
    """Capture LLM payloads on Future AGI spans without mutating os.environ."""
    signature = inspect.signature(original)

    @wraps(original)
    def wrapped(*call_args: Any, **call_kwargs: Any) -> Any:
        try:
            bound = signature.bind_partial(*call_args, **call_kwargs)
        except TypeError:
            return original(*call_args, **call_kwargs)

        span = bound.arguments.get("span")
        telemetry_config = bound.arguments.get("telemetry_config")
        if telemetry_config is None and isinstance(span, _NativeSpan):
            telemetry_config = span._self_telemetry_config
        opted_out = _is_span_content_opted_out(telemetry_config)
        if isinstance(span, _NativeSpan):
            span._suppress_content(opted_out)

        result = original(*call_args, **call_kwargs)

        if (
            not isinstance(span, _NativeSpan)
            or not span.is_recording()
            or opted_out
            or not span._self_mapper.captures_content
        ):
            return result

        if telemetry_config is not None:
            if not getattr(
                telemetry_config, "should_use_experimental_genai_semconv", True
            ):
                return result
        else:
            is_experimental = getattr(
                experimental_module, "is_experimental_semconv", None
            )
            if callable(is_experimental) and not is_experimental():
                return result

        operation_details = bound.arguments.get("operation_details_attributes")
        details: dict[str, Any] = (
            dict(operation_details) if isinstance(operation_details, Mapping) else {}
        )

        need_input = (
            not span._self_mapper.hide_input
            and SA.GEN_AI_INPUT_MESSAGES not in span._self_recorded_keys
            and "gen_ai.input.messages" not in details
        )
        need_output = (
            not span._self_mapper.hide_output
            and SA.GEN_AI_OUTPUT_MESSAGES not in span._self_recorded_keys
            and "gen_ai.output.messages" not in details
        )
        if (need_input or need_output) and span._self_inference_scope is not None:
            _populate_details_from_inference_scope(
                details,
                span._self_inference_scope,
                experimental_module,
                include_input=need_input,
                include_output=need_output,
            )

        backfill: dict[str, AttributeValue] = {}
        if not span._self_mapper.hide_input:
            for source_key, target_key in (
                ("gen_ai.input.messages", SA.GEN_AI_INPUT_MESSAGES),
                ("gen_ai.system_instructions", SA.GEN_AI_SYSTEM_INSTRUCTIONS),
            ):
                if source_key in details and target_key not in span._self_recorded_keys:
                    backfill[source_key] = _serialize_experimental_value(
                        details[source_key], experimental_module
                    )
        if (
            not span._self_mapper.hide_output
            and "gen_ai.output.messages" in details
            and SA.GEN_AI_OUTPUT_MESSAGES not in span._self_recorded_keys
        ):
            backfill["gen_ai.output.messages"] = _serialize_experimental_value(
                details["gen_ai.output.messages"], experimental_module
            )
        if backfill:
            span.set_attributes(backfill)
        return result

    return wrapped


class NativeTracer(FITracer):
    def __init__(
        self,
        tracer: trace.Tracer,
        config: TraceConfig,
        *,
        opt_outs_hide_errors: bool = False,
    ) -> None:
        super().__init__(tracer, config=config)
        self._self_mapper = _Attributes(
            config, opt_outs_hide_errors=opt_outs_hide_errors
        )

    def start_span(
        self,
        name: str,
        context: Context | None = None,
        kind: trace.SpanKind = trace.SpanKind.INTERNAL,
        attributes: Attributes = None,
        links: Sequence[trace.Link] | None = (),
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
        **kwargs: Any,
    ) -> _NativeSpan:
        parent = trace.get_current_span(context)
        telemetry_config = _adk_telemetry_config(context)
        if telemetry_config is None and isinstance(parent, _NativeSpan):
            telemetry_config = parent._self_telemetry_config
        suppressed = bool(
            get_value(_SUPPRESS_INSTRUMENTATION_KEY)
            or (
                context is not None
                and get_value(_SUPPRESS_INSTRUMENTATION_KEY, context)
            )
        )
        if (
            telemetry_config is None
            and not isinstance(parent, _NativeSpan)
            and not suppressed
        ):
            telemetry_config = _adk_telemetry_config_from_stack()
        suppress_content = _is_span_content_opted_out(telemetry_config)

        mapped = self._self_mapper.all(attributes, suppress_content=suppress_content)
        logical_kind = _kind(name)
        mapped[SA.GEN_AI_SPAN_KIND] = logical_kind
        if mapped[SA.GEN_AI_SPAN_KIND] != "LLM":
            mapped = {
                key: value
                for key, value in mapped.items()
                if not key.startswith("gen_ai.usage.")
            }
        context_session = get_value(SA.SESSION_ID)
        if context_session is None and context is not None:
            context_session = get_value(SA.SESSION_ID, context)
        context_user = get_value(SA.USER_ID)
        if context_user is None and context is not None:
            context_user = get_value(SA.USER_ID, context)

        session_from_context = context_session is not None
        user_from_context = context_user is not None

        parent_session, parent_user = _parent_identity(parent)
        parent_native_session = (
            parent._self_native_session_id
            if isinstance(parent, _NativeSpan)
            else parent_session
        )
        attribute_session = mapped.get(SA.SESSION_ID)
        native_session_id: AttributeValue | None = attribute_session
        if native_session_id is None:
            native_session_id = parent_native_session

        session_id: AttributeValue | None = (
            context_session if session_from_context else attribute_session
        )
        if session_id is None:
            session_id = parent_session
            if session_id is not None and isinstance(parent, _NativeSpan):
                session_from_context = parent._self_session_from_context

        same_session = (
            attribute_session is None
            or parent_native_session is None
            or attribute_session == parent_native_session
        )
        user_id: AttributeValue | None = (
            context_user if user_from_context else mapped.get(SA.USER_ID)
        )
        if user_id is None and same_session:
            user_id = parent_user
            if user_id is not None and isinstance(parent, _NativeSpan):
                user_from_context = parent._self_user_from_context

        if (session_id is None or user_id is None) and not suppressed:
            # When using_session() overrides the session id, filter the stack
            # walk only by the native ADK session attribute (if present) so
            # native user_id frames are not skipped.
            expected_session_id = (
                attribute_session if session_from_context else session_id
            )
            stack_session, stack_user = _adk_identity_from_stack(
                expected_session_id if isinstance(expected_session_id, str) else None
            )
            if native_session_id is None and stack_session is not None:
                native_session_id = stack_session
            if session_id is None and stack_session is not None:
                session_id = stack_session
            if user_id is None and stack_user is not None:
                user_id = stack_user

        if session_id is not None:
            if session_from_context:
                mapped[SA.SESSION_ID] = session_id
                mapped[SA.GEN_AI_CONVERSATION_ID] = session_id
            else:
                mapped.setdefault(SA.SESSION_ID, session_id)
                mapped.setdefault(SA.GEN_AI_CONVERSATION_ID, session_id)
        if user_id is not None:
            if user_from_context:
                mapped[SA.USER_ID] = user_id
            else:
                mapped.setdefault(SA.USER_ID, user_id)

        # Legacy native ADK has only the agent name in the span name.
        if mapped[SA.GEN_AI_SPAN_KIND] == "AGENT" and " " in name:
            mapped.setdefault(SA.GEN_AI_AGENT_NAME, name.split(" ", 1)[1].strip("[]"))
        if mapped[SA.GEN_AI_SPAN_KIND] == "TOOL" and " " in name:
            mapped.setdefault(SA.GEN_AI_TOOL_NAME, name.split(" ", 1)[1])
        safe_links = (
            None
            if links is None
            else [
                trace.Link(
                    link.context,
                    self._self_mapper.all(
                        link.attributes, suppress_content=suppress_content
                    ),
                )
                for link in links
            ]
        )
        inference_scope = (
            _adk_inference_scope(context)
            if logical_kind == "LLM" and not suppressed
            else None
        )
        span = super().start_span(
            name=name,
            context=context,
            kind=kind,
            attributes=mapped,
            links=safe_links,
            start_time=start_time,
            record_exception=record_exception,
            set_status_on_exception=set_status_on_exception,
            **kwargs,
        )
        if (
            span.is_recording()
            and mapped[SA.GEN_AI_SPAN_KIND] == "LLM"
            and name != "call_llm"
            and isinstance(parent, _NativeSpan)
            and parent._self_name == "call_llm"
        ):
            parent._demote_model_container()
        return _NativeSpan(
            span,
            self._self_mapper,
            name,
            logical_kind,
            session_id=session_id,
            native_session_id=native_session_id,
            user_id=user_id,
            session_from_context=session_from_context,
            user_from_context=user_from_context,
            telemetry_config=telemetry_config,
            suppress_content=suppress_content,
            inference_scope=inference_scope,
            recorded_keys=set(mapped),
        )
