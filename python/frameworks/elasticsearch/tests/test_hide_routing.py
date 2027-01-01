"""Caller-supplied ``routing`` and ``preference`` values in ``gen_ai.request.parameters`` follow the input hide
settings; the other request parameters (``size``, ``refresh`` and so on) are kept. Sync and async clients both."""
import asyncio
import json

import pytest
from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes as A

from traceai_elasticsearch import ElasticsearchInstrumentor

ROUTING = "SENTINEL-ROUTING-tenant-73"
PREFERENCE = "SENTINEL-PREFERENCE-session-29"
INPUT_FLAGS = ["hide_inputs", "hide_input_messages", "hide_input_text", "hide_input_images"]
OUTPUT_FLAGS = ["hide_outputs", "hide_output_messages", "hide_output_text"]


def _run(provider, exporter, clients, config, asynchronous):
    """Run ``search``, ``index`` and ``delete`` with sentinel routing and preference values; return the spans by
    name and a dump of every span."""
    client, make_async = clients
    instrumentor = ElasticsearchInstrumentor()
    instrumentor.instrument(tracer_provider=provider, config=config)
    try:
        if asynchronous:
            async def run():
                async_client = make_async()
                try:
                    await async_client.search(index="docs", query={"match_all": {}}, size=5,
                                              routing=ROUTING, preference=PREFERENCE)
                    await async_client.index(index="docs", id="d1", document={"title": "doc"},
                                             routing=ROUTING, refresh="wait_for")
                    await async_client.delete(index="docs", id="d1", routing=ROUTING)
                finally:
                    await async_client.close()

            asyncio.run(run())
        else:
            client.search(index="docs", query={"match_all": {}}, size=5, routing=ROUTING, preference=PREFERENCE)
            client.index(index="docs", id="d1", document={"title": "doc"}, routing=ROUTING, refresh="wait_for")
            client.delete(index="docs", id="d1", routing=ROUTING)
    finally:
        instrumentor.uninstrument()
    spans = exporter.get_finished_spans()
    dump = repr([(s.name, dict(s.attributes), [(e.name, dict(e.attributes or {})) for e in s.events],
                  s.status.description) for s in spans])
    by_name = {s.name: dict(s.attributes) for s in spans}
    assert set(by_name) == {"elasticsearch.search", "elasticsearch.index", "elasticsearch.delete"}, list(by_name)
    return by_name, dump


def _parameters(attributes):
    value = attributes.get(A.GEN_AI_REQUEST_PARAMETERS)
    return None if value is None else json.loads(value)


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("flag", INPUT_FLAGS)
def test_input_settings_remove_routing_and_preference(provider, exporter, clients, flag, asynchronous):
    spans, dump = _run(provider, exporter, clients, TraceConfig(**{flag: True}), asynchronous)
    assert ROUTING not in dump, flag
    assert PREFERENCE not in dump, flag
    # Routing was the only parameter of the delete call, so nothing is recorded for it.
    assert A.GEN_AI_REQUEST_PARAMETERS not in spans["elasticsearch.delete"], flag
    if flag == "hide_inputs":
        # Core replaces the whole request-parameters value under this setting; the sentinel checks above cover it.
        return
    # The other request parameters stay.
    assert _parameters(spans["elasticsearch.search"]) == {"size": 5}, flag
    assert _parameters(spans["elasticsearch.index"]) == {"refresh": "wait_for"}, flag


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_routing_and_preference_are_recorded_when_no_hide_setting_is_on(provider, exporter, clients, asynchronous):
    spans, _ = _run(provider, exporter, clients, TraceConfig(), asynchronous)
    assert _parameters(spans["elasticsearch.search"]) == {"size": 5, "routing": ROUTING, "preference": PREFERENCE}
    assert _parameters(spans["elasticsearch.index"]) == {"refresh": "wait_for", "routing": ROUTING}
    assert _parameters(spans["elasticsearch.delete"]) == {"routing": ROUTING}


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("flag", OUTPUT_FLAGS)
def test_output_settings_keep_routing_and_preference(provider, exporter, clients, flag, asynchronous):
    spans, _ = _run(provider, exporter, clients, TraceConfig(**{flag: True}), asynchronous)
    assert _parameters(spans["elasticsearch.search"]) == {"size": 5, "routing": ROUTING, "preference": PREFERENCE}
    assert _parameters(spans["elasticsearch.delete"]) == {"routing": ROUTING}
