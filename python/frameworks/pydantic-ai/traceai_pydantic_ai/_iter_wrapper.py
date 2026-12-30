"""Agent span for ``Agent.iter()``, the node-by-node form of a run."""

import functools
import logging
import time
from contextlib import asynccontextmanager

from opentelemetry.trace import SpanKind, Status, StatusCode

from ._agent_wrapper import (
    _active_operation,
    _is_owned_iter,
    _OperationUsage,
    _record_output,
    _record_usage,
    _run_attributes,
)
from ._attributes import PydanticAIAttributes, PydanticAISpanKind

logger = logging.getLogger(__name__)

AGENT_ITER_SPAN_NAME = "pydantic_ai.agent.iter"


def _start_attributes(agent, args, kwargs):
    try:
        return _run_attributes(agent, args, kwargs, "iter")
    except Exception as error:  # noqa: BLE001 - recording must not fail the run
        logger.debug("Agent.iter() attributes were not recorded: %s", type(error).__name__)
        return {
            PydanticAIAttributes.GEN_AI_SPAN_KIND: "AGENT",
            PydanticAIAttributes.SPAN_KIND: PydanticAISpanKind.AGENT_RUN.value,
        }


def _record_result(span, operation, result):
    for record in (
        lambda: _record_usage(span, operation.extract(result)),
        lambda: _record_output(span, result),
    ):
        try:
            record()
        except Exception as error:  # noqa: BLE001 - recording must not fail the run
            logger.debug("Agent.iter() result was not recorded: %s", type(error).__name__)


def wrap_agent_iter(original, tracer, capture_legacy_usage=False):
    @functools.wraps(original)
    @asynccontextmanager
    async def wrapper(self, *args, **kwargs):
        if _is_owned_iter(self):
            async with original(self, *args, **kwargs) as agent_run:
                yield agent_run
            return

        operation = _OperationUsage(kwargs.get("usage"), capture_legacy_usage)
        start_time = time.time()
        with tracer.start_as_current_span(
            AGENT_ITER_SPAN_NAME,
            kind=SpanKind.CLIENT,
            attributes=_start_attributes(self, args, kwargs),
            record_exception=False,
            set_status_on_exception=False,
        ) as span, _active_operation(operation):
            try:
                async with original(self, *args, **kwargs) as agent_run:
                    yield agent_run
                # None when the caller stopped before the final node.
                result = getattr(agent_run, "result", None)
                if result is not None:
                    _record_result(span, operation, result)
            except GeneratorExit:
                # The caller's own generator was closed early; the run did not fail.
                span.set_attribute(PydanticAIAttributes.IS_ERROR, False)
                span.set_status(Status(StatusCode.OK))
                raise
            except BaseException as error:
                span.set_attribute(PydanticAIAttributes.IS_ERROR, True)
                span.set_attribute(PydanticAIAttributes.ERROR_TYPE, type(error).__name__)
                span.set_attribute(PydanticAIAttributes.ERROR_MESSAGE, str(error))
                span.set_status(Status(StatusCode.ERROR, str(error)))
                span.record_exception(error)
                raise
            else:
                span.set_attribute(PydanticAIAttributes.IS_ERROR, False)
                span.set_status(Status(StatusCode.OK))
            finally:
                span.set_attribute(
                    PydanticAIAttributes.DURATION_MS, (time.time() - start_time) * 1000
                )

    return wrapper
