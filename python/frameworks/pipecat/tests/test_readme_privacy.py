"""What the README says about each hide setting is true for the attributes that Pipecat sets."""

import json
import os
import re
from pathlib import Path

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_pipecat import MappedSpanExporter

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
PRIVACY = README.partition("**Content privacy:**")[2].partition("\n## ")[0]

# The attributes of pipecat.utils.tracing (Pipecat 1.19), one text for each kind of content.
SPANS = {
    "llm": {
        "input": json.dumps([{"role": "user", "content": "<prompt>"}]),
        "output": "<answer>",
        "gen_ai.system_instructions": "<system>",
        "tools": json.dumps([{"name": "lookup", "description": "<definition>"}]),
        "param.style": "<parameter>",
    },
    "stt": {"transcript": "<caller>", "is_final": True, "user_id": "<identifier>"},
    "tts": {"text": "<speech>", "settings.style": "<setting>"},
    "execute_tool": {
        "gen_ai.tool.name": "<tool>",
        "gen_ai.tool.call.arguments": '{"a": "<arguments>"}',
        "gen_ai.tool.call.result": '{"r": "<result>"}',
    },
}
ALWAYS = {"definition", "tool", "parameter", "setting", "identifier"}
MESSAGES_IN, MESSAGES_OUT = {"prompt", "speech"}, {"answer", "caller"}
TOOL_CONTENT = {"system", "arguments", "result"}
CONTENT = MESSAGES_IN | MESSAGES_OUT | TOOL_CONTENT | {"error"}
TEXT_SETTINGS = [
    "FI_HIDE_INPUT_TEXT", "FI_HIDE_INPUT_MESSAGES", "FI_HIDE_OUTPUT_TEXT", "FI_HIDE_OUTPUT_MESSAGES",
]
# fi-instrumentation-otel 1.1.0 does not hide these fields; 1.2.2 and newer do.
OLD_CORE = TraceConfig(hide_inputs=True).mask("gen_ai.system_instructions", "x") == "x"
# A core newer than 1.5.2 hides the system instructions with the input text and input message settings too.
INPUT_TEXT_HIDES_SYSTEM = TraceConfig(hide_input_text=True).mask("gen_ai.system_instructions", "x") != "x"
SYSTEM = {"system"} if INPUT_TEXT_HIDES_SYSTEM else set()


@pytest.fixture(autouse=True)
def no_settings(monkeypatch):
    for name in list(os.environ):
        if name.startswith("FI_"):
            monkeypatch.delenv(name)


def exported(monkeypatch, *settings):
    """The kinds of content that arrive with these settings."""
    for setting in settings:
        monkeypatch.setenv(setting, "true")
    mapped, other = InMemorySpanExporter(), InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MappedSpanExporter(mapped)))
    provider.add_span_processor(SimpleSpanProcessor(other))
    tracer = provider.get_tracer("pipecat")
    for name, attributes in SPANS.items():
        with tracer.start_as_current_span(name, attributes=attributes):
            pass
    with pytest.raises(ValueError), tracer.start_as_current_span("fails"):
        raise ValueError("<error>")
    provider.shutdown()
    kinds, original = (
        set(re.findall(r"<(\w+)>", "".join(span.to_json() for span in memory.get_finished_spans())))
        for memory in (mapped, other)
    )
    assert original == CONTENT | ALWAYS  # another exporter has the original spans
    assert kinds >= ALWAYS
    return kinds - ALWAYS


def test_everything_is_exported_without_a_setting(monkeypatch):
    assert exported(monkeypatch) == CONTENT


def test_both_settings_remove_all_content(monkeypatch):
    assert "**both** `FI_HIDE_INPUTS` and `FI_HIDE_OUTPUTS`" in PRIVACY
    assert "1.2.2 or newer" in PRIVACY
    remaining = TOOL_CONTENT if OLD_CORE else set()
    assert exported(monkeypatch, "FI_HIDE_INPUTS", "FI_HIDE_OUTPUTS") == remaining


def test_one_setting_leaves_the_other_side(monkeypatch):
    remaining = MESSAGES_OUT | (TOOL_CONTENT if OLD_CORE else {"result"})
    assert exported(monkeypatch, "FI_HIDE_INPUTS") == remaining


def test_the_text_and_message_settings_leave_tools_and_system_instructions(monkeypatch):
    assert all(f"`{setting}`" in PRIVACY for setting in TEXT_SETTINGS)
    assert exported(monkeypatch, *TEXT_SETTINGS) == TOOL_CONTENT - SYSTEM


@pytest.mark.parametrize("setting", TEXT_SETTINGS)
def test_each_text_and_message_setting_hides_its_side(monkeypatch, setting):
    hidden = MESSAGES_IN | SYSTEM if "INPUT" in setting else MESSAGES_OUT
    assert exported(monkeypatch, setting) == CONTENT - hidden - {"error"}


def test_error_details_alone(monkeypatch):
    assert "`FI_HIDE_ERROR_DETAILS`" in PRIVACY
    assert exported(monkeypatch, "FI_HIDE_ERROR_DETAILS") == CONTENT - {"error"}
