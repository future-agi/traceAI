"""A LiteLLM request has one model span, and all other tracing goes on inside it."""

import asyncio
import json
import sys
from _thread import start_new_thread
from contextvars import copy_context
from functools import partial
from threading import Thread
from time import monotonic, sleep

import httpx
import litellm
import pytest
from litellm.integrations.custom_logger import CustomLogger
from litellm.llms.custom_llm import CustomLLMError
from openai import APIError, AsyncOpenAI, OpenAI
from openai.resources.chat.completions import AsyncCompletions, Completions
from opentelemetry import context, trace
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from test_lifecycle import MESSAGES, instrument, response  # noqa: F401 - fixture
from wrapt import wrap_function_wrapper


class ReleasedIntegration:
    """Wraps the OpenAI client like the released integrations: it reads only the general switch."""

    def __init__(self):
        self.recorded = 0

    def __call__(self, wrapped, instance, args, kwargs):
        if not context.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            self.recorded += 1
        return wrapped(*args, **kwargs)


ReleasedIntegration.__module__ = "traceai_released"


def web_request(provider):
    """What a web client instrumentation does around a request."""
    assert is_instrumentation_enabled()
    with provider.get_tracer("web").start_as_current_span("POST"):
        pass


def assert_web_requests_inside(exporter, name, count=1):
    *requests, model = exporter.get_finished_spans()
    assert model.name == name
    assert [span.name for span in requests] == ["POST"] * count
    assert {span.parent.span_id for span in requests} == {model.context.span_id}


@pytest.mark.parametrize("streaming", [False, True])
def test_web_request_spans_stay(instrument, streaming):  # noqa: F811
    def completion(**kwargs):
        web_request(provider)
        return stream() if streaming else response()

    def stream():
        web_request(provider)
        yield response()

    with instrument(completion=completion) as (exporter, provider):
        result = litellm.completion(model="m", messages=MESSAGES, stream=streaming)
        if streaming:
            for _ in result:
                assert not trace.get_current_span().get_span_context().is_valid
    assert_web_requests_inside(exporter, "completion", 2 if streaming else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_web_request_spans_stay_in_async_calls(instrument, streaming):  # noqa: F811
    async def acompletion(**kwargs):
        web_request(provider)
        return stream() if streaming else response()

    async def stream():
        web_request(provider)
        yield response()

    with instrument(acompletion=acompletion) as (exporter, provider):
        result = await litellm.acompletion(model="m", messages=MESSAGES, stream=streaming)
        if streaming:
            assert len([chunk async for chunk in result]) == 1
    assert_web_requests_inside(exporter, "acompletion", 2 if streaming else 1)


@pytest.mark.parametrize("openai_first", [False, True])
@pytest.mark.parametrize("client, method", [(OpenAI, "request"), (Completions, "create")])
def test_openai_integration_passes_over_the_request(
    instrument, monkeypatch, openai_first, client, method  # noqa: F811
):
    monkeypatch.setattr(client, method, lambda self: response())
    integration = ReleasedIntegration()

    def completion(**kwargs):
        return getattr(object.__new__(client), method)()

    if openai_first:
        wrap_function_wrapper(client, method, integration)
    with instrument(completion=completion) as (exporter, _):
        if not openai_first:
            wrap_function_wrapper(client, method, integration)
        for _ in range(2):
            litellm.completion(model="m", messages=MESSAGES)
        assert integration.recorded == 0
        completion()
        assert integration.recorded == 1
    assert len(exporter.get_finished_spans()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("client, method", [(AsyncOpenAI, "request"), (AsyncCompletions, "create")])
async def test_async_openai_integration_passes_over_the_request(
    instrument, monkeypatch, client, method  # noqa: F811
):
    async def answer(self):
        return response()

    monkeypatch.setattr(client, method, answer)
    integration = ReleasedIntegration()
    wrap_function_wrapper(client, method, integration)

    async def acompletion(**kwargs):
        return await getattr(object.__new__(client), method)()

    with instrument(acompletion=acompletion) as (exporter, _):
        await litellm.acompletion(model="m", messages=MESSAGES)
        assert integration.recorded == 0
        await acompletion()
        assert integration.recorded == 1
    assert len(exporter.get_finished_spans()) == 1


def test_model_request_of_a_callback_is_recorded(instrument):  # noqa: F811
    callbacks = []

    def completion(**kwargs):
        if kwargs["model"] == "m":
            judge = partial(litellm.completion, model="judge", messages=MESSAGES)
            callbacks.append(partial(copy_context().run, judge))
        return response()

    with instrument(completion=completion) as (exporter, _):
        litellm.completion(model="m", messages=MESSAGES)
        callbacks[0]()
    models = [span.attributes["gen_ai.request.model"] for span in exporter.get_finished_spans()]
    assert models == ["m", "judge"]


@pytest.mark.parametrize("streaming", [False, True])
def test_model_requests_of_a_callback_thread_are_recorded_during_the_call(
    instrument, monkeypatch, streaming  # noqa: F811
):
    """LiteLLM starts a success callback in another thread before a synchronous call returns."""
    monkeypatch.setattr(OpenAI, "request", lambda self: response())
    integration = ReleasedIntegration()
    wrap_function_wrapper(OpenAI, "request", integration)
    client = object.__new__(OpenAI)

    def callback():
        client.request()
        litellm.completion(model="judge", messages=MESSAGES)

    def provider_work():
        client.request()
        thread = Thread(target=copy_context().run, args=(callback,))
        thread.start()
        thread.join()

    def completion(**kwargs):
        if kwargs["model"] == "judge":
            return response()
        if streaming:
            return stream()
        provider_work()
        return response()

    def stream():
        yield response()
        provider_work()

    with instrument(completion=completion) as (exporter, _):
        result = litellm.completion(model="m", messages=MESSAGES, stream=streaming)
        if streaming:
            assert len(list(result)) == 1
    models = [span.attributes["gen_ai.request.model"] for span in exporter.get_finished_spans()]
    assert models == ["judge", "m"]
    assert integration.recorded == 1


@pytest.mark.asyncio
async def test_async_request_in_another_thread_and_a_callback_there(
    instrument, monkeypatch  # noqa: F811
):
    """A copy of the context carries provider work. The OpenTelemetry context alone, from its
    threading integration, reaches callbacks too."""
    monkeypatch.setattr(OpenAI, "request", lambda self: response())
    integration = ReleasedIntegration()
    wrap_function_wrapper(OpenAI, "request", integration)
    client = object.__new__(OpenAI)
    recorded = []

    def in_thread(function, *args):
        thread = Thread(target=function, args=args)
        thread.start()
        thread.join()
        recorded.append(integration.recorded)

    def callback(current):
        context.attach(current)
        client.request()

    async def acompletion(**kwargs):
        in_thread(copy_context().run, client.request)
        in_thread(callback, context.get_current())
        return response()

    with instrument(acompletion=acompletion):
        await litellm.acompletion(model="m", messages=MESSAGES)
    assert recorded == [0, 1]


CHAT = {
    "id": "synthetic", "object": "chat.completion", "created": 1, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


def respond(request):
    failing = json.loads(request.content)["model"] == "fails"
    return httpx.Response(500 if failing else 200, json={"error": {"message": "no"}} if failing else CHAT)


@pytest.fixture
def provider_requests(monkeypatch, instrument):  # noqa: F811
    """The real SDKs on a local transport, with an integration of the OpenAI client."""
    integration = ReleasedIntegration()
    monkeypatch.setattr(OpenAI, "request", OpenAI.request)
    wrap_function_wrapper(OpenAI, "request", integration)
    client = OpenAI(api_key="synthetic", max_retries=0,
                    http_client=httpx.Client(transport=httpx.MockTransport(respond)))
    for name in ("callbacks", "success_callback", "failure_callback", "input_callback"):
        monkeypatch.setattr(litellm, name, [])
    with instrument() as (exporter, _):
        yield exporter, integration, client
    client.close()


def models_of(exporter):
    return sorted(span.attributes["gen_ai.request.model"] for span in exporter.get_finished_spans())


@pytest.mark.parametrize("hook, model", [("log_failure_event", "fails"), ("log_pre_api_call", "m")])
@pytest.mark.parametrize("through", ["litellm", "openai"])
def test_model_request_of_a_callback_inside_the_call_is_recorded(provider_requests, hook, model, through):
    exporter, integration, client = provider_requests
    asked = []

    def ask(self, *args, **kwargs):
        if asked:
            return
        asked.append(1)
        if through == "litellm":
            litellm.completion(model="openai/judge", messages=MESSAGES, client=client)
        else:
            client.chat.completions.create(model="judge", messages=MESSAGES)

    litellm.callbacks = [type("Callback", (CustomLogger,), {hook: ask})()]
    try:
        litellm.completion(model=f"openai/{model}", messages=MESSAGES, client=client, num_retries=0)
    except APIError:
        assert model == "fails"
    assert asked
    # The own request of the call is never counted again, also not after the callback.
    judge = ["openai/judge"] if through == "litellm" else []
    assert models_of(exporter) == sorted([f"openai/{model}", *judge])
    assert integration.recorded == (0 if through == "litellm" else 1)


@pytest.mark.parametrize("streaming", [False, True])
def test_model_requests_of_an_own_provider_class_are_recorded(provider_requests, monkeypatch, streaming):
    exporter, integration, client = provider_requests

    class Own(litellm.CustomLLM):
        def completion(self, *args, **kwargs):
            client.chat.completions.create(model="m", messages=MESSAGES)
            return litellm.completion(model="openai/behind", messages=MESSAGES, client=client)

        def streaming(self, *args, **kwargs):
            answer = self.completion()
            yield {"text": answer.choices[0].message.content, "is_finished": True, "finish_reason": "stop",
                   "index": 0, "tool_use": None, "usage": None}

    monkeypatch.setattr(litellm, "custom_provider_map", [{"provider": "own", "custom_handler": Own()}])
    result = litellm.completion(model="own/front", messages=MESSAGES, stream=streaming)
    if streaming:
        assert "".join(chunk.choices[0].delta.content or "" for chunk in result) == "ok"
    assert models_of(exporter) == ["openai/behind", "own/front"]
    assert integration.recorded == 1


class Answering(litellm.CustomLLM):
    """An own provider class that asks a second model for each answer, and can fail first."""

    def __init__(self, client):
        super().__init__()
        self.client = client
        self.failures = 0
        self.asked = 0

    def completion(self, *args, **kwargs):
        self.asked += 1
        litellm.completion(model="openai/judge", messages=MESSAGES, client=self.client)
        if self.failures:
            self.failures -= 1
            raise CustomLLMError(status_code=500, message="not now")
        return response()

    async def acompletion(self, *args, **kwargs):
        return self.completion()

    def streaming(self, *args, **kwargs):
        self.completion()
        yield {"text": "hello", "is_finished": True, "finish_reason": "stop", "index": 0,
               "tool_use": None, "usage": None}

    async def astreaming(self, *args, **kwargs):
        for part in self.streaming():
            yield part


@pytest.fixture
def own(provider_requests, monkeypatch):
    own = Answering(provider_requests[2])
    monkeypatch.setattr(litellm, "custom_provider_map", [{"provider": "own", "custom_handler": own}])
    # LiteLLM makes the client of a fallback itself.
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(litellm, "client_session", httpx.Client(transport=transport))
    monkeypatch.setattr(litellm, "aclient_session", httpx.AsyncClient(transport=transport))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    for name in ("OPENAI_API_BASE", "OPENAI_BASE_URL"):
        monkeypatch.setenv(name, "https://provider.invalid/v1")
    return own


def ask(name, asynchronous, **request):
    if not asynchronous:
        result = getattr(litellm, name)(**request)
        return list(result) if request.get("stream") else result

    async def call():
        result = await getattr(litellm, f"a{name}")(**request)
        return [part async for part in result] if request.get("stream") else result

    return asyncio.run(call())


@pytest.mark.skipif(not hasattr(litellm, "responses"), reason="LiteLLM without the Responses API")
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_response_of_an_own_provider_class_has_one_span(provider_requests, own, asynchronous, streaming):
    exporter, _, _ = provider_requests
    try:
        ask("responses", asynchronous, model="own/front", input="hi", stream=streaming)
    except litellm.APIConnectionError as error:
        if "is not a valid LlmProviders" in str(error):
            pytest.skip("LiteLLM without own provider classes in the Responses API")
        raise
    assert own.asked == 1
    # The request that the class makes itself has its span too.
    assert models_of(exporter) == ["openai/judge", "own/front"]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("failures, options, requests", [
    (0, {"fallbacks": ["own/second"]}, 1),
    (1, {"fallbacks": ["own/second"]}, 2),
    (1, {"num_retries": 1}, 2),
    (1, {"fallbacks": ["openai/m"]}, 1),
], ids=["no failure", "fallback", "retry", "fallback to another provider"])
def test_retries_and_fallbacks_of_an_own_provider_class_have_one_span(
    provider_requests, own, asynchronous, failures, options, requests
):
    exporter, integration, _ = provider_requests
    if asynchronous and "fallbacks" in options and not hasattr(litellm, "responses"):
        pytest.skip("LiteLLM without fallbacks of async calls")
    own.failures = failures
    ask("completion", asynchronous, model="own/front", messages=MESSAGES, **options)
    assert own.asked == requests
    assert models_of(exporter) == ["openai/judge"] * requests + ["own/front"]
    assert integration.recorded == 0


@pytest.mark.parametrize("asynchronous", [False, True])
def test_an_own_provider_class_as_a_fallback_keeps_its_requests(provider_requests, own, asynchronous):
    exporter, integration, _ = provider_requests
    if asynchronous and not hasattr(litellm, "responses"):
        pytest.skip("LiteLLM without fallbacks of async calls")
    ask("completion", asynchronous, model="openai/fails", messages=MESSAGES, max_retries=0, fallbacks=["own/second"])
    assert own.asked == 1
    assert models_of(exporter) == ["openai/fails", "openai/judge"]
    assert integration.recorded == 0


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("options", [{}, {"fallbacks": ["own/second"]}], ids=["direct", "with fallbacks"])
def test_an_own_provider_class_that_asks_a_router_keeps_its_requests(
    provider_requests, own, monkeypatch, asynchronous, options
):
    exporter, integration, client = provider_requests
    if asynchronous and options and not hasattr(litellm, "responses"):
        pytest.skip("LiteLLM without fallbacks of async calls")
    router = litellm.Router(
        model_list=[{"model_name": "judge", "litellm_params": {"model": "openai/judge", "api_key": "synthetic"}}],
        num_retries=0,
    )

    def completion(*args, **kwargs):
        router.completion("judge", MESSAGES, client=client)
        return response()

    async def acompletion(*args, **kwargs):
        transport = httpx.MockTransport(respond)
        async with AsyncOpenAI(api_key="synthetic", http_client=httpx.AsyncClient(transport=transport)) as client:
            await router.acompletion("judge", MESSAGES, client=client)
        return response()

    monkeypatch.setattr(own, "completion", completion)
    monkeypatch.setattr(own, "acompletion", acompletion)
    ask("completion", asynchronous, model="own/front", messages=MESSAGES, **options)
    assert models_of(exporter) == ["openai/judge", "own/front"]
    assert integration.recorded == 0


@pytest.mark.parametrize("model, recorded", [
    ("openai/m", ["openai/m"]), ("own/front", ["openai/judge", "own/front"]),
])
def test_a_call_without_a_python_caller_is_sent_and_recorded(provider_requests, own, monkeypatch, model, recorded):
    exporter, _, _ = provider_requests
    errors = []
    monkeypatch.setattr(sys, "unraisablehook", lambda failure: errors.append(failure.exc_value))
    # The function of LiteLLM is the first Python frame of the thread, as in a greenlet or an exit hook.
    start_new_thread(litellm.completion, (), {"model": model, "messages": MESSAGES})
    deadline = monotonic() + 30
    while model not in models_of(exporter) and not errors and monotonic() < deadline:
        sleep(0.02)
    assert not errors
    assert models_of(exporter) == recorded


def test_nested_litellm_call_has_one_span(instrument):  # noqa: F811
    with instrument(
        completion=lambda **kwargs: response(),
        text_completion=lambda **kwargs: litellm.completion(model="m", messages=MESSAGES),
    ) as (exporter, _):
        litellm.text_completion(model="m", prompt="hi")
    (span,) = exporter.get_finished_spans()
    assert span.name == "text_completion"
