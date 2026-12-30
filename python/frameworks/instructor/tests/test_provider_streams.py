"""A stream object of the provider SDK works as without tracing: type, attributes, with block."""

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
