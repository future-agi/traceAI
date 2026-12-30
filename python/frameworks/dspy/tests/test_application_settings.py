"""The DSPy settings are the application's: tracing neither needs nor changes them."""

import asyncio
import importlib.util
import os
import subprocess
import sys
from threading import Thread

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import dspy
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_dspy import DSPyInstrumentor

if importlib.util.find_spec("dspy.utils.callback") is None:
    pytest.skip("this DSPy release has no callbacks", allow_module_level=True)

from dspy.utils import callback
from dspy.utils.callback import BaseCallback


class Local(dspy.Module):
    def forward(self, question):
        return dspy.Prediction(answer=question)

    async def aforward(self, question):
        await asyncio.sleep(0)
        return dspy.Prediction(answer=question)


class Own(BaseCallback):
    """An application callback that adds something to the span of the current call."""

    def on_module_start(self, call_id, instance, inputs):
        trace.get_current_span().set_attribute("own.start", instance.name)

    def on_module_end(self, call_id, outputs, exception=None):
        trace.get_current_span().set_attribute("own.end", outputs.answer)


class Named(Local):
    def __init__(self, name, inner=None):
        super().__init__()
        self.name = name
        self.inner = inner

    def forward(self, question):
        if self.inner is not None:
            self.inner(question=question)
        return dspy.Prediction(answer=self.name)


@pytest.fixture
def tracing():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = DSPyInstrumentor()
    dspy.configure(callbacks=[])
    yield instrumentor, provider, exporter
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
    dspy.configure(callbacks=[])


def run_in_thread(function, **kwargs):
    errors = []

    def run():
        try:
            function(**kwargs)
        except Exception as error:
            errors.append(error)

    thread = Thread(target=run)
    thread.start()
    thread.join()
    assert not errors


def test_callbacks_configured_after_instrument(tracing):
    instrumentor, provider, exporter = tracing
    instrumentor.instrument(tracer_provider=provider)
    for callbacks in ([BaseCallback()], []):
        exporter.clear()
        dspy.configure(callbacks=callbacks)
        Local()(question="q")
        assert [span.name for span in exporter.get_finished_spans()] == ["Local.forward"]
        assert dspy.settings.callbacks == callbacks


def test_callbacks_of_a_context(tracing):
    instrumentor, provider, exporter = tracing
    instrumentor.instrument(tracer_provider=provider)
    with dspy.context(callbacks=[BaseCallback()]):
        Local()(question="q")
    assert [span.name for span in exporter.get_finished_spans()] == ["Local.forward"]


def test_application_reads_and_extends_its_own_list(tracing):
    instrumentor, provider, exporter = tracing
    first, second = BaseCallback(), BaseCallback()
    dspy.configure(callbacks=[first])
    instrumentor.instrument(tracer_provider=provider)
    assert dspy.settings.get("callbacks") == dspy.settings.callbacks == [first]
    dspy.settings.get("callbacks").append(second)
    assert dspy.settings.callbacks == [first, second]
    dspy.configure(callbacks=dspy.settings.get("callbacks") + [BaseCallback()])
    Local()(question="q")
    assert [span.name for span in exporter.get_finished_spans()] == ["Local.forward"]


@pytest.mark.parametrize("placement", ["before", "after", "instance"])
@pytest.mark.parametrize("is_async", [False, True])
def test_own_callback_finds_the_span_of_its_call(tracing, placement, is_async):
    if is_async and not hasattr(dspy.Module, "acall"):
        pytest.skip("this DSPy release has no acall")
    instrumentor, provider, exporter = tracing
    if placement == "before":
        dspy.configure(callbacks=[Own()])
    instrumentor.instrument(tracer_provider=provider)
    if placement == "after":
        dspy.configure(callbacks=[Own()])
    inner = Named("inner")
    outer = Named("outer", inner)
    if placement == "instance":
        inner.callbacks = outer.callbacks = [Own()]
    if is_async:
        assert asyncio.run(inner.acall(question="inner")).answer == "inner"
        expected = [("inner", "inner")]
    else:
        outer(question="q")
        expected = [("inner", "inner"), ("outer", "outer")]
    spans = exporter.get_finished_spans()
    found = [(s.attributes.get("own.start"), s.attributes.get("own.end")) for s in spans]
    assert found == expected


def test_instrument_and_uninstrument_in_another_thread(tracing):
    instrumentor, provider, exporter = tracing
    run_in_thread(instrumentor.instrument, tracer_provider=provider)
    Local()(question="q")
    assert [span.name for span in exporter.get_finished_spans()] == ["Local.forward"]
    exporter.clear()
    run_in_thread(instrumentor.uninstrument)
    Local()(question="q")
    assert exporter.get_finished_spans() == ()


@pytest.mark.skipif(
    not hasattr(callback, "callback_context"),
    reason="this DSPy release cannot pickle an adapter class of the application",
)
def test_adapter_class_pickled_in_another_process(tracing, tmp_path):
    import cloudpickle

    # Only a class from another process is rebuilt; its own process returns the original.
    program = """
import sys
import cloudpickle
import dspy

class OwnAdapter(dspy.ChatAdapter):
    def format(self, signature, demos, inputs):
        return [{"role": "user", "content": inputs["question"]}]

with open(sys.argv[1], "wb") as file:
    cloudpickle.dump(OwnAdapter(), file)
"""
    path = tmp_path / "adapter.pkl"
    done = subprocess.run(
        [sys.executable, "-c", program, str(path)], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    adapter = cloudpickle.loads(path.read_bytes())
    instrumentor, provider, exporter = tracing
    instrumentor.instrument(tracer_provider=provider)
    dspy.configure(callbacks=[BaseCallback()])
    messages = adapter.format(dspy.Signature("question -> answer"), [], {"question": "q"})
    assert messages == [{"role": "user", "content": "q"}]
    assert [span.name for span in exporter.get_finished_spans()] == ["OwnAdapter.format"]


def test_the_application_configures_dspy_first_in_another_thread():
    # A process of its own: DSPy remembers the first thread that configured it.
    program = """
from threading import Thread
import dspy
from traceai_dspy import DSPyInstrumentor

DSPyInstrumentor().instrument()

def configure():
    dspy.configure(max_errors=3)
    print("configured")

thread = Thread(target=configure)
thread.start()
thread.join()
"""
    done = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=120
    )
    assert "configured" in done.stdout, done.stderr
