# go/auto changelog

Release history of `github.com/future-agi/traceAI/go/auto`. Each version is published as the tag `go/auto/v<version>`.

## Unreleased

## [0.2.2] - 2027-01-02

### Added

- `FI_TRACES_URL` names the trace collector when its address is not `FI_BASE_URL`, with or without the path `/tracer/v1/traces` or `/v1/traces`. It is used in place of `FI_BASE_URL` and of `base_url` in the config file.
- `auto.Attach(name)` connects the blank-import package of a traceAI module to the agent; `go/eino/auto`, which has its own release, is built on it. The module's spans go through your global SDK tracer provider, or through the agent's private one when you have none, and reach Future AGI either way. `FI_INSTRUMENTATIONS`, `FI_DISABLED_INSTRUMENTATIONS` and `OTEL_SDK_DISABLED` decide whether the module records, and `Report()` shows it as `auto`. The `FI_HIDE_*` switches and the replacement of known credentials apply to both copies of these spans, yours and the one sent to Future AGI. Events and links are added to the span when it ends, so a sampler does not see links given at the start. At shutdown a module can use up to half of the time to finish its spans.
- The `FI_HIDE_*` switches for inputs cover the query of a retriever (`gen_ai.retrieval.query`), and those for outputs cover the content and metadata of retrieved documents (`retrieval.documents.N.document.content` and `.document.metadata*`). The values are replaced by `__REDACTED__`.

### Changed

- An `http://` collector works, with one log line that keys and traces travel without encryption (none for literal `localhost`, `127.0.0.1` and `::1`); a later version may refuse it, so use `https://` whenever your collector supports it. `FI_ALLOW_INSECURE_HTTP=1` hides the line, `FI_ALLOW_INSECURE_HTTP=0` refuses such an address.
- An `http://` address of Future AGI is used as `https://`, and is refused with a port other than 80.
- In URLs, credential-named pairs after `#`, after a second `?` and, in addresses that begin with `http://` or `https://`, in a path segment are replaced like those in the query. In the spans of `go/eino/auto`, credentials given by name in any text (`password=value`, `--token value`) are replaced too.
- Credential value shapes are scanned in time linear in the text, and a token is replaced whole whatever its length.

## [0.2.1] - 2026-11-25

### Changed

- Hardened error handling in the privacy filter: the agent does not stop the application because of attribute content.

## [0.2.0] - 2026-11-18

### Added

- On agent-owned providers, sampled spans carry the trace's keep probability as the double attribute `fi.sampling.ratio` when it is strictly between 0 and 1, and a local fractional ratio decision writes `fi=r:<ratio>` to W3C tracestate (#713). Parent-based samplers copy a valid ratio from a sampled local or remote parent's `fi` entry at any root rate. An absent attribute means `1.0`. Roots decided at `0` or `1`, dropped or record-only spans and application-owned providers get no ratio; an invalid or absent parent starts a root without carrying its tracestate forward. Wire admission reserves one attribute slot for the ratio, and export privacy recovery keeps a valid ratio without restoring hidden content.

### Fixed

- Go auto instrumentation honors `OTEL_TRACES_SAMPLER` and `OTEL_TRACES_SAMPLER_ARG` when it creates a provider without an explicit sample rate (#711). Explicit FI rates keep parent-based ratio sampling; application-owned samplers remain unchanged, and invalid OTEL sampler settings fall back to the default with one warning.

## [0.1.0] - 2026-11-17

### Added

- First release: zero-code tracing of AI calls for Go applications (#707).
