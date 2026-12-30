"""The hide settings that the README names remove the content of native Pipecat spans."""

import os
import re
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_pipecat import MappedSpanExporter

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
PRIVACY = next(line for line in README.splitlines() if line.startswith("**Content privacy:**"))
USER, ANSWER, ERROR = "user-canary", "answer-canary", "error-canary"
HIDDEN = {
    "FI_HIDE_INPUTS": USER, "FI_HIDE_INPUT_TEXT": USER, "FI_HIDE_INPUT_MESSAGES": USER,
    "FI_HIDE_OUTPUTS": ANSWER, "FI_HIDE_OUTPUT_TEXT": ANSWER, "FI_HIDE_OUTPUT_MESSAGES": ANSWER,
    "FI_HIDE_ERROR_DETAILS": ERROR,
}


@pytest.fixture(autouse=True)
def no_settings(monkeypatch):
    for name in list(os.environ):
        if name.startswith("FI_"):
            monkeypatch.delenv(name)


def exported():
    mapped, other = InMemorySpanExporter(), InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MappedSpanExporter(mapped)))
    provider.add_span_processor(SimpleSpanProcessor(other))
    tracer = provider.get_tracer("pipecat")
    with pytest.raises(ValueError):
        with tracer.start_as_current_span("llm") as span:
            span.set_attributes({"input": USER, "output": ANSWER})
            raise ValueError(ERROR)
    provider.shutdown()
    return mapped.get_finished_spans()[0].to_json(), other.get_finished_spans()[0].to_json()


def test_the_readme_names_every_setting():
    assert set(re.findall(r"`(FI_HIDE_\w+)`", PRIVACY)) == set(HIDDEN)


def test_content_is_exported_without_a_setting():
    span, _ = exported()
    assert all(text in span for text in (USER, ANSWER, ERROR))


@pytest.mark.parametrize("setting", sorted(HIDDEN))
def test_each_named_setting_hides_its_content_in_this_exporter_only(monkeypatch, setting):
    monkeypatch.setenv(setting, "true")
    span, original = exported()
    assert HIDDEN[setting] not in span
    assert all(text in original for text in (USER, ANSWER, ERROR))
