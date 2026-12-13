"""Verify traceAI Python packages never ship top-level `fi/` namespace modules.

Top-level `fi/` belongs to the platform SDK (`futureagi`) and `agent-learning-kit`
subpackages. traceAI instrumentation ships under `fi_instrumentation/` and
`traceai_*` so installing or uninstalling traceAI never overwrites or removes
`fi/__init__.py` or other platform SDK files.
"""

from __future__ import annotations

import pathlib
import tomllib
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PYTHON_ROOT = REPO_ROOT / "python"


class TestFiNamespaceIsolation(unittest.TestCase):
    def test_no_top_level_fi_package_in_traceai_python_distributions(self) -> None:
        violations: list[str] = []
        for pyproject in sorted(PYTHON_ROOT.rglob("pyproject.toml")):
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            rel = pyproject.relative_to(REPO_ROOT).as_posix()

            # Check Hatchling / Poetry / Setuptools explicit package declarations.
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

            for pkg in [*hatch_pkgs, *poetry_pkgs, *setuptools_pkgs]:
                norm = str(pkg).strip("/").split("/")[0]
                if norm == "fi":
                    violations.append(f"{rel}: declares top-level 'fi' package ({pkg!r})")

            # Also check for any physical `fi/` package directory next to pyproject.toml
            pkg_dir = pyproject.parent / "fi"
            if pkg_dir.is_dir() and any(pkg_dir.glob("*.py")):
                violations.append(f"{rel}: contains top-level fi/ python directory")

        self.assertEqual(violations, [], "\n".join(violations))

    def test_root_fi_instrumentation_uses_fi_instrumentation_module(self) -> None:
        root_pyproject = PYTHON_ROOT / "pyproject.toml"
        data = tomllib.loads(root_pyproject.read_text(encoding="utf-8"))
        name = data.get("project", {}).get("name") or data.get("tool", {}).get("poetry", {}).get("name")
        self.assertEqual(name, "fi-instrumentation-otel")
        self.assertTrue((PYTHON_ROOT / "fi_instrumentation" / "__init__.py").is_file())
        self.assertFalse((PYTHON_ROOT / "fi").exists())


if __name__ == "__main__":
    unittest.main()
