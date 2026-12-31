"""A traced stream is the kind of generator that Instructor returns."""

import asyncio
import gc
import inspect
import subprocess
import sys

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


@pytest.mark.asyncio
async def test_async_stream_that_the_event_loop_is_closing_already_is_no_error(traces):  # noqa: F811
    exporter, provider, _ = traces

    async def slow_to_close():
        try:
            yield 1
        finally:
            await asyncio.sleep(0.01)

    source = slow_to_close()
    stream = request(provider).result(source)
    await stream.__anext__()
    # A loop that ends closes the generator of the SDK and ours at the same time.
    closed = await asyncio.gather(source.aclose(), stream.aclose(), return_exceptions=True)
    assert closed[0] is None and isinstance(closed[1], RuntimeError)
    span = one(exporter)
    assert span.attributes["instructor.stream.closed_early"] is True
    assert span.status.status_code is trace.StatusCode.UNSET


LEFT_AT_THE_END_OF_THE_LOOP = """
import asyncio
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from traceai_instructor._wrappers import _Request

provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

async def slow_to_close():
    try:
        yield 1
    finally:
        await asyncio.sleep(0.01)
        print("closed")

async def application():
    global stream
    request = _Request(provider.get_tracer("t"), "instructor.create_partial", {}, None, TraceConfig())
    stream = request.result(slow_to_close())
    await stream.__anext__()

asyncio.run(application())
"""


def test_async_stream_open_at_the_end_of_the_loop_prints_nothing():
    program = subprocess.run([sys.executable, "-c", LEFT_AT_THE_END_OF_THE_LOOP],
                             capture_output=True, text=True, timeout=60)
    assert program.returncode == 0, program.stderr
    assert program.stderr == ""
    assert program.stdout.count("closed\n") == 1
    assert program.stdout.count('"instructor.stream.closed_early": true') == 1
    assert '"status_code": "UNSET"' in program.stdout


@pytest.mark.asyncio
async def test_cancelled_clean_up_closes_the_stream_of_the_sdk(traces):  # noqa: F811
    exporter, provider, _ = traces
    seen = []

    async def items():
        try:
            yield 1
        except BaseException as error:
            seen.append(type(error))
            raise

    stream = request(provider).result(items())
    await stream.__anext__()
    # Python 3.10 does this when a loop that ends cancels the clean-up of a dropped generator.
    with pytest.raises(asyncio.CancelledError):
        await stream.athrow(asyncio.CancelledError())
    assert seen == [GeneratorExit]
    assert one(exporter).attributes["instructor.stream.closed_early"] is True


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


@pytest.mark.parametrize("read", [False, True])
def test_async_stream_made_in_an_event_loop_that_has_ended(traces, read):  # noqa: F811
    exporter, provider, _ = traces

    async def make():
        return request(provider).result(async_source([]))

    async def items():
        return [item async for item in stream]

    stream = asyncio.run(make())
    assert not exporter.get_finished_spans()
    if read:
        assert asyncio.run(items()) == [1, 2]
    del stream
    gc.collect()
    assert ("instructor.stream.closed_early" in one(exporter).attributes) is not read


OPEN_AT_THE_END = """
import atexit, sys
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from traceai_instructor._wrappers import _Request

provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
request = _Request(provider.get_tracer("t"), "instructor.create_partial", {}, None, TraceConfig())
stream = request.result(item for item in (1, 2))
if "read" in sys.argv:
    next(stream)
if "ended" in sys.argv:
    atexit.register(request.span.end)
"""


@pytest.mark.parametrize("before", [[], ["read"], ["read", "ended"]])
def test_stream_open_at_the_end_of_the_program_ends_its_span(before):
    program = subprocess.run([sys.executable, "-c", OPEN_AT_THE_END, *before],
                             capture_output=True, text=True, timeout=60)
    assert program.stderr == ""
    assert ("instructor.stream.closed_early" in program.stdout) is ("ended" not in before)


OPEN_AT_THE_END_AFTER_ANOTHER_LIBRARY = """
import asyncio, sys, weakref
weakref.finalize(sys, int)  # requests, boto3 and SQLAlchemy use finalize too

import instructor
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from traceai_instructor import InstructorInstrumentor

kind, first = sys.argv[1:]

class Stream:
    def __iter__(self): return self
    def __next__(self): return 1

class AsyncStream:
    def __aiter__(self): return self
    async def __anext__(self): return 1

async def items():
    yield 1

async def acreate(**_):
    return items() if kind == "async generator" else AsyncStream()

def create(**_):
    return (item for item in (1, 2)) if kind == "generator" else Stream()

if first == "instrument":
    InstructorInstrumentor().instrument()
provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
trace.set_tracer_provider(provider)
if first == "provider":
    InstructorInstrumentor().instrument()
async_ = kind.startswith("async")
stream = instructor.patch(create=acreate if async_ else create, mode=instructor.Mode.JSON)(
    model="m", messages=[{"role": "user", "content": "Ada"}], stream=True, response_model=None)
if async_:
    stream = asyncio.run(stream)
else:
    next(stream)
"""


@pytest.mark.parametrize("first", ["provider", "instrument"])
@pytest.mark.parametrize("kind", ["generator", "async generator", "stream", "async stream"])
def test_stream_open_at_the_end_has_its_span_when_a_library_used_finalize_first(kind, first):
    program = subprocess.run([sys.executable, "-c", OPEN_AT_THE_END_AFTER_ANOTHER_LIBRARY, kind, first],
                             capture_output=True, text=True, timeout=60)
    assert program.returncode == 0, program.stderr
    assert program.stdout.count('"instructor.stream.closed_early": true') == 1


def test_other_iterators_keep_their_proxy(traces):  # noqa: F811
    exporter, provider, _ = traces
    assert list(request(provider).result(iter([1, 2]))) == [1, 2]
    assert one(exporter).attributes["instructor.stream.chunks"] == 2
