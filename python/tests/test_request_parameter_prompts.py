"""The settings that hide input text also cover prompts inside the recorded request parameters."""

import json

import pytest

from fi_instrumentation import TraceConfig
from fi_instrumentation.fi_types import SpanAttributes
from fi_instrumentation.instrumentation.config import REDACTED_VALUE

KEY = SpanAttributes.GEN_AI_REQUEST_PARAMETERS
PROMPT = "a private préface"
# The parameters as the integration packages record them.
REQUESTS = {
    "anthropic": {"model": "m", "max_tokens": 16, "system": PROMPT, "tools": [{"name": "lookup"}]},
    "anthropic blocks": {"max_tokens": 16, "system": [{"type": "text", "text": PROMPT}]},
    "google": {"temperature": 0.5, "system_instruction": {"parts": [{"text": PROMPT}]}},
    "google camel case": {"temperature": 0.5, "systemInstruction": PROMPT},
    "titan": {"textGenerationConfig": {"topP": 0.5}, "inputText": PROMPT},
    "llama": {"max_gen_len": 5, "prompt": PROMPT},
    "nova": {"inferenceConfig": {"topP": 0.5}, "messages": [{"role": "user", "content": [{"text": PROMPT}]}]},
    "nova canvas": {"taskType": "TEXT_IMAGE", "textToImageParams": {"text": PROMPT}},
    "openai speech": {"model": "tts", "voice": "alloy", "input": PROMPT, "instructions": PROMPT},
    "openai prediction": {"model": "m", "prediction": {"type": "content", "content": PROMPT}},
    "openai thread message": {"role": "user", "content": PROMPT},
    "openai assistant run": {
        "assistant_id": "a", "additional_instructions": PROMPT, "additional_messages": [{"role": "user", "content": PROMPT}],
    },
    "openai create and run": {"assistant_id": "a", "thread": {"messages": [{"role": "user", "content": PROMPT}]}},
    "openai agents response": {"id": "resp_1", "instructions": PROMPT, "model": "m", "temperature": 1.0},
    "openai conversation": {"items": [{"type": "message", "role": "user", "content": PROMPT}], "metadata": {"topic": "demo"}},
    "openai realtime": {"session": {"type": "realtime", "instructions": PROMPT}, "expires_after": {"seconds": 60}},
    "openai completion": {"model": "m", "max_tokens": 5, "suffix": PROMPT},
    "openai tool outputs": {"stream": False, "tool_outputs": [{"tool_call_id": "c", "output": PROMPT}]},
    "openai agent session": {"store": True, "agent": {"instructions": PROMPT}, "events": [{"content": PROMPT}]},
    "openai eval": {"name": "nightly", "testing_criteria": [{"input": PROMPT}], "data_source": {"source": PROMPT}},
    "openai grader": {"model": "m", "grader": {"input": PROMPT}, "item": {"text": PROMPT}, "model_sample": PROMPT},
    "openai decision": {"model": "m", "questions": [PROMPT]},
    "openai chatkit": {"user": "u", "workflow": {"id": "w", "state_variables": {"question": PROMPT}}},
    "openai transcription": {
        "model": "m", "language": "en", "keywords": [PROMPT], "known_speaker_names": [PROMPT], "known_speaker_references": [PROMPT],
    },
    "openai image edit": {"size": "1024x1024", "markup": PROMPT, "svg": PROMPT, "input_reference": PROMPT},
    "google live token": {"uses": 1, "live_connect_constraints": {"config": {"system_instruction": PROMPT}}},
    "google video": {
        "duration_seconds": 5, "negative_prompt": PROMPT, "last_frame": {"gcs_uri": PROMPT}, "reference_images": [{"image": PROMPT}],
    },
    "google video camel case": {"fps": 24, "negativePrompt": PROMPT, "lastFrame": PROMPT, "referenceImages": [PROMPT]},
    "stability": {"output_format": "png", "search_prompt": PROMPT},
    "nova try on": {"taskType": "VIRTUAL_TRY_ON", "virtualTryOnParams": {"sourceImage": PROMPT}},
    "portkey": {"prompt_id": "p", "variables": {"question": PROMPT}},
    "langchain bind": {"model": "m", "stream": False, "instructions": PROMPT},
}


@pytest.mark.parametrize("name", sorted(REQUESTS))
@pytest.mark.parametrize("setting", ["hide_input_text", "hide_input_messages"])
def test_the_input_text_settings_leave_the_prompt_out_and_keep_the_parameters(name, setting):
    config = TraceConfig(**{setting: True})
    value = json.dumps(REQUESTS[name], ensure_ascii=False)
    expected = {key: member for key, member in REQUESTS[name].items() if PROMPT not in str(member)}
    assert expected
    assert json.loads(config.mask(KEY, value)) == expected
    assert json.loads(config.mask(KEY, lambda: value)) == expected


@pytest.mark.parametrize("name", sorted(REQUESTS))
@pytest.mark.parametrize("settings", [{}, {"hide_outputs": True}, {"hide_input_images": True}])
def test_the_parameters_do_not_change_without_an_input_text_setting(name, settings):
    value = json.dumps(REQUESTS[name], ensure_ascii=False)
    assert TraceConfig(**settings).mask(KEY, value) == value


def test_parameters_without_a_prompt_and_unreadable_parameters():
    config = TraceConfig(hide_input_text=True)
    assert config.mask(KEY, '{"temperature":  0.5}') == '{"temperature":  0.5}'
    for unreadable in (f"Parameters(prompt={PROMPT!r})", json.dumps([{"inputText": PROMPT}]), json.dumps(PROMPT)):
        assert config.mask(KEY, unreadable) == REDACTED_VALUE
    # Only the parameters: another attribute with JSON in it keeps its own rule.
    assert config.mask("metadata", '{"prompt": "x"}') == '{"prompt": "x"}'
