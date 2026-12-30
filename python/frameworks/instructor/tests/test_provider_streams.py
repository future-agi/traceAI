"""A stream object of the provider SDK works as without tracing: type, attributes, with block."""

import asyncio
import gc

import instructor
import openai
import pytest
from opentelemetry import trace
from test_request_tracing import PARAMS, sdk, streaming_response, traces  # noqa: F401 - fixture

TEXT = '{"name": "Ada", "age": 37}'


class ApplicationError(Exception):
    pass


def create_of(raw, route):
    if route == "patch":
        return instructor.patch(raw, mode=instructor.Mode.JSON).chat.completions.create
    return instructor.from_openai(raw, mode=instructor.Mode.JSON).chat.completions.create


def arguments():
    return {**PARAMS, "response_model": None, "stream": True}


def text(chunks):
    return "".join(chunk.choices[0].delta.content for chunk in chunks)


def check_span(exporter, leave):
    span, = exporter.get_finished_spans()
    assert span.name == "instructor.create"
    if leave == "end":
        assert span.status.status_code is trace.StatusCode.OK
        assert "instructor.stream.closed_early" not in span.attributes
        assert span.attributes["instructor.stream.chunks"] == len(TEXT)
    else:
        assert span.status.status_code is trace.StatusCode.UNSET
        assert span.attributes["instructor.stream.closed_early"] is True


@pytest.mark.parametrize("route", ["from_openai", "patch"])
@pytest.mark.parametrize("leave", ["end", "early", "error"])
def test_with_block(traces, route, leave):  # noqa: F811
    exporter, _, _ = traces
    with sdk(handler=lambda _: streaming_response()) as raw:
        try:
            with create_of(raw, route)(**arguments()) as stream:
                assert isinstance(stream, openai.Stream)
                assert not hasattr(stream, "send")
                response = stream.response
                assert response.status_code == 200
                if leave == "end":
                    assert text(stream) == TEXT
                else:
                    next(stream)
                if leave == "error":
                    raise ApplicationError
        except ApplicationError:
            assert leave == "error"
        assert response.is_closed
    check_span(exporter, leave)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["from_openai", "patch"])
@pytest.mark.parametrize("leave", ["end", "early", "error"])
async def test_async_with_block(traces, route, leave):  # noqa: F811
    exporter, _, _ = traces
    async with sdk(async_=True, handler=lambda _: streaming_response()) as raw:
        try:
            async with await create_of(raw, route)(**arguments()) as stream:
                assert isinstance(stream, openai.AsyncStream)
                assert hasattr(stream, "aclose") == hasattr(openai.AsyncStream, "aclose")
                response = stream.response
                assert response.status_code == 200
                if leave == "end":
                    assert text([chunk async for chunk in stream]) == TEXT
                else:
                    await stream.__anext__()
                if leave == "error":
                    raise ApplicationError
        except ApplicationError:
            assert leave == "error"
        assert response.is_closed
    check_span(exporter, leave)


@pytest.mark.parametrize("leave", ["close", "dropped"])
def test_stream_without_a_with_block(traces, leave):  # noqa: F811
    exporter, _, _ = traces
    with sdk(handler=lambda _: streaming_response()) as raw:
        stream = create_of(raw, "from_openai")(**arguments())
        next(stream)
        assert not exporter.get_finished_spans()
        if leave == "close":
            stream.close()
        del stream
        gc.collect()
    check_span(exporter, leave)


@pytest.mark.asyncio
async def test_async_stream_is_closed_with_close(traces):  # noqa: F811
    exporter, _, _ = traces
    async with sdk(async_=True, handler=lambda _: streaming_response()) as raw:
        stream = await create_of(raw, "from_openai")(**arguments())
        await stream.__anext__()
        await stream.close()
        assert stream.response.is_closed
    check_span(exporter, "close")


def test_error_of_the_provider_reaches_the_with_block(traces):  # noqa: F811
    exporter, _, _ = traces

    class Broken:
        def __iter__(self):
            return self

        def __next__(self):
            raise ConnectionError("lost")

        def __enter__(self):
            return self

        def __exit__(self, *error):
            self.left = error[0]

    broken = Broken()
    create = instructor.patch(create=lambda **_: broken, mode=instructor.Mode.JSON)
    with pytest.raises(ConnectionError):
        with create(**arguments()) as stream:
            next(stream)
    assert broken.left is ConnectionError
    span, = exporter.get_finished_spans()
    assert span.status.status_code is trace.StatusCode.ERROR


@pytest.mark.parametrize("kind", ["stream", "answer", "error"])
def test_a_plain_client_with_an_async_function_is_traced_until_the_answer(traces, kind):  # noqa: F811
    exporter, _, _ = traces

    async def acomplete(**_):
        await asyncio.sleep(0)
        if kind == "error":
            raise ConnectionError("lost")
        return TwoWayStream(False) if kind == "stream" else {"name": "Ada"}

    async def call():
        waiting = client.chat.completions.create(**{**arguments(), "stream": kind == "stream"})
        assert not exporter.get_finished_spans()
        answer = await waiting
        return [word async for word in answer] if kind == "stream" else answer

    # Instructor 1.0 makes this client for from_litellm(litellm.acompletion).
    client = instructor.Instructor(client=None, create=acomplete, mode=instructor.Mode.JSON)
    if kind == "error":
        with pytest.raises(ConnectionError):
            asyncio.run(call())
    else:
        assert asyncio.run(call()) == (["Good ", "morning ", "Ada"] if kind == "stream" else {"name": "Ada"})
    span, = exporter.get_finished_spans()
    assert span.status.status_code is (trace.StatusCode.ERROR if kind == "error" else trace.StatusCode.OK)
    assert span.attributes.get("instructor.stream.chunks") == (3 if kind == "stream" else None)


class TwoWayStream:
    """LiteLLM returns one class for sync and async calls. It has no with block."""

    def __init__(self, fail):
        self.words, self.fail = ["Good ", "morning ", "Ada"], fail

    def __iter__(self):
        return self

    def __aiter__(self):
        return self

    def __next__(self):
        if self.fail and len(self.words) < 3:
            raise ConnectionError("lost")
        if not self.words:
            raise StopIteration
        return self.words.pop(0)

    async def __anext__(self):
        try:
            return self.__next__()
        except StopIteration:
            raise StopAsyncIteration from None


@pytest.mark.parametrize("read", ["for", "next", "early", "fail"])
@pytest.mark.parametrize("async_", [False, True])
def test_a_stream_that_is_sync_and_async_works_the_way_it_was_called(traces, async_, read):  # noqa: F811
    exporter, _, _ = traces

    def complete(**_):
        return TwoWayStream(read == "fail")

    async def acomplete(**_):
        return TwoWayStream(read == "fail")

    async def drain():
        stream = await create(**arguments())
        assert not hasattr(stream, "__aenter__")
        words = [] if read in ("for", "fail") else [await stream.__anext__()]
        return words if read == "early" else words + [word async for word in stream]

    def run():
        if async_:
            return asyncio.run(drain())
        stream = create(**arguments())
        assert not hasattr(stream, "__enter__")
        words = [] if read in ("for", "fail") else [next(stream)]
        return words if read == "early" else words + list(stream)

    create = instructor.patch(create=acomplete if async_ else complete, mode=instructor.Mode.JSON)
    if read == "fail":
        with pytest.raises(ConnectionError):
            run()
    else:
        assert run() == (["Good "] if read == "early" else ["Good ", "morning ", "Ada"])
    gc.collect()
    span, = exporter.get_finished_spans()
    status = {"early": trace.StatusCode.UNSET, "fail": trace.StatusCode.ERROR}.get(read, trace.StatusCode.OK)
    assert span.status.status_code is status
    assert span.attributes["instructor.stream.chunks"] == (1 if read in ("early", "fail") else 3)
    assert span.attributes.get("instructor.stream.closed_early") == (True if read == "early" else None)
