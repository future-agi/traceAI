"""`hide_input_images` applies to a list of content parts that a package records as one value."""

import json

import pytest

from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

CONTENT = "gen_ai.input.messages.0.message.content"
DATA = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="
URL = "https://images.example.com/picture.png"
TEXT = {"type": "text", "text": "What is in this image?"}
PARTS = {
    "openai": lambda image: {"type": "image_url", "image_url": {"url": image}},
    "responses": lambda image: {"type": "input_image", "image_url": image},
    "anthropic": lambda image: {"type": "image", "source": {"type": "url", "url": image}},
    "gemini": lambda image: {"inline_data": {"mime_type": "image/png", "data": image}},
    "bedrock": lambda image: {"image": {"format": "png", "source": {"bytes": image}}},
    "file": lambda image: {"type": "file", "mediaType": "image/png", "data": image},
}


@pytest.fixture
def config():
    # The size limit for base64 images is off, so that only the setting under test acts.
    return TraceConfig(hide_input_images=True, base64_image_max_length=100_000)


@pytest.mark.parametrize("image", [DATA, URL], ids=["data", "url"])
@pytest.mark.parametrize("form", sorted(PARTS))
def test_json_content_keeps_its_text_and_loses_its_images(config, form, image):
    recorded = config.mask(CONTENT, json.dumps([TEXT, PARTS[form](image)]))
    assert image not in recorded
    assert TEXT in json.loads(recorded)


@pytest.mark.parametrize("image", [DATA, URL], ids=["data", "url"])
@pytest.mark.parametrize("form", sorted(PARTS))
def test_content_written_with_str_keeps_its_text_and_loses_its_images(config, form, image):
    recorded = config.mask(CONTENT, str([TEXT, PARTS[form](image)]))
    assert image not in recorded
    assert TEXT["text"] in recorded


@pytest.mark.parametrize("image", [DATA, URL], ids=["data", "url"])
@pytest.mark.parametrize("form", ["openai", "responses", "anthropic", "gemini"])
def test_content_that_cannot_be_read_is_redacted(config, form, image):
    cut = str([PARTS[form](image), TEXT])[:-4]
    with_repr = f"[{PARTS[form](image)}, <object at 0x1>]"
    assert config.mask(CONTENT, cut) == config.mask(CONTENT, with_repr) == REDACTED_VALUE


@pytest.mark.parametrize("sequence", [list, tuple])
@pytest.mark.parametrize("form", sorted(PARTS))
def test_a_list_of_parts_keeps_its_text_and_loses_its_images(config, form, sequence):
    recorded = config.mask(CONTENT, sequence([TEXT, PARTS[form](URL)]))
    assert URL not in str(recorded)
    assert TEXT in recorded


@pytest.mark.parametrize("image", [DATA, URL], ids=["data", "url"])
def test_messages_recorded_as_one_value(config, image):
    messages = [{"role": "user", "content": [TEXT, PARTS["openai"](image)]}]
    recorded = json.loads(config.mask("gen_ai.input.messages", json.dumps(messages)))
    assert recorded == [{"role": "user", "content": [TEXT]}]


def test_an_image_inside_text(config):
    assert config.mask(CONTENT, f"before {DATA} after") == f"before {REDACTED_VALUE} after"


@pytest.mark.parametrize(
    "text",
    [
        "Describe the image, please.",
        "Is 'image' a word?",
        '{"question": "which image format is smaller?"}',
        '"a quoted image"',
        json.dumps([TEXT]),
    ],
)
def test_text_without_an_image_is_unchanged(config, text):
    recorded = config.mask(CONTENT, text)
    assert recorded == text or json.loads(recorded) == json.loads(text)


def test_content_is_unchanged_when_the_setting_is_off():
    content = json.dumps([TEXT, PARTS["openai"](URL)])
    assert TraceConfig().mask(CONTENT, content) == content


def test_output_messages_are_not_input(config):
    content = json.dumps([PARTS["openai"](URL)])
    assert config.mask("gen_ai.output.messages.0.message.content", content) == content


def test_the_setting_applies_to_an_exported_span(config):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with FITracer(provider.get_tracer("test"), config).start_as_current_span("chat") as span:
        span.set_attribute(CONTENT, json.dumps([TEXT, PARTS["openai"](URL)]))
    provider.shutdown()
    exported = exporter.get_finished_spans()[0].to_json()
    assert URL not in exported
    assert "What is in this" in exported
