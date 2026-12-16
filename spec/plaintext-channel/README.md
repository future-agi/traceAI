# Plain-channel rule oracle

`plaintext-rule-oracle.json.gz` is the sealed cross-language oracle for the plain-channel rule. For every combination of transport, host, caller, key source, opt-in, proxy environment and `NO_PROXY`, it states whether a Future AGI key may be sent and how. Python (`python/tests/test_plaintext_oracle_conformance.py`) and TypeScript (`typescript/packages/fi-core/test/plaintext-oracle.test.cjs`) both run this one file.

`SHA256SUMS` holds the sum of the `.gz` bytes and the sum of the JSON after gunzip. Both suites check them, and Python also pins them, along with the header's `generator_commit`, in `python/tests/oracle_conformance.py`. Replace the file only with a newly sealed oracle, and update the sums and the pins in the same change.
