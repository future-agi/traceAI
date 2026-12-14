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


def test_vertex_update_span_end_to_end_populates_model_and_enforces_image_privacy():
    from google.cloud.aiplatform_v1.types import Content, GenerateContentRequest, Part, Blob
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from traceai_vertexai._wrapper import _update_span

    req = GenerateContentRequest(
        model="publishers/google/models/gemini-2.5-flash",
        contents=[
            Content(
                role="user",
                parts=[
                    Part(text="describe this"),
                    Part(inline_data=Blob(mime_type="image/png", data=b"x" * 64)),
                ],
            )
        ],
    )
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer(__name__).start_as_current_span("vtx-test") as span:
        _update_span(req, span, TraceConfig(hide_input_images=True))
    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs.get(SpanAttributes.GEN_AI_REQUEST_MODEL) == "publishers/google/models/gemini-2.5-flash"
    assert not any(MessageContentAttributes.MESSAGE_CONTENT_IMAGE in k for k in attrs)

    exporter2 = InMemorySpanExporter()
    provider2 = TracerProvider()
    provider2.add_span_processor(SimpleSpanProcessor(exporter2))
    with provider2.get_tracer(__name__).start_as_current_span("vtx-cap") as span2:
        _update_span(req, span2, TraceConfig(base64_image_max_length=16))
    attrs2 = exporter2.get_finished_spans()[0].attributes
    assert attrs2.get(SpanAttributes.GEN_AI_REQUEST_MODEL) == "publishers/google/models/gemini-2.5-flash"
    img_vals = [v for k, v in attrs2.items() if MessageContentAttributes.MESSAGE_CONTENT_IMAGE in k]
    assert img_vals == [REDACTED_VALUE]
