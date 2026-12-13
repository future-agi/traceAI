# Changelog

## [Unreleased]

### Fixed
- With `hide_outputs`, `hide_output_messages` or `hide_output_text`, `cohere.tool_calls.N.name` and `cohere.tool_calls.N.parameters` are no longer recorded on `Client.chat`, `AsyncClient.chat` and `Client.chat_stream` spans; before, only `AsyncClient.chat_stream` left them out. All four chat paths now apply this rule in the shared response extractor.
- With `hide_outputs`, `hide_output_messages` or `hide_output_text`, `cohere.rerank.N.index`, `cohere.rerank.N.relevance_score` and `cohere.rerank.scores` are no longer recorded on `Client.rerank` and `AsyncClient.rerank` spans, matching `output.value`, which already hid the same values. `cohere.results_count` is still recorded.

### Changed
- `cohere.tool_calls_count` is recorded on `AsyncClient.chat_stream` spans under the output hide settings, as on the other chat paths. It holds only the number of tool calls.

## [0.1.3] - 2026-11-19

- With `hide_inputs`, `hide_input_messages`, `hide_input_text` or `hide_input_images`, the whole-response `output.value` is built from response-side fields (text, tool calls, citations, finish reason, usage) while any input hide setting is on, so `chat_history` and other request echoes are not recorded.

## [0.1.2] - 2026-11-12

### Changed
- traceai-cohere now requires fi-instrumentation-otel 1.0.0 or later. Action: Upgrade fi-instrumentation-otel if your environment pins an earlier version.

### Fixed
- AsyncClient chat streams are traced; chat calls are also traced when the history holds SDK message objects or when history, tools, documents or preamble is set to None; and typed embedding responses other than base64 record a preview of the first vector.

## [0.1.1] - 2026-10-29

### Fixed
- Publish package changes merged after 0.1.0 was uploaded to PyPI; one-time bootstrap patch for the automated release pipeline.
