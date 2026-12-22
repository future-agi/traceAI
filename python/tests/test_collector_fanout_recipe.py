"""Contract tests for the OTel Collector Jaeger fan-out + contact-sampling recipe."""

from __future__ import annotations

import pathlib

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
RECIPE_YAML = REPO_ROOT / "docs" / "configuration" / "collector-jaeger-fanout-contact-sampling.yaml"
RECIPE_DOC = REPO_ROOT / "docs" / "configuration" / "otel-collector-jaeger-fanout.md"


def test_collector_fanout_recipe_yaml_structure():
    assert RECIPE_YAML.is_file(), f"Missing collector recipe: {RECIPE_YAML}"
    cfg = yaml.safe_load(RECIPE_YAML.read_text(encoding="utf-8"))
    assert isinstance(cfg, dict)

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
