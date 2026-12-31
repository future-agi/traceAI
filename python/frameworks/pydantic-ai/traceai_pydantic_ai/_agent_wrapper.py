"""Agent wrapper for Pydantic AI instrumentation.

This module provides wrapping for Pydantic AI Agent class to add
comprehensive tracing beyond the built-in instrumentation.
"""

import copy
import dataclasses
import functools
import inspect
import json
import logging
import time
import uuid
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any, Callable, Dict, NewType, Optional, TypeVar, Union, get_origin

from fi_instrumentation.fi_types import (
    FiMimeTypeValues,
    FiSpanKindValues,
    SpanAttributes,
)
from opentelemetry import context as context_api
from opentelemetry import trace as trace_api
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from ._attributes import (
    PydanticAIAttributes,
    PydanticAISpanKind,
    get_model_provider,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Span names
AGENT_RUN_SPAN_NAME = "pydantic_ai.agent.run"
MODEL_REQUEST_SPAN_NAME = "pydantic_ai.model.request"
TOOL_CALL_SPAN_NAME = "pydantic_ai.tool.call"

# run_sync delegates to run in a copied async context. Suppress only that
# delegation, not nested agent operations or tracing in unrelated tasks.
_SYNC_DELEGATION: ContextVar[Any] = ContextVar("pydantic_ai_sync_delegation", default=None)


def safe_serialize(obj: Any, max_length: int = 2000) -> str:
    """Safely serialize an object to string.

    Args:
        obj: Object to serialize
        max_length: Maximum string length

    Returns:
        Serialized string
    """
    if obj is None:
        return ""

    if isinstance(obj, str):
        result = obj
    elif isinstance(obj, (dict, list)):
        try:
            result = json.dumps(obj, default=str)
        except (TypeError, ValueError):
            result = str(obj)
    else:
        result = str(obj)

    if len(result) > max_length:
        return result[: max_length - 3] + "..."

    return result


def extract_model_info(agent: Any) -> Dict[str, Any]:
    """Extract model information from an agent.

    Args:
        agent: Pydantic AI Agent instance

    Returns:
        Dict with model info
    """
    info = {}

    # Try to get model from agent
    model = getattr(agent, "model", None)
    if model:
        if isinstance(model, str):
            info["model_name"] = model
            info["model_provider"] = get_model_provider(model)
        elif hasattr(model, "model_name"):
            info["model_name"] = model.model_name
            info["model_provider"] = get_model_provider(model.model_name)
        elif hasattr(model, "name"):
            info["model_name"] = model.name
            info["model_provider"] = get_model_provider(model.name)

    return info


def _usage_values(usage: Any) -> Optional[Dict[str, Any]]:
    """Copy known counters; None means unknown, not measured zero."""
    if usage is None:
        return None
    values = {}
    for key, names in {
        "input_tokens": ("request_tokens", "input_tokens"),
        "output_tokens": ("response_tokens", "output_tokens"),
        "total_tokens": ("total_tokens",),
        "requests": ("requests",),
    }.items():
        for name in names:
            value = getattr(usage, name, None)
            if isinstance(value, int):
                values[key] = value
                break
    return values


def _sum_usage(samples):
    values = {}
    for sample in samples:
        for key, value in (sample or {}).items():
            values[key] = values.get(key, 0) + value
    return values


class _OperationUsage:
    def __init__(self, budget, capture_legacy=False):
        self.budget = budget
        self.capture_legacy = capture_legacy
        self.samples = []
        self.context = None

    def extract(self, result):
        if self.capture_legacy:
            # The SDK may create the effective budget itself. Select it from
            # the original result, without supplying/replacing application args
            # or assuming the first Usage.incr target is the run's budget.
            budget = getattr(result, "usage", None)
            if callable(budget):
                budget = budget()
            return _sum_usage(sample for target, sample in self.samples if target is budget)
        values = _response_usage(result)
        if values is not None:
            return values
        if self.budget is not None:
            # No attributable measurements is not permission to count other
            # operations' changes to the same mutable aggregate.
            return {}
        return extract_usage(result)


def _parent_run_context():
    operation = _ACTIVE_USAGE.get()
    # Historical SDK NoOpTracer scopes install an invalid current span. Keep
    # genuine nested logical runs attached, but prefer valid application spans.
    if operation is not None and not trace_api.get_current_span().get_span_context().is_valid:
        return operation.context
    return None


_ACTIVE_USAGE: ContextVar[Any] = ContextVar("pydantic_ai_operation_usage", default=None)

# run() and run_stream() enter their agent's iter() once. That entry belongs to the
# span the outer method already has.
_ITER_OWNER: ContextVar[Optional[list]] = ContextVar("pydantic_ai_iter_owner", default=None)


@contextmanager
def _owns_iter(agent):
    owner = [agent]
    _ITER_OWNER.set(owner)
    try:
        yield
    finally:
        owner.clear()


def _is_owned_iter(agent):
    """Whether run() or run_stream() of this agent is the caller. True once per run."""
    owner = _ITER_OWNER.get()
    if not owner or owner[0] is not agent:
        return False
    owner.clear()
    return True


@contextmanager
def _active_operation(operation):
    """Make the current span the parent of a streamed run's model and tool spans.

    SDKs with a no-op tracer replace the current span, see _parent_run_context().
    """
    operation.context = context_api.get_current()
    token = _ACTIVE_USAGE.set(operation)
    try:
        yield
    finally:
        # A stream may be closed from another task, whose context never held the token.
        with suppress(ValueError):
            _ACTIVE_USAGE.reset(token)


def wrap_legacy_usage_incr(original):
    """Historical responses omit usage. Observe only this run's budget updates.

    Keep the SDK's real shared budget intact (including limits and identity),
    and never infer usage from changes made by another task or nested run.
    """
    @functools.wraps(original)
    def incr(self, incr_usage, *args, **kwargs):
        operation = _ACTIVE_USAGE.get()
        sample = _usage_values(incr_usage)
        result = original(self, incr_usage, *args, **kwargs)
        if operation is not None:
            operation.samples.append((self, sample))
        return result
    return incr


def _response_usage(result):
    new_messages = getattr(result, "new_messages", None)
    if callable(new_messages):
        messages = new_messages()
        if isinstance(messages, (list, tuple)):
            responses = [m for m in messages if getattr(m, "kind", None) == "response"]
            if all(getattr(m, "usage", None) is not None for m in responses):
                return _sum_usage(_usage_values(m.usage) for m in responses)
    return None


def extract_usage(
    result: Any, previous_usage: Optional[Dict[str, Any]] = None
) -> Optional[Dict[str, Any]]:
    """Prefer run-local response counters over a mutable aggregate budget."""
    values = _response_usage(result)
    if values is not None:
        return values

    # Historical SDKs expose usage() and no counters on ModelResponse. Shared
    # budgets use _OperationUsage samples above; unshared results are run-local.
    usage = getattr(result, "usage", None)
    if callable(usage):
        usage = usage()
    values = _usage_values(usage)
    if values is not None and previous_usage is not None:
        return {key: value - previous_usage.get(key, 0) for key, value in values.items()}
    return values


def _record_usage(span, usage):
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        if usage is not None and key in usage:
            span.set_attribute(f"gen_ai.usage.{key}", usage[key])


def _record_summary_usage(span, usage):
    """Usage that the run's model spans have too, marked so that a total leaves it out."""
    if usage:
        span.set_attribute(SpanAttributes.FI_USAGE_CONTRIBUTION, "none")
    _record_usage(span, usage)


def _record_output(span: Span, result: Any) -> None:
    """Record the same bounded text for canonical and compatibility consumers."""
    output = getattr(result, "output", None)
    if output is None:
        output = getattr(result, "data", None)
    _record_output_value(span, output)


def _record_output_value(span: Span, output: Any) -> None:
    if output is not None:
        serialized = safe_serialize(output)
        span.set_attribute(PydanticAIAttributes.RUN_RESULT, serialized)
        span.set_attribute(PydanticAIAttributes.OUTPUT_VALUE, serialized)
        # Even structured values are text: truncation may make them invalid JSON.
        span.set_attribute(PydanticAIAttributes.OUTPUT_MIME_TYPE, "text/plain")


def _agent_instructions(agent: Any) -> str:
    """The instructions the agent was given as text. One that a function returns is not known before the run."""
    instructions = getattr(agent, "instructions", None)
    if callable(instructions):
        # The decorator that adds an instruction. The SDK keeps the instructions themselves in this field.
        instructions = getattr(agent, "_instructions", None)
    texts = []
    for item in instructions if isinstance(instructions, (list, tuple)) else [instructions]:
        # Newer SDKs keep an item with its source, and an item can be a part with a text.
        item = getattr(item, "instruction", item)
        text = getattr(item, "content", item)
        if isinstance(text, str) and text:
            texts.append(text)
    return "\n\n".join(texts)


class _Name(str):
    """A name that is written without quotes inside a list."""

    def __repr__(self) -> str:
        return str(self)


def _output_type(value: Any) -> Any:
    """The output type as it is recorded: a function, a method or another callable by its qualified name."""
    if isinstance(value, (list, tuple)):
        items = [_output_type(item) for item in value]
        if all(new is old for new, old in zip(items, value)):
            return value
        return items if isinstance(value, list) else tuple(items)
    if isinstance(value, (type, NewType)) or get_origin(value) is not None:
        return value
    if callable(value):
        while isinstance(value, functools.partial):
            value = value.func
        name = getattr(value, "__qualname__", None)
        return _Name(name if isinstance(name, str) else type(value).__qualname__)
    if dataclasses.is_dataclass(value):
        # A marker of the SDK, such as ToolOutput, around types and functions.
        fields = {field.name: getattr(value, field.name, None) for field in dataclasses.fields(value)}
        named = {name: _output_type(field) for name, field in fields.items()}
        if any(named[name] is not field for name, field in fields.items()):
            value = copy.copy(value)
            for name, field in named.items():
                object.__setattr__(value, name, field)
    return value


def _run_attributes(
    agent: Any, args: tuple, kwargs: dict, method_name: str
) -> Dict[str, Any]:
    """Keep sync and async operation attributes identical."""
    # Generate run ID
    run_id = str(uuid.uuid4())

    # Extract prompt
    prompt = ""
    if args:
        prompt = safe_serialize(args[0])
    elif "user_prompt" in kwargs:
        prompt = safe_serialize(kwargs["user_prompt"])

    # Get model info
    model_info = extract_model_info(agent)

    # Build attributes
    attributes = {
        PydanticAIAttributes.SPAN_KIND: PydanticAISpanKind.AGENT_RUN.value,
        PydanticAIAttributes.GEN_AI_SPAN_KIND: "AGENT",
        PydanticAIAttributes.RUN_ID: run_id,
        PydanticAIAttributes.RUN_METHOD: method_name,
        PydanticAIAttributes.RUN_PROMPT: prompt,
        PydanticAIAttributes.INPUT_VALUE: prompt,
        PydanticAIAttributes.INPUT_MIME_TYPE: "text/plain",
    }

    # Add agent info
    if hasattr(agent, "name") and agent.name:
        attributes[PydanticAIAttributes.GEN_AI_AGENT_NAME] = agent.name

    # Add model info
    if model_info.get("model_name"):
        attributes[PydanticAIAttributes.MODEL_NAME] = model_info["model_name"]
    if model_info.get("model_provider"):
        attributes[PydanticAIAttributes.MODEL_PROVIDER] = model_info["model_provider"]

    # Add instructions if available
    instructions = _agent_instructions(agent)
    if instructions:
        attributes[PydanticAIAttributes.AGENT_INSTRUCTIONS] = safe_serialize(instructions, 500)

    # Add result type info
    result_type = (
        kwargs.get("output_type")
        or getattr(agent, "result_type", None)
        or getattr(agent, "output_type", None)
    )
    if result_type and result_type is not str:
        attributes[PydanticAIAttributes.AGENT_RESULT_TYPE] = str(_output_type(result_type))
        attributes[PydanticAIAttributes.RUN_IS_STRUCTURED] = True
    else:
        attributes[PydanticAIAttributes.RUN_IS_STRUCTURED] = False

    # Check for message history
    message_history = kwargs.get("message_history")
    if message_history:
        attributes[PydanticAIAttributes.RUN_MESSAGE_HISTORY_LENGTH] = len(
            message_history
        )

    return attributes


def _infer_agent_name(agent, kwargs, original, frame):
    """Name an unnamed agent after its variable in the caller of ``frame``.

    The SDK does this from the frame that called it. With tracing on, that frame is
    our wrapper, and many releases would call every agent ``self``. Returns the
    arguments for the SDK, which does not infer a second time.
    """
    try:
        if (
            kwargs.get("infer_name", True)
            and agent.name is None
            and "infer_name" in inspect.signature(original).parameters
        ):
            agent._infer_name(frame)
            return {**kwargs, "infer_name": False}
    except Exception as error:  # noqa: BLE001 - the SDK then infers the name itself
        logger.debug("The agent name was not inferred: %s", type(error).__name__)
    return kwargs


def wrap_agent_run(
    original_method: Callable,
    tracer: trace_api.Tracer,
    method_name: str,
    capture_legacy_usage: bool = False,
) -> Callable:
    """Wrap an agent run method with tracing.

    Args:
        original_method: Original run method
        tracer: OpenTelemetry tracer
        method_name: Name of the method (run, run_sync, etc.)

    Returns:
        Wrapped method
    """

    @functools.wraps(original_method)
    async def async_wrapper(self, *args, **kwargs):
        if method_name == "run" and _SYNC_DELEGATION.get() is self:
            token = _SYNC_DELEGATION.set(None)
            try:
                with _owns_iter(self):
                    return await original_method(self, *args, **kwargs)
            finally:
                _SYNC_DELEGATION.reset(token)

        kwargs = _infer_agent_name(self, kwargs, original_method, inspect.currentframe())
        attributes = _run_attributes(self, args, kwargs, method_name)
        operation_usage = _OperationUsage(kwargs.get("usage"), capture_legacy_usage)

        start_time = time.time()

        with tracer.start_as_current_span(
            AGENT_RUN_SPAN_NAME,
            kind=SpanKind.CLIENT,
            attributes=attributes,
            context=_parent_run_context(),
        ) as span:
            operation_usage.context = context_api.get_current()
            try:
                usage_token = _ACTIVE_USAGE.set(operation_usage)
                try:
                    with _owns_iter(self):
                        result = await original_method(self, *args, **kwargs)
                finally:
                    _ACTIVE_USAGE.reset(usage_token)

                # Record result
                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.DURATION_MS, duration_ms)

                # Extract and record usage
                _record_usage(span, operation_usage.extract(result))

                # Record output
                _record_output(span, result)

                span.set_attribute(PydanticAIAttributes.IS_ERROR, False)
                span.set_status(Status(StatusCode.OK))

                return result

            except Exception as e:
                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.DURATION_MS, duration_ms)
                span.set_attribute(PydanticAIAttributes.IS_ERROR, True)
                span.set_attribute(PydanticAIAttributes.ERROR_TYPE, type(e).__name__)
                span.set_attribute(PydanticAIAttributes.ERROR_MESSAGE, str(e))
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise

    @functools.wraps(original_method)
    def sync_wrapper(self, *args, **kwargs):
        kwargs = _infer_agent_name(self, kwargs, original_method, inspect.currentframe())
        attributes = _run_attributes(self, args, kwargs, method_name)
        operation_usage = _OperationUsage(kwargs.get("usage"), capture_legacy_usage)

        start_time = time.time()

        with tracer.start_as_current_span(
            AGENT_RUN_SPAN_NAME,
            kind=SpanKind.CLIENT,
            attributes=attributes,
            context=_parent_run_context(),
        ) as span:
            operation_usage.context = context_api.get_current()
            try:
                token = _SYNC_DELEGATION.set(self)
                usage_token = _ACTIVE_USAGE.set(operation_usage)
                try:
                    result = original_method(self, *args, **kwargs)
                finally:
                    _ACTIVE_USAGE.reset(usage_token)
                    _SYNC_DELEGATION.reset(token)

                # Record result
                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.DURATION_MS, duration_ms)

                # Extract and record usage
                _record_usage(span, operation_usage.extract(result))

                _record_output(span, result)

                span.set_attribute(PydanticAIAttributes.IS_ERROR, False)
                span.set_status(Status(StatusCode.OK))

                return result

            except Exception as e:
                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.DURATION_MS, duration_ms)
                span.set_attribute(PydanticAIAttributes.IS_ERROR, True)
                span.set_attribute(PydanticAIAttributes.ERROR_TYPE, type(e).__name__)
                span.set_attribute(PydanticAIAttributes.ERROR_MESSAGE, str(e))
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise

    # Return appropriate wrapper based on method type
    if method_name == "run_sync":
        return sync_wrapper
    else:
        return async_wrapper


def _tool_function_attributes(
    tool_name: str,
    tool_description: Optional[str],
    args: tuple,
    kwargs: dict,
) -> Dict[str, Any]:
    attributes: Dict[str, Any] = {
        PydanticAIAttributes.SPAN_KIND: PydanticAISpanKind.TOOL_CALL.value,
        PydanticAIAttributes.GEN_AI_SPAN_KIND: FiSpanKindValues.TOOL.value,
        PydanticAIAttributes.GEN_AI_TOOL_NAME: tool_name,
        SpanAttributes.GEN_AI_TOOL_NAME: tool_name,
    }

    if tool_description:
        truncated_description = tool_description[:500]
        attributes[PydanticAIAttributes.GEN_AI_TOOL_DESCRIPTION] = truncated_description
        attributes[SpanAttributes.GEN_AI_TOOL_DESCRIPTION] = truncated_description

    # Skip RunContext which is typically the first positional arg.
    serialized_args = None
    if len(args) > 1:
        serialized_args = safe_serialize(args[1:])
    if kwargs:
        serialized_kwargs = safe_serialize(kwargs)
        if serialized_args is not None:
            serialized_args = f"{serialized_args}, {serialized_kwargs}"
        else:
            serialized_args = serialized_kwargs
    if serialized_args is not None:
        attributes[PydanticAIAttributes.TOOL_ARGS] = serialized_args
        attributes[PydanticAIAttributes.INPUT_VALUE] = serialized_args
        attributes[PydanticAIAttributes.INPUT_MIME_TYPE] = FiMimeTypeValues.TEXT.value

    return attributes


def _record_tool_result(span: Span, result: Any) -> None:
    serialized = safe_serialize(result)
    span.set_attribute(PydanticAIAttributes.TOOL_RESULT, serialized)
    if result is not None:
        span.set_attribute(PydanticAIAttributes.OUTPUT_VALUE, serialized)
        span.set_attribute(PydanticAIAttributes.OUTPUT_MIME_TYPE, FiMimeTypeValues.TEXT.value)


def wrap_tool_function(
    tool_func: Callable,
    tracer: trace_api.Tracer,
    tool_name: str,
    tool_description: Optional[str] = None,
) -> Callable:
    """Wrap a tool function with tracing.

    Args:
        tool_func: Original tool function
        tracer: OpenTelemetry tracer
        tool_name: Name of the tool
        tool_description: Optional tool description

    Returns:
        Wrapped function
    """

    @functools.wraps(tool_func)
    async def async_wrapper(*args, **kwargs):
        attributes = _tool_function_attributes(tool_name, tool_description, args, kwargs)
        start_time = time.time()

        with tracer.start_as_current_span(
            f"{TOOL_CALL_SPAN_NAME}.{tool_name}",
            kind=SpanKind.INTERNAL,
            attributes=attributes,
        ) as span:
            try:
                result = await tool_func(*args, **kwargs)

                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.TOOL_DURATION_MS, duration_ms)
                _record_tool_result(span, result)
                span.set_attribute(PydanticAIAttributes.TOOL_IS_ERROR, False)
                span.set_status(Status(StatusCode.OK))

                return result

            except Exception as e:
                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.TOOL_DURATION_MS, duration_ms)
                span.set_attribute(PydanticAIAttributes.TOOL_IS_ERROR, True)
                span.set_attribute(PydanticAIAttributes.TOOL_ERROR_MESSAGE, str(e))
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise

    @functools.wraps(tool_func)
    def sync_wrapper(*args, **kwargs):
        attributes = _tool_function_attributes(tool_name, tool_description, args, kwargs)
        start_time = time.time()

        with tracer.start_as_current_span(
            f"{TOOL_CALL_SPAN_NAME}.{tool_name}",
            kind=SpanKind.INTERNAL,
            attributes=attributes,
        ) as span:
            try:
                result = tool_func(*args, **kwargs)

                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.TOOL_DURATION_MS, duration_ms)
                _record_tool_result(span, result)
                span.set_attribute(PydanticAIAttributes.TOOL_IS_ERROR, False)
                span.set_status(Status(StatusCode.OK))

                return result

            except Exception as e:
                duration_ms = (time.time() - start_time) * 1000
                span.set_attribute(PydanticAIAttributes.TOOL_DURATION_MS, duration_ms)
                span.set_attribute(PydanticAIAttributes.TOOL_IS_ERROR, True)
                span.set_attribute(PydanticAIAttributes.TOOL_ERROR_MESSAGE, str(e))
                span.set_status(Status(StatusCode.ERROR, str(e)))
                span.record_exception(e)
                raise

    # Check if function is async
    import asyncio

    if asyncio.iscoroutinefunction(tool_func):
        return async_wrapper
    else:
        return sync_wrapper
