# Changelog

All notable changes to traceAI-pinecone will be documented in this file.

## [Unreleased]

### Fixed
- Spans are now created through the FI tracer with the configured `TraceConfig` (passed as `config=` to `instrument()`, or read from the `FI_HIDE_*` environment variables), so hide settings, error-detail handling and PII redaction apply to Pinecone spans.
- With any of `hide_inputs`, `hide_input_text`, `hide_input_messages` or `hide_input_images` on, caller-supplied values are no longer recorded: `db.vector.update.id`, `db.vector.namespace` and `db.vector.query.filter` (query, delete, describe_index_stats). A metadata filter is free-form JSON from the caller and can hold text, so the text and message settings omit it too. This is the same rule as traceai-marqo and traceai-elasticsearch.
- With any of `hide_outputs`, `hide_output_text` or `hide_output_messages` on, `db.vector.results.ids` and `db.vector.results.scores` are no longer recorded on query spans.
- Counts, dimensions, flags, the index name and the index host are recorded as before.

### Changed
- The minimum `fi-instrumentation-otel` is now 1.2.2 (was 0.1.11), and the minimum Python is 3.10: that core release does not import on Python 3.9. Hiding error details (the error status description, `exception.message` and `exception.stacktrace`) when a content hide setting is on is done by the core TraceConfig, which does it from that release on.

## [0.1.1] - 2026-10-29

### Fixed
- Publish package changes merged after 0.1.0 was uploaded to PyPI; one-time bootstrap patch for the automated release pipeline.

## [0.1.0] - 2025-01-24

### Added
- Initial release
- Instrumentation for Pinecone v3+ and v4+ APIs
- Support for `query`, `upsert`, `delete`, `fetch`, `update`, `describe_index_stats` operations
- OpenTelemetry semantic conventions for vector database operations
- Namespace support
- Filter expression tracking
- Result metrics (count, scores, IDs)
