## [Unreleased]

- Chat completion tool attributes now follow the hide settings on the sync, async and streaming paths. With `hide_inputs`, `huggingface.tools` and `huggingface.tool_choice` are not recorded; they are request parameters, not input messages, so `hide_input_messages` and `hide_input_text` leave them recorded. With `hide_outputs`, `hide_output_messages` or `hide_output_text`, `huggingface.choices.N.tool_calls.M.name` and `.arguments` (non-streaming) and `huggingface.tool_calls` (sync streaming) are not recorded. The async streaming path records no response content, so only the request-side rule applies there. The counts `huggingface.tools_count` and `huggingface.choices.N.tool_calls_count` are kept.

## [0.1.2] - 2026-11-19

- With `hide_inputs`, `hide_input_messages`, `hide_input_text` or `hide_input_images`, the whole-response `output.value` is built from response-side fields (generated text, finish reason, token counts, choices, usage) while any input hide setting is on, so `details.prefill` is not recorded.
- Input token counts are kept under the input hide settings; the prefill tokens themselves are not.
- Requires Python 3.10 or later.

## [0.1.1] - 2026-11-12

### Changed
- traceai-huggingface now requires fi-instrumentation-otel 1.0.0 or later. Action: Upgrade fi-instrumentation-otel if your environment pins an earlier version.

