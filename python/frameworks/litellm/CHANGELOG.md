

## [Unreleased]

### Changed
- traceai-litellm now requires fi-instrumentation-otel 1.2.2 or later and installs tenacity, which LiteLLM's retry helpers import. Action: Upgrade fi-instrumentation-otel if your environment pins an earlier version. For `litellm.responses`, install `traceAI-litellm[responses]`.
- `input.value` on completion spans is now an object, `{"model": ..., "messages": [...]}`, instead of a bare list of messages. Images in it are `gen_ai.input.images` references; tool calls and tool results are kept.

### Added
- `litellm.text_completion`, `litellm.atext_completion`, `litellm.responses` and `litellm.aresponses` calls are traced, streaming included.

### Fixed
- Completions with `n` > 1 record every choice and its finish reason; embedding batches record each input next to its vector.
- Input image hiding and the base64 image cap apply to every copy of an image, including tool-call conversations, and generated Responses images are never copied into `output.value`.
- A traced stream is still an instance of LiteLLM's stream type, so `litellm.interactions.create(stream=True)` and other callers that check the type keep streaming. Stream spans end once on exhaustion, close, error, cancellation, a final Responses event, or when an unread stream is discarded.
- Uninstrumenting restores `Protect.protect`.

## [0.1.12] - 2026-11-12

### Changed
- traceai-litellm now requires fi-instrumentation-otel 1.0.0 or later. Action: Upgrade fi-instrumentation-otel if your environment pins an earlier version.

### Fixed
- LiteLLM spans record only known invocation parameters on completion, embedding and image generation calls, sync and async, so API keys and headers passed to LiteLLM are no longer recorded in span attributes.
- A failed LiteLLM stream ends its span and restores the current context, async stream setup keeps the provider's exception, and successful streams record token usage when the stream includes it.
- Completion calls with a structured-output response_format class, or another argument that tracing cannot serialize, complete normally.
- Positional calls record their model and input, image-generation calls record token usage when LiteLLM reports it, and input capture keeps a conversation's system and earlier text messages.

## [0.1.11] - 2026-10-29

### Fixed
- Publish package changes merged after 0.1.10 was uploaded to PyPI; one-time bootstrap patch for the automated release pipeline.

## [0.1.8] - 2025-07-08
### Feature
- Added support for OpenAI's Dall-E image generation models

## [0.1.7] - 2025-06-10
### Feature
- Added support for ai-evaluation

## [0.1.6] - 2025-05-29
### Feature
- Updated dependencies to the latest versions.

## [0.1.5] - 2025-05-23
### Feature
- Added support for FutureAGI's protect

## [0.1.4] - 2025-05-08
### Feature
- Updated dependencies to the latest versions.

## [0.1.3] - 2025-04-14
### Changed
- Updated dependencies to the latest versions.
