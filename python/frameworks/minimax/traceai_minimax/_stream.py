"""Compatibility proxies: preserve the OpenAI stream's lifetime and interface."""

import logging
from typing import Any, Dict, Optional

from opentelemetry import trace as trace_api
from wrapt import ObjectProxy

from traceai_minimax._utils import _finish_tracing, _to_dict
from traceai_minimax._with_span import _WithSpan

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _StreamState:
    def __init__(self, span: _WithSpan, extractor: Any, parameters: Dict[str, Any]) -> None:
        self._span = span
        self._extractor = extractor
        self._parameters = parameters

    def process(self, chunk: Any) -> None:
        try:
            self._extractor.process_chunk(_to_dict(chunk))
        except Exception:
            logger.exception("Failed to accumulate MiniMax response")

    def finish(self, error: Optional[BaseException] = None, *, completed: bool = False) -> None:
        """End the span once, with whatever the stream delivered."""
        if not self._span.is_recording:
            return
        status = trace_api.Status(trace_api.StatusCode.OK if completed else trace_api.StatusCode.UNSET)
        if error is not None:
            self._span.record_exception(error)
            status = trace_api.Status(trace_api.StatusCode.ERROR, f"{type(error).__name__}: {error}")
        try:
            _finish_tracing(
                status=status,
                with_span=self._span,
                attributes=self._extractor.get_attributes(),
                extra_attributes=self._extractor.get_extra_attributes(self._parameters),
            )
        except Exception:
            logger.exception("Failed to finalize MiniMax stream")
            self._span.finish_tracing(status=status)

    def __del__(self) -> None:
        # The application dropped the stream without reading it to the end or closing it.
        try:
            self.finish()
        except Exception:
            pass


def _sdk_close(stream: Any, response_close: str) -> Any:
    """The stream's own close, or its response's: the first openai 1.x streams have none."""
    return getattr(stream, "close", None) or getattr(getattr(stream, "response", None), response_close, None)


class _Stream(ObjectProxy):  # type: ignore[misc]
    def __init__(self, stream: Any, state: _StreamState) -> None:
        super().__init__(stream)
        self._self_state = state
        self._self_iterator = iter(stream)

    def __iter__(self) -> Any:
        return self

    def __next__(self) -> Any:
        try:
            chunk = next(self._self_iterator)
        except StopIteration:
            self._self_state.finish(completed=True)
            raise
        except BaseException as error:
            self._self_state.finish(error)
            raise
        self._self_state.process(chunk)
        return chunk

    def __enter__(self) -> Any:
        self.__wrapped__.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            return self.__wrapped__.__exit__(exc_type, exc, tb)
        finally:
            self._self_state.finish(exc)

    def close(self) -> None:
        try:
            if close := _sdk_close(self.__wrapped__, "close"):
                close()
        finally:
            self._self_state.finish()


class _AsyncStream(ObjectProxy):  # type: ignore[misc]
    def __init__(self, stream: Any, state: _StreamState) -> None:
        super().__init__(stream)
        self._self_state = state
        self._self_iterator = stream.__aiter__()

    def __aiter__(self) -> Any:
        return self

    async def __anext__(self) -> Any:
        try:
            chunk = await self._self_iterator.__anext__()
        except StopAsyncIteration:
            self._self_state.finish(completed=True)
            raise
        except BaseException as error:
            self._self_state.finish(error)
            raise
        self._self_state.process(chunk)
        return chunk

    async def __aenter__(self) -> Any:
        await self.__wrapped__.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            return await self.__wrapped__.__aexit__(exc_type, exc, tb)
        finally:
            self._self_state.finish(exc)

    async def close(self) -> None:
        try:
            if close := _sdk_close(self.__wrapped__, "aclose"):
                await close()
        finally:
            self._self_state.finish()

    async def aclose(self) -> None:
        # The close spelling of the async generator this proxy replaced.
        await self.close()
