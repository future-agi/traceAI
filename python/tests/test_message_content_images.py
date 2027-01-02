"""`hide_input_images` applies to a list of content parts that a package records as one value."""

import base64
import hashlib
import json
import textwrap
import warnings

import pytest

from fi_instrumentation import FITracer, TraceConfig
from fi_instrumentation.instrumentation.config import REDACTED_VALUE
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

CONTENT = "gen_ai.input.messages.0.message.content"
PIXELS = base64.b64encode(
    b"\x89PNG\r\n\x1a\n" + b"".join(hashlib.sha256(bytes([i])).digest() for i in range(60))
).decode()
DATA = "data:image/png;base64," + PIXELS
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


class Part:
    """An SDK's own part object: only its repr is recorded."""

    def __init__(self, image):
        self.image = image

    def __repr__(self):
        return f"ImageBlock(type='image', source=Source(type='url', url={self.image!r}))"


@pytest.fixture(params=[32_000, 100_000], ids=["default size limit", "higher size limit"])
def config(request):
    # The images here are smaller than both limits, so only the setting under test removes them.
    return TraceConfig(hide_input_images=True, base64_image_max_length=request.param)


def shows_the_image(recorded):
    flat = str(recorded).replace("\\", "").replace("\n", "").replace(" ", "")
    return URL in flat or any(PIXELS[i:i + 20] in flat for i in range(0, len(PIXELS) - 20, 20))


@pytest.mark.parametrize("image", [DATA, URL], ids=["data", "url"])
@pytest.mark.parametrize("form", sorted(PARTS))
@pytest.mark.parametrize("write", [json.dumps, list, tuple])
def test_content_keeps_its_text_and_loses_its_images(config, write, form, image):
    recorded = config.mask(CONTENT, write([TEXT, PARTS[form](image)]))
    assert not shows_the_image(recorded)
    assert TEXT["text"] in str(recorded)


@pytest.mark.parametrize("form", sorted(PARTS))
def test_content_written_with_str(config, form):
    recorded = config.mask(CONTENT, str([TEXT, PARTS[form](URL)]))
    assert not shows_the_image(recorded)
    assert TEXT["text"] in recorded
    # The image cap replaces such a text as a whole when it holds an embedded image.
    assert not shows_the_image(config.mask(CONTENT, str([TEXT, PARTS[form](DATA)])))


@pytest.mark.parametrize("image", [DATA, URL], ids=["data", "url"])
@pytest.mark.parametrize("form", ["openai", "responses", "anthropic", "gemini"])
def test_content_that_cannot_be_read_is_redacted(config, form, image):
    cut = str([PARTS[form](image), TEXT])[:-4]
    for content in (cut, f"[{PARTS[form](image)}, <object at 0x1>]", str([TEXT, Part(image)])):
        assert not shows_the_image(config.mask(CONTENT, content))


@pytest.mark.parametrize("image", [DATA, URL], ids=["data", "url"])
def test_messages_recorded_as_one_value(config, image):
    messages = [{"role": "user", "content": [TEXT, PARTS["openai"](image)]}]
    recorded = json.loads(config.mask("gen_ai.input.messages", json.dumps(messages)))
    assert recorded == [{"role": "user", "content": [TEXT]}]


LINES = textwrap.wrap(PIXELS, 76)
SVG = "<svg xmlns='http://www.w3.org/2000/svg'><text>private drawing</text></svg>"
EMBEDDED = {
    "one line": DATA,
    "lines": "data:image/png;base64," + "\n".join(LINES),
    "short lines": "data:image/png;base64," + "\r\n".join(textwrap.wrap(PIXELS, 64)),
    "indented": "data:image/png;base64,\n    " + "\n    ".join(LINES),
    "javascript": "data:image/png;base64," + "' +\n  '".join(LINES),
    "space": "data:image/png;base64, " + PIXELS,
    "upper case": "DATA:IMAGE/PNG;BASE64," + PIXELS,
    "svg utf8": "data:image/svg+xml;utf8," + SVG,
    "svg": "data:image/svg+xml," + SVG,
}


@pytest.mark.parametrize("image", EMBEDDED.values(), ids=EMBEDDED.keys())
@pytest.mark.parametrize("prompt", ['Why? <img src="{}">', "![x]({}) and {}", "a {{ background: url({}) }}", "[see] {}"])
def test_no_piece_of_an_image_inside_text_stays(config, prompt, image):
    text = prompt.format(image, image)
    for content in (text, json.dumps(text), json.dumps([{"type": "text", "text": text}])):
        recorded = config.mask(CONTENT, content)
        assert not shows_the_image(recorded)
        assert "private drawing" not in recorded


@pytest.mark.parametrize(
    "text",
    [
        "Describe the image, please.",
        'My upload fails with 415. I send "Content-Type": "image/png". What is wrong?',
        "What does the 'image_url' field do?",
        '[question] Why is {"type": "image"} rejected? See https://docs.example.com',
        '{"containers":[{"name":"web","image":"nginx:1.25"}]}',
        '{"question": "which image format is smaller?","n":1.0e5,"a":[1,2]}',
        '{"image size": 1, "a": 1, "a": 2}',
        '{"properties":{"image_url":{"type":"string"},"mime_type":{"const":"image/png"}}}',
        '{"layers":[{"type":"image","name":"background"}]}',
        "[1, 2]  # image sizes",
        "('image', 1)",
        r"['\d+ image']",
        r'["image \ud83d cut emoji"]',
        '"a quoted image"',
        "[" * 5000 + "image",
        json.dumps([TEXT]),
        str([TEXT]),
    ],
)
def test_text_without_an_image_is_unchanged(config, text):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert config.mask(CONTENT, text) == text


def test_the_text_of_a_single_part_is_not_searched(config):
    text = json.dumps(PARTS["openai"](URL))
    assert config.mask("gen_ai.input.messages.0.message.contents.0.message_content.text", text) == text


def test_half_an_emoji_next_to_an_image_can_be_exported(config):
    content = r'[{"type": "text", "text": "cut \ud83d"}, ' + json.dumps(PARTS["openai"](URL)) + "]"
    recorded = config.mask(CONTENT, content)
    recorded.encode("utf-8")
    assert json.loads(recorded) == [{"type": "text", "text": "cut \ud83d"}]


def test_a_single_image_part_is_redacted(config):
    assert config.mask(CONTENT, json.dumps(PARTS["openai"](URL))) == REDACTED_VALUE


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
