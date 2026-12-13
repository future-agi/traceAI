"""Verify traceAI Python packages never ship top-level `fi/` namespace modules.

Top-level `fi/` belongs to the platform SDK (`futureagi`) and `agent-learning-kit`
subpackages. traceAI instrumentation ships under `fi_instrumentation/` and
`traceai_*` so installing or uninstalling traceAI never overwrites or removes
`fi/__init__.py` or other platform SDK files.
"""

from __future__ import annotations

import pathlib
import re
import unittest

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PYTHON_ROOT = REPO_ROOT / "python"


def _declared_top_level_packages(pyproject_text: str) -> list[str]:
    if tomllib is not None:
        data = tomllib.loads(pyproject_text)
        hatch_pkgs = (
            data.get("tool", {})
            .get("hatch", {})
            .get("build", {})
            .get("targets", {})
            .get("wheel", {})
            .get("packages", [])
        )
        poetry_pkgs = [
            p.get("include", "")
            for p in data.get("tool", {}).get("poetry", {}).get("packages", [])
            if isinstance(p, dict)
        ]
        setuptools_pkgs = (
            data.get("tool", {})
            .get("setuptools", {})
            .get("packages", [])
        )
        if isinstance(setuptools_pkgs, dict):
            setuptools_pkgs = []
        return [str(pkg) for pkg in [*hatch_pkgs, *poetry_pkgs, *setuptools_pkgs]]

    # Python 3.10 zero-dependency fallback when neither tomllib nor tomli is installed.
    pkgs: list[str] = []
    for m in re.finditer(r'include\s*=\s*["\']([^"\']+)["\']', pyproject_text):
        pkgs.append(m.group(1))
    for m in re.finditer(r'packages\s*=\s*\[([^\]]+)\]', pyproject_text, re.S):
        for q in re.finditer(r'["\']([^"\']+)["\']', m.group(1)):
            pkgs.append(q.group(1))
    return pkgs


def _project_name(pyproject_text: str) -> str | None:
    if tomllib is not None:
        data = tomllib.loads(pyproject_text)
        return data.get("project", {}).get("name") or data.get("tool", {}).get("poetry", {}).get("name")
    m = re.search(r'^name\s*=\s*["\']([^"\']+)["\']', pyproject_text, re.M)
    return m.group(1) if m else None


class TestFiNamespaceIsolation(unittest.TestCase):
    def test_no_top_level_fi_package_in_traceai_python_distributions(self) -> None:
        violations: list[str] = []
        for pyproject in sorted(PYTHON_ROOT.rglob("pyproject.toml")):
            text = pyproject.read_text(encoding="utf-8")
            rel = pyproject.relative_to(REPO_ROOT).as_posix()

            for pkg in _declared_top_level_packages(text):
                norm = str(pkg).strip("/").split("/")[0]
                if norm == "fi":
                    violations.append(f"{rel}: declares top-level 'fi' package ({pkg!r})")

            pkg_dir = pyproject.parent / "fi"
            if pkg_dir.is_dir() and any(pkg_dir.glob("*.py")):
                violations.append(f"{rel}: contains top-level fi/ python directory")

        self.assertEqual(violations, [], "\n".join(violations))

    def test_root_fi_instrumentation_uses_fi_instrumentation_module(self) -> None:
        root_pyproject = PYTHON_ROOT / "pyproject.toml"
        text = root_pyproject.read_text(encoding="utf-8")
        self.assertEqual(_project_name(text), "fi-instrumentation-otel")
        self.assertTrue((PYTHON_ROOT / "fi_instrumentation" / "__init__.py").is_file())
        self.assertFalse((PYTHON_ROOT / "fi").exists())


if __name__ == "__main__":
    unittest.main()
