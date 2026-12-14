"""Ensure optional fi.evals.Protect absence never emits import-time warnings."""

from __future__ import annotations

import ast
from pathlib import Path


FRAMEWORKS_ROOT = Path(__file__).resolve().parents[1] / "frameworks"


def _iter_protect_import_warning_calls(source: str) -> list[int]:
    """Return line numbers of logger.warning calls referencing optional Protect."""
    tree = ast.parse(source)
    hits: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "warning"):
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                text = arg.value.lower()
                if "protect" in text or "ai-evaluation" in text:
                    hits.append(node.lineno)
                    break
    return hits


def test_no_framework_emits_warning_for_missing_optional_protect() -> None:
    """All Python framework instrumentors must log missing optional Protect at debug level."""
    offenders: list[str] = []
    init_files = sorted(FRAMEWORKS_ROOT.glob("*/traceai_*/__init__.py"))
    assert init_files, f"no framework __init__.py files found under {FRAMEWORKS_ROOT}"

    for path in init_files:
        lines = _iter_protect_import_warning_calls(path.read_text(encoding="utf-8"))
        for lineno in lines:
            offenders.append(f"{path.relative_to(FRAMEWORKS_ROOT)}:{lineno}")

    assert not offenders, (
        "Framework instrumentors must not emit logger.warning when optional fi.evals.Protect "
        f"is absent; found: {offenders}"
    )
