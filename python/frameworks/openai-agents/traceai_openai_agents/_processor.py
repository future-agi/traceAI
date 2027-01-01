from __future__ import annotations

import logging
from collections import OrderedDict
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Iterable, Iterator, Mapping, Optional, Union

from agents import MCPListToolsSpanData
from agents.tracing import Span, Trace, TracingProcessor
from agents.tracing.span_data import (
    AgentSpanData,
    CustomSpanData,
    FunctionSpanData,
    GenerationSpanData,
    GuardrailSpanData,
    HandoffSpanData,
    ResponseSpanData,
    SpanData,
)
from fi_instrumentation import safe_json_dumps
from fi_instrumentation.instrumentation.config import REDACTED_VALUE, TraceConfig
from fi_instrumentation.fi_types import (
    FiLLMProviderValues,
    FiLLMSystemValues,
    FiMimeTypeValues,
    FiSpanKindValues,
    MessageAttributes,
    MessageContentAttributes,
    SpanAttributes,
    ToolAttributes,
    ToolCallAttributes,
)
from openai.types.responses import (
    EasyInputMessageParam,
    FunctionTool,
    Response,
    ResponseCustomToolCall,
    ResponseCustomToolCallOutputParam,
    ResponseCustomToolCallParam,
    ResponseFunctionToolCall,
    ResponseFunctionToolCallParam,
    ResponseInputContentParam,
    ResponseInputItemParam,
    ResponseOutputItem,
    ResponseOutputMessage,
    ResponseOutputMessageParam,
    ResponseOutputRefusal,
    ResponseOutputText,
    ResponseUsage,
    Tool,
)
from openai.types.responses.response_input_item_param import FunctionCallOutput, Message
from openai.types.responses.response_output_message_param import Content
from opentelemetry.context import attach, detach
from opentelemetry.trace import Span as OtelSpan
from opentelemetry.trace import (
    Status,
    StatusCode,
    Tracer,
    TracerProvider,
    set_span_in_context,
)
from opentelemetry.util.types import AttributeValue
from typing_extensions import assert_never

logger = logging.getLogger(__name__)

_CONTENT_SETTINGS = (
    "hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images",
    "hide_outputs", "hide_output_messages", "hide_output_text",
)


class FiTracingProcessor(TracingProcessor):
    _MAX_HANDOFFS_IN_FLIGHT = 1000

    def __init__(
        self,
        tracer: Tracer,
        *,
        tracer_provider: Optional[TracerProvider] = None,
        attachments: Any = None,
        trace_config: Any = None,
        attachment_capture: Any = None,
    ) -> None:
        self._tracer = tracer
        # The provider is borrowed, not owned. Never shut down a shared provider.
        self._tracer_provider = tracer_provider
        # The shared attachment manager (None unless an enabled one was passed).
        self._attachments = attachments
        self._trace_config = trace_config
        self._attachment_capture = attachment_capture
        self._root_spans: dict[str, OtelSpan] = {}
        self._otel_spans: dict[str, OtelSpan] = {}
        self._tokens: dict[str, object] = {}
        self._trace_inputs: dict[str, dict[str, AttributeValue]] = {}
        self._trace_outputs: dict[str, dict[str, AttributeValue]] = {}
        self._trace_errors: dict[str, Status] = {}
        self._trace_fallback_errors: dict[str, Status] = {}
        self._parents: dict[str, Optional[str]] = {}
        self._span_inputs: dict[str, dict[str, AttributeValue]] = {}
        self._span_outputs: dict[str, dict[str, AttributeValue]] = {}
        self._reverse_handoffs_dict: OrderedDict[str, str] = OrderedDict()
        self._stopped = False

    def stop(self) -> None:
        """Start no more spans. Spans that are already open still end with their run."""
        self._stopped = True

    def on_trace_start(self, trace: Trace) -> None:
        """Called when a trace is started.

        Args:
            trace: The trace that started.
        """
        if self._stopped:
            return
        export_fn = getattr(trace, "export", None)
        trace_data = (export_fn() if callable(export_fn) else None) or {}
        attributes = {GEN_AI_SPAN_KIND: FiSpanKindValues.AGENT.value}
        if (group_id := trace_data.get("group_id")) is not None:
            attributes[SpanAttributes.SESSION_ID] = group_id
        if (metadata := trace_data.get("metadata")) is not None:
            attributes[METADATA] = safe_json_dumps(metadata)
        otel_span = self._tracer.start_span(name=trace.name, attributes=attributes)
        self._root_spans[trace.trace_id] = otel_span

    def on_trace_end(self, trace: Trace) -> None:
        """Called when a trace is finished.

        Args:
            trace: The trace that started.
        """
        initial_input = self._trace_inputs.pop(trace.trace_id, None)
        final_output = self._trace_outputs.pop(trace.trace_id, None)
        trace_error = self._trace_errors.pop(trace.trace_id, None)
        fallback_error = self._trace_fallback_errors.pop(trace.trace_id, None)
        if root_span := self._root_spans.pop(trace.trace_id, None):
            try:
                if isinstance(initial_input, dict):
                    root_span.set_attributes(initial_input)
                try:
                    if isinstance(final_output, Response):
                        root_span.set_attribute(OUTPUT_MIME_TYPE, JSON)
                        root_span.set_attribute(OUTPUT_VALUE, _get_output_from_response(final_output))
                        for k, v in _get_attributes_from_response(final_output, include_usage=False):
                            root_span.set_attribute(k, v)
                    elif isinstance(final_output, dict):
                        root_span.set_attributes(final_output)
                except Exception:
                    logger.warning("Could not map OpenAI Agents trace attributes")
                if trace_error is not None:
                    root_status = trace_error
                elif fallback_error is not None and not final_output:
                    root_status = fallback_error
                else:
                    root_status = Status(StatusCode.OK)
                root_span.set_status(root_status)
            finally:
                root_span.end()
        for key in list(self._reverse_handoffs_dict):
            if key.endswith(f":{trace.trace_id}"):
                del self._reverse_handoffs_dict[key]

    def on_span_start(self, span: Span[Any]) -> None:
        """Called when a span is started.

        Args:
            span: The span that started.
        """
        if self._stopped or not span.started_at:
            return
        if self._is_below_open_spans(span) and isinstance(
            span.span_data, (AgentSpanData, GenerationSpanData, ResponseSpanData)
        ):
            # The workflow goes on after its earlier errors. The end of a span does not
            # show that: older SDKs end the agent span of a failed run without an error.
            self._trace_errors.pop(span.trace_id, None)
            self._trace_fallback_errors.pop(span.trace_id, None)
        start_time = datetime.fromisoformat(span.started_at)
        parent_span = (
            self._otel_spans.get(span.parent_id)
            if span.parent_id
            else self._root_spans.get(span.trace_id)
        )
        context = set_span_in_context(parent_span) if parent_span else None
        span_name = _get_span_name(span)
        otel_span = self._tracer.start_span(
            name=span_name,
            context=context,
            start_time=_as_utc_nano(start_time),
            attributes={
                GEN_AI_SPAN_KIND: _get_span_kind(span.span_data),
                GEN_AI_PROVIDER_NAME: FiLLMSystemValues.OPENAI.value,
            },
        )
        if isinstance(span.span_data, CustomSpanData):
            otel_span.set_attributes(self._custom_data(INPUT_VALUE, INPUT_MIME_TYPE, span.span_data))
        self._otel_spans[span.span_id] = otel_span
        self._parents[span.span_id] = span.parent_id
        self._tokens[span.span_id] = attach(set_span_in_context(otel_span))

    def _is_below_open_spans(self, span: Span[Any]) -> bool:
        """Whether every span above ``span`` is still open.

        It is not so for work that is left over from a run that has ended, such as the
        agent of a guardrail.
        """
        parent_id = span.parent_id
        while parent_id:
            if parent_id not in self._otel_spans:
                return False
            parent_id = self._parents.get(parent_id)
        return True

    def on_span_end(self, span: Span[Any]) -> None:
        """Called when a span is finished. Should not block or raise exceptions.

        Args:
            span: The span that finished.
        """
        if token := self._tokens.pop(span.span_id, None):
            detach(token)  # type: ignore[arg-type]
        if not (otel_span := self._otel_spans.pop(span.span_id, None)):
            return
        try:
            self._set_span_attributes(span, otel_span)
        except Exception:
            # Attribute conversion must not leak data or leave a recording span.
            logger.warning("Failed to convert span attributes")
        finally:
            end_time: Optional[int] = None
            try:
                if span.ended_at:
                    try:
                        end_time = _as_utc_nano(datetime.fromisoformat(span.ended_at))
                    except ValueError:
                        pass
                span_status = _get_span_status(span)
                if span_status.status_code == StatusCode.ERROR:
                    if isinstance(span.span_data, (AgentSpanData, GenerationSpanData, ResponseSpanData)):
                        self._trace_errors.setdefault(span.trace_id, span_status)
                    else:
                        self._trace_fallback_errors.setdefault(span.trace_id, span_status)
                otel_span.set_status(status=span_status)
            finally:
                otel_span.end(end_time)

    def _set_span_attributes(self, span: Span[Any], otel_span: OtelSpan) -> None:
        otel_span.update_name(_get_span_name(span))
        try:
            otel_span.set_attributes(self._span_inputs.pop(span.span_id, {}))
            otel_span.set_attributes(self._span_outputs.pop(span.span_id, {}))
            self._set_end_attributes(span, otel_span)
        except Exception:
            # A malformed diagnostic field must not break the customer's run or
            # leave an OTel span open. Do not log potentially sensitive payloads.
            logger.warning("Could not map OpenAI Agents span attributes")
        finally:
            self._parents.pop(span.span_id, None)

    def _set_end_attributes(self, span: Span[Any], otel_span: OtelSpan) -> None:
        data = span.span_data
        if isinstance(data, ResponseSpanData):
            inputs: dict[str, AttributeValue] = {}
            outputs: dict[str, AttributeValue] = {}
            propagated_outputs: dict[str, AttributeValue] = {}
            if data.input is not None:
                inputs[INPUT_VALUE] = (
                    data.input
                    if isinstance(data.input, str)
                    else safe_json_dumps(data.input)
                )
                if isinstance(data.input, list):
                    inputs[INPUT_MIME_TYPE] = JSON
                    inputs.update(_get_attributes_from_input(data.input))
            if isinstance(response := data.response, Response):
                self._trace_outputs[span.trace_id] = response
                out_val = _get_output_from_response(response)
                outputs[OUTPUT_MIME_TYPE] = JSON
                outputs[OUTPUT_VALUE] = out_val
                propagated_outputs[OUTPUT_MIME_TYPE] = JSON
                propagated_outputs[OUTPUT_VALUE] = out_val
                outputs.update(_get_attributes_from_response(response))
                propagated_outputs.update(
                    _get_attributes_from_response(response, include_usage=False)
                )
                # Instructions belong with the first input, not the last output.
                for key in list(outputs):
                    if key.startswith(GEN_AI_INPUT_MESSAGES + "."):
                        inputs[key] = outputs.pop(key)
                        propagated_outputs.pop(key, None)
            otel_span.set_attributes(inputs)
            otel_span.set_attributes(outputs)
            # Newer SDKs retain usage even when sensitive response data is disabled.
            otel_span.set_attributes(
                dict(
                    _get_attributes_from_chat_completions_usage(
                        getattr(data, "usage", None)
                    )
                )
            )
            self._propagate_model_io(span, inputs, propagated_outputs)
            if isinstance(data.response, Response):
                self._trace_outputs[span.trace_id] = data.response
        elif isinstance(data, GenerationSpanData):
            attributes = dict(_get_attributes_from_generation_span_data(data))
            otel_span.set_attributes(attributes)
            inputs = {
                key: value
                for key, value in attributes.items()
                if key in (INPUT_VALUE, INPUT_MIME_TYPE)
                or key.startswith(GEN_AI_INPUT_MESSAGES + ".")
            }
            outputs = {
                key: value
                for key, value in attributes.items()
                if key in (OUTPUT_VALUE, OUTPUT_MIME_TYPE)
                or key.startswith(GEN_AI_OUTPUT_MESSAGES + ".")
            }
            if outputs and data.model is not None:
                outputs[GEN_AI_REQUEST_MODEL] = data.model
            self._propagate_model_io(span, inputs, outputs)
        elif isinstance(data, FunctionSpanData):
            output = data.output
            if self._attachments is not None and output is not None:
                from traceai_openai_agents._attachments import capture_function_output

                _, output = capture_function_output(
                    self._attachments,
                    otel_span,
                    data.name,
                    output,
                    trace_config=self._trace_config,
                    capture=self._attachment_capture,
                )
            for k, v in _get_attributes_from_function_span_data(data, output):
                otel_span.set_attribute(k, v)
        elif isinstance(data, MCPListToolsSpanData):
            for k, v in _get_attributes_from_mcp_list_tool_span_data(data):
                otel_span.set_attribute(k, v)
        elif isinstance(data, GuardrailSpanData):
            otel_span.set_attribute("guardrail.triggered", data.triggered)
        elif isinstance(data, CustomSpanData):
            otel_span.set_attributes(self._custom_data(OUTPUT_VALUE, OUTPUT_MIME_TYPE, data))
        elif isinstance(data, HandoffSpanData):
            for field in ("from_agent", "to_agent"):
                if (value := getattr(data, field)) is not None:
                    otel_span.set_attribute(f"openai.agents.handoff.{field}", value)
            # Set this dict to find the parent node when the agent span starts
            if data.to_agent and data.from_agent:
                key = f"{data.to_agent}:{span.trace_id}"
                self._reverse_handoffs_dict[key] = data.from_agent
                # Cap the size of the dict
                while len(self._reverse_handoffs_dict) > self._MAX_HANDOFFS_IN_FLIGHT:
                    self._reverse_handoffs_dict.popitem(last=False)
        elif isinstance(data, AgentSpanData):
            otel_span.set_attribute(GRAPH_NODE_ID, data.name)
            # Lookup the parent node if exists
            key = f"{data.name}:{span.trace_id}"
            if parent_node := self._reverse_handoffs_dict.pop(key, None):
                otel_span.set_attribute(GRAPH_NODE_PARENT_ID, parent_node)

        elif data.type in ("task", "turn"):
            # Feature detection keeps the declared 0.2.6 SDK floor working.
            # Task/turn usage aggregates the request spans below it. Canonical
            # gen_ai.usage.* stays on request spans only, so readers that sum
            # every span in a trace do not count these tokens twice.
            usage_attrs = {
                _WRAPPER_USAGE_PREFIX + key.removeprefix(_CANONICAL_USAGE_PREFIX): value
                for key, value in _get_attributes_from_chat_completions_usage(
                    getattr(data, "usage", None)
                )
            }
            if usage_attrs:
                usage_attrs["fi.usage.contribution"] = "none"
                otel_span.set_attributes(usage_attrs)
            if data.type == "turn":
                otel_span.set_attribute("openai.agents.turn", data.turn)
                otel_span.set_attribute("openai.agents.agent_name", data.agent_name)
        elif data.type in ("transcription", "speech", "speech_group"):
            otel_span.set_attributes(dict(_get_attributes_from_audio(data)))
        if (metadata := getattr(data, "metadata", None)) is not None:
            otel_span.set_attribute(METADATA, safe_json_dumps(metadata))

    def _custom_data(self, value_key: str, mime_type_key: str, data: CustomSpanData) -> dict[str, AttributeValue]:
        """The data of a custom span. It can hold input and output, so each of the settings that hide one covers it."""
        # The provider has the settings given to register(), else those of the environment. The environment does not
        # count here: a configuration given to the instrumentor in code decides instead of it.
        given, environment = getattr(self._tracer_provider, "trace_config", None), TraceConfig()
        hidden = any(
            getattr(self._trace_config, setting, False) is True
            or (getattr(given, setting, False) is True and getattr(environment, setting, False) is not True)
            for setting in _CONTENT_SETTINGS
        )
        return {value_key: REDACTED_VALUE if hidden else safe_json_dumps(data.data), mime_type_key: JSON}

    def _propagate_model_io(
        self,
        span: Span[Any],
        inputs: dict[str, AttributeValue],
        outputs: dict[str, AttributeValue],
    ) -> None:
        # Store detached attributes, not mutable SDK data objects. Across model
        # turns, retain the first available input and last completed output.
        if span.trace_id in self._root_spans:
            if inputs:
                self._trace_inputs.setdefault(span.trace_id, inputs)
            if outputs:
                self._trace_outputs[span.trace_id] = outputs
        parent_id = span.parent_id
        while parent_id and parent_id in self._otel_spans:
            if inputs:
                self._span_inputs.setdefault(parent_id, inputs)
            if outputs:
                self._span_outputs[parent_id] = outputs
            parent_id = self._parents.get(parent_id)

    def force_flush(self) -> None:
        """Flush the supplied OTel provider, if it supports flushing."""
        if callable(flush := getattr(self._tracer_provider, "force_flush", None)):
            flush()

    def shutdown(self) -> None:
        """Drain exports without taking ownership of a shared OTel provider."""
        self.force_flush()
        self._root_spans.clear()
        self._otel_spans.clear()
        self._tokens.clear()
        self._trace_inputs.clear()
        self._trace_outputs.clear()
        self._trace_errors.clear()
        self._trace_fallback_errors.clear()
        self._parents.clear()
        self._span_inputs.clear()
        self._span_outputs.clear()
        self._reverse_handoffs_dict.clear()


def _as_utc_nano(dt: datetime) -> int:
    return int(dt.astimezone(timezone.utc).timestamp() * 1_000_000_000)


def _get_span_name(obj: Span[Any]) -> str:
    if hasattr(data := obj.span_data, "name") and isinstance(name := data.name, str):
        return name
    if isinstance(obj.span_data, HandoffSpanData) and obj.span_data.to_agent:
        return f"handoff to {obj.span_data.to_agent}"
    return obj.span_data.type  # type: ignore[no-any-return]


def _get_span_kind(obj: SpanData) -> str:
    if isinstance(obj, AgentSpanData):
        return FiSpanKindValues.AGENT.value
    if isinstance(obj, FunctionSpanData):
        return FiSpanKindValues.TOOL.value
    if isinstance(obj, GenerationSpanData):
        return FiSpanKindValues.LLM.value
    if isinstance(obj, ResponseSpanData):
        return FiSpanKindValues.LLM.value
    if isinstance(obj, HandoffSpanData):
        return FiSpanKindValues.TOOL.value
    if isinstance(obj, CustomSpanData):
        return FiSpanKindValues.CHAIN.value
    if isinstance(obj, GuardrailSpanData):
        return FiSpanKindValues.CHAIN.value
    return FiSpanKindValues.CHAIN.value


def _get_attributes_from_input(
    obj: Iterable[ResponseInputItemParam],
    msg_idx: int = 1,
) -> Iterator[tuple[str, AttributeValue]]:
    for i, item in enumerate(obj, msg_idx):
        prefix = f"{GEN_AI_INPUT_MESSAGES}.{i}."
        if "type" not in item:
            if "role" in item and "content" in item:
                yield from _get_attributes_from_message_param(
                    {  # type: ignore[misc, arg-type]
                        "type": "message",
                        "role": item["role"],  # type: ignore[typeddict-item]
                        "content": item["content"],  # type: ignore[typeddict-item]
                    },
                    prefix,
                )
        elif item["type"] == "message":
            yield from _get_attributes_from_message_param(item, prefix)
        elif item["type"] == "file_search_call":
            continue  # TODO
        elif item["type"] == "computer_call":
            continue  # TODO
        elif item["type"] == "computer_call_output":
            continue  # TODO
        elif item["type"] == "web_search_call":
            continue  # TODO
        elif item["type"] == "function_call":
            yield f"{prefix}{MESSAGE_ROLE}", "assistant"
            yield from _get_attributes_from_response_function_tool_call_param(
                item,
                f"{prefix}{MESSAGE_TOOL_CALLS}.0.",
            )
        elif item["type"] == "function_call_output":
            yield from _get_attributes_from_function_call_output(item, prefix)
        elif item["type"] == "custom_tool_call":
            yield f"{prefix}{MessageAttributes.MESSAGE_ROLE}", "assistant"
            yield from _get_attributes_from_response_custom_tool_call_param(
                item,
                f"{prefix}{MessageAttributes.MESSAGE_TOOL_CALLS}.0.",
            )
        elif item["type"] == "custom_tool_call_output":
            yield from _get_attributes_from_response_custom_tool_call_output_param(item, prefix)
        elif item["type"] == "reasoning":
            continue  # TODO
        elif item["type"] == "item_reference":
            continue  # TODO
        elif item["type"] == "image_generation_call":
            continue  # TODO
        elif item["type"] == "code_interpreter_call":
            continue  # TODO
        elif item["type"] == "local_shell_call":
            continue  # TODO
        elif item["type"] == "local_shell_call_output":
            continue  # TODO
        elif item["type"] == "mcp_list_tools":
            continue  # TODO
        elif item["type"] == "mcp_approval_request":
            continue  # TODO
        elif item["type"] == "mcp_approval_response":
            continue  # TODO
        elif item["type"] == "mcp_call":
            continue  # TODO
        elif TYPE_CHECKING and item["type"] is not None:
            assert_never(item["type"])


def _get_attributes_from_message_param(
    obj: Union[
        EasyInputMessageParam,
        Message,
        ResponseOutputMessageParam,
    ],
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    yield f"{prefix}{MESSAGE_ROLE}", obj["role"]
    if content := obj.get("content"):
        if isinstance(content, str):
            yield f"{prefix}{MESSAGE_CONTENT}", content
        elif isinstance(content, list):
            yield from _get_attributes_from_message_content_list(content, prefix)


def _get_attributes_from_response_function_tool_call_param(
    obj: ResponseFunctionToolCallParam,
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    yield f"{prefix}{TOOL_CALL_ID}", obj["call_id"]
    yield f"{prefix}{TOOL_CALL_FUNCTION_NAME}", obj["name"]
    if obj["arguments"] != "{}":
        yield f"{prefix}{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}", obj["arguments"]


def _get_attributes_from_response_custom_tool_call_param(
    obj: ResponseCustomToolCallParam,
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    if (call_id := obj.get("call_id")) is not None:
        yield f"{prefix}{ToolCallAttributes.TOOL_CALL_ID}", call_id
    if (name := obj.get("name")) is not None:
        yield f"{prefix}{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}", name
    if (input_data := obj.get("input")) is not None:
        yield (
            f"{prefix}{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
            safe_json_dumps({"input": input_data}),
        )


def _get_attributes_from_response_custom_tool_call_output_param(
    obj: ResponseCustomToolCallOutputParam,
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    yield f"{prefix}{MessageAttributes.MESSAGE_ROLE}", "tool"
    if (call_id := obj.get("call_id")) is not None:
        yield f"{prefix}{MessageAttributes.MESSAGE_TOOL_CALL_ID}", call_id
    if (output := obj.get("output")) is not None:
        yield f"{prefix}{MessageAttributes.MESSAGE_CONTENT}", output


def _get_attributes_from_function_call_output(
    obj: FunctionCallOutput,
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    yield f"{prefix}{MESSAGE_ROLE}", "tool"
    yield f"{prefix}{MESSAGE_TOOL_CALL_ID}", obj["call_id"]
    yield f"{prefix}{MESSAGE_CONTENT}", obj["output"]


def _get_attributes_from_generation_span_data(
    obj: GenerationSpanData,
) -> Iterator[tuple[str, AttributeValue]]:
    if isinstance(model := obj.model, str):
        yield GEN_AI_REQUEST_MODEL, model
    if isinstance(obj.model_config, dict) and (
        param := {k: v for k, v in obj.model_config.items() if v is not None}
    ):
        yield GEN_AI_REQUEST_PARAMETERS, safe_json_dumps(param)
        if base_url := param.get("base_url"):
            if "api.openai.com" in base_url:
                yield GEN_AI_PROVIDER_NAME, FiLLMProviderValues.OPENAI.value
    yield from _get_attributes_from_chat_completions_input(obj.input)
    yield from _get_attributes_from_chat_completions_output(obj.output)
    yield from _get_attributes_from_chat_completions_usage(obj.usage)


def _get_attributes_from_audio(data: SpanData) -> Iterator[tuple[str, AttributeValue]]:
    # Never export binary/base64 audio. Text follows the same directional
    # privacy controls as other inputs/outputs, with no raw duplicate payload.
    if data.type in ("speech", "speech_group") and data.input is not None:
        yield INPUT_VALUE, data.input
        yield INPUT_MIME_TYPE, FiMimeTypeValues.TEXT.value
    if data.type == "transcription" and data.output is not None:
        yield OUTPUT_VALUE, data.output
        yield OUTPUT_MIME_TYPE, FiMimeTypeValues.TEXT.value
    for name in ("input_format", "output_format", "first_content_at"):
        if (value := getattr(data, name, None)) is not None:
            yield f"openai.agents.audio.{name}", value
    if (model := getattr(data, "model", None)) is not None:
        yield GEN_AI_REQUEST_MODEL, model
    if (config := getattr(data, "model_config", None)) is not None:
        yield GEN_AI_REQUEST_PARAMETERS, safe_json_dumps(config)


def _get_attributes_from_mcp_list_tool_span_data(
    obj: MCPListToolsSpanData,
) -> Iterator[tuple[str, AttributeValue]]:
    yield OUTPUT_VALUE, safe_json_dumps(obj.result)
    yield OUTPUT_MIME_TYPE, JSON


def _get_attributes_from_chat_completions_input(
    obj: Optional[Iterable[Mapping[str, Any]]],
) -> Iterator[tuple[str, AttributeValue]]:
    if obj is None:
        return
    try:
        yield INPUT_VALUE, safe_json_dumps(obj)
        yield INPUT_MIME_TYPE, JSON
    except Exception:
        pass
    yield from _get_attributes_from_chat_completions_message_dicts(
        obj,
        f"{GEN_AI_INPUT_MESSAGES}.",
    )


def _get_attributes_from_chat_completions_output(
    obj: Optional[Iterable[Mapping[str, Any]]],
) -> Iterator[tuple[str, AttributeValue]]:
    if obj is None:
        return
    try:
        yield OUTPUT_VALUE, safe_json_dumps(obj)
        yield OUTPUT_MIME_TYPE, JSON
    except Exception:
        pass
    for index, message in enumerate(obj):
        # The SDK's streaming Chat Completions path stores a completed Response
        # envelope, whereas the non-streaming path stores chat messages.
        if message.get("object") == "response":
            response = Response.model_validate(message)
            yield from _get_attributes_from_response_output(response.output, msg_idx=index)
        else:
            yield from _get_attributes_from_chat_completions_message_dicts(
                [message], f"{GEN_AI_OUTPUT_MESSAGES}.", msg_idx=index,
            )


def _get_attributes_from_chat_completions_message_dicts(
    obj: Iterable[Mapping[str, Any]],
    prefix: str = "",
    msg_idx: int = 0,
    tool_call_idx: int = 0,
) -> Iterator[tuple[str, AttributeValue]]:
    if not isinstance(obj, Iterable):
        return
    for msg in obj:
        if isinstance(role := msg.get("role"), str):
            yield f"{prefix}{msg_idx}.{MESSAGE_ROLE}", role
        if content := msg.get("content"):
            yield from _get_attributes_from_chat_completions_message_content(
                content,
                f"{prefix}{msg_idx}.",
            )
        if isinstance(tool_call_id := msg.get("tool_call_id"), str):
            yield f"{prefix}{msg_idx}.{MESSAGE_TOOL_CALL_ID}", tool_call_id
        if isinstance(tool_calls := msg.get("tool_calls"), Iterable):
            for tc in tool_calls:
                yield from _get_attributes_from_chat_completions_tool_call_dict(
                    tc,
                    f"{prefix}{msg_idx}.{MESSAGE_TOOL_CALLS}.{tool_call_idx}.",
                )
                tool_call_idx += 1
        msg_idx += 1


def _get_attributes_from_chat_completions_message_content(
    obj: Union[str, Iterable[Mapping[str, Any]]],
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    if isinstance(obj, str):
        yield f"{prefix}{MESSAGE_CONTENT}", obj
    elif isinstance(obj, Iterable):
        for i, item in enumerate(obj):
            if not isinstance(item, Mapping):
                continue
            yield from _get_attributes_from_chat_completions_message_content_item(
                item,
                f"{prefix}{MESSAGE_CONTENTS}.{i}.",
            )


def _get_attributes_from_chat_completions_message_content_item(
    obj: Mapping[str, Any],
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    if obj.get("type") == "text" and (text := obj.get("text")):
        yield f"{prefix}{MESSAGE_CONTENT_TYPE}", "text"
        yield f"{prefix}{MESSAGE_CONTENT_TEXT}", text


def _get_attributes_from_chat_completions_tool_call_dict(
    obj: Mapping[str, Any],
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    if id_ := obj.get("id"):
        yield f"{prefix}{TOOL_CALL_ID}", id_
    if function := obj.get("function"):
        if name := function.get("name"):
            yield f"{prefix}{TOOL_CALL_FUNCTION_NAME}", name
        if arguments := function.get("arguments"):
            if arguments != "{}":
                yield f"{prefix}{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}", arguments


_CANONICAL_USAGE_PREFIX = "gen_ai.usage."
_WRAPPER_USAGE_PREFIX = "openai.agents.usage."


def _get_attributes_from_chat_completions_usage(
    obj: Optional[Mapping[str, Any]],
) -> Iterator[tuple[str, AttributeValue]]:
    if not obj:
        return
    for field, attribute in (
        ("input_tokens", GEN_AI_USAGE_INPUT_TOKENS),
        ("output_tokens", GEN_AI_USAGE_OUTPUT_TOKENS),
        ("total_tokens", GEN_AI_USAGE_TOTAL_TOKENS),
    ):
        if (value := obj.get(field)) is not None:
            yield attribute, value
    for field, detail, attribute in (
        ("input_tokens_details", "cached_tokens", GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ),
        ("output_tokens_details", "reasoning_tokens", GEN_AI_USAGE_OUTPUT_TOKENS_REASONING),
    ):
        if isinstance(details := obj.get(field), Mapping) and (value := details.get(detail)) is not None:
            yield attribute, value


# convert dict, tuple, etc into one of these types ['bool', 'str', 'bytes', 'int', 'float']
def _convert_to_primitive(value: Any) -> Union[bool, str, bytes, int, float]:
    if isinstance(value, (bool, str, bytes, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return safe_json_dumps(value)
    if isinstance(value, dict):
        return safe_json_dumps(value)
    return str(value)


_UNSET = object()


def _get_attributes_from_function_span_data(
    obj: FunctionSpanData,
    output: Any = _UNSET,
) -> Iterator[tuple[str, AttributeValue]]:
    # ``output`` is a telemetry copy in which admitted media are fi-attachment URIs.
    if output is _UNSET:
        output = obj.output
    yield GEN_AI_TOOL_NAME, obj.name
    if obj.input:
        yield INPUT_VALUE, obj.input
        yield INPUT_MIME_TYPE, JSON
    if output is not None:
        yield OUTPUT_VALUE, _convert_to_primitive(output)
        if (
            isinstance(output, str)
            and len(output) > 1
            and output[0] == "{"
            and output[-1] == "}"
        ):
            yield OUTPUT_MIME_TYPE, JSON


def _get_attributes_from_message_content_list(
    obj: Iterable[Union[ResponseInputContentParam, Content]],
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    for i, item in enumerate(obj):
        if item["type"] == "input_text" or item["type"] == "output_text":
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TYPE}", "text"
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TEXT}", item["text"]
        elif item["type"] == "input_image":
            # TODO
            ...
        elif item["type"] == "input_file":
            # TODO
            ...
        elif item["type"] == "refusal":
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TYPE}", "text"
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TEXT}", item["refusal"]
        elif item["type"] == "input_audio":
            # TODO: Handle input audio (OpenAI 1.105.0+)
            ...
        elif TYPE_CHECKING:
            assert_never(item["type"])


def _get_output_from_response(response: Response) -> str:
    """Keep echoed request fields out of output without mutating the SDK response."""
    if text_output := _get_text_from_response(response):
        return text_output
    # Match the OpenAI instrumentor's response-owned allowlist. A denylist would
    # let new SDK request-echo fields bypass directional input privacy settings.
    return response.model_dump_json(
        include={
            "id", "object", "created_at", "model", "status", "output", "usage",
            "incomplete_details",
        },
        exclude_none=True,
    )


def _get_text_from_response(response: Response) -> Optional[str]:
    """Extracts the concatenated text from a Response object."""
    texts = []
    if not hasattr(response, "output") or not response.output:
        return None
    for item in response.output:
        if isinstance(item, ResponseOutputMessage) and item.content:
            for content_item in item.content:
                if isinstance(content_item, ResponseOutputText):
                    texts.append(content_item.text)
    return " ".join(texts) if texts else None


def _get_attributes_from_response(
    obj: Response, *, include_usage: bool = True
) -> Iterator[tuple[str, AttributeValue]]:
    yield from _get_attributes_from_tools(obj.tools)
    # Wrapper spans copy response metadata, but only LLM requests contribute usage.
    if include_usage:
        yield from _get_attributes_from_usage(obj.usage)
    yield from _get_attributes_from_response_output(obj.output)
    if isinstance(obj.instructions, str):
        yield from _get_attributes_from_response_instruction(obj.instructions)
    else:
        pass  # TODO: handle list instructions
    yield GEN_AI_REQUEST_MODEL, obj.model
    param = obj.model_dump(
        exclude_none=True,
        exclude={"object", "tools", "usage", "output", "error", "status"},
    )
    yield GEN_AI_REQUEST_PARAMETERS, safe_json_dumps(param)


def _get_attributes_from_tools(
    tools: Optional[Iterable[Tool]],
) -> Iterator[tuple[str, AttributeValue]]:
    if not tools:
        return
    for i, tool in enumerate(tools):
        if isinstance(tool, FunctionTool):
            yield (
                f"{GEN_AI_TOOL_DEFINITIONS}.{i}.{TOOL_JSON_SCHEMA}",
                safe_json_dumps(
                    {
                        "type": "function",
                        "function": {
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": tool.parameters,
                            "strict": tool.strict,
                        },
                    }
                ),
            )
        else:
            pass


def _get_attributes_from_response_output(
    obj: Iterable[ResponseOutputItem],
    msg_idx: int = 0,
) -> Iterator[tuple[str, AttributeValue]]:
    tool_call_idx = 0
    for i, item in enumerate(obj):
        if item.type == "message":
            prefix = f"{GEN_AI_OUTPUT_MESSAGES}.{msg_idx}."
            yield from _get_attributes_from_message(item, prefix)
            msg_idx += 1
        elif item.type == "function_call":
            yield f"{GEN_AI_OUTPUT_MESSAGES}.{msg_idx}.{MESSAGE_ROLE}", "assistant"
            prefix = f"{GEN_AI_OUTPUT_MESSAGES}.{msg_idx}.{MESSAGE_TOOL_CALLS}.{tool_call_idx}."
            yield from _get_attributes_from_function_tool_call(item, prefix)
            tool_call_idx += 1
        elif item.type == "custom_tool_call":
            prefix = f"{GEN_AI_OUTPUT_MESSAGES}.{msg_idx}."
            yield f"{prefix}{MESSAGE_ROLE}", "assistant"
            yield from _get_attributes_from_response_custom_tool_call(
                item,
                f"{prefix}{MESSAGE_TOOL_CALLS}.{tool_call_idx}.",
            )
            tool_call_idx += 1
        elif item.type == "file_search_call":
            ...  # TODO
        elif item.type == "web_search_call":
            ...  # TODO
        elif item.type == "computer_call":
            ...  # TODO
        elif item.type == "reasoning":
            ...  # TODO
        elif item.type == "image_generation_call":
            ...  # TODO
        elif item.type == "code_interpreter_call":
            ...  # TODO
        elif item.type == "local_shell_call":
            ...  # TODO
        elif item.type == "mcp_call":
            ...  # TODO
        elif item.type == "mcp_list_tools":
            ...  # TODO
        elif item.type == "mcp_approval_request":
            ...  # TODO
        elif TYPE_CHECKING:
            assert_never(item)


def _get_attributes_from_response_instruction(
    instructions: Optional[str],
) -> Iterator[tuple[str, AttributeValue]]:
    if not instructions:
        return
    yield f"{GEN_AI_INPUT_MESSAGES}.0.{MESSAGE_ROLE}", "system"
    yield f"{GEN_AI_INPUT_MESSAGES}.0.{MESSAGE_CONTENT}", instructions


def _get_attributes_from_function_tool_call(
    obj: ResponseFunctionToolCall,
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    yield f"{prefix}{TOOL_CALL_ID}", obj.call_id
    yield f"{prefix}{TOOL_CALL_FUNCTION_NAME}", obj.name
    if obj.arguments != "{}":
        yield f"{prefix}{TOOL_CALL_FUNCTION_ARGUMENTS_JSON}", obj.arguments


def _get_attributes_from_response_custom_tool_call(
    obj: ResponseCustomToolCall,
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    if (call_id := obj.call_id) is not None:
        yield f"{prefix}{ToolCallAttributes.TOOL_CALL_ID}", call_id
    if (name := obj.name) is not None:
        yield f"{prefix}{ToolCallAttributes.TOOL_CALL_FUNCTION_NAME}", name
    if (input_data := obj.input) is not None:
        yield (
            f"{prefix}{ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON}",
            safe_json_dumps({"input": input_data}),
        )


def _get_attributes_from_message(
    obj: ResponseOutputMessage,
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    yield f"{prefix}{MESSAGE_ROLE}", obj.role
    for i, item in enumerate(obj.content):
        if isinstance(item, ResponseOutputText):
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TYPE}", "text"
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TEXT}", item.text
        elif isinstance(item, ResponseOutputRefusal):
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TYPE}", "text"
            yield f"{prefix}{MESSAGE_CONTENTS}.{i}.{MESSAGE_CONTENT_TEXT}", item.refusal
        elif TYPE_CHECKING:
            assert_never(item)


def _get_attributes_from_usage(
    obj: Optional[ResponseUsage],
) -> Iterator[tuple[str, AttributeValue]]:
    if not obj:
        return
    yield GEN_AI_USAGE_OUTPUT_TOKENS, obj.output_tokens
    yield GEN_AI_USAGE_INPUT_TOKENS, obj.input_tokens
    yield GEN_AI_USAGE_TOTAL_TOKENS, obj.total_tokens
    yield GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ, obj.input_tokens_details.cached_tokens
    yield GEN_AI_USAGE_OUTPUT_TOKENS_REASONING, obj.output_tokens_details.reasoning_tokens


def _get_span_status(obj: Span[Any]) -> Status:
    if error := getattr(obj, "error", None):
        return Status(
            status_code=StatusCode.ERROR, description=f"{error.get('message')}: {error.get('data')}"
        )
    else:
        return Status(StatusCode.OK)


def _flatten(
    obj: Mapping[str, Any],
    prefix: str = "",
) -> Iterator[tuple[str, AttributeValue]]:
    for key, value in obj.items():
        if isinstance(value, dict):
            yield from _flatten(value, f"{prefix}{key}.")
        elif isinstance(value, (str, int, float, bool, str)):
            yield f"{prefix}{key}", value
        else:
            yield f"{prefix}{key}", str(value)


def _to_dict(result: Any) -> Any:
    if not result:
        return
    if hasattr(result, "to_dict"):
        return result.to_dict()
    elif hasattr(result, "__dict__"):
        return result.__dict__
    elif isinstance(result, list):
        return [_to_dict(item) for item in result]
    elif isinstance(result, dict):
        return {key: _to_dict(value) for key, value in result.items()}
    else:
        return result
        
INPUT_MIME_TYPE = SpanAttributes.INPUT_MIME_TYPE
INPUT_VALUE = SpanAttributes.INPUT_VALUE
GEN_AI_INPUT_MESSAGES = SpanAttributes.GEN_AI_INPUT_MESSAGES
GEN_AI_REQUEST_PARAMETERS = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
GEN_AI_REQUEST_MODEL = SpanAttributes.GEN_AI_REQUEST_MODEL
GEN_AI_OUTPUT_MESSAGES = SpanAttributes.GEN_AI_OUTPUT_MESSAGES
GEN_AI_PROVIDER_NAME = SpanAttributes.GEN_AI_PROVIDER_NAME
GEN_AI_PROVIDER_NAME = SpanAttributes.GEN_AI_PROVIDER_NAME
GEN_AI_USAGE_OUTPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS
GEN_AI_USAGE_INPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS
GEN_AI_USAGE_TOTAL_TOKENS = SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS
GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS_CACHE_READ
GEN_AI_USAGE_OUTPUT_TOKENS_REASONING = (
    SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS_REASONING
)
GEN_AI_TOOL_DEFINITIONS = SpanAttributes.GEN_AI_TOOL_DEFINITIONS
METADATA = SpanAttributes.METADATA
GEN_AI_SPAN_KIND = SpanAttributes.GEN_AI_SPAN_KIND
OUTPUT_MIME_TYPE = SpanAttributes.OUTPUT_MIME_TYPE
OUTPUT_VALUE = SpanAttributes.OUTPUT_VALUE
GEN_AI_TOOL_DESCRIPTION = SpanAttributes.GEN_AI_TOOL_DESCRIPTION
GEN_AI_TOOL_NAME = SpanAttributes.GEN_AI_TOOL_NAME
TOOL_PARAMETERS = SpanAttributes.TOOL_PARAMETERS
GRAPH_NODE_ID = SpanAttributes.GRAPH_NODE_ID
GRAPH_NODE_PARENT_ID = SpanAttributes.GRAPH_NODE_PARENT_ID

MESSAGE_CONTENT = MessageAttributes.MESSAGE_CONTENT
MESSAGE_CONTENTS = MessageAttributes.MESSAGE_CONTENTS
MESSAGE_CONTENT_IMAGE = MessageContentAttributes.MESSAGE_CONTENT_IMAGE
MESSAGE_CONTENT_TEXT = MessageContentAttributes.MESSAGE_CONTENT_TEXT
MESSAGE_CONTENT_TYPE = MessageContentAttributes.MESSAGE_CONTENT_TYPE
MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON = MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON
MESSAGE_FUNCTION_CALL_NAME = MessageAttributes.MESSAGE_FUNCTION_CALL_NAME
MESSAGE_ROLE = MessageAttributes.MESSAGE_ROLE
MESSAGE_TOOL_CALLS = MessageAttributes.MESSAGE_TOOL_CALLS
MESSAGE_TOOL_CALL_ID = MessageAttributes.MESSAGE_TOOL_CALL_ID

TOOL_CALL_FUNCTION_ARGUMENTS_JSON = ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON
TOOL_CALL_FUNCTION_NAME = ToolCallAttributes.TOOL_CALL_FUNCTION_NAME
TOOL_CALL_ID = ToolCallAttributes.TOOL_CALL_ID

TOOL_JSON_SCHEMA = ToolAttributes.TOOL_JSON_SCHEMA

JSON = FiMimeTypeValues.JSON.value
