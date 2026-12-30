"""A traced stream is the kind of generator that Instructor returns."""

import asyncio
import gc
import inspect

import instructor
import pytest
from opentelemetry import trace
from test_request_tracing import PARAMS, sdk, streaming_response, traces  # noqa: F401 - fixture
from traceai_instructor._wrappers import _Request
from fi_instrumentation import TraceConfig


def request(provider):
    return _Request(provider.get_tracer("t"), "instructor.create_partial", {}, None, TraceConfig())


def source(log):
    try:
        try:
            log.append((yield 1))
            yield 2
        except ValueError:
            yield "caught"
    finally:
        log.append("closed")
    return "end"


async def async_source(log):
    try:
        try:
            log.append((yield 1))
            yield 2
        except ValueError:
            yield "caught"
    finally:
        log.append("closed")


def one(exporter):
    (span,) = exporter.get_finished_spans()
    return span


@pytest.mark.parametrize("method", ["create_partial", "create_iterable"])
def test_sdk_generator_stays_a_generator(traces, method):  # noqa: F811
    exporter, _, _ = traces
    with sdk(handler=lambda _: streaming_response(method == "create_iterable")) as raw:
        stream = getattr(instructor.from_openai(raw, mode=instructor.Mode.JSON), method)(**PARAMS)
        if isinstance(stream, list):
            pytest.skip("this Instructor returns a list")
        assert inspect.isgenerator(stream)
        assert list(stream)
    assert one(exporter).status.status_code is trace.StatusCode.OK


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["create_partial", "create_iterable"])
async def test_sdk_async_generator_stays_an_async_generator(traces, method):  # noqa: F811
    exporter, _, _ = traces
    async with sdk(async_=True, handler=lambda _: streaming_response(method == "create_iterable")) as raw:
        stream = getattr(instructor.from_openai(raw, mode=instructor.Mode.JSON), method)(**PARAMS)
        assert inspect.isasyncgen(stream)
        assert [item async for item in stream]
    assert one(exporter).status.status_code is trace.StatusCode.OK


def test_send_throw_and_return_value_pass_through(traces):  # noqa: F811
    exporter, provider, _ = traces
    log = []
    stream = request(provider).result(source(log))
    assert next(stream) == 1
    assert not trace.get_current_span().get_span_context().is_valid
    assert stream.send("sent") == 2
    assert stream.throw(ValueError()) == "caught"
    with pytest.raises(StopIteration) as end:
        next(stream)
    assert end.value.value == "end"
    assert log == ["sent", "closed"]
    assert one(exporter).attributes["instructor.stream.chunks"] == 3


@pytest.mark.asyncio
async def test_asend_and_athrow_pass_through(traces):  # noqa: F811
    exporter, provider, _ = traces
    log = []
    stream = request(provider).result(async_source(log))
    assert await stream.__anext__() == 1
    assert await stream.asend("sent") == 2
    assert await stream.athrow(ValueError()) == "caught"
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()
    assert log == ["sent", "closed"]
    assert one(exporter).attributes["instructor.stream.chunks"] == 3


def test_error_reaches_the_application_and_the_span(traces):  # noqa: F811
    exporter, provider, _ = traces
    stream = request(provider).result(source([]))
    next(stream)
    with pytest.raises(KeyError):
        stream.throw(KeyError("mine"))
    assert one(exporter).status.status_code is trace.StatusCode.ERROR


@pytest.mark.parametrize("leave", ["break", "close", "close unread", "unread"])
def test_stream_left_early_ends_its_span(traces, leave):  # noqa: F811
    exporter, provider, _ = traces
    log = []

    def application():
        stream = request(provider).result(source(log))
        if leave == "break":
            for _ in stream:
                return
        if leave == "close":
            next(stream)
        if leave.startswith("close"):
            stream.close()

    application()
    gc.collect()
    assert one(exporter).attributes["instructor.stream.closed_early"] is True
    assert log == ([] if "unread" in leave else ["closed"])


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", [False, True])
async def test_async_stream_left_early_ends_its_span(traces, unread):  # noqa: F811
    exporter, provider, _ = traces
    stream = request(provider).result(async_source([]))
    if not unread:
        await stream.__anext__()
    await stream.aclose()
    assert one(exporter).attributes["instructor.stream.closed_early"] is True


def test_async_stream_dropped_at_the_end_of_the_loop_is_no_error(traces):  # noqa: F811
    exporter, provider, _ = traces

    async def application():
        async for _ in request(provider).result(async_source([])):
            break

    asyncio.run(application())
    gc.collect()
    span = one(exporter)
    assert span.attributes["instructor.stream.closed_early"] is True
    assert span.status.status_code is trace.StatusCode.UNSET


@pytest.mark.parametrize("read", [False, True])
def test_async_stream_made_outside_an_event_loop(traces, read):  # noqa: F811
    exporter, provider, _ = traces
    stream = request(provider).result(async_source([]))

    async def application():
        assert [item async for item in stream] == [1, 2]

    if read:
        asyncio.run(application())
    del stream, application
    gc.collect()
    assert ("instructor.stream.closed_early" in one(exporter).attributes) is not read


def test_other_iterators_keep_their_proxy(traces):  # noqa: F811
    exporter, provider, _ = traces
    assert list(request(provider).result(iter([1, 2]))) == [1, 2]
    assert one(exporter).attributes["instructor.stream.chunks"] == 2
