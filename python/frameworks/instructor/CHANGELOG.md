## [0.3.0] - 2026-12-13

### Changed
- Instructor extraction spans now use `gen_ai.span.kind = "CHAIN"` (previously `TOOL`) with `fi.usage.contribution = "none"`, so they never double-count token or cost totals alongside child LLM spans. Action: Update saved filters and alerts that select Instructor spans by `TOOL` to use `CHAIN`.
- Span names are now `instructor.create`, `instructor.create_with_completion`, `instructor.create_partial` and `instructor.create_iterable`. They were previously derived from the wrapped function's module path (`{module}.{function}`, such as `instructor.client.create`), and `patch()` client construction no longer gets its own span. Action: Update span-name filters, dashboards and alerts to the new names.
- traceai-instructor now requires instructor 1.10.0 or later (was 1.0.0) and fi-instrumentation-otel 1.2.2 or later (was 1.0.0). Action: Upgrade both packages if your environment pins earlier versions.

### Fixed
- Content privacy flags are respected for messages, parsed output and exception details, and SDK client instances are no longer serialized during request tracing.



## [0.2.2] - 2026-11-12

### Changed
- traceai-instructor now requires fi-instrumentation-otel 1.0.0 or later. Action: Upgrade fi-instrumentation-otel if your environment pins an earlier version.

## [0.2.1] - 2026-10-29

### Fixed
- Publish package changes merged after 0.2.0 was uploaded to PyPI; one-time bootstrap patch for the automated release pipeline.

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
