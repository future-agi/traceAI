"""Contract tests for the OTel Collector Jaeger fan-out + contact-sampling recipe."""

from __future__ import annotations

import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
RECIPE_YAML = REPO_ROOT / "docs" / "configuration" / "collector-jaeger-fanout-contact-sampling.yaml"
RECIPE_DOC = REPO_ROOT / "docs" / "configuration" / "otel-collector-jaeger-fanout.md"


def _parse_scalar(raw: str):
    value = raw.strip()
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in inner.split(",")]
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        return value[1:-1]
    if value == "true":
        return True
    if value == "false":
        return False
    try:
        return int(value)
    except ValueError:
        return value


def _parse_simple_yaml(text: str) -> dict:
    """Parse the collector recipe YAML subset using only the Python standard library."""
    tokens: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        tokens.append((indent, stripped))

    def parse_block(index: int, base_indent: int):
        if index >= len(tokens):
            return {}, index
        if tokens[index][1].startswith("- "):
            items = []
            while index < len(tokens) and tokens[index][0] == base_indent and tokens[index][1].startswith("- "):
                rest = tokens[index][1][2:].strip()
                index += 1
                if ":" in rest:
                    k, v = rest.split(":", 1)
                    entry = {}
                    v = v.strip()
                    if v:
                        entry[k.strip()] = _parse_scalar(v)
                    elif index < len(tokens) and tokens[index][0] > base_indent:
                        entry[k.strip()], index = parse_block(index, tokens[index][0])
                    if index < len(tokens) and tokens[index][0] > base_indent:
                        extra, index = parse_block(index, tokens[index][0])
                        if isinstance(extra, dict):
                            entry.update(extra)
                    items.append(entry)
                else:
                    items.append(_parse_scalar(rest))
            return items, index

        mapping = {}
        while index < len(tokens) and tokens[index][0] == base_indent:
            line = tokens[index][1]
            if line.startswith("- "):
                break
            k, v = line.split(":", 1)
            key = k.strip()
            val = v.strip()
            index += 1
            if val:
                mapping[key] = _parse_scalar(val)
            elif index < len(tokens) and tokens[index][0] > base_indent:
                mapping[key], index = parse_block(index, tokens[index][0])
            else:
                mapping[key] = None
        return mapping, index

    parsed, next_idx = parse_block(0, 0)
    assert next_idx == len(tokens), f"Unparsed YAML tokens starting at {next_idx}"
    assert isinstance(parsed, dict)
    return parsed


def test_collector_fanout_recipe_yaml_structure():
    assert RECIPE_YAML.is_file(), f"Missing collector recipe: {RECIPE_YAML}"
    cfg = _parse_simple_yaml(RECIPE_YAML.read_text(encoding="utf-8"))

    # Auth extension injects Future AGI credentials + project header without app changes.
    ext = cfg["extensions"]["headers_setter/futureagi"]
    header_keys = {entry["key"] for entry in ext["headers"]}
    assert header_keys == {"X-Api-Key", "X-Secret-Key", "X-Project-Name"}

    # Tail sampling keeps ERROR spans and contact-consistent fi.sample.bucket range.
    ts = cfg["processors"]["tail_sampling/futureagi"]
    policies = {p["name"]: p for p in ts["policies"]}
    assert policies["keep-errors"]["type"] == "status_code"
    assert "ERROR" in policies["keep-errors"]["status_code"]["status_codes"]
    bucket_policy = policies["contact-bucket-1pct"]
    assert bucket_policy["type"] == "numeric_attribute"
    assert bucket_policy["numeric_attribute"]["key"] == "fi.sample.bucket"
    assert bucket_policy["numeric_attribute"]["min_value"] == 0

    # Exporters: Jaeger + Future AGI using the headers_setter authenticator.
    exporters = cfg["exporters"]
    assert "otlp/jaeger" in exporters
    assert exporters["otlphttp/futureagi"]["auth"]["authenticator"] == "headers_setter/futureagi"

    # Two independent pipelines: full traces -> Jaeger, tail-sampled -> Future AGI.
    pipelines = cfg["service"]["pipelines"]
    assert "headers_setter/futureagi" in cfg["service"]["extensions"]
    assert pipelines["traces/jaeger"]["exporters"] == ["otlp/jaeger"]
    assert "tail_sampling/futureagi" not in pipelines["traces/jaeger"]["processors"]
    assert "tail_sampling/futureagi" in pipelines["traces/futureagi"]["processors"]
    assert pipelines["traces/futureagi"]["exporters"] == ["otlphttp/futureagi"]


def test_collector_fanout_doc_exists_and_references_contract():
    assert RECIPE_DOC.is_file(), f"Missing guide: {RECIPE_DOC}"
    text = RECIPE_DOC.read_text(encoding="utf-8")
    assert "fi.sample.bucket" in text
    assert "headers_setter/futureagi" in text
    assert "collector-jaeger-fanout-contact-sampling.yaml" in text
