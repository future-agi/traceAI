## [Unreleased]

### Fixed
- Tracing turns on when only `pydantic-ai-slim` is installed. Before, the tracer required the `pydantic-ai` package by name, so a slim-only install logged a dependency conflict and traced nothing. Someone on the slim package who had no traces now gets them, tool arguments and results included, under the privacy settings the package already honours (`TraceConfig`, `FI_HIDE_*`). Installs without the slim package are checked as before.

## [0.2.0] - 2026-11-12

### Changed
- traceai-pydantic-ai now requires Python 3.10 or later. Action: Stay on the previous traceai-pydantic-ai release if you run Python 3.9.

### Fixed
- Instrumented run_stream works as an async context manager, the tracing content privacy settings apply to captured content, and spans use the standard span kinds and content attributes.
- Streamed agent runs (run_stream) record their input and, once the stream is consumed, their output, like non-streamed runs.
