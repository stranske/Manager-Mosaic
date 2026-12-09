"""Guard synced automation scripts against ruff pep8-naming on exception groups."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_LLM_PROVIDER = REPO_ROOT / "tools" / "llm_provider.py"


def _assert_llm_provider_json_exception_group_is_snake_case() -> None:
    """Guard the sync #226 regression site named in the deliberate-break marker."""
    text = _LLM_PROVIDER.read_text(encoding="utf-8")
    assert "_jsonValu_ERRORS" not in text, "mixedCase except alias regressed in llm_provider"
    assert "_json_value_errors" in text, (
        "tools/llm_provider.py must define snake_case _json_value_errors "
        "(lint-ruff N816 on sync PR #226)"
    )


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
    _assert_llm_provider_json_exception_group_is_snake_case()
