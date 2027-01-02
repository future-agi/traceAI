"""The line about recorded content when init() enables the package, each case in its own process."""

import json
import os
import subprocess
import sys

import pytest

CAPTURE_ENV = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
ADK_CAPTURE_ENV = "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS"
START = """
import json
import logging
import sys

import fi_instrumentation
from fi_instrumentation import TraceConfig
from opentelemetry.sdk.trace import TracerProvider

if "log" in sys.argv:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
config = TraceConfig() if "config" in sys.argv else None
fi_instrumentation.init(tracer_provider=TracerProvider(), config=config)
"""
USE_ADK = """
import google.adk.runners
from google.adk.version import __version__

major, minor = map(int, __version__.split(".")[:2])
schema = sys.modules.get("google.adk.telemetry._schema_version")
new = (major, minor) >= (2, 13) and schema.resolve_schema_version() >= 2
print(json.dumps(new))
"""


def _run(tmp_path, source, *arguments, env=None, toml=None):
    if toml is not None:
        (tmp_path / "futureagi.toml").write_text(toml)
    inherited = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("FI_", "TRACEAI_", "OMEGA_"))
        and name not in (CAPTURE_ENV, ADK_CAPTURE_ENV)
    }
    done = subprocess.run(
        [sys.executable, "-c", source, *arguments],
        env={**inherited, **(env or {})},
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
    )
    assert done.returncode == 0, done.stderr
    return done


def _lines(done):
    return [line for line in done.stderr.splitlines() if " traceai_google_adk " in line]


def test_one_line_says_that_content_is_recorded(tmp_path):
    done = _run(tmp_path, START + USE_ADK, "log")
    (line,) = _lines(done)
    new = json.loads(done.stdout)
    assert line.startswith("WARNING " if new else "INFO ")
    assert "are recorded unless your settings hide them." in line
    assert "FI_HIDE_INPUTS=true and FI_HIDE_OUTPUTS=true" in line


def test_the_line_is_shown_without_a_logging_setup(tmp_path):
    done = _run(tmp_path, START + USE_ADK)
    new = json.loads(done.stdout)
    assert done.stderr.count("are recorded") == (1 if new else 0)


def test_a_program_without_adk_writes_nothing(tmp_path):
    done = _run(tmp_path, START + "assert 'google.adk' not in sys.modules")
    assert (done.stdout, done.stderr) == ("", "")


@pytest.mark.parametrize(
    "settings",
    [
        {"env": {"FI_HIDE_INPUTS": "true"}},
        {"env": {"FI_HIDE_INPUTS": "false"}},
        {"env": {CAPTURE_ENV: "NO_CONTENT"}},
        {"env": {CAPTURE_ENV: "SPAN_AND_EVENT"}},
        {"env": {ADK_CAPTURE_ENV: "false"}},
        {"toml": "hide_inputs = true\nhide_outputs = true\n"},
        {"toml": "hide_outputs = false\n"},
    ],
)
def test_no_line_when_a_setting_says_what_to_record(tmp_path, settings):
    assert _lines(_run(tmp_path, START + USE_ADK, "log", **settings)) == []


def test_no_line_with_a_config_for_init(tmp_path):
    assert _lines(_run(tmp_path, START + USE_ADK, "log", "config")) == []


OWN_CALL = """
import asyncio

from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceai_google_adk import GoogleADKInstrumentor

provider, exporter = TracerProvider(), InMemorySpanExporter()
provider.add_span_processor(SimpleSpanProcessor(exporter))
hidden = TraceConfig(hide_inputs=True, hide_outputs=True)
assert "google.adk" not in sys.modules
GoogleADKInstrumentor().instrument(tracer_provider=provider, config=eval(sys.argv[2]))

sys.path.insert(0, sys.argv[1])
import test_native

asyncio.run(test_native.run_agent(workflow=True))
spans = exporter.get_finished_spans()
print(json.dumps([len(spans), bool(test_native._content_places(spans))]))
"""


@pytest.mark.parametrize(
    ("config", "lines", "recorded"),
    [("None", 1, True), ("TraceConfig()", 0, True), ("hidden", 0, False)],
)
def test_one_true_line_when_the_program_instruments_too(
    tmp_path, config, lines, recorded
):
    """The program's own call imports ADK, which makes init() instrument it inside."""
    done = _run(
        tmp_path, START + OWN_CALL, os.path.dirname(__file__), config, "log"
    )
    found = _lines(done)
    assert len(found) == lines, found
    assert all(line.startswith("WARNING ") and "are recorded" in line for line in found)
    count, content = json.loads(done.stdout.splitlines()[-1])
    assert count
    assert content is recorded


INIT_PROVIDER = """
from opentelemetry import trace
from traceai_google_adk import GoogleADKInstrumentor

shown = "config=" in sys.argv[1]
hidden = TraceConfig(hide_inputs=True, hide_outputs=True)
provider = TracerProvider()
trace.set_tracer_provider(provider)
fi_instrumentation.init(tracer_provider=provider, config=hidden if shown else None)
assert "google.adk" not in sys.modules
GoogleADKInstrumentor().instrument()
assert "google.adk" in sys.modules
"""


@pytest.mark.parametrize(
    ("where", "toml"),
    [("config=", None), ("toml", "hide_inputs = true\nhide_outputs = true\n")],
)
def test_no_line_when_init_hides_what_its_provider_sends(tmp_path, where, toml):
    """The program's own call has no config, but it sends with the settings of init()."""
    setup = START[: START.index("config = ")] + INIT_PROVIDER
    assert _lines(_run(tmp_path, setup, where, "log", toml=toml)) == []


def test_a_later_call_writes_its_line_after_two_threads_at_once(tmp_path):
    source = """
import threading

from traceai_google_adk import GoogleADKInstrumentor

provider = TracerProvider()
instrument = lambda: GoogleADKInstrumentor().instrument(tracer_provider=provider)
threads = [threading.Thread(target=instrument) for _ in range(2)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
GoogleADKInstrumentor().uninstrument()
print("LATER", file=sys.stderr, flush=True)
instrument()
"""
    setup = START[: START.index("config = ")] + source
    done = _run(tmp_path, setup, "log")
    assert done.stderr.partition("LATER")[2].count("are recorded") == 1
