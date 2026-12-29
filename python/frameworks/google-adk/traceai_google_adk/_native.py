"""Enrich ADK-owned spans without replacing its execution or stream lifecycle."""

import json
import sys
from typing import Any, Mapping, Sequence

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
    def __init__(self, config: TraceConfig) -> None:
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

    def map(self, key: str, value: AttributeValue) -> dict[str, AttributeValue]:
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
            if self.hide_output if output else self.hide_input:
                return {}
            mapped = {target: value}
            if target in {SA.GEN_AI_INPUT_MESSAGES, SA.GEN_AI_OUTPUT_MESSAGES}:
                mapped[SA.OUTPUT_VALUE if output else SA.INPUT_VALUE] = value
                mapped[SA.OUTPUT_MIME_TYPE if output else SA.INPUT_MIME_TYPE] = (
                    "application/json"
                )
            return mapped
        if key in {"gcp.vertex.agent.llm_request", "gcp.vertex.agent.llm_response"}:
            return self._legacy_payload(key, value)
        return {}

    def _legacy_payload(
        self, key: str, value: AttributeValue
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
        if key.endswith("llm_response"):
            usage = data.get("usage_metadata")
            if isinstance(usage, dict):
                for source, target in _USAGE.items():
                    count = usage.get(source)
                    if isinstance(count, int) and not isinstance(count, bool):
                        attrs[target] = count
            if not self.hide_output and isinstance(data.get("content"), dict):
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
            if not self.hide_input:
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
        self, attributes: Mapping[str, AttributeValue] | None
    ) -> dict[str, AttributeValue]:
        result: dict[str, AttributeValue] = {}
        for key, value in (attributes or {}).items():
            result.update(self.map(key, value))
        if attributes and SA.SESSION_ID in attributes:
            result[SA.SESSION_ID] = attributes[SA.SESSION_ID]
        return result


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
        user_id: AttributeValue | None = None,
        session_from_context: bool = False,
        user_from_context: bool = False,
    ) -> None:
        super().__init__(span)
        self._self_mapper = mapper
        self._self_name = name
        self._self_kind = kind
        self._self_session_id = session_id
        self._self_user_id = user_id
        self._self_session_from_context = session_from_context
        self._self_user_from_context = user_from_context

    def _demote_model_container(self) -> None:
        # Legacy ADK may nest generate_content under call_llm. Keep its native
        # topology, but account for the model call and tokens only on the leaf.
        self._self_kind = "CHAIN"
        self.__wrapped__.set_attribute(SA.GEN_AI_SPAN_KIND, "CHAIN")

    def set_attribute(self, key: str, value: AttributeValue) -> None:
        self.set_attributes({key: value})

    def set_attributes(self, attributes: Mapping[str, AttributeValue]) -> None:
        mapped = self._self_mapper.all(attributes)
        if self._self_kind != "LLM":
            mapped = {
                key: value
                for key, value in mapped.items()
                if not key.startswith("gen_ai.usage.")
            }
        if self._self_session_from_context:
            mapped.pop(SA.SESSION_ID, None)
            mapped.pop(SA.GEN_AI_CONVERSATION_ID, None)
        elif SA.SESSION_ID in mapped:
            self._self_session_id = mapped[SA.SESSION_ID]
        if self._self_user_from_context:
            mapped.pop(SA.USER_ID, None)
        elif SA.USER_ID in mapped:
            self._self_user_id = mapped[SA.USER_ID]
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
        mapped = self._self_mapper.all(attributes)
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
        self.__wrapped__.add_link(context, attributes=self._self_mapper.all(attributes))

    def __enter__(self) -> "_NativeSpan":
        return self

    def __exit__(self, *args: Any) -> Any:
        return self.__wrapped__.__exit__(*args)


class NativeTracer(FITracer):
    def __init__(self, tracer: trace.Tracer, config: TraceConfig) -> None:
        super().__init__(tracer, config=config)
        self._self_mapper = _Attributes(config)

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
        mapped = self._self_mapper.all(attributes)
        logical_kind = _kind(name)
        mapped[SA.GEN_AI_SPAN_KIND] = logical_kind
        parent = trace.get_current_span(context)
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
        attribute_session = mapped.get(SA.SESSION_ID)
        session_id: AttributeValue | None = (
            context_session if session_from_context else attribute_session
        )
        if session_id is None:
            session_id = parent_session
            if session_id is not None and isinstance(parent, _NativeSpan):
                session_from_context = parent._self_session_from_context

        same_session = (
            attribute_session is None
            or parent_session is None
            or attribute_session == parent_session
        )
        user_id: AttributeValue | None = (
            context_user if user_from_context else mapped.get(SA.USER_ID)
        )
        if user_id is None and same_session:
            user_id = parent_user
            if user_id is not None and isinstance(parent, _NativeSpan):
                user_from_context = parent._self_user_from_context

        if (
            (session_id is None or user_id is None)
            and not get_value(_SUPPRESS_INSTRUMENTATION_KEY)
            and not (
                context is not None
                and get_value(_SUPPRESS_INSTRUMENTATION_KEY, context)
            )
        ):
            expected_session_id = session_id if isinstance(session_id, str) else None
            stack_session, stack_user = _adk_identity_from_stack(expected_session_id)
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
                trace.Link(link.context, self._self_mapper.all(link.attributes))
                for link in links
            ]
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
            user_id=user_id,
            session_from_context=session_from_context,
            user_from_context=user_from_context,
        )
