"""A dict passed as ``config`` is read as a TraceConfig, and the spans follow it."""

from types import MappingProxyType

import pytest
from fi_instrumentation import TraceConfig
from traceai_claude_agent_sdk import ClaudeAgentInstrumentor

from .test_trace_config import (  # noqa: F401 - clean_env and harness are fixtures
    _INPUTS_MARKED,
    _OUTPUTS_MARKED,
    _check_content,
    _converse,
    _expect,
    _instrument,
    clean_env,
    harness,
)


@pytest.mark.parametrize("via_helper", [False, True], ids=["instrumentor", "helper"])
@pytest.mark.parametrize(
    "settings, expect",
    [
        ({}, _expect()),
        ({"hide_inputs": True}, _INPUTS_MARKED),
        (MappingProxyType({"hide_outputs": True}), _OUTPUTS_MARKED),
    ],
    ids=["empty", "hide_inputs", "read-only-hide_outputs"],
)
def test_the_spans_follow_a_dict(harness, settings, expect, via_helper):  # noqa: F811 - fixture
    _instrument(harness, settings, via_helper)
    _check_content(_converse(harness), expect)
    # What attachments read to decide whether media may be captured.
    assert ClaudeAgentInstrumentor._instance._trace_config == TraceConfig(**settings)


def test_a_dict_leaves_the_other_settings_to_the_environment(harness):  # noqa: F811 - fixture
    harness.monkeypatch.setenv("FI_HIDE_INPUTS", "true")
    _instrument(harness, {"hide_outputs": False})
    _check_content(_converse(harness), _INPUTS_MARKED)


@pytest.mark.parametrize("settings", [{"hide_input": True}, {"hide_inputs": "nope"}], ids=["unknown", "wrong-type"])
def test_a_dict_that_cannot_be_read_names_the_setting(harness, settings):  # noqa: F811 - fixture
    with pytest.raises(TypeError, match=next(iter(settings))):
        _instrument(harness, settings)
