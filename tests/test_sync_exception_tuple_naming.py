"""Guard synced automation scripts against ruff pep8-naming on exception groups."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tarfile
from io import BytesIO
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


# Same invocation as Gate job lint-ruff (reusable-10-ci-python.yml).
_GATE_LINT_RUFF_ARGS = ("check", "--extend-exclude", ".workflows-lib", ".")

# MixedCase except-tuple aliases that failed Gate lint-ruff on sync PR #226 before maint-68
# can regenerate the branch from a green main.
_SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES: tuple[tuple[str, str], ...] = (
    ("scripts/check_deliberate_break.py", "_subpsubpImpoOSEr_ERRORS"),
    ("scripts/langchain/issue_pr_context.py", "_binaUnicUnicValu_ERRORS"),
    ("scripts/langchain/progress_reviewer.py", "_jsonVali_ERRORS"),
    ("scripts/ledger_validate.py", "_subpsubp_ERRORS"),
    ("scripts/runner_lib/core.py", "_binaUnicValujson_ERRORS"),
    ("scripts/sync_status_file_ignores.py", "_binaValu_ERRORS"),
    ("scripts/sync_test_dependencies.py", "_confOSErUnic_ERRORS"),
    ("scripts/sync_test_dependencies.py", "_InvaInvaValu_ERRORS"),
    ("tools/llm_provider.py", "_jsonValu_ERRORS"),
)

# Snake_case replacements from fix(lint) N816 — must survive maint-68 resync from main.
_SYNC_PR_226_SNAKE_CASE_EXCEPT_ALIASES: tuple[tuple[str, str], ...] = (
    ("scripts/check_deliberate_break.py", "_subprocess_import_os_errors"),
    ("scripts/langchain/issue_pr_context.py", "_binascii_unicode_value_errors"),
    ("scripts/langchain/progress_reviewer.py", "_json_validation_errors"),
    ("scripts/ledger_validate.py", "_subprocess_run_errors"),
    ("scripts/runner_lib/core.py", "_binascii_unicode_value_json_errors"),
    ("scripts/sync_status_file_ignores.py", "_binascii_value_errors"),
    ("scripts/sync_test_dependencies.py", "_config_os_unicode_errors"),
    ("scripts/sync_test_dependencies.py", "_invalid_requirement_version_errors"),
    ("tools/llm_provider.py", "_json_value_errors"),
)

_SYNC_WORKFLOWS_DELIVERY_REF = "origin/sync/workflows-delivery"

_SYNC_PR_226_N816_FIX_PATHS: tuple[str, ...] = tuple(
    dict.fromkeys(path for path, _ in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES)
)

# ``origin/sync/workflows-delivery`` reports eight global N816 violations before merge;
# ``_InvaInvaValu_ERRORS`` in ``sync_test_dependencies.py`` is function-scoped (N806) there.
_SYNC_PR_226_SYNC_DELIVERY_GLOBAL_N816_COUNT = 8


def _sync_workflows_delivery_ref_available() -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", _SYNC_WORKFLOWS_DELIVERY_REF],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def _extract_git_ref_into(directory: Path, ref: str) -> None:
    archive = subprocess.run(
        ["git", "archive", ref],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    with tarfile.open(fileobj=BytesIO(archive.stdout), mode="r:*") as tar:
        tar.extractall(directory, filter="data")


def _run_gate_lint_ruff(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ruff", *_GATE_LINT_RUFF_ARGS],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("rel_path", "bad_alias"),
    _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES,
    ids=[f"{path}:{alias}" for path, alias in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES],
)
def test_sync_pr_226_regression_alias_not_present(rel_path: str, bad_alias: str) -> None:
    """Each site must stay fixed so maint-68 regeneration on sync PR #226 can pass summary."""
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert bad_alias not in text, f"sync PR #226 N816 alias regressed in {rel_path}"


@pytest.mark.parametrize(
    ("rel_path", "good_alias"),
    _SYNC_PR_226_SNAKE_CASE_EXCEPT_ALIASES,
    ids=[f"{path}:{alias}" for path, alias in _SYNC_PR_226_SNAKE_CASE_EXCEPT_ALIASES],
)
def test_sync_pr_226_snake_case_replacement_present(rel_path: str, good_alias: str) -> None:
    """Replacement except groups must remain after workflows sync / maint-68 regeneration."""
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert good_alias in text, f"sync PR #226 N816 fix missing snake_case alias in {rel_path}"


def test_synced_exception_groups_pass_ruff_pep8_naming() -> None:
    """Reproduce Gate lint-ruff failures from sync PR #226 (issue #227).

    Runs the same ``ruff check`` as Gate lint-ruff on the whole tree (not only
    scripts/tools) so maint-68 regeneration on sync PR #226 cannot pass summary
    while N816 violations remain anywhere in the repository.
    """
    result = subprocess.run(
        [sys.executable, "-m", "ruff", *_GATE_LINT_RUFF_ARGS],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    _assert_llm_provider_json_exception_group_is_snake_case()


def test_sync_delivery_head_fails_gate_lint_ruff_before_main_merge(tmp_path: Path) -> None:
    """sync/workflows-delivery still carries the N816 sites this PR fixes on main."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")

    _extract_git_ref_into(tmp_path, _SYNC_WORKFLOWS_DELIVERY_REF)
    result = _run_gate_lint_ruff(tmp_path)
    combined = result.stdout + result.stderr
    assert result.returncode != 0, "expected sync delivery head to fail Gate lint-ruff pre-merge"
    assert "N816" in combined
    n816_count = combined.count("N816 ")
    assert n816_count == _SYNC_PR_226_SYNC_DELIVERY_GLOBAL_N816_COUNT, (
        "sync delivery global N816 count must match maint-68 regression scope "
        f"(expected {_SYNC_PR_226_SYNC_DELIVERY_GLOBAL_N816_COUNT}, got {n816_count})"
    )


def test_maint_68_regeneration_passes_gate_lint_ruff_on_sync_delivery_overlay(
    tmp_path: Path,
) -> None:
    """Model post-merge maint-68: workflows snapshot plus merged main fixes pass lint-ruff."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")

    _extract_git_ref_into(tmp_path, _SYNC_WORKFLOWS_DELIVERY_REF)
    for rel_path in _SYNC_PR_226_N816_FIX_PATHS:
        dest = tmp_path / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel_path, dest)

    for rel_path, bad_alias in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES:
        overlay_text = (tmp_path / rel_path).read_text(encoding="utf-8")
        assert bad_alias not in overlay_text, (
            "maint-68 overlay must not keep sync PR #226 mixedCase except alias "
            f"{bad_alias!r} in {rel_path}"
        )

    result = _run_gate_lint_ruff(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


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
