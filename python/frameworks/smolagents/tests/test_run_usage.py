"""The tokens of a run are marked as a summary when its model spans have them too."""

import pytest
import smolagents
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from smolagents import CodeAgent, models
from smolagents.models import ChatMessage, Model
from traceai_smolagents import SmolagentsInstrumentor

TokenUsage = getattr(smolagents.monitoring, "TokenUsage", None)
if TokenUsage is None:
    pytest.skip("this release has no usage on its messages", allow_module_level=True)
MARK = "fi.usage.contribution"


def answer(messages):
    if "call-the-helper" in str(messages) and "helper-result" not in str(messages):
        return "Thought: x\n<code>\nfinal_answer(helper('helper-result'))\n</code>"
    return "Thought: x\n<code>\nfinal_answer('done')\n</code>"


class ProviderModel(Model):
    """Stands in for a model class of the SDK, which the instrumentor wraps."""

    def generate(self, messages, **kwargs):
        return ChatMessage(role="assistant", content=answer(messages), token_usage=TokenUsage(100, 50))

    def generate_stream(self, messages, **kwargs):
        yield models.ChatMessageStreamDelta(content=answer(messages))
        yield models.ChatMessageStreamDelta(content="", token_usage=TokenUsage(100, 50))


@pytest.fixture
def spans(monkeypatch):
    # The instrumentor wraps the model classes that the package exports.
    monkeypatch.setattr(smolagents, "ProviderModel", ProviderModel, raising=False)
    exporter, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = SmolagentsInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    yield exporter.get_finished_spans
    instrumentor.uninstrument()


def tokens_counted(finished):
    """What a total over all spans has, as the platform adds them up."""
    return sum(s.attributes.get("gen_ai.usage.total_tokens", 0) for s in finished
               if s.attributes.get(MARK) != "none")


def make_agent(**kwargs):
    return CodeAgent(tools=[], model=ProviderModel(), verbosity_level=0, **kwargs)


def test_a_run_counts_its_requests_once(spans):
    agent = make_agent()
    agent.run("one")
    (run,) = [s for s in spans() if s.name == "CodeAgent.run"]
    assert run.attributes["gen_ai.usage.total_tokens"] == 150
    assert run.attributes[MARK] == "none"
    assert tokens_counted(spans()) == 150


def test_a_run_that_goes_on_counts_its_own_requests(spans):
    agent = make_agent()
    agent.run("one")
    agent.run("two", reset=False)
    assert tokens_counted(spans()) == 300


def test_an_agent_that_calls_another_one(spans):
    helper = make_agent(name="helper", description="helps")
    make_agent(managed_agents=[helper]).run("call-the-helper")
    requests = [s for s in spans() if s.name.startswith("ProviderModel")]
    assert len(requests) > 1
    assert tokens_counted(spans()) == 150 * len(requests)


def test_a_streamed_run(spans):
    if "stream_outputs" not in CodeAgent.__init__.__code__.co_varnames:
        pytest.skip("this release does not stream model outputs")
    for _ in make_agent(stream_outputs=True).run("one", stream=True):
        pass
    assert tokens_counted(spans()) == 150


class OwnModel(Model):
    """A model class of the application, which has no span."""

    def generate(self, messages, **kwargs):
        return ChatMessage(role="assistant", content=answer(messages), token_usage=TokenUsage(700, 70))


class ModelAroundAnother(Model):
    def generate(self, messages, **kwargs):
        return self.inner.generate(messages)


def test_a_run_whose_model_has_no_span_keeps_its_tokens(spans):
    CodeAgent(tools=[], model=OwnModel(), verbosity_level=0).run("one")
    assert not [s for s in spans() if s.attributes["gen_ai.span.kind"] == "LLM"]
    assert tokens_counted(spans()) == 770


@pytest.mark.parametrize("own_model", [True, False])
def test_a_callback_that_asks_another_model(spans, own_model):
    other = ProviderModel()
    agent = CodeAgent(tools=[], model=OwnModel() if own_model else ProviderModel(), verbosity_level=0,
                      step_callbacks=[lambda step, agent=None: other.generate([]) and None])
    agent.run("one")
    asked = [s for s in spans() if s.name.startswith("ProviderModel")]
    assert tokens_counted(spans()) == 150 * len(asked) + (770 if own_model else 0)


def test_a_model_class_around_one_with_spans(spans):
    model = ModelAroundAnother()
    model.inner = ProviderModel()
    agent = CodeAgent(tools=[], model=model, verbosity_level=0)
    agent.run("one")
    agent.run("two", reset=False)
    assert tokens_counted(spans()) == 300
