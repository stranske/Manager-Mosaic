"""Protect automation files from exception tuple naming regressions."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
# Same argv tail as Gate job lint-ruff (reusable-10-ci-python.yml).
_GATE_LINT_RUFF_ARGS = ("check", "--extend-exclude", ".workflows-lib", ".")
AUTOMATION_FILES = (
    "scripts/check_deliberate_break.py",
    "scripts/langchain/issue_pr_context.py",
    "scripts/langchain/progress_reviewer.py",
    "scripts/ledger_validate.py",
    "scripts/runner_lib/core.py",
    "scripts/sync_status_file_ignores.py",
    "scripts/sync_test_dependencies.py",
    "tools/llm_provider.py",
)


def test_synced_exception_groups_pass_ruff_pep8_naming() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--select", "N806,N816", *AUTOMATION_FILES],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_gate_lint_ruff_tree_matches_ci() -> None:
    """Mirror Gate lint-ruff on the full tree (sync PR #226 summary failure surface)."""
    result = subprocess.run(
        [sys.executable, "-m", "ruff", *_GATE_LINT_RUFF_ARGS],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
