"""The input settings apply to every field of the run span that holds the input."""

import json
from types import SimpleNamespace

import pytest
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from smolagents import CodeAgent
from smolagents.models import ChatMessage, Model
from traceai_smolagents import SmolagentsInstrumentor
from traceai_smolagents._wrappers import _smolagent_run_attributes

TASK, ARGUMENT, DESCRIPTION = "synthetic-task", "synthetic-argument", "synthetic-description"
TEXT_SETTINGS = ["hide_inputs", "hide_input_messages", "hide_input_text"]


CODE = "final_answer('done')"
# The code block of the current releases and of the earlier ones.
ANSWER = f"Thought: x\n<code>\n{CODE}\n</code>\n```py\n{CODE}\n```<end_code>"


class OfflineModel(Model):
    last_input_token_count = last_output_token_count = 0

    def generate(self, messages, **kwargs):
        return ChatMessage(role="assistant", content=ANSWER)

    __call__ = generate


def _run_span(config=None):
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = SmolagentsInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    try:
        helper = CodeAgent(tools=[], model=OfflineModel(), name="helper", description=DESCRIPTION)
        agent = CodeAgent(tools=[], model=OfflineModel(), managed_agents=[helper], verbosity_level=0)
        # The agent keeps the task of a run, with the arguments in it, for the next one.
        for _ in range(2):
            assert agent.run(TASK, additional_args={"table": ARGUMENT, "rows": 5}) == "done"
    finally:
        instrumentor.uninstrument()
    return [s for s in exporter.get_finished_spans() if s.name == "CodeAgent.run"][-1]


@pytest.mark.parametrize("in_code", [True, False])
@pytest.mark.parametrize("setting", [*TEXT_SETTINGS, "hide_input_images"])
def test_the_task_and_the_arguments_follow_the_input_settings(monkeypatch, setting, in_code):
    if not in_code:
        monkeypatch.setenv("FI_" + setting.upper(), "true")
    span = _run_span(TraceConfig(**{setting: True}) if in_code else None)
    text = json.dumps(dict(span.attributes))
    assert TASK not in text and ARGUMENT not in text
    assert (DESCRIPTION in text) is (setting == "hide_input_images")
    assert span.attributes["smolagents.task"] == "__REDACTED__"
    # The names of the arguments stay.
    assert json.loads(span.attributes["smolagents.additional_args"]) == {
        "table": "__REDACTED__", "rows": "__REDACTED__"}
    assert span.attributes["smolagents.managed_agents.0.name"] == "helper"
    assert span.attributes["output.value"] == "done"


@pytest.mark.parametrize("config", [None, TraceConfig(hide_outputs=True)])
def test_the_input_is_recorded_without_an_input_setting(config):
    attributes = _run_span(config).attributes
    assert TASK in attributes["smolagents.task"]
    assert json.loads(attributes["smolagents.additional_args"]) == {"table": ARGUMENT, "rows": 5}
    assert attributes["smolagents.managed_agents.0.description"] == DESCRIPTION


@pytest.mark.parametrize("setting", TEXT_SETTINGS)
@pytest.mark.parametrize("field", ["additional_prompting", "managed_agent_prompt"])
def test_prompts_of_earlier_releases_follow_the_input_settings(setting, field):
    managed = SimpleNamespace(name="helper", description=DESCRIPTION, **{field: "synthetic-prompt"})
    agent = SimpleNamespace(task=TASK, max_steps=2, tools={}, managed_agents={"helper": managed})
    hidden = dict(_smolagent_run_attributes(agent, {}, TraceConfig(**{setting: True})))
    assert "synthetic" not in json.dumps(hidden)
    shown = dict(_smolagent_run_attributes(agent, {}, TraceConfig()))
    assert shown[f"smolagents.managed_agents.0.{field}"] == "synthetic-prompt"


def test_arguments_that_are_not_a_mapping_are_hidden():
    agent = SimpleNamespace(task="", max_steps=2, tools={}, managed_agents={})
    hidden = dict(_smolagent_run_attributes(
        agent, {"additional_args": [ARGUMENT]}, TraceConfig(hide_inputs=True)))
    assert hidden["smolagents.additional_args"] == "__REDACTED__"
