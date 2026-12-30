"""Agent span for ``Agent.iter()``, the node-by-node form of a run."""

import functools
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
from ._attributes import PydanticAIAttributes

AGENT_ITER_SPAN_NAME = "pydantic_ai.agent.iter"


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
            attributes=_run_attributes(self, args, kwargs, "iter"),
            record_exception=False,
            set_status_on_exception=False,
        ) as span, _active_operation(operation):
            try:
                async with original(self, *args, **kwargs) as agent_run:
                    yield agent_run
                # None when the caller stopped before the final node.
                result = getattr(agent_run, "result", None)
                if result is not None:
                    _record_usage(span, operation.extract(result))
                    _record_output(span, result)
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
