import json
from types import SimpleNamespace

from fi_instrumentation.fi_types import MessageContentAttributes, SpanAttributes
from fi_instrumentation.instrumentation.config import REDACTED_VALUE, TraceConfig
from traceai_vertexai._wrapper import _filter_input_images, _parse_part


def test_vertex_parse_part_respects_hide_input_images_and_max_length():
    part = SimpleNamespace(
        text="",
        inline_data=SimpleNamespace(mime_type="image/png", data=b"x" * 64),
        file_data=SimpleNamespace(mime_type="", file_uri=""),
    )
    hidden = dict(_parse_part(part, config=TraceConfig(hide_input_images=True)))
    assert MessageContentAttributes.MESSAGE_CONTENT_IMAGE not in hidden

    capped = dict(_parse_part(part, config=TraceConfig(base64_image_max_length=16)))
    assert capped[MessageContentAttributes.MESSAGE_CONTENT_IMAGE] == REDACTED_VALUE


def test_vertex_filter_input_images_respects_hide_and_cap():
    imgs = ["data:image/png;base64," + ("A" * 64), "gs://bucket/img.jpg"]
    assert _filter_input_images(imgs, TraceConfig(hide_input_images=True)) is None
    assert _filter_input_images(imgs, TraceConfig(hide_inputs=True)) is None
    assert _filter_input_images(imgs, TraceConfig(hide_input_messages=True)) is None
    capped = _filter_input_images(imgs, TraceConfig(base64_image_max_length=32))
    assert capped == [REDACTED_VALUE, "gs://bucket/img.jpg"]
