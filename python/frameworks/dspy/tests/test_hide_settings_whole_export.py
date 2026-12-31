"""With a hide setting on, no word of the prompt or of the answer is anywhere in the exported spans."""

import asyncio
import json
from contextlib import suppress

import dspy
import pytest
from dspy.utils import DummyLM
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_dspy import DSPyInstrumentor

pytest.importorskip("dspy.utils.callback", reason="this release has no adapter spans")

PROMPT = "quokka-prompt"
ANSWER = "narwhal-answer"
INPUT_SETTINGS = ["hide_inputs", "hide_input_messages", "hide_input_text"]
OUTPUT_SETTINGS = ["hide_outputs", "hide_output_messages", "hide_output_text"]


def adapters():
    names = [name for name in ("ChatAdapter", "JSONAdapter", "XMLAdapter") if hasattr(dspy, name)]
    return [pytest.param(getattr(dspy, name), id=name) for name in names]


def exported(adapter, *, asynchronous=False, fails=False, **settings):
    """All that the spans of one prediction hold: names, attributes, events and status."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=TraceConfig(**settings))
    try:
        options = {"adapter": adapter()} if "adapter" in DummyLM.__init__.__code__.co_varnames else {}
        model = DummyLM([{"answer": ANSWER}] * 9, **options)
        predict = dspy.Predict("question -> number: int" if fails else "question -> answer")
        # The dummy model of older releases cannot answer every adapter; the spans have both texts all the same.
        with dspy.context(lm=model, adapter=adapter()), suppress(Exception):
            if asynchronous:
                asyncio.run(predict.acall(question=PROMPT))
            else:
                predict(question=PROMPT)
    finally:
        instrumentor.uninstrument()
        provider.shutdown()
    return [
        (span.name, dict(span.attributes), [(event.name, dict(event.attributes)) for event in span.events], span.status.description)
        for span in exporter.get_finished_spans()
    ]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("adapter", adapters())
def test_prompt_and_answer_are_recorded_without_a_setting(adapter, asynchronous):
    if asynchronous and not hasattr(dspy.Predict, "acall"):
        pytest.skip("this release has no async calls")
    everything = json.dumps(exported(adapter, asynchronous=asynchronous), default=str)
    assert PROMPT in everything
    if not asynchronous:
        assert ANSWER in everything


@pytest.mark.parametrize("fails", [False, True], ids=["answered", "not-parsed"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("adapter", adapters())
@pytest.mark.parametrize("setting", INPUT_SETTINGS + OUTPUT_SETTINGS)
def test_a_hide_setting_covers_the_whole_export(setting, adapter, asynchronous, fails):
    if asynchronous and not hasattr(dspy.Predict, "acall"):
        pytest.skip("this release has no async calls")
    spans = exported(adapter, asynchronous=asynchronous, fails=fails, **{setting: True})
    assert spans
    hidden = PROMPT if setting in INPUT_SETTINGS else ANSWER
    assert [span for span in spans if hidden in json.dumps(span, default=str)] == []


@pytest.mark.parametrize("setting", ["hide_input_images", *INPUT_SETTINGS])
def test_the_formatted_prompt_is_hidden_like_an_input(setting):
    (output,) = [span[1] for span in exported(dspy.ChatAdapter, **{setting: True}) if span[0].endswith(".format")]
    assert output["output.value"] == "__REDACTED__" and "output.mime_type" not in output


@pytest.mark.parametrize("setting", INPUT_SETTINGS)
def test_the_answer_stays_readable_when_only_inputs_are_hidden(setting):
    (parsed,) = [span[1] for span in exported(dspy.ChatAdapter, **{setting: True}) if span[0].endswith(".parse")]
    assert ANSWER in parsed["output.value"]


@pytest.mark.parametrize("setting", OUTPUT_SETTINGS)
def test_the_prompt_stays_readable_when_only_outputs_are_hidden(setting):
    spans = exported(dspy.ChatAdapter, **{setting: True})
    assert any(PROMPT in str(span[1].get("input.value")) for span in spans)
