"""Adapter classes of the application work as without tracing: the same answer and the same number of model requests."""

import importlib.util
import os
from collections import Counter

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from traceai_dspy import DSPyInstrumentor

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("dspy.utils.callback") is None,
    reason="this DSPy has no callbacks",
)


def adapters():
    class Empty(dspy.ChatAdapter):
        pass

    class OwnFormat(dspy.ChatAdapter):
        def format(self, *args, **kwargs):
            return super().format(*args, **kwargs)

    class OwnParse(dspy.ChatAdapter):
        def parse(self, *args, **kwargs):
            return super().parse(*args, **kwargs)

    class Child(Empty):
        pass

    class ChildOfOwnFormat(OwnFormat):
        pass

    return {kind.__name__: kind for kind in (Empty, OwnFormat, OwnParse, Child, ChildOfOwnFormat)}


BEFORE = adapters()


def ask(adapter):
    from dspy.utils.dummies import DummyLM

    lm = DummyLM([{"answer": "fine"}] * 4)
    with dspy.context(lm=lm, adapter=adapter()):
        answer = dspy.Predict("question -> answer")(question="q").answer
    return answer, len(lm.history)


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    yield lambda: Counter(span.name for span in exporter.get_finished_spans())
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
    provider.shutdown()


@pytest.mark.parametrize("made", ["before", "after"])
@pytest.mark.parametrize("name", BEFORE)
def test_an_adapter_of_the_application(spans, made, name):
    adapter = (BEFORE if made == "before" else adapters())[name]
    assert ask(adapter) == ("fine", 1)
    names = spans()
    assert names[f"{name}.format"] >= 1 and names[f"{name}.parse"] >= 1
    assert names["DummyLM.__call__"] == 1


@pytest.mark.parametrize("name", BEFORE)
def test_an_adapter_made_while_tracing_works_after_it(spans, name):
    adapter = adapters()[name]
    DSPyInstrumentor().uninstrument()
    assert ask(adapter) == ask(BEFORE[name]) == ("fine", 1)
    assert not spans()


def test_a_callback_of_the_application_sees_each_step(spans):
    from dspy.utils.callback import BaseCallback

    class Steps(BaseCallback):
        def __init__(self):
            self.seen = []

        def on_adapter_format_start(self, call_id, instance, inputs):
            self.seen.append(("format", type(instance).__name__))

        def on_adapter_parse_end(self, call_id, outputs, exception=None):
            self.seen.append(("parse", exception))

    steps = Steps()
    with dspy.context(callbacks=[*dspy.settings.callbacks, steps]):
        assert ask(adapters()["Empty"]) == ("fine", 1)
    assert set(steps.seen) == {("format", "Empty"), ("parse", None)}
