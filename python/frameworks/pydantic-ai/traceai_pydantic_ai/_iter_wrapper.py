"""Agent span for ``Agent.iter()``, the node-by-node form of a run."""

import functools
import inspect
import logging
import time
import weakref
from contextlib import asynccontextmanager, contextmanager, suppress

from opentelemetry import context as context_api
from opentelemetry.trace import SpanKind, Status, StatusCode, use_span

from ._agent_wrapper import (
    _ACTIVE_USAGE,
    _is_owned_iter,
    _OperationUsage,
    _parent_run_context,
    _record_output,
    _record_summary_usage,
    _run_attributes,
)
from ._attributes import PydanticAIAttributes, PydanticAISpanKind

logger = logging.getLogger(__name__)

AGENT_ITER_SPAN_NAME = "pydantic_ai.agent.iter"

# id of an open run's AgentRun and of its graph state -> (a weak reference to it, its _IterRun).
_OPEN = {}


class _IterRun:
    """An open ``iter()`` block.

    Its span is current only while the SDK works on the run, never while the caller's code
    does: the caller may leave the block in another task, or not at all.
    """

    def __init__(self, span, usage):
        self.span = span
        self.usage = usage
        self._followed = []

    @contextmanager
    def step(self):
        with use_span(
            self.span, end_on_exit=False, record_exception=False, set_status_on_exception=False
        ):
            self.usage.context = context_api.get_current()
            token = _ACTIVE_USAGE.set(self.usage)
            try:
                yield
            finally:
                # A step that is abandoned with its task ends in another context.
                with suppress(ValueError):
                    _ACTIVE_USAGE.reset(token)

    def follow(self, agent_run):
        # Streaming a node is called with the run's graph state, not with the AgentRun.
        for find in (lambda: agent_run, lambda: agent_run.ctx.state):
            try:
                item = find()
                key = id(item)
                _OPEN[key] = (weakref.ref(item, lambda _, key=key: _OPEN.pop(key, None)), self)
                self._followed.append(key)
            except Exception as error:  # noqa: BLE001 - its spans are then recorded on their own
                logger.debug("Agent.iter() run is not followed: %s", type(error).__name__)

    def close(self):
        for key in self._followed:
            _OPEN.pop(key, None)
        self._followed.clear()


def _open_run(item):
    entry = _OPEN.get(id(item))
    return entry[1] if entry is not None and entry[0]() is item else None


def wrap_step(original):
    """``AgentRun.__anext__`` and ``AgentRun.next``: run the step inside the run's span."""

    @functools.wraps(original)
    async def step(self, *args, **kwargs):
        run = _open_run(self)
        if run is None:
            return await original(self, *args, **kwargs)
        with run.step():
            return await original(self, *args, **kwargs)

    return step


async def _events(stream, run):
    """The events of a tool node; pulling one may run a tool."""
    iterator = stream.__aiter__()
    try:
        while True:
            try:
                with run.step():
                    event = await iterator.__anext__()
            except StopAsyncIteration:
                return
            yield event
    finally:
        close = getattr(iterator, "aclose", None)
        if close is not None:
            with run.step():
                await close()


class _NodeStream:
    def __init__(self, manager, run, tools):
        self._manager = manager
        self._run = run
        self._tools = tools

    async def __aenter__(self):
        with self._run.step():
            stream = await self._manager.__aenter__()
        return _events(stream, self._run) if self._tools and hasattr(stream, "__aiter__") else stream

    async def __aexit__(self, *error):
        with self._run.step():
            return await self._manager.__aexit__(*error)


def wrap_node_stream(original, tools=False):
    """``node.stream(agent_run.ctx)``, which the caller uses to stream one step of the run."""

    @functools.wraps(original)
    def stream(self, *args, **kwargs):
        manager = original(self, *args, **kwargs)
        context = args[0] if args else kwargs.get("ctx")
        run = _open_run(getattr(context, "state", None))
        return manager if run is None else _NodeStream(manager, run, tools)

    return stream


def supports_iter(original):
    """The first releases with ``iter()`` have a synchronous context manager, which is left alone."""
    return inspect.isasyncgenfunction(inspect.unwrap(original))


def _start_attributes(agent, args, kwargs):
    try:
        return _run_attributes(agent, args, kwargs, "iter")
    except Exception as error:  # noqa: BLE001 - recording must not fail the run
        logger.debug("Agent.iter() attributes were not recorded: %s", type(error).__name__)
        return {
            PydanticAIAttributes.GEN_AI_SPAN_KIND: "AGENT",
            PydanticAIAttributes.SPAN_KIND: PydanticAISpanKind.AGENT_RUN.value,
        }


def _record_result(span, usage, result):
    for record in (
        lambda: _record_summary_usage(span, usage.extract(result)),
        lambda: _record_output(span, result),
    ):
        try:
            record()
        except Exception as error:  # noqa: BLE001 - recording must not fail the run
            logger.debug("Agent.iter() result was not recorded: %s", type(error).__name__)


def _finish(span, start_time, error=None):
    if error is None:
        span.set_attribute(PydanticAIAttributes.IS_ERROR, False)
        span.set_status(Status(StatusCode.OK))
    else:
        span.set_attribute(PydanticAIAttributes.IS_ERROR, True)
        span.set_attribute(PydanticAIAttributes.ERROR_TYPE, type(error).__name__)
        span.set_attribute(PydanticAIAttributes.ERROR_MESSAGE, str(error))
        span.set_status(Status(StatusCode.ERROR, str(error)))
        span.record_exception(error)
    span.set_attribute(PydanticAIAttributes.DURATION_MS, (time.time() - start_time) * 1000)
    span.end()


def wrap_agent_iter(original, tracer, capture_legacy_usage=False):
    @functools.wraps(original)
    @asynccontextmanager
    async def wrapper(self, *args, **kwargs):
        if _is_owned_iter(self):
            async with original(self, *args, **kwargs) as agent_run:
                yield agent_run
            return

        usage = _OperationUsage(kwargs.get("usage"), capture_legacy_usage)
        start_time = time.time()
        span = tracer.start_span(
            AGENT_ITER_SPAN_NAME,
            kind=SpanKind.CLIENT,
            attributes=_start_attributes(self, args, kwargs),
            context=_parent_run_context(),
        )
        run = _IterRun(span, usage)
        try:
            manager = original(self, *args, **kwargs)
            with run.step():
                agent_run = await manager.__aenter__()
            run.follow(agent_run)
            try:
                yield agent_run
            except BaseException as error:
                with run.step():
                    handled = await manager.__aexit__(type(error), error, error.__traceback__)
                if not handled:
                    raise
            else:
                with run.step():
                    await manager.__aexit__(None, None, None)
            # None when the caller stopped before the final node.
            result = getattr(agent_run, "result", None)
            if result is not None:
                _record_result(span, usage, result)
        except GeneratorExit:
            # The caller's own generator was closed early; the run did not fail.
            _finish(span, start_time)
            raise
        except BaseException as error:
            _finish(span, start_time, error)
            raise
        else:
            _finish(span, start_time)
        finally:
            run.close()

    return wrapper
