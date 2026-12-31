"""What a GenerateContent span holds from the request, with the real SDK and a stubbed transport."""

import asyncio
import json

import pytest
from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from google.genai import errors, types
from google.genai.models import AsyncModels, Models
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from traceai_google_genai import GoogleGenAIInstrumentor

SYSTEM = "synthetic system instruction"
ANSWER = types.GenerateContentResponse(
    candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="ok")]))]
)


@pytest.fixture
def traced(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = GoogleGenAIInstrumentor()

    def start(answer, config=None):
        def generate_content(self, *, model, contents, config=None):
            return answer()

        async def async_generate_content(self, *, model, contents, config=None):
            return await answer()

        monkeypatch.setattr(Models, "generate_content", generate_content)
        monkeypatch.setattr(AsyncModels, "generate_content", async_generate_content)
        instrumentor.instrument(tracer_provider=provider, config=config)
        return exporter

    yield start
    instrumentor.uninstrument()
    provider.shutdown()


def only_span(exporter):
    (span,) = exporter.get_finished_spans()
    return span


SYSTEM_FORMS = {
    "object": types.GenerateContentConfig(system_instruction=SYSTEM, temperature=0.5),
    "dict": {"system_instruction": SYSTEM, "temperature": 0.5},
    "content": types.GenerateContentConfig(
        system_instruction=types.Content(parts=[types.Part(text=SYSTEM)]), temperature=0.5
    ),
    "list": types.GenerateContentConfig(system_instruction=[SYSTEM], temperature=0.5),
    "content dict": {"system_instruction": {"parts": [{"text": SYSTEM}]}, "temperature": 0.5},
    "part dict": {"system_instruction": {"text": SYSTEM}, "temperature": 0.5},
    "list of part dicts": {"system_instruction": [{"text": SYSTEM}], "temperature": 0.5},
    "camel case key": {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "temperature": 0.5},
}


@pytest.mark.parametrize("form", sorted(SYSTEM_FORMS))
def test_system_instruction_is_a_message_in_every_form(traced, form, caplog):
    exporter = traced(lambda: ANSWER)
    Models(None).generate_content(model="gemini-test", contents="hi", config=SYSTEM_FORMS[form])
    assert caplog.records == []
    attributes = only_span(exporter).attributes
    parameters = json.loads(attributes[SpanAttributes.GEN_AI_REQUEST_PARAMETERS])
    assert parameters["temperature"] == 0.5
    assert SYSTEM in json.dumps(parameters)
    prefix = f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.0."
    assert attributes[f"{prefix}message.role"] == "system"
    assert SYSTEM in [value for key, value in attributes.items() if key.startswith(prefix)]


@pytest.mark.parametrize("hidden", ["hide_inputs", "hide_input_messages", "hide_input_text"])
@pytest.mark.parametrize("form", sorted(SYSTEM_FORMS))
def test_the_system_message_follows_the_input_settings(traced, hidden, form):
    exporter = traced(lambda: ANSWER, TraceConfig(**{hidden: True}))
    Models(None).generate_content(model="gemini-test", contents="hi", config=SYSTEM_FORMS[form])
    messages = {
        key: value
        for key, value in only_span(exporter).attributes.items()
        if key.startswith(SpanAttributes.GEN_AI_INPUT_MESSAGES)
    }
    assert SYSTEM not in str(messages)


@pytest.mark.parametrize(
    "instruction",
    [
        {"unknown": SYSTEM},
        [{"fileData": {"fileUri": SYSTEM, "mimeType": "text/plain"}}],
        types.File(name="files/1", uri=SYSTEM),
    ],
    ids=["unknown dict", "list of file dicts", "file"],
)
def test_system_instruction_without_readable_text_is_recorded_as_json(traced, instruction):
    exporter = traced(lambda: ANSWER)
    Models(None).generate_content(model="gemini-test", contents="hi", config={"system_instruction": instruction})
    assert SYSTEM in only_span(exporter).attributes[f"{SpanAttributes.GEN_AI_INPUT_MESSAGES}.0.message.content"]


def test_a_request_that_tracing_cannot_read_still_succeeds(traced):
    class UnreadableConfig(types.GenerateContentConfig):
        def model_dump(self, **kwargs):
            raise ValueError("synthetic")

    exporter = traced(lambda: ANSWER)
    answer = Models(None).generate_content(model="gemini-test", contents="hi", config=UnreadableConfig(temperature=0.5))
    assert answer is ANSWER
    assert only_span(exporter).status.status_code is StatusCode.OK


@pytest.mark.parametrize("messages", [1, 80])
def test_failed_request_names_its_model(traced, messages):
    def refuse():
        raise errors.ServerError(500, {"error": {"message": "synthetic error"}}, None)

    exporter = traced(refuse)
    contents = [types.Content(role="user", parts=[types.Part(text="hi")])] * messages
    with pytest.raises(errors.ServerError):
        Models(None).generate_content(model="gemini-test", contents=contents)
    span = only_span(exporter)
    assert span.attributes[SpanAttributes.GEN_AI_REQUEST_MODEL] == "gemini-test"
    assert span.status.status_code is StatusCode.ERROR


def test_cancelled_request_ends_its_span(traced):
    exporter = traced(lambda: asyncio.sleep(60))

    async def run():
        call = asyncio.ensure_future(AsyncModels(None).generate_content(model="gemini-test", contents="hi"))
        await asyncio.sleep(0.05)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(run())
    assert only_span(exporter).status.status_code is StatusCode.ERROR
