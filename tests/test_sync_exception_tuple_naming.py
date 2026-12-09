"""Protect automation files from exception tuple naming regressions."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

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

# MixedCase except-tuple aliases that failed Gate lint-ruff on sync PR #226.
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

_COMPLIANT_ALIAS_STYLES: tuple[tuple[str, str], ...] = (
    (
        "workflows_pr_5819_upper_snake_case",
        "\n".join(
            [
                "_SUBPROCESS_IMPORT_OS_ERRORS = (OSError,)",
                "_BASE64_DECODE_ERRORS = (ValueError,)",
                "_JSON_VALIDATION_ERRORS = (ValueError,)",
                "_SUBPROCESS_ERRORS = (OSError,)",
                "_RECORD_DECODE_ERRORS = (ValueError,)",
                "_BASE64_VALUE_ERRORS = (ValueError,)",
                "_CONFIG_READ_ERRORS = (OSError,)",
                "_JSON_VALUE_ERRORS = (ValueError,)",
                "",
                "",
                "def _parse() -> tuple[type[Exception], ...]:",
                "    requirement_parse_errors = (ValueError,)",
                "    return requirement_parse_errors",
                "",
            ]
        ),
    ),
    (
        "consumer_pr_228_lower_snake_case",
        "\n".join(
            [
                "_subprocess_import_os_errors = (OSError,)",
                "_binascii_unicode_value_errors = (ValueError,)",
                "_json_validation_errors = (ValueError,)",
                "_subprocess_run_errors = (OSError,)",
                "_binascii_unicode_value_json_errors = (ValueError,)",
                "_binascii_value_errors = (ValueError,)",
                "_config_os_unicode_errors = (OSError,)",
                "_json_value_errors = (ValueError,)",
                "",
                "",
                "def _parse() -> tuple[type[Exception], ...]:",
                "    _invalid_requirement_version_errors = (ValueError,)",
                "    return _invalid_requirement_version_errors",
                "",
            ]
        ),
    ),
)


def _run_gate_lint_ruff(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ruff", *_GATE_LINT_RUFF_ARGS],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_ruff_pep8_naming(targets: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--select", "N806,N816", *targets],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_synced_exception_groups_pass_ruff_pep8_naming() -> None:
    result = _run_ruff_pep8_naming(AUTOMATION_FILES)
    assert result.returncode == 0, result.stdout + result.stderr


def test_gate_lint_ruff_tree_matches_ci() -> None:
    """Mirror Gate lint-ruff on the full tree (sync PR #226 summary failure surface)."""
    result = _run_gate_lint_ruff(REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("rel_path", "bad_alias"),
    _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES,
    ids=[f"{path}:{alias}" for path, alias in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES],
)
def test_sync_pr_226_regression_alias_not_present(rel_path: str, bad_alias: str) -> None:
    """Each site must stay free of the mixedCase alias without pinning replacement spelling."""
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert bad_alias not in text, f"sync PR #226 N816/N806 alias regressed in {rel_path}"


def test_mixedcase_except_tuple_alias_fails_ruff_n816(tmp_path: Path) -> None:
    """Document the module-level mixedCase pattern flagged by Ruff N816 on sync PR #226."""
    bad_alias = "_jsonValu_ERRORS"
    sample = tmp_path / "except_tuple_sample.py"
    sample.write_text(f"{bad_alias} = (ValueError,)\n", encoding="utf-8")
    result = _run_ruff_pep8_naming((str(sample),))
    assert result.returncode != 0, "expected N816 to flag mixedCase module except-tuple alias"
    assert "N816" in result.stdout + result.stderr
    assert bad_alias in result.stdout + result.stderr


def test_mixedcase_local_except_tuple_alias_fails_ruff_n806(tmp_path: Path) -> None:
    """Document the function-scoped mixedCase pattern flagged by Ruff N806 on sync PR #226."""
    bad_alias = "_InvaInvaValu_ERRORS"
    sample = tmp_path / "local_except_tuple_sample.py"
    sample.write_text(
        f"def _parse() -> tuple[type[Exception], ...]:\n"
        f"    {bad_alias} = (ValueError,)\n"
        f"    return {bad_alias}\n",
        encoding="utf-8",
    )
    result = _run_ruff_pep8_naming((str(sample),))
    assert result.returncode != 0, "expected N806 to flag mixedCase local except-tuple alias"
    assert "N806" in result.stdout + result.stderr
    assert bad_alias in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("style_name", "source"),
    _COMPLIANT_ALIAS_STYLES,
    ids=[style for style, _ in _COMPLIANT_ALIAS_STYLES],
)
def test_compliant_except_tuple_aliases_pass_ruff_pep8_naming(
    tmp_path: Path,
    style_name: str,
    source: str,
) -> None:
    """Both upstream UPPER_SNAKE_CASE and consumer snake_case styles satisfy Ruff N806/N816."""
    sample = tmp_path / f"{style_name}.py"
    sample.write_text(source, encoding="utf-8")
    result = _run_ruff_pep8_naming((str(sample),))
    assert result.returncode == 0, result.stdout + result.stderr


def test_issue_230_legacy_lowercase_alias_assertion_fails_on_workflows_style() -> None:
    """Reproduce sync PR #226 pytest failure: main required PR #228 lowercase names only."""
    _, workflows_source = _COMPLIANT_ALIAS_STYLES[0]
    pr_228_llm_provider_alias = "_json_value_errors"
    with pytest.raises(AssertionError):
        assert pr_228_llm_provider_alias in workflows_source
