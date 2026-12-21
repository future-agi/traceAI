"""Regression tests for vLLM async stream close, disposal, iterable messages, and privacy."""

import asyncio
import gc
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from traceai_vllm import VLLMInstrumentor
from traceai_vllm._wrappers import _AsyncCompletionsWrapper, _CompletionsWrapper


def _make_tracer(config=None):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = VLLMInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    return instrumentor, provider, exporter


def _vllm_instance():
    instance = MagicMock()
    instance._client = MagicMock()
    instance._client.base_url = "http://localhost:8000/v1"
    return instance


def _chunk(text):
    chunk = SimpleNamespace(
        model="meta-llama/Llama-3.1-8B-Instruct",
        choices=[SimpleNamespace(delta=SimpleNamespace(content=text))],
        usage=None,
    )
    chunk.model_dump = lambda: {
        "model": chunk.model,
        "choices": [{"delta": {"content": text}}],
    }
    return chunk


def test_async_stream_aclose_finishes_span_once():
    """Calling the SDK aclose() alias must route through the traced close path."""
    instrumentor, provider, exporter = _make_tracer()
    closed = []

    class FakeAsyncStream:
        def __init__(self):
            self._items = iter([_chunk("part-1"), _chunk("part-2")])

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self._items)
            except StopIteration:
                raise StopAsyncIteration

        async def close(self):
            closed.append(True)

        async def aclose(self):
            await self.close()

    try:
        wrapper = _AsyncCompletionsWrapper(
            tracer=instrumentor._tracer,
            vllm_base_urls=["localhost:8000"],
        )

        async def _create(*args, **kwargs):
            return FakeAsyncStream()

        async def run():
            stream = await wrapper(
                _create,
                _vllm_instance(),
                (),
                {
                    "model": "meta-llama/Llama-3.1-8B-Instruct",
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": True,
                },
            )
            await stream.__anext__()
            await stream.aclose()

        asyncio.run(run())
        assert closed == [True]
        assert provider.force_flush()
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].status.status_code == StatusCode.OK
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.parametrize("use_async", [False, True])
def test_hide_invocation_parameters_omits_them_from_input_value(use_async):
    """hide_llm_invocation_parameters must not duplicate parameters into input.value."""
    config = TraceConfig(hide_llm_invocation_parameters=True)
    instrumentor, provider, exporter = _make_tracer(config=config)
    resp = SimpleNamespace(
        model="meta-llama/Llama-3.1-8B-Instruct",
        choices=[SimpleNamespace(message=SimpleNamespace(role="assistant", content="ok"))],
        usage=None,
    )
    resp.model_dump = lambda: {"model": resp.model, "choices": [{"message": {"role": "assistant", "content": "ok"}}]}

    try:
        kwargs = {
            "model": "meta-llama/Llama-3.1-8B-Instruct",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.42,
            "max_tokens": 99,
            "best_of": 3,
            "seed": 12345,
        }
        if use_async:
            wrapper = _AsyncCompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
            )

            async def _create(*a, **kw):
                return resp

            asyncio.run(wrapper(_create, _vllm_instance(), (), kwargs))
        else:
            wrapper = _CompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
            )
            wrapper(lambda *a, **kw: resp, _vllm_instance(), (), kwargs)

        assert provider.force_flush()
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        attrs = spans[0].attributes
        assert SpanAttributes.GEN_AI_REQUEST_PARAMETERS not in attrs
        raw_input = json.loads(attrs[SpanAttributes.INPUT_VALUE])
        assert raw_input["messages"] == [{"role": "user", "content": "hello"}]
        for param in ("temperature", "max_tokens", "best_of", "seed"):
            assert param not in raw_input
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.parametrize("use_async", [False, True])
def test_single_use_iterable_messages_preserved_for_sdk_and_tracing(use_async):
    """A generator passed as messages must not be exhausted before calling the SDK."""
    instrumentor, provider, exporter = _make_tracer()
    seen_messages = []
    resp = SimpleNamespace(
        model="meta-llama/Llama-3.1-8B-Instruct",
        choices=[SimpleNamespace(message=SimpleNamespace(role="assistant", content="ok"))],
        usage=None,
    )
    resp.model_dump = lambda: {"model": resp.model}

    try:
        msg_gen = (m for m in [{"role": "user", "content": "turn-1"}, {"role": "user", "content": "turn-2"}])
        if use_async:
            wrapper = _AsyncCompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
                )

            async def _create(*a, **kw):
                seen_messages.extend(list(kw["messages"]))
                return resp

            asyncio.run(wrapper(_create, _vllm_instance(), (), {"model": "m", "messages": msg_gen}))
        else:
            wrapper = _CompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
                )

            def _create(*a, **kw):
                seen_messages.extend(list(kw["messages"]))
                return resp

            wrapper(_create, _vllm_instance(), (), {"model": "m", "messages": msg_gen})

        assert seen_messages == [
            {"role": "user", "content": "turn-1"},
            {"role": "user", "content": "turn-2"},
        ]
        assert provider.force_flush()
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].attributes[f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.1.message.content"] == "turn-2"
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("stream_flag", [False, True])
def test_raw_response_object_does_not_dump_dict_or_wrap_as_stream(use_async, stream_flag):
    """Non-model raw response wrappers must not serialize __dict__ headers or be wrapped as streams."""
    instrumentor, provider, exporter = _make_tracer()

    class RawResponseWrapper:
        def __init__(self):
            self.headers = {"authorization": "Bearer synthetic-raw-header-token"}
            self._client = "synthetic-client-ref"

    raw = RawResponseWrapper()
    try:
        kwargs = {
            "model": "meta-llama/Llama-3.1-8B-Instruct",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": stream_flag,
        }
        if use_async:
            wrapper = _AsyncCompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
                )

            async def _create(*a, **kw):
                return raw

            result = asyncio.run(wrapper(_create, _vllm_instance(), (), kwargs))
        else:
            wrapper = _CompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
                )
            result = wrapper(lambda *a, **kw: raw, _vllm_instance(), (), kwargs)

        assert result is raw
        assert provider.force_flush()
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert "synthetic-raw-header-token" not in spans[0].to_json()
        assert SpanAttributes.OUTPUT_VALUE not in spans[0].attributes
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


@pytest.mark.parametrize("use_async", [False, True])
def test_abandoned_stream_disposal_finishes_span_once(use_async):
    """Abandoning a stream without exhausting or closing it still ends the span on GC."""
    instrumentor, provider, exporter = _make_tracer()

    class FakeSyncStream:
        def __init__(self):
            self._items = iter([_chunk("a"), _chunk("b")])

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._items)

    class FakeAsyncStream:
        def __init__(self):
            self._items = iter([_chunk("a"), _chunk("b")])

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self._items)
            except StopIteration:
                raise StopAsyncIteration

    try:
        if use_async:
            wrapper = _AsyncCompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
                )

            async def _create(*a, **kw):
                return FakeAsyncStream()

            async def run():
                stream = await wrapper(
                    _create,
                    _vllm_instance(),
                    (),
                    {"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                )
                await stream.__anext__()

            asyncio.run(run())
        else:
            wrapper = _CompletionsWrapper(
                tracer=instrumentor._tracer,
                vllm_base_urls=["localhost:8000"],
                )
            stream = wrapper(
                lambda *a, **kw: FakeSyncStream(),
                _vllm_instance(),
                (),
                {"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True},
            )
            next(stream)
            del stream

        gc.collect()
        assert provider.force_flush()
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].status.status_code == StatusCode.OK
    finally:
        instrumentor.uninstrument()
        provider.shutdown()
