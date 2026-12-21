"""Tests for quiet optional-protect imports and LlamaIndex duplicate LLM span deduplication."""

from __future__ import annotations

import importlib
import inspect
import logging
from typing import Any

from llama_index.core.base.llms.base import BaseLLM
from llama_index.core.base.llms.types import (
    CompletionResponse,
    LLMMetadata,
)
from llama_index.core.instrumentation.events.llm import (
    LLMCompletionEndEvent,
    LLMCompletionStartEvent,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fi_instrumentation import FITracer, TraceConfig
from traceai_llamaindex._handler import EventHandler


class _SyntheticOpenAILike(BaseLLM):
    @property
    def metadata(self) -> LLMMetadata:
        return LLMMetadata(model_name="synthetic-model")

    def chat(self, messages, **kwargs):
        raise NotImplementedError

    def complete(self, prompt: str, formatted: bool = False, **kwargs: Any) -> CompletionResponse:
        return CompletionResponse(text="Hello there!")

    def stream_chat(self, messages, **kwargs):
        raise NotImplementedError

    def stream_complete(self, prompt: str, formatted: bool = False, **kwargs: Any):
        raise NotImplementedError

    async def achat(self, messages, **kwargs):
        raise NotImplementedError

    async def acomplete(self, prompt: str, formatted: bool = False, **kwargs: Any):
        return CompletionResponse(text="Hello there!")

    async def astream_chat(self, messages, **kwargs):
        raise NotImplementedError

    async def astream_complete(self, prompt: str, formatted: bool = False, **kwargs: Any):
        raise NotImplementedError

    def _as_query_component(self, **kwargs: Any):
        raise NotImplementedError


def test_nested_duplicate_llm_complete_span_is_deduplicated():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test-llamaindex"), config=TraceConfig())
    event_handler = EventHandler(tracer=tracer, config=TraceConfig())
    span_handler = event_handler._span_handler

    llm = _SyntheticOpenAILike()
    sig = inspect.signature(llm.complete)
    bound = sig.bind("Say hi")

    outer_id = "OpenAILike.complete-outer"
    inner_id = "OpenAILike.complete-inner"

    outer = span_handler.new_span(outer_id, bound, instance=llm, parent_span_id=None)
    assert outer is not None
    span_handler.open_spans[outer_id] = outer

    # Nested @dispatcher.span on the same LLM instance & method name folds into outer span.
    inner = span_handler.new_span(inner_id, bound, instance=llm, parent_span_id=outer_id)
    assert inner is None

    # Events emitted with the inner span_id still attach to the outer span.
    start_evt = LLMCompletionStartEvent(
        prompt="Say hi",
        additional_kwargs={},
        model_dict={"model": "synthetic-model"},
        span_id=inner_id,
    )
    end_evt = LLMCompletionEndEvent(
        prompt="Say hi",
        response=CompletionResponse(text="Hello there!"),
        span_id=inner_id,
    )
    event_handler.handle(start_evt)
    event_handler.handle(end_evt)

    # Exiting inner is a no-op; exiting outer ends the single span.
    assert span_handler.prepare_to_exit_span(inner_id, bound, instance=llm, result=CompletionResponse(text="Hello there!")) is None
    span_handler.prepare_to_exit_span(outer_id, bound, instance=llm, result=CompletionResponse(text="Hello there!"))
    span_handler.open_spans.pop(outer_id, None)

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].name == "OpenAILike.complete"
    assert "Hello there!" in str(spans[0].attributes.get("output.value", ""))


def test_import_without_optional_protect_emits_no_warning():
    import os
    import subprocess
    import sys

    script = (
        "import logging, sys\n"
        "records = []\n"
        "class H(logging.Handler):\n"
        "    def emit(self, r): records.append((r.levelno, r.getMessage()))\n"
        "logging.getLogger('traceai_llamaindex').addHandler(H())\n"
        "sys.modules['fi.evals'] = None\n"
        "import traceai_llamaindex\n"
        "bad = [m for lvl, m in records if lvl >= logging.WARNING]\n"
        "assert not bad, f'unexpected warnings: {bad}'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_llm_instance_and_structured_outputs_emit_no_pydantic_deprecation_warning():
    import warnings

    from llama_index.core.instrumentation.events.llm import LLMStructuredPredictEndEvent
    from pydantic import BaseModel

    class _StructuredOut(BaseModel):
        answer: str
        note: str = "default"

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = FITracer(provider.get_tracer("test-llamaindex"), config=TraceConfig())
    event_handler = EventHandler(tracer=tracer, config=TraceConfig())
    span_handler = event_handler._span_handler

    llm = _SyntheticOpenAILike()
    sig = inspect.signature(llm.complete)
    bound = sig.bind("Say hi")

    span_id = "OpenAILike.complete-warning-check"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        span = span_handler.new_span(span_id, bound, instance=llm, parent_span_id=None)
        assert span is not None
        span_handler.open_spans[span_id] = span
        event_handler.handle(
            LLMStructuredPredictEndEvent(
                output=_StructuredOut(answer="ok"),
                span_id=span_id,
            )
        )
        span_handler.prepare_to_exit_span(span_id, bound, instance=llm, result="ok")
        span_handler.open_spans.pop(span_id, None)

    pydantic_deprecated = [
        w for w in caught
        if "model_dump_json" in str(w.message) or "PydanticDeprecated" in type(w.message).__name__
    ]
    assert not pydantic_deprecated, f"unexpected Pydantic deprecation warnings: {[str(w.message) for w in pydantic_deprecated]}"
