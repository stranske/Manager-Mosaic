"""Guard synced automation scripts against ruff pep8-naming on exception groups."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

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


_AUTOMATION_RUFF_TARGETS = ("scripts", "tools", ".github/scripts")


def test_synced_exception_groups_pass_ruff_pep8_naming() -> None:
    """Reproduce Gate lint-ruff failures from sync PR #226 (issue #227).

    Runs the same full ``ruff check`` that Python CI applies to automation paths
    so a mixedCase except-tuple alias cannot slip in via only N806/N816 selection.
    """
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *_AUTOMATION_RUFF_TARGETS],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    _assert_llm_provider_json_exception_group_is_snake_case()


@pytest.mark.parametrize(
    "bad_alias",
    [
        "_jsonValu_ERRORS",
    ],
)
def test_mixedcase_except_tuple_alias_fails_ruff_n816(bad_alias: str, tmp_path: Path) -> None:
    """Document the sync PR #226 regression pattern the Gate lint-ruff job reported."""
    sample = tmp_path / "except_tuple_sample.py"
    sample.write_text(f"{bad_alias} = (ValueError,)\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--select",
            "N816",
            str(sample),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0, "expected N816 to flag mixedCase except-tuple alias"
    assert bad_alias in result.stdout + result.stderr
