"""``init(config=...)``, ``auto_instrument`` and ``register(trace_config=...)`` take a dict of the settings.

Each program runs in its own process, with a local exporter and no network address of a real host.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from fi_instrumentation import TraceConfig
from fi_instrumentation.instrumentation.config import as_trace_config

PROGRAM = """
import json, sys
import fi_instrumentation
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

exporter = InMemorySpanExporter()
{setup}
span = provider.get_tracer("traceai_test").start_span("call", attributes={{"gen_ai.span.kind": "LLM", "input.value": "hello"}})
span.end()
provider.force_flush()
print(json.dumps([s.attributes.get("input.value") for s in exporter.get_finished_spans()]))
"""
INIT = "provider = fi_instrumentation.init(span_exporter=exporter, batch=False, config={config})"
AUTO = """
from fi_instrumentation.fi_types import ProjectType
provider = fi_instrumentation.register(project_name="p", project_type=ProjectType.OBSERVE, verbose=False, batch=False,
                                       span_exporter=exporter)
fi_instrumentation.auto_instrument(tracer_provider=provider, config={config})
from fi_instrumentation.auto import _manager
print("handed on:", _manager._state.trace_config == TraceConfig(hide_inputs=True))
"""


def run(setup, config, tmp_path):
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("FI_", "OTEL_"))}
    environment.update(
        FI_BASE_URL="http://127.0.0.1:9", FI_API_KEY="offline", FI_SECRET_KEY="offline",
        PYTHONPATH=os.pathsep.join([str(Path(__file__).parents[1]), environment.get("PYTHONPATH", "")]),
    )
    program = PROGRAM.format(setup=textwrap.dedent(setup).format(config=config))
    return subprocess.run(
        [sys.executable, "-c", program], cwd=tmp_path, env=environment,
        capture_output=True, text=True, timeout=60, check=False,
    )


def test_a_dict_works_like_a_trace_config(tmp_path):
    given = [run(INIT, config, tmp_path) for config in
             ('{"hide_inputs": True}', "TraceConfig(hide_inputs=True)", "{}")]
    values = [json.loads(result.stdout.splitlines()[-1]) for result in given]
    assert values == [["__REDACTED__"], ["__REDACTED__"], ["hello"]]


def test_auto_instrument_hands_the_settings_on(tmp_path):
    result = run(AUTO, '{"hide_inputs": True}', tmp_path)
    assert result.returncode == 0, result.stderr
    assert "handed on: True" in result.stdout


@pytest.mark.parametrize("config, named", [
    ('{"hide_input": True}', "hide_input;"), ('{"hide_inputs": "yes please"}', "hide_inputs"), ('"hide"', "not str"),
])
def test_a_setting_that_cannot_be_read_stops_init(config, named, tmp_path):
    result = run(INIT, config, tmp_path)
    assert result.returncode != 0
    error = result.stderr.splitlines()[-1]
    assert "ConfigError" in error and named in error
    assert "yes please" not in result.stderr.splitlines()[-1]


def test_register_takes_a_dict_and_refuses_an_unknown_setting():
    from fi_instrumentation.fi_types import ProjectType
    from fi_instrumentation.otel import register

    options = {"project_name": "p", "project_type": ProjectType.OBSERVE, "verbose": False}
    provider = register(trace_config={"hide_outputs": True}, **options)
    provider.shutdown()
    assert provider.trace_config == TraceConfig(hide_outputs=True)
    with pytest.raises(ValueError, match="trace_config has no setting hide_output;"):
        register(trace_config={"hide_output": True}, **options)


def test_the_error_setting_has_its_public_name():
    assert as_trace_config({"hide_error_details": True}) == TraceConfig(hide_error_details=True)
    config = TraceConfig()
    assert as_trace_config(config) is config


def test_settings_of_an_own_class_need_a_mask_and_have_to_be_an_object():
    class Settings:
        def mask(self, key, value):
            return value

    own = Settings()
    assert as_trace_config(own) is own
    for wrong in (Settings, TraceConfig, object()):
        with pytest.raises(ValueError, match="config must be a TraceConfig or a dict of its settings"):
            as_trace_config(wrong)
