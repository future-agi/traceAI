"""Regression test: importing traceai_openai without optional fi.evals emits no warnings or output."""

from __future__ import annotations

import os
import subprocess
import sys


def test_import_traceai_openai_without_fi_evals_is_silent() -> None:
    script = (
        "import logging, sys\n"
        "records = []\n"
        "class H(logging.Handler):\n"
        "    def emit(self, r):\n"
        "        records.append((r.levelno, r.getMessage()))\n"
        "logging.getLogger().addHandler(H())\n"
        "logging.getLogger('traceai_openai').addHandler(H())\n"
        "sys.modules['fi.evals'] = None\n"
        "import traceai_openai\n"
        "bad = [m for lvl, m in records if lvl >= logging.WARNING]\n"
        "assert not bad, f'unexpected warnings: {bad}'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    assert proc.returncode == 0, f"rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert proc.stdout == "", f"unexpected stdout on import: {proc.stdout!r}"
    assert proc.stderr == "", f"unexpected stderr on import: {proc.stderr!r}"
