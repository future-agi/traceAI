"""A Portkey request has one model span, and all other tracing goes on inside it."""

import pytest
from opentelemetry import context
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from test_lifecycle import MODULES, RESPONSE, resource, tracing  # noqa: F401 - fixture
from wrapt import wrap_function_wrapper


def web_request(provider):
    """What a web client instrumentation does around a request."""
    assert is_instrumentation_enabled()
    with provider.get_tracer("web").start_as_current_span("POST"):
        pass


def assert_web_requests_inside(exporter, count=1):
    *requests, model = exporter.get_finished_spans()
    assert model.name == "Completions"
    assert [span.name for span in requests] == ["POST"] * count
    assert {span.parent.span_id for span in requests} == {model.context.span_id}


@pytest.mark.parametrize("kind", MODULES)
@pytest.mark.parametrize("streaming", [False, True])
def test_web_request_spans_stay(tracing, kind, streaming):  # noqa: F811
    provider, exporter, _ = tracing
    obj, params = resource(kind)

    def answer(*args, **kwargs):
        web_request(provider)
        return stream() if streaming else RESPONSE

    def stream():
        web_request(provider)
        yield {"choices": []}

    obj._post = obj.normal_create = obj.stream_create = answer
    result = obj.create(**params, stream=streaming)
    if streaming:
        assert list(result) == [{"choices": []}]
    assert_web_requests_inside(exporter, 2 if streaming else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", MODULES)
async def test_web_request_spans_stay_in_async_calls(tracing, kind):  # noqa: F811
    provider, exporter, _ = tracing
    obj, params = resource(kind, asynchronous=True)

    async def answer(*args, **kwargs):
        web_request(provider)
        return RESPONSE

    obj._post = obj.normal_create = answer
    assert await obj.create(**params) is RESPONSE
    assert_web_requests_inside(exporter)


def test_openai_integration_passes_over_the_request(tracing, monkeypatch):  # noqa: F811
    """Portkey before 1.6 sends through the OpenAI client. Released integrations read only the general switch."""
    openai = pytest.importorskip("openai")
    recorded = []

    class ReleasedIntegration:
        def __call__(self, wrapped, instance, args, kwargs):
            if not context.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
                recorded.append(instance)
            return wrapped(*args, **kwargs)

    ReleasedIntegration.__module__ = "traceai_released"
    monkeypatch.setattr(openai.OpenAI, "request", lambda self: RESPONSE)
    wrap_function_wrapper(openai.OpenAI, "request", ReleasedIntegration())
    client = object.__new__(openai.OpenAI)
    _, exporter, _ = tracing
    obj, params = resource("chat")
    obj._post = obj.normal_create = lambda *args, **kwargs: client.request()
    assert obj.create(**params) is RESPONSE
    assert not recorded
    client.request()
    assert recorded == [client]
    assert len(exporter.get_finished_spans()) == 1
