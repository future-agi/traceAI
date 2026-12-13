## [0.3.0] - 2026-12-13

### Changed
- Emitted instructor extraction wrapper spans with `fi.span.kind=CHAIN` (updated from `TOOL`) and `fi.usage.contribution="none"` so aggregate wrapper spans never double-count token or cost totals alongside child LLM spans.
- Preserved content privacy flags and avoided serializing client instances during request tracing.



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
