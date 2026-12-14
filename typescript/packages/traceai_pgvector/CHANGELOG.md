## [0.2.0] - 2026-12-13

### Changed
- Unified pgvector query classification across `vectorOnly` filtering and span metadata (`queryAttributes`), stripping SQL comments and literals before operator detection.
- Preserved `fi.span.kind=VECTOR_DB` on all traced `pg` spans while emitting `pgvector vectorSearch` (with distance metric, `top_k`, and dense vector `dimensions`) for vector similarity queries and `pgvector query` / `insert` / `update` / `delete` for non-vector SQL.
- Improved `pg` query lifecycle handling for callbacks, promises, emitters, and read timeouts without mutating reusable or frozen query objects.

# Changelog

## 0.1.1 (2026-10-29)

### Bug Fixes

* Repair package entry points and type declarations to target the emitted build. CommonJS `require()` and native Node `import()` now resolve the same CommonJS implementation with named exports.
