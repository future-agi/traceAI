"""DSPy's lifecycle callbacks adapted to FITracer (no provider calls or patches)."""

import inspect
import os
import sys
from asyncio import CancelledError
from dataclasses import dataclass
from functools import partial
from threading import RLock
from typing import Any
from weakref import WeakSet

import dspy
from dspy.utils.callback import BaseCallback
from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.fi_types import (
    DocumentAttributes,
    FiSpanKindValues,
    SpanAttributes,
)
from opentelemetry import context, trace
from opentelemetry.trace import StatusCode

from traceai_dspy import (
    DSPyJSONEncoder,
    _flatten,
    _get_predict_span_name,
    _llm_input_messages,
    _llm_output_messages,
    _record_error,
)

from traceai_dspy._call_keys import remember_keys
from traceai_dspy._context import current_call_scope
from traceai_dspy._privacy import (
    capture_attributes,
    generation_parameters,
    lm_inputs,
    payload,
)
from traceai_dspy._usage import LMUsage


@dataclass
class _Call:
    span: trace.Span
    token: Any
    kind: str
    instance: Any = None
    usage: LMUsage | None = None


def _payload(value: Any) -> str:
    # DSPyJSONEncoder handles Predictions without serializing Module/LM __dict__
    # (which can contain clients, callbacks and credentials).
    return payload(value, DSPyJSONEncoder)


def _named_inputs(module: Any, inputs: dict[str, Any]) -> dict[str, Any]:
    """The inputs of a module under the names of its ``forward``."""
    if inputs.keys() != {"args", "kwargs"}:
        return inputs
    try:
        # From the class: DSPy warns when forward is read from the module itself.
        cls = type(module)
        method = getattr(cls, "forward", None) or cls.aforward
        bound = inspect.signature(method).bind(module, *inputs["args"], **inputs["kwargs"])
        named = dict(list(bound.arguments.items())[1:])  # without self
        for parameter in bound.signature.parameters.values():
            if parameter.kind is inspect.Parameter.VAR_KEYWORD:
                named.update(named.pop(parameter.name, {}))
        return named
    except Exception:  # e.g. inputs that forward() does not accept
        return inputs


_callbacks: "WeakSet[_DSPyCallback]" = WeakSet()


def _new_locks() -> None:
    for callback in list(_callbacks):
        callback._lock = RLock()


# Another thread of the parent process can hold a lock at the moment of the fork.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_new_locks)


class _DSPyCallback(BaseCallback):
    def __init__(self, tracer: FITracer, config: TraceConfig) -> None:
        self._tracer = tracer
        self._config = config
        self._calls: dict[str, _Call] = {}
        self._lock = RLock()
        self._enabled = True
        _callbacks.add(self)

    def disable(self) -> None:
        with self._lock:
            self._enabled = False

    def has_active_call(self, instance: Any) -> bool:
        with self._lock:
            return any(call.instance is instance for call in self._calls.values())

    def _start(
        self,
        call_id: str,
        instance: Any,
        inputs: dict[str, Any],
        operation: str,
        kind: str = FiSpanKindValues.CHAIN.value,
    ) -> None:
        with self._lock:
            if self._enabled and kind == FiSpanKindValues.LLM.value:
                # Also of a call that is not traced: a step around it can fail with it.
                remember_keys(getattr(instance, "kwargs", None), inputs)
            if (
                not self._enabled
                or call_id in self._calls
                or context.get_value(context._SUPPRESS_INSTRUMENTATION_KEY)
            ):
                return
            scope = current_call_scope()
            if scope is not None and scope.call_id is None:
                scope.call_id = call_id
            name = f"{type(instance).__name__}.{operation}"
            if operation == "forward":
                name = _get_predict_span_name(instance)
                inputs = _named_inputs(instance, inputs)
                if isinstance(instance, dspy.Retrieve):
                    kind = FiSpanKindValues.RETRIEVER.value
            if kind == FiSpanKindValues.LLM.value:
                inputs = lm_inputs(
                    inputs,
                    hide_parameters=self._config.hide_llm_invocation_parameters,
                )
            attributes = {
                SpanAttributes.GEN_AI_SPAN_KIND: kind,
                SpanAttributes.INPUT_VALUE: _payload(inputs),
                SpanAttributes.INPUT_MIME_TYPE: "application/json",
            }
            if kind == FiSpanKindValues.TOOL.value and isinstance(instance, dspy.Tool):
                attributes[SpanAttributes.GEN_AI_TOOL_NAME] = instance.name
            if kind == FiSpanKindValues.LLM.value:
                attributes.update(_llm_input_messages(inputs))
                if prompt := inputs.get("prompt"):
                    attributes[SpanAttributes.GEN_AI_PROMPTS] = _payload(prompt)
                model = getattr(instance, "model", None) or getattr(
                    instance, "model_name", None
                )
                if isinstance(model, str):
                    attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] = model
                # LM kwargs may hold provider credentials: record only generation
                # controls, never arbitrary client configuration.
                parameters = dict(getattr(instance, "kwargs", {}) or {})
                parameters.update(inputs.get("kwargs", {}) or {})
                attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS] = _payload(
                    generation_parameters(parameters)
                )
            span = self._tracer.start_span(
                name, attributes=capture_attributes(attributes, self._config)
            )
            ctx = trace.set_span_in_context(span)
            usage = LMUsage() if kind == FiSpanKindValues.LLM.value else None
            token = context.attach(usage.attach_to(ctx) if usage else ctx)
            self._calls[call_id] = _Call(span, token, kind, instance, usage)

    def _end(
        self, call_id: str, outputs: Any, exception: BaseException | None = None
    ) -> None:
        with self._lock:
            call = self._calls.pop(call_id, None)
        if call is None:
            return
        try:
            if call.usage is not None:
                # Also on a failed call: the requests before the failure were sent.
                call.span.set_attributes(call.usage.attributes())
            # Older DSPy callbacks catch Exception rather than BaseException,
            # but still invoke the end handler in finally during cancellation.
            active_exception = sys.exc_info()[1]
            if exception is None and isinstance(
                active_exception, (CancelledError, KeyboardInterrupt, SystemExit)
            ):
                exception = active_exception
            if exception is not None:
                _record_error(call.span, exception, self._config)
            else:
                call.span.set_attributes(
                    capture_attributes(
                        {
                            SpanAttributes.OUTPUT_VALUE: _payload(outputs),
                            SpanAttributes.OUTPUT_MIME_TYPE: "application/json",
                        },
                        self._config,
                    )
                )
                if call.kind == FiSpanKindValues.LLM.value:
                    call.span.set_attributes(dict(_llm_output_messages(outputs)))
                elif call.kind == FiSpanKindValues.RETRIEVER.value and hasattr(
                    outputs, "get"
                ):
                    call.span.set_attributes(
                        dict(
                            _flatten(
                                {
                                    SpanAttributes.RETRIEVAL_DOCUMENTS: [
                                        {DocumentAttributes.DOCUMENT_CONTENT: text}
                                        for text in outputs.get("passages", [])
                                    ]
                                }
                            )
                        )
                    )
                call.span.set_status(StatusCode.OK)
        finally:
            scope = current_call_scope()
            if scope is not None and scope.call_id == call_id:
                scope.finish = partial(self._finish, call)
            else:
                self._finish(call)

    @staticmethod
    def _finish(call: _Call) -> None:
        # End callbacks execute in the same task/thread as their starts,
        # including DSPy stream workers and coroutine cancellation.
        context.detach(call.token)
        call.span.end()

    def on_module_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        # DSPy 2.x routes BaseLM subclasses other than LM to module callbacks.
        if isinstance(instance, getattr(dspy, "BaseLM", dspy.LM)):
            self.on_lm_start(call_id, instance, inputs)
        else:
            self._start(call_id, instance, inputs, "forward")

    on_module_end = _end

    def on_lm_start(self, call_id: str, instance: Any, inputs: dict[str, Any]) -> None:
        self._start(call_id, instance, inputs, "__call__", FiSpanKindValues.LLM.value)

    on_lm_end = _end

    def on_tool_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "__call__", FiSpanKindValues.TOOL.value)

    on_tool_end = _end

    def on_adapter_format_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "format")

    on_adapter_format_end = _end

    def on_adapter_parse_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "parse")

    on_adapter_parse_end = _end

    def on_evaluate_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "evaluate")

    on_evaluate_end = _end

    def on_compile_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "compile")

    on_compile_end = _end

    def on_interpreter_execute_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "execute", FiSpanKindValues.TOOL.value)

    on_interpreter_execute_end = _end

    def on_interpreter_tool_call_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "tool_call", FiSpanKindValues.TOOL.value)

    on_interpreter_tool_call_end = _end

    def on_interpreter_startup_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "startup", FiSpanKindValues.TOOL.value)

    on_interpreter_startup_end = _end

    def on_interpreter_shutdown_start(
        self, call_id: str, instance: Any, inputs: dict[str, Any]
    ) -> None:
        self._start(call_id, instance, inputs, "shutdown", FiSpanKindValues.TOOL.value)

    on_interpreter_shutdown_end = _end
