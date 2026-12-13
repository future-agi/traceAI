"""Caller-supplied document ids (``index``, ``delete``) follow the input hide settings; result ids and scores
returned by ``search`` follow the output hide settings. Sync and async clients both."""
import asyncio

import pytest
from fi_instrumentation import TraceConfig

from traceai_elasticsearch import ElasticsearchInstrumentor

DOC_ID = "SENTINEL-DOC-ID-51"
INPUT_FLAGS = ["hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images"]
OUTPUT_FLAGS = ["hide_outputs", "hide_output_messages", "hide_output_text"]
RESULT_KEYS = ("db.vector.results.ids", "db.vector.results.scores", "elasticsearch.top_score")


def _writes(provider, exporter, clients, config, asynchronous):
    """Run ``index`` then ``delete`` with a sentinel id; return the spans by name and a dump of every span."""
    client, make_async = clients
    instrumentor = ElasticsearchInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    try:
        if asynchronous:
            async def run():
                async_client = make_async()
                try:
                    await async_client.index(index="docs", id=DOC_ID, document={"title": "doc"})
                    await async_client.delete(index="docs", id=DOC_ID)
                finally:
                    await async_client.close()

            asyncio.run(run())
        else:
            client.index(index="docs", id=DOC_ID, document={"title": "doc"})
            client.delete(index="docs", id=DOC_ID)
    finally:
        instrumentor.uninstrument()
    spans = exporter.get_finished_spans()
    dump = repr([(dict(s.attributes), [(e.name, dict(e.attributes or {})) for e in s.events], s.status.description)
                 for s in spans])
    return {s.name: dict(s.attributes) for s in spans}, dump


def _search(provider, exporter, clients, config, asynchronous):
    client, make_async = clients
    instrumentor = ElasticsearchInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    try:
        if asynchronous:
            async def run():
                async_client = make_async()
                try:
                    await async_client.search(index="docs", query={"match_all": {}})
                finally:
                    await async_client.close()

            asyncio.run(run())
        else:
            client.search(index="docs", query={"match_all": {}})
    finally:
        instrumentor.uninstrument()
    spans = exporter.get_finished_spans()
    assert len(spans) == 1, [s.name for s in spans]
    return dict(spans[0].attributes)


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("flag", INPUT_FLAGS)
def test_input_settings_remove_the_document_id_of_index_and_delete(provider, exporter, clients, flag, asynchronous):
    spans, dump = _writes(provider, exporter, clients, TraceConfig(**{flag: True}), asynchronous)
    assert set(spans) == {"elasticsearch.index", "elasticsearch.delete"}
    for name, attributes in spans.items():
        assert "elasticsearch.document_id" not in attributes, (flag, name)
        # Operation metadata stays.
        assert attributes["db.operation.name"] == name.split(".", 1)[1]
        assert attributes["db.vector.index.name"] == "docs"
    assert DOC_ID not in dump, flag
    assert spans["elasticsearch.index"]["elasticsearch.result"] == "created"
    assert spans["elasticsearch.delete"]["elasticsearch.result"] == "deleted"


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_the_document_id_is_recorded_when_no_hide_setting_is_on(provider, exporter, clients, asynchronous):
    spans, _ = _writes(provider, exporter, clients, TraceConfig(), asynchronous)
    assert spans["elasticsearch.index"]["elasticsearch.document_id"] == DOC_ID
    assert spans["elasticsearch.delete"]["elasticsearch.document_id"] == DOC_ID


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("flag", OUTPUT_FLAGS)
def test_output_settings_keep_the_caller_supplied_document_id(provider, exporter, clients, flag, asynchronous):
    spans, _ = _writes(provider, exporter, clients, TraceConfig(**{flag: True}), asynchronous)
    assert spans["elasticsearch.index"]["elasticsearch.document_id"] == DOC_ID, flag
    assert spans["elasticsearch.delete"]["elasticsearch.document_id"] == DOC_ID, flag


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("flag", OUTPUT_FLAGS)
def test_output_settings_remove_result_ids_and_scores(provider, exporter, clients, flag, asynchronous):
    attributes = _search(provider, exporter, clients, TraceConfig(**{flag: True}), asynchronous)
    for key in RESULT_KEYS:
        assert key not in attributes, (flag, key)
    assert not any(k.startswith("retrieval.documents") for k in attributes), flag
    assert attributes["db.vector.results.count"] == 2


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("config", [TraceConfig(), TraceConfig(hide_inputs=True)], ids=["default", "hide_inputs"])
def test_result_ids_and_scores_are_recorded_when_no_output_setting_is_on(provider, exporter, clients, config,
                                                                         asynchronous):
    attributes = _search(provider, exporter, clients, config, asynchronous)
    assert list(attributes["db.vector.results.ids"]) == ["d1", "d2"]
    assert list(attributes["db.vector.results.scores"]) == [1.5, 0.5]
    assert attributes["elasticsearch.top_score"] == 1.5
    assert attributes["retrieval.documents.0.document.id"] == "d1"
