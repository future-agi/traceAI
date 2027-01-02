"""Compatibility proxies: preserve the OpenAI stream's lifetime and interface."""

import logging
from typing import Any, Callable, Dict, List, Optional

from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.util.types import AttributeValue
from wrapt import ObjectProxy

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class _StreamState:
    def __init__(self, span: Span, output_attributes: Callable[[List[Any], str], Dict[str, AttributeValue]]) -> None:
        self._span = span
        self._output_attributes = output_attributes
        self._chunks: List[Any] = []

    def process(self, chunk: Any) -> None:
        if self._span.is_recording():
            self._chunks.append(chunk)

    def _content(self) -> str:
        deltas = (chunk.choices[0].delta for chunk in self._chunks if getattr(chunk, "choices", None))
        return "".join(getattr(delta, "content", None) or "" for delta in deltas)

    def finish(self, error: Optional[BaseException] = None, *, completed: bool = False) -> None:
        """End the span once, with whatever the stream delivered."""
        if not self._span.is_recording():
            return
        try:
            self._span.set_attributes(self._output_attributes(self._chunks, self._content()))
        except Exception:
            logger.exception("Failed to record the xAI stream output")
        if error is not None:
            self._span.record_exception(error)
            self._span.set_status(Status(StatusCode.ERROR, str(error)))
        elif completed:
            self._span.set_status(Status(StatusCode.OK))
        self._span.end()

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
