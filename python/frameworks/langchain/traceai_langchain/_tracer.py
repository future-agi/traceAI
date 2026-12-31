import dataclasses
import json
import logging
import math
import re
import time
import traceback
from contextvars import ContextVar
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock_time
from decimal import Decimal
from enum import Enum
from itertools import chain
from pathlib import PurePath
from threading import RLock
from types import MemberDescriptorType
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Generic,
    Hashable,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
    cast,
)
from uuid import UUID

import wrapt  # type: ignore
from fi_instrumentation import (
    REDACTED_VALUE,
    TraceConfig,
    get_attributes_from_context,
    safe_json_dumps,
)
from fi_instrumentation.fi_types import (
    DocumentAttributes,
    EmbeddingAttributes,
    FiMimeTypeValues,
    FiSpanKindValues,
    ImageAttributes,
    MessageAttributes,
    MessageContentAttributes,
    RerankerAttributes,
    SpanAttributes,
    ToolCallAttributes,
)
from fi_instrumentation.instrumentation._tracers import FITracer
from langchain_core.documents import Document
from langchain_core.load.serializable import Serializable
from pydantic import BaseModel as PydanticBaseModel
from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.messages.human import HumanMessage
from langchain_core.tracers import BaseTracer, LangChainTracer
from langchain_core.tracers.schemas import Run
from opentelemetry import context as context_api
from opentelemetry import trace as trace_api
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.semconv.trace import SpanAttributes as OTELSpanAttributes
from opentelemetry.trace import Span
from opentelemetry.util.types import AttributeValue
from wrapt import ObjectProxy

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

_AUDIT_TIMING = False

# Per-step attach slot used by BaseChatModel.stream / astream wrappers so the
# LLM span started inline during on_chat_model_start becomes current for the
# underlying SDK call and is detached before yielding to the consumer.
_stream_attach_slot: ContextVar[Optional[List[Any]]] = ContextVar(
    "traceai_langchain_stream_attach_slot", default=None
)


@wrapt.decorator  # type: ignore
def audit_timing(wrapped: Any, _: Any, args: Any, kwargs: Any) -> Any:
    if not _AUDIT_TIMING:
        return wrapped(*args, **kwargs)
    start_time = time.perf_counter()
    try:
        return wrapped(*args, **kwargs)
    finally:
        latency_ms = (time.perf_counter() - start_time) * 1000


K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class _DictWithLock(ObjectProxy, Generic[K, V]):  # type: ignore
    """
    A wrapped dictionary with lock
    """

    def __init__(self, wrapped: Optional[Dict[str, V]] = None) -> None:
        super().__init__(wrapped or {})
        self._self_lock = RLock()

    def get(self, key: K, default: Optional[V] = None) -> Optional[V]:
        with self._self_lock:
            return cast(Optional[V], self.__wrapped__.get(key, default))

    def pop(self, key: K, *args: Any) -> Optional[V]:
        with self._self_lock:
            return cast(Optional[V], self.__wrapped__.pop(key, *args))

    def __getitem__(self, key: K) -> V:
        with self._self_lock:
            return cast(V, super().__getitem__(key))

    def __setitem__(self, key: K, value: V) -> None:
        with self._self_lock:
            super().__setitem__(key, value)

    def __delitem__(self, key: K) -> None:
        with self._self_lock:
            super().__delitem__(key)


class FiTracer(BaseTracer):
    run_inline = True
    __slots__ = ("_tracer", "_spans_by_run", "_context_by_run")

    def _extract_content(self, data: Any) -> Any:
        """Extract clean content from various message formats"""
        if isinstance(data, dict):
            # Handle dictionary format
            if "content" in data:
                return data["content"]
            if "generations" in data and isinstance(data["generations"], list):
                for gen in data["generations"][0]:  # Take first generation
                    if "text" in gen:
                        return gen["text"]
                    if "message" in gen and isinstance(gen["message"], dict):
                        return gen["message"].get("content")
            if "messages" in data and isinstance(data["messages"], list):
                messages_content = []
                for msg_list in data["messages"]:
                    if isinstance(msg_list, list):
                        for msg in msg_list:
                            if isinstance(msg, dict) and "kwargs" in msg:
                                content = msg["kwargs"].get("content")
                                if content:
                                    messages_content.append(content)
                    elif isinstance(msg_list, HumanMessage):
                        messages_content.append(msg_list.content)
                return (
                    messages_content[0]
                    if len(messages_content) == 1
                    else messages_content
                )
            if "input" in data:
                return data["input"]
            if "query" in data:
                return data["query"]
            return data
        elif hasattr(data, "content"):
            # Handle message objects
            return data.content
        elif isinstance(data, (list, tuple)):
            # Handle list format
            if len(data) == 1:
                return self._extract_content(data[0])
            return [self._extract_content(item) for item in data]
        return data

    def _send_span_data_to_api(
        self, span: Span, input_data: Any, output_data: Any
    ) -> None:
        """Send span data to API and add to span attributes"""
        try:
            # cleaned_input = self._extract_content(input_data)
            cleaned_output = self._extract_content(output_data)

            span_data = {
                "span_id": span.context.span_id,
                # "input": cleaned_input,
                "output": cleaned_output,
            }

            # Input/output are already captured in gen_ai.input/output.messages
            # No need for redundant attributes
            pass

        except Exception as e:
            logger.exception(f"Error sending span data to API: {e}")

    def __init__(self, fi_tracer: "FITracer", *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if TYPE_CHECKING:
            # check that `run_map` still exists in parent class
            assert self.run_map
        self.run_map = _DictWithLock[str, Run](self.run_map)
        self._tracer = fi_tracer
        self._spans_by_run: Dict[UUID, Span] = _DictWithLock[UUID, Span]()
        self._context_by_run: Dict[UUID, Dict[str, Any]] = _DictWithLock[
            UUID, Dict[str, Any]
        ]()
        self._lock = RLock()  # handlers may be run in a thread by langchain
        # Run ids whose chain run ended in a LangGraph interrupt (an intentional
        # pause, not an error) — used to keep the node span status OK.
        self._interrupt_run_ids: Dict[UUID, bool] = _DictWithLock[UUID, bool]()
        # The error object passed to on_*_error, so the status description is
        # built from it instead of `run.error` (repr + full traceback).
        self._errors_by_run: Dict[UUID, BaseException] = _DictWithLock[
            UUID, BaseException
        ]()
        # Propagated child tool errors keyed by ancestor run_id as
        # (tool_name, detail, from_output) so parent chain/agent spans reflect
        # tool failures even when caught by ToolNode while respecting hide_outputs.
        self._child_errors_by_run: Dict[
            UUID, Tuple[Optional[str], Optional[str], bool]
        ] = _DictWithLock[UUID, Tuple[Optional[str], Optional[str], bool]]()

    def get_span(self, run_id: UUID) -> Optional[Span]:
        return self._spans_by_run.get(run_id)

    @audit_timing  # type: ignore
    def _start_trace(self, run: Run) -> None:
        self.run_map[str(run.id)] = run
        if context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return

        # Capture context attributes at span start time
        captured_context = dict(get_attributes_from_context())

        with self._lock:
            parent_context = (
                trace_api.set_span_in_context(parent)
                if (parent_run_id := run.parent_run_id)
                and (parent := self._spans_by_run.get(parent_run_id))
                else None
            )
            # Store the captured context for this run
            self._context_by_run[run.id] = captured_context

        # We can't use real time because the handler may be
        # called in a background thread.
        start_time_utc_nano = _as_utc_nano(run.start_time)
        span = self._tracer.start_span(
            name=run.name,
            context=parent_context,
            start_time=start_time_utc_nano,
        )

        # The following line of code is commented out to serve as a reminder that in a system
        # of callbacks, attaching the context can be hazardous because there is no guarantee
        # that the context will be detached. An error could happen between callbacks leaving
        # the context attached forever, and all future spans will use it as parent. What's
        # worse is that the error could have also prevented the span from being exported,
        # leaving all future spans as orphans. That is a very bad scenario.
        # token = context_api.attach(context)
        with self._lock:
            self._spans_by_run[run.id] = span

        slot = _stream_attach_slot.get()
        if slot is not None and slot[0] == run.id and slot[1] is None:
            slot[1] = context_api.attach(trace_api.set_span_in_context(span))

        # Send initial span data with input
        input_data = None
        if run.inputs:
            if isinstance(run.inputs, dict):
                input_data = (
                    run.inputs.get("input") or run.inputs.get("query") or run.inputs
                )
            else:
                input_data = run.inputs

        # self._send_span_data_to_api(
        #     span_id=format(span.context.span_id, "016x"),
        #     input_data=input_data,
        #     output_data=None  # Output not available at start
        # )

    def _propagate_child_error(
        self,
        run: Run,
        tool_name: Optional[str],
        detail: Optional[str],
        *,
        from_output: bool,
    ) -> None:
        visited: Set[UUID] = set()
        parent_id = run.parent_run_id
        with self._lock:
            while parent_id is not None and parent_id not in visited:
                visited.add(parent_id)
                if (
                    self._spans_by_run.get(parent_id) is not None
                    and self._child_errors_by_run.get(parent_id) is None
                ):
                    self._child_errors_by_run[parent_id] = (
                        tool_name,
                        detail,
                        from_output,
                    )
                parent_run = self.run_map.get(str(parent_id))
                if parent_run is None:
                    break
                parent_id = parent_run.parent_run_id

    @audit_timing  # type: ignore
    def _end_trace(self, run: Run) -> None:
        # Drain all per-run bookkeeping atomically under self._lock BEFORE any
        # early return so concurrent child propagation cannot re-insert an entry
        # after teardown and nothing leaks under suppression.
        with self._lock:
            self.run_map.pop(str(run.id), None)
            span = self._spans_by_run.pop(run.id, None)
            captured_context = self._context_by_run.pop(run.id, {})
            is_interrupt = bool(self._interrupt_run_ids.pop(run.id, False))
            error = self._errors_by_run.pop(run.id, None)
            child_error = self._child_errors_by_run.pop(run.id, None)
        if span is None:
            return

        # Skip the export/processing work while suppressed, but still end the span —
        # an already-started span must be closed or it leaks.
        if not context_api.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            tool_output_error: Optional[Tuple[Optional[str], Optional[str]]] = None
            run_type = (run.run_type or "").lower()
            if not is_interrupt and run.error is None:
                if run_type == "tool":
                    tool_output_error = _extract_tool_error(run.outputs, is_tool=True)
                elif run_type == "chain":
                    tool_output_error = _extract_tool_error(
                        run.outputs, inputs=run.inputs, is_tool=False
                    )
            if not is_interrupt:
                if run_type == "tool" and run.error is not None:
                    detail = _error_description(error, run.error)
                    self._propagate_child_error(
                        run, run.name, detail, from_output=False
                    )
                elif tool_output_error is not None:
                    tool_name, detail = tool_output_error
                    resolved_name = tool_name or (run.name if run_type == "tool" else None)
                    self._propagate_child_error(
                        run, resolved_name, detail, from_output=True
                    )
            try:
                _update_span(
                    span,
                    run,
                    captured_context,
                    is_interrupt=is_interrupt,
                    error=error,
                    tool_output_error=tool_output_error,
                    child_error=child_error,
                )

                # Send final span data with both input and output
                output_data = None
                if run.outputs:
                    if isinstance(run.outputs, dict):
                        output_data = (
                            run.outputs.get("output")
                            or run.outputs.get("result")
                            or run.outputs
                        )
                    else:
                        output_data = run.outputs

                self._send_span_data_to_api(
                    span=span, input_data=run.inputs, output_data=output_data
                )

            except Exception:
                logger.exception("Failed to update span with run data.")
        # We can't use real time because the handler may be
        # called in a background thread.
        end_time_utc_nano = _as_utc_nano(run.end_time) if run.end_time else None
        span.end(end_time=end_time_utc_nano)

    def _persist_run(self, run: Run) -> None:
        pass

    def _handle_error(
        self,
        error: BaseException,
        run_id: UUID,
        forward: Callable[..., Run],
        *args: Any,
        **kwargs: Any,
    ) -> Run:
        """Shared handling for the llm/chain/tool/retriever error callbacks.

        A LangGraph control-flow signal (dynamic ``interrupt()`` / HITL, ``Command``,
        graph delegation) is an intentional pause, not a failure: mark the span as an
        interrupt and keep its status OK (finalized in ``_end_trace``). Genuine errors
        are recorded as exceptions.
        """
        span = self._spans_by_run.get(run_id)
        if _is_graph_interrupt(error):
            # Any control-flow bubble-up (interrupt/HITL, Command, delegation) is
            # intentional, not a failure: keep the span OK. Guard on a tracked span so
            # the flag can't leak for an untracked run, and tag the `langgraph.interrupt`
            # marker only for an actual HITL interrupt() (not Command/delegation).
            if span is not None:
                self._interrupt_run_ids[run_id] = True
                if _is_hitl_interrupt(error):
                    span.set_attribute("langgraph.interrupt", True)
                    span.add_event("interrupt", {"langgraph.interrupt": True})
        elif span is not None:
            self._errors_by_run[run_id] = error
            _record_exception(span, error)
        try:
            # `forward` ends the run synchronously (`_end_trace` consumes the error).
            return forward(error, *args, run_id=run_id, **kwargs)
        finally:
            self._errors_by_run.pop(run_id, None)

    def on_llm_error(
        self, error: BaseException, *args: Any, run_id: UUID, **kwargs: Any
    ) -> Run:
        return self._handle_error(error, run_id, super().on_llm_error, *args, **kwargs)

    def on_chain_error(
        self, error: BaseException, *args: Any, run_id: UUID, **kwargs: Any
    ) -> Run:
        return self._handle_error(error, run_id, super().on_chain_error, *args, **kwargs)

    def on_retriever_error(
        self, error: BaseException, *args: Any, run_id: UUID, **kwargs: Any
    ) -> Run:
        return self._handle_error(
            error, run_id, super().on_retriever_error, *args, **kwargs
        )

    def on_tool_error(
        self, error: BaseException, *args: Any, run_id: UUID, **kwargs: Any
    ) -> Run:
        return self._handle_error(error, run_id, super().on_tool_error, *args, **kwargs)

    def on_interrupt(self, event: Any = None, *args: Any, **kwargs: Any) -> None:
        """Handle LangGraph's graph-lifecycle interrupt callback (langgraph >= 1.2).

        LangGraph dispatches ``on_interrupt`` to every registered callback handler on
        a HITL pause; implementing it avoids an ``AttributeError`` log each interrupt
        and marks the graph run's span. The permissive signature tolerates callback
        shape differences across langgraph versions.
        """
        self._mark_graph_lifecycle(event, "interrupt")

    def on_resume(self, event: Any = None, *args: Any, **kwargs: Any) -> None:
        """Handle LangGraph's graph-lifecycle resume callback (langgraph >= 1.2)."""
        self._mark_graph_lifecycle(event, "resume")

    def _mark_graph_lifecycle(self, event: Any, kind: str) -> None:
        run_id = getattr(event, "run_id", None)
        span = self._spans_by_run.get(run_id) if run_id is not None else None
        if span is not None:
            span.add_event(f"langgraph.{kind}")

    def on_chat_model_start(self, *args: Any, **kwargs: Any) -> Run:
        """
        This emulates the behavior of the LangChainTracer.
        https://github.com/langchain-ai/langchain/blob/c01467b1f4f9beae8f1edb105b17aa4f36bf6573/libs/core/langchain_core/tracers/langchain.py#L115

        Although this method exists on the parent class, i.e. `BaseTracer`,
        it requires setting `self._schema_format = "original+chat"`.
        https://github.com/langchain-ai/langchain/blob/c01467b1f4f9beae8f1edb105b17aa4f36bf6573/libs/core/langchain_core/tracers/base.py#L170

        But currently self._schema_format is marked for internal use.
        https://github.com/langchain-ai/langchain/blob/c01467b1f4f9beae8f1edb105b17aa4f36bf6573/libs/core/langchain_core/tracers/base.py#L60
        """  # noqa: E501
        return LangChainTracer.on_chat_model_start(self, *args, **kwargs)  # type: ignore


try:
    from langgraph.errors import GraphBubbleUp as _GraphBubbleUp
except Exception:  # langgraph is optional / older versions may differ
    _GraphBubbleUp = None

try:
    from langgraph.errors import GraphInterrupt as _GraphInterrupt
except Exception:
    _GraphInterrupt = None


def _is_hitl_interrupt(error: BaseException) -> bool:
    """True only for a dynamic ``interrupt()`` (HITL pause) — a subset of the
    control-flow bubble-ups; used to scope the ``langgraph.interrupt`` marker so it
    does not also tag ``Command``/graph-delegation handoffs."""
    return _GraphInterrupt is not None and isinstance(error, _GraphInterrupt)


def _is_graph_interrupt(error: BaseException) -> bool:
    """True for LangGraph control-flow signals (dynamic ``interrupt()``/HITL,
    ``Command``, graph delegation) which are intentional pauses, not errors."""
    return _GraphBubbleUp is not None and isinstance(error, _GraphBubbleUp)


@audit_timing  # type: ignore
def _record_exception(span: Span, error: BaseException) -> None:
    # Core >=1.2 owns error masking and provider error codes. Older supported
    # cores need the integration's input/output privacy fallback.
    if _legacy_hides_error_details(span):
        span.add_event("exception", {
            OTELSpanAttributes.EXCEPTION_TYPE: _qualified_type_name(error),
            OTELSpanAttributes.EXCEPTION_ESCAPED: False,
        })
        return
    # Stacktraces belong only in exception events, never in status descriptions.
    if isinstance(error, Exception):
        span.record_exception(error)
        return
    exception_message = str(error)
    if not exception_message:
        exception_message = repr(error)
    attributes: Dict[str, AttributeValue] = {
        OTELSpanAttributes.EXCEPTION_TYPE: _qualified_type_name(error),
        OTELSpanAttributes.EXCEPTION_MESSAGE: exception_message,
        OTELSpanAttributes.EXCEPTION_ESCAPED: False,
    }
    try:
        attributes[OTELSpanAttributes.EXCEPTION_STACKTRACE] = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
    except Exception:
        logger.exception("Failed to record exception stacktrace.")
    span.add_event(name="exception", attributes=attributes)


def _qualified_type_name(error: BaseException) -> str:
    module = type(error).__module__
    qualname = type(error).__qualname__
    return f"{module}.{qualname}" if module and module != "builtins" else qualname


def _legacy_hides_error_details(span: Span) -> bool:
    config = getattr(span, "_self_config", None)
    return (
        isinstance(config, TraceConfig)
        and not hasattr(config, "hide_error_details")
        and bool(config.hide_inputs or config.hide_outputs)
    )


def _hides_error_details(span: Span) -> bool:
    config = getattr(span, "_self_config", None)
    if not isinstance(config, TraceConfig):
        return False
    # Respect explicit False on core >=1.2, including with hide_inputs=True.
    if hasattr(config, "hide_error_details"):
        return bool(config.hide_error_details)
    return _legacy_hides_error_details(span)


# `run.error` is `repr(error)` immediately followed by the formatted traceback.
_TRACEBACK_MARKER = "Traceback (most recent call last)"


def _error_description(
    error: Optional[BaseException], run_error: Optional[str]
) -> Optional[str]:
    """The exception message only, never `run.error`'s traceback.

    LangChain sets `run.error` to `repr(error)` plus the formatted traceback,
    which carries local file paths and source lines.
    """
    if error is not None:
        try:
            return str(error) or None
        except Exception:
            return None
    if not run_error:
        return None
    # No error object (callback not routed through on_*_error): keep the repr
    # part and drop the traceback.
    return run_error.split(_TRACEBACK_MARKER, 1)[0].strip() or None


_MAX_TOOL_ERROR_DEPTH = 8


def _format_child_tool_error(
    tool_name: Optional[str], detail: Optional[str]
) -> str:
    if tool_name and detail:
        return f"Tool '{tool_name}' failed: {detail}"
    if detail:
        return detail
    if tool_name:
        return f"Tool '{tool_name}' failed"
    return "Tool execution failed"


def _extract_message_text(content: Any) -> Optional[str]:
    if isinstance(content, str):
        return content.strip() or None
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
            elif isinstance(item, Mapping):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        if parts:
            return "\n".join(parts)
    if content is None:
        return None
    text = _safe_json_dumps(content).strip()
    return text or None


def _hides_output_content(span: Span) -> bool:
    config = getattr(span, "_self_config", None)
    return isinstance(config, TraceConfig) and any(
        getattr(config, name, False)
        for name in ("hide_outputs", "hide_output_messages", "hide_output_text")
    )


def _is_a(obj: Any, *kinds: type) -> bool:
    """``isinstance()`` that does not ask the object for its ``__class__``: a lazy object loads itself for that."""
    return issubclass(type(obj), kinds)


def _is_text(value: Any, text: str) -> bool:
    return isinstance(value, str) and value == text


def _message_id(value: Any) -> Any:
    """An id to compare messages with, also when the application uses a list or a dict."""
    return value if value is None or _is_a(value, str, int) else _text(value, inside=True)


def _stored(obj: Any, name: str) -> Any:
    """The value of a field that ``obj`` holds itself, else ``None``.

    ``getattr()`` can run code of the application, for example a property or the query of a database row.
    """
    held = getattr(obj, "__dict__", None)
    if isinstance(held, dict) and name in held:
        return held[name]
    member = next((vars(cls)[name] for cls in type(obj).__mro__ if name in vars(cls)), None)
    if isinstance(member, MemberDescriptorType):  # a dataclass with slots
        try:
            return member.__get__(obj)
        except AttributeError:
            return None
    return None if hasattr(type(member), "__get__") else member


def _match_error_tool_message(
    obj: Any,
) -> Optional[Tuple[Optional[str], Optional[str], Any, Any]]:
    """Return (tool_name, error_text, msg_id, tool_call_id) if obj is an error ToolMessage."""
    if _is_a(obj, ToolMessage):
        if getattr(obj, "status", None) == "error":
            name = getattr(obj, "name", None)
            content = getattr(obj, "content", None)
            text = _extract_message_text(content)
            return (
                name if isinstance(name, str) else None,
                text,
                getattr(obj, "id", None),
                getattr(obj, "tool_call_id", None),
            )
        return None
    if _is_a(obj, dict):
        if _is_text(obj.get("status"), "error") and _is_text(obj.get("type", obj.get("role")), "tool"):
            name = obj.get("name")
            text = _extract_message_text(obj.get("content"))
            return (
                name if isinstance(name, str) else None,
                text,
                _message_id(obj.get("id")),
                _message_id(obj.get("tool_call_id")),
            )
        id_parts = obj.get("id")
        kwargs = obj.get("kwargs")
        if (
            isinstance(id_parts, list)
            and id_parts
            and isinstance(id_parts[-1], str)
            and id_parts[-1].startswith("ToolMessage")
            and isinstance(kwargs, dict)
            and _is_text(kwargs.get("status"), "error")
        ):
            name = kwargs.get("name")
            text = _extract_message_text(kwargs.get("content"))
            return (
                name if isinstance(name, str) else None,
                text,
                _message_id(kwargs.get("id")),
                _message_id(kwargs.get("tool_call_id")),
            )
    return None


def _iter_error_tool_messages(
    value: Any, _depth: int = 0, _seen: Optional[Set[int]] = None
) -> Iterator[Tuple[Optional[str], Optional[str], Any, Any]]:
    if value is None or _is_a(value, int, float, str, bytes):
        return
    if _depth > _MAX_TOOL_ERROR_DEPTH:
        return
    if _seen is None:
        _seen = set()
    obj_id = id(value)
    if obj_id in _seen:
        return
    _seen.add(obj_id)
    try:
        matched = _match_error_tool_message(value)
        if matched is not None:
            yield matched
            return
        if _is_a(value, BaseMessage):
            return
        if _is_a(value, dict):
            for v in list(value.values()):
                yield from _iter_error_tool_messages(v, _depth + 1, _seen)
            return
        if _is_a(value, list, tuple):
            for item in value:
                yield from _iter_error_tool_messages(item, _depth + 1, _seen)
            return
        if dataclasses.is_dataclass(type(value)):
            for f in dataclasses.fields(type(value)):
                yield from _iter_error_tool_messages(_stored(value, f.name), _depth + 1, _seen)
            return
        if _is_a(value, PydanticBaseModel):
            fields = getattr(type(value), "model_fields", None)
            if isinstance(fields, Mapping):
                for name in fields:
                    yield from _iter_error_tool_messages(_stored(value, name), _depth + 1, _seen)
    except Exception:  # noqa: BLE001 - a value that cannot be read must not cost the span
        logger.debug("A value of the run could not be searched for tool errors.")
    finally:
        _seen.discard(obj_id)


def _extract_tool_error(
    outputs: Any, *, inputs: Any = None, is_tool: bool = False
) -> Optional[Tuple[Optional[str], Optional[str]]]:
    if not outputs:
        return None
    prior_exact: Set[Tuple[Any, Any, Any, Any]] = set()
    prior_without_id: Set[Tuple[Any, Any, Any]] = set()
    if not is_tool and inputs is not None:
        for tool_name, error_text, msg_id, tool_call_id in _iter_error_tool_messages(inputs):
            prior_exact.add((msg_id, tool_call_id, tool_name, error_text))
            if msg_id is None:
                prior_without_id.add((tool_call_id, tool_name, error_text))
    for tool_name, error_text, msg_id, tool_call_id in _iter_error_tool_messages(outputs):
        if not is_tool:
            if (msg_id, tool_call_id, tool_name, error_text) in prior_exact:
                continue
            if (tool_call_id, tool_name, error_text) in prior_without_id:
                continue
        return tool_name, error_text
    return None


@audit_timing  # type: ignore
def _update_span(
    span: Span,
    run: Run,
    captured_context: Dict[str, Any],
    is_interrupt: bool = False,
    error: Optional[BaseException] = None,
    tool_output_error: Optional[Tuple[Optional[str], Optional[str]]] = None,
    child_error: Optional[Tuple[Optional[str], Optional[str], bool]] = None,
) -> None:
    own_error = run.error is not None and not is_interrupt
    output_failed = tool_output_error is not None and not is_interrupt
    child_failed = child_error is not None and not is_interrupt
    failed = own_error or output_failed or child_failed
    if not failed:
        span.set_status(trace_api.StatusCode.OK)
    else:
        hide_output_detail = _hides_output_content(span)
        if own_error:
            description = _error_description(error, run.error)
        elif output_failed and tool_output_error is not None:
            tool_name, detail = tool_output_error
            if hide_output_detail:
                description = _format_child_tool_error(tool_name, None)
            else:
                description = detail or _format_child_tool_error(tool_name, None)
        elif child_error is not None:
            tool_name, detail, from_output = child_error
            if from_output and hide_output_detail:
                description = _format_child_tool_error(tool_name, None)
            else:
                description = _format_child_tool_error(tool_name, detail)
        else:
            description = None
        span.set_status(
            trace_api.Status(
                trace_api.StatusCode.ERROR,
                None if _legacy_hides_error_details(span) else description,
            )
        )
    # Failed model outputs contain provider error bodies, headers and request
    # ids. Drop all output representations when error details are hidden.
    outputs = None if failed and _hides_error_details(span) else run.outputs
    span_kind = (
        FiSpanKindValues.AGENT
        if "agent" in run.name.lower()
        else _langchain_run_type_to_span_kind(run.run_type)
    )
    span.set_attribute(GEN_AI_SPAN_KIND, span_kind.value)
    span.set_attributes(dict(captured_context))
    filtered_data, images, eval_input, query = _filter_images(
        run.inputs.get("messages", [])
    )
    # Older supported cores do not mask the aggregate image attribute.
    config = getattr(span, "_self_config", None)
    if isinstance(config, TraceConfig) and (
        config.hide_inputs or config.hide_input_images
    ):
        images = []

    if not filtered_data:
        if isinstance(run.inputs, dict):
            if input_value := run.inputs.get("input"):
                filtered_data = _text(input_value)
            elif query := run.inputs.get("query"):
                filtered_data = _text(query)
            elif question := run.inputs.get("question"):
                filtered_data = _text(question)
        else:
            filtered_data = None

    # A chain whose output carries its request input (a pass-through, an assign) is not
    # recorded as output.value while an input hide setting is on.
    value_outputs = outputs
    if run.run_type == "chain" and _hides_input_content(config) and _echoes_input(run.inputs, outputs):
        value_outputs = None
    # A prompt template's output is the formatted prompt: the request content itself.
    if run.run_type == "prompt" and _hides_input_content(config):
        value_outputs = None
        outputs = None

    span.set_attributes(
        dict(
            _flatten(
                chain(
                    _as_span_input(filtered_data),
                    _as_output(_convert_io(value_outputs)),
                    _as_input_images(images),
                    _as_eval_input(eval_input),
                    _prompts(run.inputs),
                    _input_messages(run.inputs),
                    _output_messages(outputs),
                    _prompt_template(run),
                    _invocation_parameters(run),
                    _model_name(run.extra),
                    _token_counts(run.outputs),
                    _function_calls(outputs),
                    _tools(run),
                    _retrieval_documents(run),
                    _metadata(run, captured_context),
                    _session_id_from_thread_id(run, captured_context),
                    # Keep the full run input canonical, not the first message's query.
                    _as_raw_input_output(run, value_outputs),
                )
            )
        )
    )


def _hides_input_content(config: Any) -> bool:
    return isinstance(config, TraceConfig) and any(
        getattr(config, name, False)
        for name in ("hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images")
    )


_MIN_ECHO_LENGTH = 4
_MAX_ECHO_DEPTH = 32
_MAX_ECHO_NODES = 20000


class _Undecidable(Exception):
    """The comparison cannot be completed (too deep, too large, unreadable): the output is treated as an echo."""


def _children(value: Any) -> Any:
    """The parts of a non-scalar value as (key, part) pairs: mapping items, sequence items (no key), and the
    fields of model-like objects. None when the value is not a container."""
    if isinstance(value, Mapping):
        return [(k if isinstance(k, str) else None, v) for k, v in value.items()]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [(None, v) for v in value]
    for method in ("model_dump", "dict"):
        dump = getattr(value, method, None)
        if callable(dump):
            try:
                dumped = dump()
            except Exception:  # noqa: BLE001
                continue
            if isinstance(dumped, Mapping):
                return [(k if isinstance(k, str) else None, v) for k, v in dumped.items()]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return [(f.name, getattr(value, f.name, None)) for f in dataclasses.fields(value)]
    parts = [(name, getattr(value, name, None)) for name in ("page_content", "content", "metadata") if hasattr(value, name)]
    if parts:
        return parts
    fields = getattr(value, "__dict__", None)
    if isinstance(fields, Mapping) and fields:
        return [(k if isinstance(k, str) else None, v) for k, v in fields.items()]
    return None


def _is_message_like(value: Any) -> bool:
    """A LangChain message or document. Other objects, even with a ``content`` field, are read whole."""
    return isinstance(value, (BaseMessage, Document))


# Labels a content part carries whatever it says: its kind, ids, tool name, status and media/format labels.
_PART_KEYS = ("type", "id", "name", "status", "call_id", "tool_use_id", "detail", "media_type", "mime_type",
              "source_type", "format")
# Keys of a part whose mapping value describes a media item (``image_url.detail``, ``source.media_type``).
_PART_HOLDERS = ("image_url", "input_audio", "source", "file")


def _part_leaves(part: Any, drop: tuple = _PART_KEYS) -> Any:
    """A content part without its labels: ``drop`` (``_PART_KEYS`` for a message's own parts) at the part's top
    level, ``_PART_KEYS`` at the top level of its media holders ``image_url``, ``input_audio``, ``source`` and
    ``file``, and ``type`` and ``id`` of the content blocks in the part's or a holder's own ``content`` (a list of
    blocks or a single block, each read as a part, recursively). Nothing else is dropped: any mapping reached
    through another key, or nested in a holder, is user data and keeps every key (``json.file.name``,
    ``meta.source.format``, ``json.content[].id``)."""
    if not isinstance(part, Mapping):
        return part
    out = {}
    for k, v in part.items():
        if k in drop:
            continue
        if k in _PART_HOLDERS and isinstance(v, Mapping):
            out[k] = {hk: _content_blocks(hv) if hk == "content" else hv for hk, hv in v.items() if hk not in _PART_KEYS}
        elif k == "content":
            out[k] = _content_blocks(v)
        else:
            out[k] = v
    return out


def _content_blocks(content: Any) -> Any:
    """The ``content`` of a part or holder: each nested content block (a list of them, or a single one) without its
    ``type`` and ``id``, read as a part; any other value stays."""
    if isinstance(content, (list, tuple)):
        return [_part_leaves(item, ("type", "id")) for item in content]
    if isinstance(content, Mapping):
        return _part_leaves(content, ("type", "id"))
    return content


def _message_parts(value: Any) -> list:
    """What an input message or document says: its ``content`` (a string, or every part of a content list but
    the parts' ``type`` and ``id``), ``page_content``, and the argument values of its tool calls. Never its type,
    id, name, example, metadata or other schema fields, which every message carries whatever its text is."""
    parts: list = []
    content = getattr(value, "content", None)
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, (list, tuple)):
        parts.extend(_part_leaves(item) for item in content)
    page_content = getattr(value, "page_content", None)
    if isinstance(page_content, str):
        parts.append(page_content)
    for field in ("tool_calls", "invalid_tool_calls", "tool_call_chunks"):
        calls = getattr(value, field, None)
        if isinstance(calls, (list, tuple)):
            for call in calls:
                args = call.get("args") if isinstance(call, Mapping) else getattr(call, "args", None)
                if isinstance(args, str):
                    # Streamed or malformed calls carry their arguments as (possibly partial) JSON text.
                    try:
                        parts.append(json.loads(args))
                    except ValueError:
                        parts.append(args)
                        parts.extend(re.findall(r'"((?:[^"\\]|\\.)*)(?:"|$)', args))
                elif args is not None:
                    parts.append(args)
    return parts


def _input_children(value: Any) -> Any:
    """The parts of an input value the echo comparison looks for: those of a LangChain message or document are its
    text-bearing fields only, anything else has all its parts (see ``_children``). None when not a container."""
    if _is_message_like(value):
        return [(None, part) for part in _message_parts(value)]
    fields = getattr(type(value), "model_fields", None)
    if isinstance(value, PydanticBaseModel) and isinstance(fields, Mapping):
        # Read the fields themselves, so messages and documents inside keep the narrowing (model_dump makes dicts).
        # Undeclared fields (``extra="allow"``) and computed fields are input too; a computed field that raises
        # makes the comparison undecidable (an echo).
        parts = [(n, getattr(value, n, None)) for n in fields]
        extra = getattr(value, "model_extra", None)
        if isinstance(extra, Mapping):
            parts.extend((k if isinstance(k, str) else None, v) for k, v in extra.items())
        computed = getattr(type(value), "model_computed_fields", None)
        if isinstance(computed, Mapping):
            parts.extend((n, getattr(value, n)) for n in computed)
        return parts
    return _children(value)


def _string_leaves(value: Any, found: list, nodes: list, depth: int = 0, children_of: Callable[[Any], Any] = _children) -> None:
    """Every string leaf of ``value`` (anything unreadable is a text leaf of its own). Every node visited counts
    toward the budget, not only the leaves; running out of budget raises _Undecidable."""
    nodes[0] += 1
    if depth > _MAX_ECHO_DEPTH or nodes[0] > _MAX_ECHO_NODES:
        raise _Undecidable
    if value is None or isinstance(value, (bool, int, float)):
        return
    if isinstance(value, str):
        found.append(value)
        return
    children = children_of(value)
    if children is None:
        found.append(str(value))
        return
    for _, child in children:
        _string_leaves(child, found, nodes, depth + 1, children_of)


def _same(value: Any, target: Any) -> bool:
    """Equal and of comparable types; a boolean only equals a boolean."""
    if isinstance(value, bool) or isinstance(target, bool):
        comparable = type(value) is type(target)
    else:
        comparable = type(value) is type(target) or isinstance(value, type(target)) or isinstance(target, type(value))
    return comparable and value == target


def _contains_value(value: Any, target: Any, nodes: list, depth: int = 0) -> bool:
    """True when ``value`` or any part of it (within the node and depth budget) equals ``target``."""
    nodes[0] += 1
    if depth > _MAX_ECHO_DEPTH or nodes[0] > _MAX_ECHO_NODES:
        raise _Undecidable
    if _same(value, target):
        return True
    children = _children(value)
    if children is None:
        return False
    return any(_contains_value(child, target, nodes, depth + 1) for _, child in children)


def _unwrap(value: Any) -> Any:
    """Strip the single-key ``{"input": x}`` / ``{"output": x}`` wrappers LangChain puts around a non-mapping
    value, and single-element tuples."""
    for _ in range(_MAX_ECHO_DEPTH):
        if isinstance(value, Mapping) and len(value) == 1 and next(iter(value)) in ("input", "output"):
            value = next(iter(value.values()))
        elif isinstance(value, tuple) and len(value) == 1:
            value = value[0]
        else:
            return value
    raise _Undecidable


def _echoes_input(inputs: Any, outputs: Any) -> bool:
    """True when the run's output repeats its input, judged by structure and by string content.

    1. Identity: the output, or any part of it, equals the whole unwrapped input (any type, scalars included).
    2. Pass-through / assign shape: the output is a mapping holding every top-level key of the input mapping
       with an equal value.
    3. String content: an input string of four characters or more (read from the text-bearing fields of input
       LangChain messages and documents, from every part of anything else) occurs in any string of the output
       (every field, messages and documents included) or in its JSON rendering, also in the JSON-escaped form.
    4. Anything that cannot be decided (too deep, too large, unreadable, any error) counts as an echo.

    The input's message type, id, name, metadata and other schema fields are not used as text to look for, a
    boolean is never matched by an equal number, and nothing is matched by its field name: a node's new message is not an echo of the earlier messages in its state because
    they share ``type: "ai"`` or ``finish_reason``.
    """
    if not inputs or not outputs:
        return False
    try:
        # 1. identity, of the whole output or of any part of it
        whole = _unwrap(inputs)
        if _same(_unwrap(outputs), whole):
            return True
        empty = whole is None or (isinstance(whole, (str, bytes, Mapping, list, tuple, set, frozenset)) and len(whole) == 0)
        if not empty and _contains_value(outputs, whole, [0]):
            return True
        # 2. pass-through / assign shape
        if isinstance(inputs, Mapping) and isinstance(outputs, Mapping) and inputs:
            if all(key in outputs and outputs[key] == value for key, value in inputs.items()):
                return True
        # 3. string content
        in_strings: list = []
        out_strings: list = []
        _string_leaves(inputs, in_strings, [0], children_of=_input_children)
        _string_leaves(outputs, out_strings, [0])
        text = "\x00".join(out_strings)
        rendered = _safe_json_dumps(outputs)
        for leaf in in_strings:
            if len(leaf) >= _MIN_ECHO_LENGTH and (leaf in text or leaf in rendered or safe_json_dumps(leaf)[1:-1] in rendered):
                return True
        return False
    except Exception:  # noqa: BLE001 - when the comparison cannot be made, the output is not recorded
        return True


def _langchain_run_type_to_span_kind(run_type: str) -> FiSpanKindValues:
    try:
        return FiSpanKindValues(run_type.upper())
    except ValueError:
        return FiSpanKindValues.UNKNOWN


def stop_on_exception(
    wrapped: Callable[..., Iterator[Tuple[str, Any]]],
) -> Callable[..., Iterator[Tuple[str, Any]]]:
    def wrapper(*args: Any, **kwargs: Any) -> Iterator[Tuple[str, Any]]:
        start_time = time.perf_counter()
        try:
            yield from wrapped(*args, **kwargs)
        except Exception:
            logger.exception("Failed to get attribute.")
        finally:
            if _AUDIT_TIMING:
                latency_ms = (time.perf_counter() - start_time) * 1000

    return wrapper


@stop_on_exception
def _flatten(
    key_values: Iterable[Tuple[str, Any]]
) -> Iterator[Tuple[str, AttributeValue]]:
    for key, value in key_values:
        if value is None:
            continue
        if isinstance(value, Mapping):
            for sub_key, sub_value in _flatten(value.items()):
                yield f"{key}.{sub_key}", sub_value
        elif isinstance(value, List) and any(
            isinstance(item, Mapping) for item in value
        ):
            for index, sub_mapping in enumerate(value):
                for sub_key, sub_value in _flatten(sub_mapping.items()):
                    yield f"{key}.{index}.{sub_key}", sub_value
        else:
            if isinstance(value, Enum):
                value = value.value
            yield key, value


@stop_on_exception
def _as_input(values: Iterable[str]) -> Iterator[Tuple[str, str]]:
    return zip((INPUT_VALUE, INPUT_MIME_TYPE), values)


def _as_span_input(input: List[str]) -> Iterator[Tuple[str, Any]]:
    yield INPUT_VALUE, json.dumps(input)


@stop_on_exception
def _as_output(values: Iterable[str]) -> Iterator[Tuple[str, str]]:
    return zip((OUTPUT_VALUE, OUTPUT_MIME_TYPE), values)


def _as_input_images(image_urls: List[str]) -> Iterator[Tuple[str, Any]]:
    if image_urls:
        yield INPUT_IMAGES, json.dumps(image_urls)


def _as_eval_input(values: Iterable[str]) -> Iterator[Tuple[str, str]]:
    yield INPUT_VALUE, json.dumps(values)


_MAX_JSON_DEPTH = 32

_MESSAGE_TYPE_TO_ROLE = {
    "human": "user",
    "HumanMessageChunk": "user",
    "ai": "assistant",
    "AIMessageChunk": "assistant",
    "system": "system",
    "SystemMessageChunk": "system",
    "tool": "tool",
    "ToolMessageChunk": "tool",
    "function": "function",
    "FunctionMessageChunk": "function",
}


def _serialize_base_message(
    msg: BaseMessage, depth: int, seen: Set[int]
) -> Dict[str, Any]:
    msg_type = getattr(msg, "type", None) or ""
    if msg_type in ("chat", "ChatMessageChunk"):
        role = getattr(msg, "role", None) or "chat"
    else:
        role = _MESSAGE_TYPE_TO_ROLE.get(
            msg_type, msg_type or type(msg).__name__.lower()
        )
    result: Dict[str, Any] = {
        "role": role,
        "content": _to_jsonable(getattr(msg, "content", ""), depth + 1, seen, True),
    }
    for field in (
        "name",
        "id",
        "tool_call_id",
        "status",
        "tool_calls",
        "invalid_tool_calls",
        "artifact",
        "usage_metadata",
        "additional_kwargs",
        "response_metadata",
    ):
        val = getattr(msg, field, None)
        if val is None:
            continue
        if isinstance(val, (dict, list)) and not val:
            continue
        result[field] = _to_jsonable(val, depth + 1, seen, True)
    return result


# Dataclasses of ``langgraph.types`` that a graph has as its input or output.
_LANGGRAPH_TYPES = frozenset({"Command", "GraphOutput", "Interrupt", "Overwrite"})
_VALUE_TYPES = (date, clock_time, timedelta, Decimal, Enum, PurePath, UUID)


def _text(obj: Any, inside: bool = False) -> str:
    """The text an object has for itself. ``inside`` a message or a model Python writes an object with ``repr()``."""
    try:
        return repr(obj) if inside else str(obj)
    except Exception:  # noqa: BLE001 - an object without a text must not cost the other values
        return f"<{type(obj).__name__}>"


_STANDARD_LIBRARY = frozenset({"builtins", "collections", "datetime", "decimal", "enum", "pathlib", "uuid"})
_PYDANTIC = frozenset({"pydantic", "pydantic_core", "sqlmodel"})
_LANGCHAIN = frozenset({"langchain", "langchain_core", "langchain_classic", "langgraph"})


def _package(module: Any) -> str:
    """The package of a module. ``langchain_tools`` is not LangChain, it can be a module of the application."""
    return str(module).partition(".")[0]


def _has_own_text(model: PydanticBaseModel) -> bool:
    """Whether the application's class says how the model is written.

    A tool, model or retriever of the application is one: LangChain writes it without the fields that have their
    default value.
    """
    if isinstance(model, Serializable) and _package(type(model).__module__) not in _PYDANTIC | _LANGCHAIN:
        return True
    for name in ("__str__", "__repr__", "__repr_str__", "__repr_args__"):
        owner = next((cls for cls in type(model).__mro__ if name in vars(cls)), None)
        if owner is not None and _package(owner.__module__) not in _PYDANTIC | _LANGCHAIN:
            return True
    return False


def _is_written_by_its_class(value: Any) -> bool:
    """Whether a text, a number or a container is of a class with its own text, such as the URL of a database."""
    owner = next((cls for cls in type(value).__mro__ if "__repr__" in vars(cls)), object)
    module = getattr(vars(owner).get("__repr__"), "__module__", None) or owner.__module__
    return _package(module) not in _STANDARD_LIBRARY | _PYDANTIC | _LANGCHAIN


def _hides_its_value(value: Any) -> bool:
    """Whether a text or number class writes itself without its value, such as ``CardNumber('***')``.

    Other classes with their own text, such as the numbers of numpy, stay the value.
    """
    if not _is_a(value, str, int, float, *_VALUE_TYPES) or not _is_written_by_its_class(value):
        return False
    base = next((kind for kind in (str, int, float) if _is_a(value, kind)), None)
    plain = base.__repr__(value).strip("'\"") if base else _text(value)
    return plain not in _text(value, True)


def _key_name(key: Any) -> str:
    """The name of a key that JSON cannot hold: one plain value as its text, any other key as its type.

    The values in a tuple or an object have no names, so nothing says whether they can be recorded.
    """
    kind = type(key)
    if _is_a(key, Enum) and type(key._name_) is str:
        return f"{kind.__name__}.{key._name_}"
    return _text(key) if _is_a(key, bytes, *_VALUE_TYPES) else f"<{kind.__name__}>"


def _unused(name: Any, entries: Dict[Any, Any], numbers: Dict[Any, int]) -> Any:
    """``name``, with a number when it is in ``entries``: two keys can have the same name, and both entries stay."""
    free = name
    while free in entries:
        numbers[name] = numbers.get(name, 1) + 1
        free = f"{name} {numbers[name]}"
    return free


def _to_jsonable(
    obj: Any, _depth: int = 0, _seen: Optional[Set[int]] = None, _inside: bool = False
) -> Any:
    """Convert dicts, lists, messages, documents, pydantic models and LangGraph's own types into clean JSON values.

    An object of the application is recorded with its text.
    """
    if _inside and (_hides_its_value(obj) or _is_a(obj, dict, list, tuple) and _is_written_by_its_class(obj)):
        return _text(obj, True)
    if obj is None or _is_a(obj, int, str):
        return obj
    if _is_a(obj, bytes, bytearray, memoryview):
        return f"<bytes len={len(obj)}>"
    if _is_a(obj, float):
        return obj if math.isfinite(obj) else None
    if _is_a(obj, *_VALUE_TYPES):
        return _text(obj)
    if _depth >= _MAX_JSON_DEPTH:
        return _text(obj, _inside)
    if _seen is None:
        _seen = set()
    obj_id = id(obj)
    if obj_id in _seen:
        return "<circular>"
    _seen.add(obj_id)
    try:
        if _is_a(obj, BaseMessage):
            return _serialize_base_message(obj, _depth, _seen)
        if _is_a(obj, Document):
            doc: Dict[str, Any] = {
                "page_content": getattr(obj, "page_content", ""),
                "metadata": _to_jsonable(getattr(obj, "metadata", {}), _depth + 1, _seen, True),
            }
            if (doc_id := getattr(obj, "id", None)) is not None:
                doc["id"] = _to_jsonable(doc_id, _depth + 1, _seen, True)
            return doc
        if _is_a(obj, dict):
            entries: Dict[Any, Any] = {}
            numbers: Dict[Any, int] = {}
            for k, v in list(obj.items()):
                if _inside and _hides_its_value(k):
                    key = _text(k, True)
                else:
                    is_json = k is None or _is_a(k, str, int, float)
                    key = _unused(k if is_json else _key_name(k), entries, numbers)
                entries[key] = _to_jsonable(v, _depth + 1, _seen, _inside)
            return entries
        if _is_a(obj, list, tuple):
            return [_to_jsonable(item, _depth + 1, _seen, _inside) for item in obj]
        if type(obj).__module__ == "langgraph.types" and type(obj).__name__ in _LANGGRAPH_TYPES:
            return {
                f.name: _to_jsonable(getattr(obj, f.name, None), _depth + 1, _seen, True)
                for f in dataclasses.fields(obj)
            }
        if _is_a(obj, PydanticBaseModel) and not _has_own_text(obj):
            out: Dict[str, Any] = {}
            for field_name, field_info in type(obj).model_fields.items():
                if (
                    getattr(field_info, "exclude", None) is True
                    or getattr(field_info, "repr", None) is False
                ):
                    continue
                out[field_name] = _to_jsonable(_stored(obj, field_name), _depth + 1, _seen, True)
            extra = getattr(obj, "model_extra", None)
            if isinstance(extra, Mapping):
                for ek, ev in extra.items():
                    out[str(ek)] = _to_jsonable(ev, _depth + 1, _seen, True)
            computed = getattr(type(obj), "model_computed_fields", None)
            if isinstance(computed, Mapping):
                for ck, cinfo in computed.items():
                    if getattr(cinfo, "repr", None) is False:
                        continue
                    try:
                        out[ck] = _to_jsonable(getattr(obj, ck), _depth + 1, _seen, True)
                    except Exception:
                        pass
            return out
        # The types of pydantic fields, such as a URL or a secret, write their value with str().
        return _text(obj, _inside and _package(type(obj).__module__) not in _PYDANTIC)
    except Exception:  # noqa: BLE001 - for example a dict that another thread changes
        return f"<{type(obj).__name__}>"
    finally:
        _seen.discard(obj_id)


def _safe_json_dumps(obj: Any) -> str:
    return safe_json_dumps(_to_jsonable(obj))


def _as_raw_input_output(
    run: Run, outputs: Optional[Mapping[str, Any]]
) -> Iterator[Tuple[str, Any]]:
    if raw_input := run.inputs:
        yield INPUT_VALUE, safe_json_dumps(_replace_image_blocks(_to_jsonable(raw_input)))
    if raw_output := outputs:
        yield OUTPUT_VALUE, _safe_json_dumps(raw_output)


def _as_query(values: Iterable[str]) -> Iterator[Tuple[str, str]]:
    if values:
        yield INPUT_VALUE, _safe_json_dumps(values)


def _convert_io(obj: Optional[Mapping[str, Any]]) -> Iterator[str]:
    if not obj:
        return
    assert isinstance(obj, dict), f"expected dict, found {type(obj)}"
    if len(obj) == 1 and _is_a(value := next(iter(obj.values())), str):
        yield value
    else:
        obj = dict(_replace_nan(obj))
        yield _safe_json_dumps(obj)
        yield FiMimeTypeValues.JSON.value


def _replace_nan(obj: Mapping[str, Any]) -> Iterator[Tuple[str, Any]]:
    for k, v in list(obj.items()):
        if _is_a(v, float) and not math.isfinite(v):
            yield k, None
        else:
            yield k, v


@stop_on_exception
def _prompts(inputs: Optional[Mapping[str, Any]]) -> Iterator[Tuple[str, List[str]]]:
    """Yields prompts if present."""
    if not inputs:
        return
    assert hasattr(inputs, "get"), f"expected Mapping, found {type(inputs)}"
    if prompts := inputs.get("prompts"):
        yield GEN_AI_PROMPTS, prompts


@stop_on_exception
def _input_messages(
    inputs: Optional[Mapping[str, Any]],
) -> Iterator[Tuple[str, List[Dict[str, Any]]]]:
    """Yields chat messages if present."""
    if not inputs:
        return
    assert hasattr(inputs, "get"), f"expected Mapping, found {type(inputs)}"
    # There may be more than one set of messages. We'll use just the first set.
    if not (multiple_messages := inputs.get("messages")):
        return
    assert isinstance(
        multiple_messages, Iterable
    ), f"expected Iterable, found {type(multiple_messages)}"
    # This will only get the first set of messages.
    if not (first_messages := next(iter(multiple_messages), None)):
        return
    parsed_messages = []
    if isinstance(first_messages, list):
        for message_data in first_messages:
            if isinstance(message_data, BaseMessage):
                parsed_messages.append(
                    dict(_parse_message_data(message_data.to_json()))
                )
            elif hasattr(message_data, "get"):
                parsed_messages.append(dict(_parse_message_data(message_data)))
            else:
                raise ValueError(
                    f"failed to parse message of type {type(message_data)}"
                )
    elif isinstance(first_messages, BaseMessage):
        parsed_messages.append(dict(_parse_message_data(first_messages.to_json())))
    elif hasattr(first_messages, "get"):
        parsed_messages.append(dict(_parse_message_data(first_messages)))
    else:
        raise ValueError(f"failed to parse messages of type {type(first_messages)}")
    if parsed_messages:
        yield GEN_AI_INPUT_MESSAGES, parsed_messages


@stop_on_exception
def _output_messages(
    outputs: Optional[Mapping[str, Any]],
) -> Iterator[Tuple[str, List[Dict[str, Any]]]]:
    """Yields chat messages if present."""
    if not outputs:
        return
    assert hasattr(outputs, "get"), f"expected Mapping, found {type(outputs)}"
    # There may be more than one set of generations. We'll use just the first set.
    if not (multiple_generations := outputs.get("generations")):
        return
    assert isinstance(
        multiple_generations, Iterable
    ), f"expected Iterable, found {type(multiple_generations)}"
    # This will only get the first set of generations.
    if not (first_generations := next(iter(multiple_generations), None)):
        return
    assert isinstance(
        first_generations, Iterable
    ), f"expected Iterable, found {type(first_generations)}"
    parsed_messages = []
    for generation in first_generations:
        assert hasattr(generation, "get"), f"expected Mapping, found {type(generation)}"
        if message_data := generation.get("message"):
            if isinstance(message_data, BaseMessage):
                parsed_messages.append(
                    dict(_parse_message_data(message_data.to_json()))
                )
            elif hasattr(message_data, "get"):
                parsed_messages.append(dict(_parse_message_data(message_data)))
            else:
                raise ValueError(f"fail to parse message of type {type(message_data)}")
    if parsed_messages:
        yield GEN_AI_OUTPUT_MESSAGES, parsed_messages


@stop_on_exception
def _parse_message_data(
    message_data: Optional[Mapping[str, Any]]
) -> Iterator[Tuple[str, Any]]:
    """Parses message data to grab message role, content, etc."""
    if not message_data:
        return
    assert hasattr(message_data, "get"), f"expected Mapping, found {type(message_data)}"
    id_ = message_data.get("id")
    assert isinstance(id_, List), f"expected list, found {type(id_)}"
    message_class_name = id_[-1]
    if message_class_name.startswith("HumanMessage"):
        role = "user"
    elif message_class_name.startswith("AIMessage"):
        role = "assistant"
    elif message_class_name.startswith("SystemMessage"):
        role = "system"
    elif message_class_name.startswith("FunctionMessage"):
        role = "function"
    elif message_class_name.startswith("ToolMessage"):
        role = "tool"
    elif message_class_name.startswith("ChatMessage"):
        role = message_data["kwargs"]["role"]
    else:
        raise ValueError(f"Cannot parse message of type: {message_class_name}")
    yield MESSAGE_ROLE, role
    if kwargs := message_data.get("kwargs"):
        assert hasattr(kwargs, "get"), f"expected Mapping, found {type(kwargs)}"
        if content := kwargs.get("content"):
            if isinstance(content, str):
                yield MESSAGE_CONTENT, content
            elif isinstance(content, list):
                for i, obj in enumerate(content):
                    assert hasattr(obj, "get"), f"expected Mapping, found {type(obj)}"
                    for k, v in _get_attributes_from_message_content(obj):
                        yield f"{MESSAGE_CONTENTS}.{i}.{k}", v
        additional_kwargs = kwargs.get("additional_kwargs") or {}
        assert hasattr(
            additional_kwargs, "get"
        ), f"expected Mapping, found {type(additional_kwargs)}"
        # LangChain's normalized calls are authoritative; providers may also
        # include a redundant legacy representation in additional_kwargs.
        if tool_calls := kwargs.get("tool_calls") or additional_kwargs.get("tool_calls"):
            assert isinstance(
                tool_calls, Iterable
            ), f"expected Iterable, found {type(tool_calls)}"
            message_tool_calls = []
            for tool_call in tool_calls:
                if message_tool_call := dict(_get_tool_call(tool_call)):
                    message_tool_calls.append(message_tool_call)
            if message_tool_calls:
                yield MESSAGE_TOOL_CALLS, message_tool_calls
        if additional_kwargs:
            if function_call := additional_kwargs.get("function_call"):
                assert hasattr(
                    function_call, "get"
                ), f"expected Mapping, found {type(function_call)}"
                if name := function_call.get("name"):
                    assert isinstance(name, str), f"expected str, found {type(name)}"
                    yield MESSAGE_FUNCTION_CALL_NAME, name
                if arguments := function_call.get("arguments"):
                    assert isinstance(
                        arguments, str
                    ), f"expected str, found {type(arguments)}"
                    yield MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON, arguments
            # Add handling for tool_outputs
            if tool_outputs := additional_kwargs.get("tool_outputs"):
                assert isinstance(
                    tool_outputs, Iterable
                ), f"expected Iterable, found {type(tool_outputs)}"
                yield "tool_outputs", safe_json_dumps(tool_outputs)

            if audio := additional_kwargs.get("audio"):
                yield MessageContentAttributes.MESSAGE_CONTENT_TYPE, "audio"
                if audio_data := audio.get("data"):
                    yield MessageContentAttributes.MESSAGE_CONTENT_AUDIO, audio_data
                if transcript := audio.get("transcript"):
                    yield MessageContentAttributes.MESSAGE_AUDIO_TRANSCRIPT, transcript


@stop_on_exception
def _get_tool_call(tool_call: Optional[Mapping[str, Any]]) -> Iterator[Tuple[str, Any]]:
    if not tool_call:
        return
    assert hasattr(tool_call, "get"), f"expected Mapping, found {type(tool_call)}"
    if "args" in tool_call:
        arguments = tool_call["args"]
        assert isinstance(arguments, Mapping), f"expected Mapping, found {type(arguments)}"
        function = {
            "name": tool_call.get("name"),
            "arguments": safe_json_dumps(arguments),
        }
    else:
        function = tool_call.get("function")
    if function:
        assert hasattr(function, "get"), f"expected Mapping, found {type(function)}"
        if name := function.get("name"):
            assert isinstance(name, str), f"expected str, found {type(name)}"
            yield TOOL_CALL_FUNCTION_NAME, name
        if arguments := function.get("arguments"):
            assert isinstance(arguments, str), f"expected str, found {type(arguments)}"
            yield TOOL_CALL_FUNCTION_ARGUMENTS_JSON, arguments
    if id_ := tool_call.get("id"):
        assert isinstance(id_, str), f"expected str, found {type(id_)}"
        yield TOOL_CALL_ID, id_


@stop_on_exception
def _prompt_template(run: Run) -> Iterator[Tuple[str, AttributeValue]]:
    yield from _parse_prompt_template(run.inputs, run.serialized)


@stop_on_exception
def _parse_prompt_template(
    inputs: Mapping[str, str],
    serialized: Optional[Mapping[str, Any]],
) -> Iterator[Tuple[str, AttributeValue]]:
    if (
        not serialized
        or not isinstance(serialized, Mapping)
        or not (kwargs := serialized.get("kwargs"))
        or not isinstance(kwargs, Mapping)
    ):
        return
    if _get_cls_name(prompt := kwargs.get("prompt")).endswith("PromptTemplate"):
        yield from _parse_prompt_template(inputs, prompt)
    elif _get_cls_name(serialized).endswith("ChatPromptTemplate"):
        messages = kwargs.get("messages")
        assert isinstance(messages, Sequence), f"expected list, found {type(messages)}"
        # FIXME: Multiple templates are possible (and the templated messages can also be
        # interleaved with user massages), but we only have room for one template.
        message = messages[0]
        assert isinstance(message, Mapping), f"expected dict, found {type(message)}"
        if partial_variables := kwargs.get("partial_variables"):
            assert isinstance(
                partial_variables, Mapping
            ), f"expected dict, found {type(partial_variables)}"
            inputs = {**partial_variables, **inputs}
        yield from _parse_prompt_template(inputs, message)
    elif _get_cls_name(serialized).endswith("PromptTemplate") and isinstance(
        (template := kwargs.get("template")), str
    ):
        yield GEN_AI_PROMPT_TEMPLATE_NAME, template
        if input_variables := kwargs.get("input_variables"):
            assert isinstance(
                input_variables, list
            ), f"expected list, found {type(input_variables)}"
            template_variables = {}
            for variable in input_variables:
                if (value := inputs.get(variable)) is not None:
                    template_variables[variable] = value
            if template_variables:
                yield GEN_AI_PROMPT_TEMPLATE_VARIABLES, _safe_json_dumps(template_variables)


@stop_on_exception
def _invocation_parameters(run: Run) -> Iterator[Tuple[str, str]]:
    """Yields invocation parameters if present."""
    if run.run_type.lower() != "llm":
        return
    if not (extra := run.extra):
        return
    assert hasattr(extra, "get"), f"expected Mapping, found {type(extra)}"
    if invocation_parameters := extra.get("invocation_params"):
        assert isinstance(
            invocation_parameters, Mapping
        ), f"expected Mapping, found {type(invocation_parameters)}"
        yield GEN_AI_REQUEST_PARAMETERS, _safe_json_dumps(invocation_parameters)


@stop_on_exception
def _model_name(extra: Optional[Mapping[str, Any]]) -> Iterator[Tuple[str, str]]:
    """Yields model name if present."""
    if not extra:
        return
    assert hasattr(extra, "get"), f"expected Mapping, found {type(extra)}"
    if not (invocation_params := extra.get("invocation_params")):
        return
    for key in ["model_name", "model"]:
        if name := invocation_params.get(key):
            yield GEN_AI_REQUEST_MODEL, name
            return


@stop_on_exception
def _token_counts(outputs: Optional[Mapping[str, Any]]) -> Iterator[Tuple[str, int]]:
    """Yields token count information if present.

    The message's ``usage_metadata`` (LangChain's normalized usage) comes
    first. The provider's raw ``llm_output`` usage is the fallback: Anthropic's
    raw ``input_tokens`` leaves out cached prompt tokens, which
    ``usage_metadata`` counts, so a cached prompt was reported as a few tokens.
    """
    if not (
        token_usage := (
            _parse_token_usage_for_streaming_outputs(outputs)
            or _parse_token_usage_for_non_streaming_outputs(outputs)
        )
    ):
        return
    for attribute_name, keys in [
        (
            GEN_AI_USAGE_INPUT_TOKENS,
            (
                "prompt_tokens",
                "input_tokens",  # Anthropic-specific key
            ),
        ),
        (
            GEN_AI_USAGE_OUTPUT_TOKENS,
            (
                "completion_tokens",
                "output_tokens",  # Anthropic-specific key
            ),
        ),
        (GEN_AI_USAGE_TOTAL_TOKENS, ("total_tokens",)),
    ]:
        if (token_count := _get_first_value(token_usage, keys)) is not None:
            yield attribute_name, token_count


def _parse_token_usage_for_non_streaming_outputs(
    outputs: Optional[Mapping[str, Any]],
) -> Any:
    """
    Parses output to get token usage information for non-streaming LLMs, i.e.,
    when `stream_usage` is set to false.
    """
    if (
        outputs
        and hasattr(outputs, "get")
        and (llm_output := outputs.get("llm_output"))
        and hasattr(llm_output, "get")
        and (
            token_usage := _get_first_value(
                llm_output,
                (
                    "token_usage",
                    "usage",  # Anthropic-specific key
                ),
            )
        )
    ):
        return token_usage
    return None


def _parse_token_usage_for_streaming_outputs(
    outputs: Optional[Mapping[str, Any]],
) -> Any:
    """
    Parses output to get token usage information for streaming LLMs, i.e., when
    `stream_usage` is set to true.
    """
    if (
        outputs
        and hasattr(outputs, "get")
        and (generations := outputs.get("generations"))
        and hasattr(generations, "__getitem__")
        and generations[0]
        and hasattr(generations[0], "__getitem__")
        and (generation := generations[0][0])
        and hasattr(generation, "get")
        and (message := generation.get("message"))
        and hasattr(message, "get")
        and (kwargs := message.get("kwargs"))
        and hasattr(kwargs, "get")
        and (token_usage := kwargs.get("usage_metadata"))
    ):
        return token_usage
    return None


@stop_on_exception
def _function_calls(outputs: Optional[Mapping[str, Any]]) -> Iterator[Tuple[str, str]]:
    """Yields function call information if present."""
    if not outputs:
        return
    assert hasattr(outputs, "get"), f"expected Mapping, found {type(outputs)}"
    try:
        function_call_data = deepcopy(
            outputs["generations"][0][0]["message"]["kwargs"]["additional_kwargs"][
                "function_call"
            ]
        )
        function_call_data["arguments"] = json.loads(function_call_data["arguments"])
        yield GEN_AI_TOOL_CALL, safe_json_dumps(function_call_data)
    except Exception:
        pass


@stop_on_exception
def _tools(run: Run) -> Iterator[Tuple[str, str]]:
    """Yields tool attributes if present."""
    if run.run_type.lower() != "tool":
        return
    if not (serialized := run.serialized):
        return
    assert hasattr(serialized, "get"), f"expected Mapping, found {type(serialized)}"
    if name := serialized.get("name"):
        yield GEN_AI_TOOL_NAME, name
    if description := serialized.get("description"):
        yield GEN_AI_TOOL_DESCRIPTION, description


@stop_on_exception
def _retrieval_documents(run: Run) -> Iterator[Tuple[str, List[Mapping[str, Any]]]]:
    if run.run_type.lower() != "retriever":
        return
    if not (outputs := run.outputs):
        return
    assert hasattr(outputs, "get"), f"expected Mapping, found {type(outputs)}"
    documents = outputs.get("documents")
    assert isinstance(
        documents, Iterable
    ), f"expected Iterable, found {type(documents)}"
    yield RETRIEVAL_DOCUMENTS, [dict(_as_document(document)) for document in documents]


@stop_on_exception
def _metadata(run: Run, captured_context: Mapping[str, Any]) -> Iterator[Tuple[str, str]]:
    """
    Takes the LangChain chain metadata and adds it to the trace

    The ``metadata`` attribute also keeps what ``using_metadata(...)`` or
    ``using_attributes(metadata=...)`` set; the run's own value wins for a key in both.
    """
    if not run.extra or not (metadata := run.extra.get("metadata")):
        return
    assert isinstance(metadata, Mapping), f"expected Mapping, found {type(metadata)}"

    # Add all metadata fields as individual span attributes
    for key, value in metadata.items():
        if value is not None:
            # Convert value to string for span attributes
            str_value = _text(value)

            # Map specific keys to standard attribute names
            if key == "user_id":
                yield "user.id", str_value
            elif key == "session_id":
                yield "session.id", str_value
            elif key == "langgraph_node":
                # Canonical graph-node enrichment, derived from LangGraph's own
                # callback metadata — no node-function wrapping required. Emit the
                # node-identity attributes only on the node's OWN chain run (its run
                # is named after the node), not on nested LLM/tool child runs which
                # inherit this metadata — otherwise consumers that count node-id
                # spans would over-count. Children still keep the raw `langgraph_node`
                # attribute below. The node's parent is captured by the span
                # hierarchy (parent_run_id).
                if run.name == str_value:
                    yield GRAPH_NODE_NAME, str_value
                    yield GRAPH_NODE_ID, str_value
                yield f"{key}", str_value
            else:
                # Add other metadata with metadata prefix to avoid conflicts
                yield f"{key}", str_value

    # Handle legacy session ID keys for backward compatibility
    if legacy_session_id := (
        metadata.get(LANGCHAIN_SESSION_ID)
        or metadata.get(LANGCHAIN_CONVERSATION_ID)
        or metadata.get(LANGCHAIN_THREAD_ID)
    ):
        yield GEN_AI_CONVERSATION_ID, legacy_session_id

    # Also include the full metadata as JSON for completeness
    try:
        context_metadata = json.loads(captured_context.get(METADATA) or "{}")
    except (TypeError, ValueError):
        context_metadata = None
    if not isinstance(context_metadata, dict):
        # Not a JSON object: nothing to merge, the run's own metadata is kept.
        context_metadata = {}
    yield METADATA, _safe_json_dumps({**context_metadata, **metadata})


@stop_on_exception
def _session_id_from_thread_id(
    run: Run, captured_context: Mapping[str, Any]
) -> Iterator[Tuple[str, str]]:
    """Fall back to LangGraph's ``thread_id`` for ``session.id``.

    LangGraph copies ``configurable.thread_id`` into run metadata, so every node,
    LLM and tool run of a thread carries it. It is used only when nothing more
    specific set the session: ``using_session(...)`` (already on the span from
    ``captured_context``) and ``metadata["session_id"]`` (emitted by ``_metadata``)
    both win. A blank ``thread_id`` sets nothing. The choice is made per run, so a
    session set for only part of a graph run covers only the runs inside it.
    """
    if SESSION_ID in captured_context:
        return
    if not run.extra or not isinstance(metadata := run.extra.get("metadata"), Mapping):
        return
    if metadata.get(LANGCHAIN_SESSION_ID) is not None:
        return
    thread_id = metadata.get(LANGCHAIN_THREAD_ID)
    if thread_id is None or (isinstance(thread_id, str) and not thread_id.strip()):
        return
    yield SESSION_ID, str(thread_id)


@stop_on_exception
def _as_document(document: Any) -> Iterator[Tuple[str, Any]]:
    if page_content := getattr(document, "page_content", None):
        assert isinstance(
            page_content, str
        ), f"expected str, found {type(page_content)}"
        yield DOCUMENT_CONTENT, page_content
    if metadata := getattr(document, "metadata", None):
        assert isinstance(
            metadata, Mapping
        ), f"expected Mapping, found {type(metadata)}"
        yield DOCUMENT_METADATA, _safe_json_dumps(metadata)


def _as_utc_nano(dt: datetime) -> int:
    return int(dt.astimezone(timezone.utc).timestamp() * 1_000_000_000)


def _get_cls_name(serialized: Optional[Mapping[str, Any]]) -> str:
    """
    For a `Serializable` object, its class name, i.e. `cls.__name__`, is the last element of
    its `lc_id`. See https://github.com/langchain-ai/langchain/blob/9e4a0e76f6aa9796ad7baa7f623ba98274676c6f/libs/core/langchain_core/load/serializable.py#L159

    For example, for the class `langchain.llms.openai.OpenAI`, the id is
    ["langchain", "llms", "openai", "OpenAI"], and `cls.__name__` is "OpenAI".
    """  # noqa E501
    if serialized is None or not hasattr(serialized, "get"):
        return ""
    if (
        (id_ := serialized.get("id"))
        and isinstance(id_, list)
        and isinstance(id_[-1], str)
    ):
        return id_[-1]
    return ""


KeyType = TypeVar("KeyType")
ValueType = TypeVar("ValueType")


def _get_first_value(
    mapping: Mapping[KeyType, ValueType], keys: Iterable[KeyType]
) -> Optional[ValueType]:
    """
    Returns the first non-null value corresponding to an input key, or None if
    no non-null value is found.
    """
    if not hasattr(mapping, "get"):
        return None
    return next(
        (value for key in keys if (value := mapping.get(key)) is not None),
        None,
    )


def _get_attributes_from_message_content(
    content: Mapping[str, Any],
) -> Iterator[Tuple[str, AttributeValue]]:
    content = dict(content)
    type_ = content.pop("type")
    if type_ == "text":
        yield f"{MESSAGE_CONTENT_TYPE}", "text"
        if text := content.pop("text"):
            yield f"{MESSAGE_CONTENT_TEXT}", text
    elif type_ == "image_url":
        yield f"{MESSAGE_CONTENT_TYPE}", "image"
        if image := content.pop("image_url"):
            for key, value in _get_attributes_from_image(image):
                yield f"{MESSAGE_CONTENT_IMAGE}.{key}", value
    elif type_ == "input_image":
        yield f"{MESSAGE_CONTENT_TYPE}", "image"
        if image_url := content.pop("image_url", None):
            # Handle direct URL string for input_image type
            yield f"{MESSAGE_CONTENT_IMAGE}", image_url
    elif type_ == "input_audio":
        if audio := content.pop("input_audio"):
            yield f"{MESSAGE_CONTENT_TYPE}", "audio"
            yield f"{MESSAGE_CONTENT_AUDIO}", audio.get("data", "")


def _get_image_url(image: Any) -> Optional[str]:
    url = image.get("url") if isinstance(image, Mapping) else image
    if not isinstance(url, str) or not url:
        return None
    return REDACTED_VALUE if url.lower().startswith("data:") else url


def _get_attributes_from_image(
    image: Any,
) -> Iterator[Tuple[str, AttributeValue]]:
    if url := _get_image_url(image):
        yield f"{IMAGE_URL}", url


def _replace_image_blocks(value: Any) -> Any:
    """Keep the conversation intact while replacing images with safe placeholders."""
    if isinstance(value, dict):
        if value.get("type") == "image_url":
            if url := _get_image_url(value.get("image_url")):
                return {"type": "text", "text": f"[Image: {url}]"}
        return {key: _replace_image_blocks(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_image_blocks(item) for item in value]
    return value


def _filter_images(messages: Any) -> Tuple[Any, List[str], str, str]:
    filtered_data = []
    images = []
    eval_input = []
    query = ""

    if not messages or not isinstance(messages, list):
        return messages, [], "", ""

    for message_group in messages:
        if not isinstance(message_group, list):
            continue

        for message in message_group:
            if isinstance(message, dict):
                kwargs = message.get("kwargs", {})
                if not isinstance(kwargs, dict):
                    continue

                content = kwargs.get("content")
                if isinstance(content, str):
                    filtered_data.append({"type": "text", "text": content})
                    eval_input.append(content)
                elif isinstance(content, list):
                    for obj in content:
                        if not isinstance(obj, dict):
                            continue

                        if obj.get("type") == "text":
                            filtered_data.append(obj)
                            text = obj.get("text")
                            if text:
                                eval_input.append(str(text))
                        elif obj.get("type") == "image_url":
                            image_url = _get_image_url(obj.get("image_url"))
                            if image_url:
                                images.append(image_url)
                                filtered_data.append(
                                    {"type": "text", "text": f"[Image: {image_url}]"}
                                )

    if eval_input and len(eval_input) > 0:
        query = eval_input[0]
    eval_input = " | ".join(map(str, eval_input))
    return filtered_data, images, eval_input, query


LANGCHAIN_SESSION_ID = "session_id"
LANGCHAIN_CONVERSATION_ID = "conversation_id"
LANGCHAIN_THREAD_ID = "thread_id"

DOCUMENT_CONTENT = DocumentAttributes.DOCUMENT_CONTENT
DOCUMENT_ID = DocumentAttributes.DOCUMENT_ID
DOCUMENT_METADATA = DocumentAttributes.DOCUMENT_METADATA
DOCUMENT_SCORE = DocumentAttributes.DOCUMENT_SCORE
EMBEDDING_EMBEDDINGS = SpanAttributes.EMBEDDING_EMBEDDINGS
EMBEDDING_MODEL_NAME = SpanAttributes.EMBEDDING_MODEL_NAME
EMBEDDING_TEXT = EmbeddingAttributes.EMBEDDING_TEXT
EMBEDDING_VECTOR = EmbeddingAttributes.EMBEDDING_VECTOR
IMAGE_URL = ImageAttributes.IMAGE_URL
INPUT_MIME_TYPE = SpanAttributes.INPUT_MIME_TYPE
INPUT_VALUE = SpanAttributes.INPUT_VALUE
INPUT_IMAGES = SpanAttributes.INPUT_IMAGES
OUTPUT_VALUE = SpanAttributes.OUTPUT_VALUE
GEN_AI_TOOL_CALL = SpanAttributes.GEN_AI_TOOL_CALL
GEN_AI_INPUT_MESSAGES = SpanAttributes.GEN_AI_INPUT_MESSAGES
GEN_AI_REQUEST_PARAMETERS = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
GEN_AI_REQUEST_MODEL = SpanAttributes.GEN_AI_REQUEST_MODEL
GEN_AI_OUTPUT_MESSAGES = SpanAttributes.GEN_AI_OUTPUT_MESSAGES
GEN_AI_PROMPTS = SpanAttributes.GEN_AI_PROMPTS
GEN_AI_PROMPT_TEMPLATE_NAME = SpanAttributes.GEN_AI_PROMPT_TEMPLATE_NAME
GEN_AI_PROMPT_TEMPLATE_VARIABLES = SpanAttributes.GEN_AI_PROMPT_TEMPLATE_VARIABLES
GEN_AI_USAGE_OUTPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_OUTPUT_TOKENS
GEN_AI_USAGE_INPUT_TOKENS = SpanAttributes.GEN_AI_USAGE_INPUT_TOKENS
GEN_AI_USAGE_TOTAL_TOKENS = SpanAttributes.GEN_AI_USAGE_TOTAL_TOKENS
MESSAGE_CONTENT = MessageAttributes.MESSAGE_CONTENT
MESSAGE_CONTENTS = MessageAttributes.MESSAGE_CONTENTS
MESSAGE_CONTENT_IMAGE = MessageContentAttributes.MESSAGE_CONTENT_IMAGE
MESSAGE_CONTENT_AUDIO = MessageContentAttributes.MESSAGE_CONTENT_AUDIO
MESSAGE_CONTENT_TEXT = MessageContentAttributes.MESSAGE_CONTENT_TEXT
MESSAGE_CONTENT_TYPE = MessageContentAttributes.MESSAGE_CONTENT_TYPE
MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON = (
    MessageAttributes.MESSAGE_FUNCTION_CALL_ARGUMENTS_JSON
)
MESSAGE_FUNCTION_CALL_NAME = MessageAttributes.MESSAGE_FUNCTION_CALL_NAME
MESSAGE_NAME = MessageAttributes.MESSAGE_NAME
MESSAGE_ROLE = MessageAttributes.MESSAGE_ROLE
MESSAGE_TOOL_CALLS = MessageAttributes.MESSAGE_TOOL_CALLS
METADATA = SpanAttributes.METADATA
GEN_AI_SPAN_KIND = SpanAttributes.GEN_AI_SPAN_KIND
GRAPH_NODE_ID = SpanAttributes.GEN_AI_AGENT_GRAPH_NODE_ID
GRAPH_NODE_NAME = SpanAttributes.GEN_AI_AGENT_GRAPH_NODE_NAME
OUTPUT_MIME_TYPE = SpanAttributes.OUTPUT_MIME_TYPE
RERANKER_INPUT_DOCUMENTS = RerankerAttributes.RERANKER_INPUT_DOCUMENTS
RERANKER_MODEL_NAME = RerankerAttributes.RERANKER_MODEL_NAME
RERANKER_OUTPUT_DOCUMENTS = RerankerAttributes.RERANKER_OUTPUT_DOCUMENTS
RERANKER_QUERY = RerankerAttributes.RERANKER_QUERY
RERANKER_TOP_K = RerankerAttributes.RERANKER_TOP_K
RETRIEVAL_DOCUMENTS = SpanAttributes.RETRIEVAL_DOCUMENTS
GEN_AI_CONVERSATION_ID = SpanAttributes.GEN_AI_CONVERSATION_ID
SESSION_ID = SpanAttributes.SESSION_ID
TOOL_CALL_FUNCTION_ARGUMENTS_JSON = ToolCallAttributes.TOOL_CALL_FUNCTION_ARGUMENTS_JSON
TOOL_CALL_FUNCTION_NAME = ToolCallAttributes.TOOL_CALL_FUNCTION_NAME
TOOL_CALL_ID = ToolCallAttributes.TOOL_CALL_ID
GEN_AI_TOOL_DESCRIPTION = SpanAttributes.GEN_AI_TOOL_DESCRIPTION
GEN_AI_TOOL_NAME = SpanAttributes.GEN_AI_TOOL_NAME
TOOL_PARAMETERS = SpanAttributes.TOOL_PARAMETERS
