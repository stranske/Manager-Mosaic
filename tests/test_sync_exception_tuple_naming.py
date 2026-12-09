"""Guard synced automation scripts against ruff pep8-naming on exception groups."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_synced_exception_groups_pass_ruff_pep8_naming() -> None:
    """Reproduce Gate lint-ruff N806/N816 failures from sync PR #226 (issue #227)."""
    targets = [
        "scripts",
        "tools",
        ".github/scripts/gate_summary.py",
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--select",
            "N806,N816",
            *targets,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
