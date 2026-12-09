"""Protect automation files from exception tuple naming regressions."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
import tarfile
from io import BytesIO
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

_SYNC_WORKFLOWS_DELIVERY_REF = "origin/sync/workflows-delivery"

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

_SYNC_PR_226_N816_FIX_PATHS: tuple[str, ...] = tuple(
    dict.fromkeys(path for path, _ in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES)
)

# ``origin/sync/workflows-delivery`` reports eight global N816 violations before merge;
# ``_InvaInvaValu_ERRORS`` in ``sync_test_dependencies.py`` is function-scoped (N806) there.
_SYNC_PR_226_SYNC_DELIVERY_GLOBAL_N816_COUNT = 8

# Issue #231: maint-68 must promote from Workflows main at or after this commit (snake_case sync).
_ISSUE_231_WORKFLOWS_SOURCE_FLOOR = "844b30b16469a6df4d0cbde1223a19913eba5f5b"
_SYNC_PR_226_STALE_WORKFLOWS_SOURCE = "a6ba22107f981e9531d41c71fbf39ae9530e3279"
# PR #226 head while sync/workflows-delivery still snapshots the stale Workflows source (pre-#231 floor).
_SYNC_PR_226_STALE_DELIVERY_HEAD_SHA = "bfa23e4492e116891810a4aa398843044a8dba49"
_MANAGER_MOSAIC_CONSUMER_REPO = "stranske/Manager-Mosaic"
_CANARY_EVIDENCE_B64_PREFIX = "Canary evidence JSON (base64):"
# Subset promote for PR #226: phase=promote ignores scope_head_sha and binds canary evidence rows.
_MAINT_68_MANAGER_MOSAIC_SUBSET_PROMOTE_INPUT_KEYS = frozenset(
    {
        "canary_evidence_json",
        "delivery_scope",
        "dry_run",
        "phase",
        "repos",
    }
)
_WORKFLOWS_REMOTE_URL = "https://github.com/stranske/Workflows.git"
_MAINT_68_SCOPE_HEAD_DISPATCH_INPUT_KEYS = frozenset(
    {
        "delivery_scope",
        "dry_run",
        "phase",
        "repos",
        "scope_head_sha",
    }
)


def _maint_68_scope_head_dispatch_inputs_for_issue_231() -> dict[str, str]:
    """Workflow dispatch inputs when sync-core promotes Manager-Mosaic at the #231 floor SHA."""
    return {
        "repos": _MANAGER_MOSAIC_CONSUMER_REPO,
        "phase": "promote",
        "delivery_scope": "full",
        "scope_head_sha": _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
        "dry_run": "false",
    }


def _maint_68_subset_promote_dispatch_inputs(canary_evidence_json: str) -> dict[str, str]:
    """Maint 68 Manager-Mosaic promote: source_commit is bound from Maint 71 canary evidence."""
    return {
        "repos": _MANAGER_MOSAIC_CONSUMER_REPO,
        "phase": "promote",
        "delivery_scope": "full",
        "dry_run": "false",
        "canary_evidence_json": canary_evidence_json,
    }


def _git_ls_remote_sha(repository_url: str, ref: str) -> str | None:
    result = subprocess.run(
        ["git", "ls-remote", repository_url, ref],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return result.stdout.split()[0]


_WORKFLOWS_MAIN_FETCH_REF = "refs/tmp/issue-231-workflows-main"


def _git_merge_base_is_ancestor(ancestor: str, descendant: str) -> bool | None:
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


def _fetch_workflows_main_lineage_for_issue_231() -> str | None:
    """Fetch recent Workflows main plus the #231 floor commit for ancestry checks."""
    main_fetch = subprocess.run(
        [
            "git",
            "fetch",
            "--depth",
            "4096",
            _WORKFLOWS_REMOTE_URL,
            f"main:{_WORKFLOWS_MAIN_FETCH_REF}",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    floor_fetch = subprocess.run(
        [
            "git",
            "fetch",
            "--depth",
            "1",
            _WORKFLOWS_REMOTE_URL,
            f"{_ISSUE_231_WORKFLOWS_SOURCE_FLOOR}:refs/tmp/issue-231-workflows-floor",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    stale_fetch = subprocess.run(
        [
            "git",
            "fetch",
            "--depth",
            "1",
            _WORKFLOWS_REMOTE_URL,
            f"{_SYNC_PR_226_STALE_WORKFLOWS_SOURCE}:refs/tmp/issue-231-workflows-stale",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    if main_fetch.returncode != 0 or floor_fetch.returncode != 0 or stale_fetch.returncode != 0:
        return None
    tip = subprocess.run(
        ["git", "rev-parse", _WORKFLOWS_MAIN_FETCH_REF],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if tip.returncode != 0 or not tip.stdout.strip():
        return None
    return tip.stdout.strip()


def _sync_workflows_delivery_ref_available() -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", _SYNC_WORKFLOWS_DELIVERY_REF],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def _sync_delivery_commit_message() -> str:
    result = subprocess.run(
        ["git", "log", "-1", "--format=%B", _SYNC_WORKFLOWS_DELIVERY_REF],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _sync_delivery_head_sha() -> str | None:
    if not _sync_workflows_delivery_ref_available():
        return None
    result = subprocess.run(
        ["git", "rev-parse", _SYNC_WORKFLOWS_DELIVERY_REF],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha if len(sha) == 40 else None


def _parse_workflows_source_commit(commit_message: str) -> str | None:
    prefix = "Source commit:"
    for line in commit_message.splitlines():
        if line.startswith(prefix):
            sha = line[len(prefix) :].strip()
            return sha if len(sha) == 40 else None
    return None


def _sync_delivery_workflows_source_commit() -> str | None:
    if not _sync_workflows_delivery_ref_available():
        return None
    return _parse_workflows_source_commit(_sync_delivery_commit_message())


def _sync_delivery_uses_stale_workflows_source() -> bool:
    source = _sync_delivery_workflows_source_commit()
    return source == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE


def _parse_sync_delivery_canary_evidence(commit_message: str) -> dict | None:
    for line in commit_message.splitlines():
        if not line.startswith(_CANARY_EVIDENCE_B64_PREFIX):
            continue
        payload = line[len(_CANARY_EVIDENCE_B64_PREFIX) :].strip()
        try:
            decoded = json.loads(base64.b64decode(payload))
        except (ValueError, json.JSONDecodeError):
            return None
        if not isinstance(decoded, dict):
            return None
        return decoded
    return None


def _canary_evidence_source_commits(evidence: dict) -> frozenset[str]:
    commits: set[str] = set()
    for row in evidence.get("results", []):
        source_commit = row.get("source_commit")
        if isinstance(source_commit, str) and len(source_commit) == 40:
            commits.add(source_commit)
    return frozenset(commits)


def _canary_evidence_repos(evidence: dict) -> frozenset[str]:
    repos: set[str] = set()
    for row in evidence.get("results", []):
        repo = row.get("repo")
        if isinstance(repo, str) and repo.strip():
            repos.add(repo.strip())
    return frozenset(repos)


def _mosaic_source_commit_from_canary_evidence(evidence: dict) -> str | None:
    for row in evidence.get("results", []):
        if row.get("repo") != _MANAGER_MOSAIC_CONSUMER_REPO:
            continue
        source_commit = row.get("source_commit")
        if isinstance(source_commit, str) and len(source_commit) == 40:
            return source_commit
    return None


def _promote_bound_workflows_source_from_canary_evidence(evidence: dict) -> str | None:
    """Maint 68 promote compiles source_commit from canary evidence rows (fleet-wide binding)."""
    commits = _canary_evidence_source_commits(evidence)
    if len(commits) == 1:
        return next(iter(commits))
    mosaic_source = _mosaic_source_commit_from_canary_evidence(evidence)
    return mosaic_source


def _fetch_workflows_commit_ref(sha: str, ref_name: str) -> bool:
    result = subprocess.run(
        [
            "git",
            "fetch",
            "--depth",
            "1",
            _WORKFLOWS_REMOTE_URL,
            f"{sha}:{ref_name}",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    return result.returncode == 0


_WORKFLOWS_FLOOR_ANCESTRY_REF = "refs/tmp/issue-231-workflows-floor"
_WORKFLOWS_STALE_SOURCE_REF = "refs/tmp/issue-231-workflows-stale"
_WORKFLOWS_SOURCE_CANDIDATE_REF = "refs/tmp/issue-231-workflows-source-candidate"


def _ensure_workflows_issue_231_source_refs() -> bool:
    """Fetch Workflows SHAs for issue #231 floor vs PR #226 stale snapshot comparisons."""
    floor_ok = _fetch_workflows_commit_ref(
        _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
        _WORKFLOWS_FLOOR_ANCESTRY_REF,
    )
    stale_ok = _fetch_workflows_commit_ref(
        _SYNC_PR_226_STALE_WORKFLOWS_SOURCE,
        _WORKFLOWS_STALE_SOURCE_REF,
    )
    return floor_ok and stale_ok


def _workflows_git_show_text(workflows_ref: str, rel_path: str) -> str | None:
    result = subprocess.run(
        ["git", "show", f"{workflows_ref}:{rel_path}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout


def _materialize_workflows_automation_files(directory: Path, workflows_ref: str) -> tuple[str, ...]:
    written: list[str] = []
    for rel_path in AUTOMATION_FILES:
        text = _workflows_git_show_text(workflows_ref, rel_path)
        if text is None:
            continue
        dest = directory / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        written.append(rel_path)
    return tuple(written)


def _workflows_source_satisfies_issue_231_floor(source: str) -> bool | None:
    """True when Workflows source includes issue #231 snake_case template (floor is ancestor)."""
    if source == _ISSUE_231_WORKFLOWS_SOURCE_FLOOR:
        return True
    if source == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE:
        return False
    if not _fetch_workflows_commit_ref(
        _ISSUE_231_WORKFLOWS_SOURCE_FLOOR, _WORKFLOWS_FLOOR_ANCESTRY_REF
    ):
        return None
    if not _fetch_workflows_commit_ref(source, _WORKFLOWS_SOURCE_CANDIDATE_REF):
        return None
    ancestry = _git_merge_base_is_ancestor(
        _WORKFLOWS_FLOOR_ANCESTRY_REF,
        _WORKFLOWS_SOURCE_CANDIDATE_REF,
    )
    if ancestry is None:
        return None
    return ancestry


def _maint_68_canary_evidence_structural_promote_ready(evidence: dict) -> bool:
    """Fleet-wide canary rows name Manager-Mosaic and agree on a single source_commit."""
    commits = _canary_evidence_source_commits(evidence)
    if len(commits) != 1:
        return False
    source = next(iter(commits))
    if source == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE:
        return False
    repos = _canary_evidence_repos(evidence)
    if _MANAGER_MOSAIC_CONSUMER_REPO not in repos:
        return False
    mosaic_source = _mosaic_source_commit_from_canary_evidence(evidence)
    return mosaic_source == source


def _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence: dict) -> bool:
    """True when Maint 71 evidence can promote Manager-Mosaic at Workflows source >= #231 floor."""
    if not _maint_68_canary_evidence_structural_promote_ready(evidence):
        return False
    source = next(iter(_canary_evidence_source_commits(evidence)))
    floor_ok = _workflows_source_satisfies_issue_231_floor(source)
    return floor_ok is True


def _issue_231_green_summary_preconditions_met(
    *,
    workflows_source: str,
    evidence: dict | None,
    gate_lint_ruff_returncode: int,
) -> bool:
    """Gate ``summary`` N816 path on PR #226 after maint-68 promote from the #231 Workflows floor."""
    if gate_lint_ruff_returncode != 0:
        return False
    if workflows_source == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE:
        return False
    floor_ok = _workflows_source_satisfies_issue_231_floor(workflows_source)
    if floor_ok is not True:
        return False
    if evidence is None:
        return False
    return _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence)


def _sync_delivery_promote_bound_workflows_source() -> str | None:
    if not _sync_workflows_delivery_ref_available():
        return None
    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())
    if evidence is None:
        return None
    return _promote_bound_workflows_source_from_canary_evidence(evidence)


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
    """Each site must stay fixed so maint-68 regeneration on sync PR #226 can pass summary."""
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert bad_alias not in text, f"sync PR #226 N816/N806 alias regressed in {rel_path}"


@pytest.mark.parametrize(
    ("rel_path", "good_alias"),
    _SYNC_PR_226_SNAKE_CASE_EXCEPT_ALIASES,
    ids=[f"{path}:{alias}" for path, alias in _SYNC_PR_226_SNAKE_CASE_EXCEPT_ALIASES],
)
def test_sync_pr_226_snake_case_replacement_present(rel_path: str, good_alias: str) -> None:
    """Replacement except groups must remain after workflows sync / maint-68 regeneration."""
    text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert good_alias in text, f"sync PR #226 N816 fix missing snake_case alias in {rel_path}"


def test_sync_delivery_records_workflows_source_commit() -> None:
    """Maint-68 promote commits must record Workflows source_commit for verification (#231)."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    source = _sync_delivery_workflows_source_commit()
    assert source is not None, "sync delivery head must include 'Source commit:' in commit body"


def test_sync_delivery_body_source_matches_canary_evidence_binding() -> None:
    """Maint-68 promote binds to canary evidence source_commit, not only dispatch scope_head_sha."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    commit_message = _sync_delivery_commit_message()
    body_source = _parse_workflows_source_commit(commit_message)
    assert body_source is not None
    evidence = _parse_sync_delivery_canary_evidence(commit_message)
    assert evidence is not None, "sync delivery commit must embed Maint 71 canary evidence JSON"
    evidence_sources = _canary_evidence_source_commits(evidence)
    assert evidence_sources, "canary evidence must list at least one source_commit row"
    assert evidence_sources == {body_source}, (
        "Source commit: line must match the fleet-wide canary evidence binding "
        f"(body={body_source}, evidence sources={sorted(evidence_sources)})"
    )


def test_sync_delivery_stale_canary_evidence_fleet_pins_stale_workflows_source() -> None:
    """Open-canary rows on the stale promote still bind every repo to Workflows a6ba221."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip("canary fleet pin check applies only while sync delivery is on stale source")
    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())
    assert evidence is not None
    evidence_sources = _canary_evidence_source_commits(evidence)
    assert evidence_sources == {_SYNC_PR_226_STALE_WORKFLOWS_SOURCE}


def test_sync_delivery_stale_canary_evidence_omits_manager_mosaic_row() -> None:
    """Stale promote evidence lists canary repos only; Manager-Mosaic needs a fresh Maint 71 row."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip(
            "Manager-Mosaic omission check applies only while sync delivery is on stale source"
        )
    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())
    assert evidence is not None
    repos = _canary_evidence_repos(evidence)
    assert repos, "canary evidence must list at least one repo row"
    assert _MANAGER_MOSAIC_CONSUMER_REPO not in repos


def test_maint_68_scope_head_dispatch_inputs_pin_issue_231_workflows_floor() -> None:
    """Document the Maint 68 promote dispatch sync-core must run after fresh Maint 71 evidence."""
    inputs = _maint_68_scope_head_dispatch_inputs_for_issue_231()
    assert frozenset(inputs) == _MAINT_68_SCOPE_HEAD_DISPATCH_INPUT_KEYS
    assert inputs["repos"] == _MANAGER_MOSAIC_CONSUMER_REPO
    assert inputs["scope_head_sha"] == _ISSUE_231_WORKFLOWS_SOURCE_FLOOR
    assert inputs["phase"] == "promote"


def test_maint_68_subset_promote_dispatch_inputs_bind_canary_evidence_json() -> None:
    """Production promote refuses scope_head_sha alone; sync-core must pass Maint 71 evidence JSON."""
    sample_canary = json.dumps(_FLOOR_FLEET_PROMOTE_EVIDENCE)
    inputs = _maint_68_subset_promote_dispatch_inputs(sample_canary)
    assert frozenset(inputs) == _MAINT_68_MANAGER_MOSAIC_SUBSET_PROMOTE_INPUT_KEYS
    assert inputs["repos"] == _MANAGER_MOSAIC_CONSUMER_REPO
    assert inputs["phase"] == "promote"
    assert inputs["canary_evidence_json"] == sample_canary
    scope_head = _maint_68_scope_head_dispatch_inputs_for_issue_231()
    assert "scope_head_sha" in scope_head
    assert "canary_evidence_json" not in scope_head
    assert "scope_head_sha" not in inputs
    assert "canary_evidence_json" in inputs


def test_issue_231_floor_canary_evidence_json_qualifies_subset_promote_dispatch() -> None:
    """When Maint 71 supplies floor fleet JSON, structural promote readiness must pass."""
    canary_json = json.dumps(_FLOOR_FLEET_PROMOTE_EVIDENCE)
    evidence = json.loads(canary_json)
    assert _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence)
    dispatch = _maint_68_subset_promote_dispatch_inputs(canary_json)
    assert json.loads(dispatch["canary_evidence_json"]) == evidence


def test_sync_delivery_stale_head_sha_pins_pr_226_until_floor_promote() -> None:
    """While Workflows source stays a6ba221, PR #226 head must advance only via sync-core promote."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip("stale delivery head pin applies only before maint-68 floor promote")
    head = _sync_delivery_head_sha()
    assert head == _SYNC_PR_226_STALE_DELIVERY_HEAD_SHA
    assert _sync_delivery_workflows_source_commit() == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE


def test_issue_231_workflows_source_floor_is_reachable_on_workflows_remote() -> None:
    """Promote target SHA must exist on stranske/Workflows before sync-core can bind it."""
    resolved = _git_ls_remote_sha(_WORKFLOWS_REMOTE_URL, _ISSUE_231_WORKFLOWS_SOURCE_FLOOR)
    if resolved is None:
        pytest.skip("Workflows remote unreachable from this runner")
    assert resolved == _ISSUE_231_WORKFLOWS_SOURCE_FLOOR


def test_issue_231_workflows_floor_is_contained_in_workflows_main() -> None:
    """Maint 68 promote at the #231 floor must target a commit already merged to Workflows main."""
    main_tip = _fetch_workflows_main_lineage_for_issue_231()
    if main_tip is None:
        pytest.skip("Workflows remote unreachable from this runner")
    floor_on_main = _git_merge_base_is_ancestor(
        _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
        _WORKFLOWS_MAIN_FETCH_REF,
    )
    if floor_on_main is None:
        pytest.skip("Workflows ancestry could not be resolved from shallow fetch")
    assert floor_on_main, "issue #231 floor SHA must be contained in recent Workflows main"


def test_stale_pr_226_workflows_snapshot_differs_from_issue_231_floor() -> None:
    """PR #226 head still pins a6ba221; issue #231 requires regeneration from 844b30b1 or later."""
    assert _SYNC_PR_226_STALE_WORKFLOWS_SOURCE != _ISSUE_231_WORKFLOWS_SOURCE_FLOOR
    stale = _git_ls_remote_sha(_WORKFLOWS_REMOTE_URL, _SYNC_PR_226_STALE_WORKFLOWS_SOURCE)
    floor = _git_ls_remote_sha(_WORKFLOWS_REMOTE_URL, _ISSUE_231_WORKFLOWS_SOURCE_FLOOR)
    if stale is None or floor is None:
        pytest.skip("Workflows remote unreachable from this runner")
    assert stale == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE
    assert floor == _ISSUE_231_WORKFLOWS_SOURCE_FLOOR


def test_stale_pr_226_workflows_snapshot_does_not_satisfy_issue_231_floor() -> None:
    """Stale a6ba221 is not on the Workflows lineage that contains the #231 floor fix."""
    result = _workflows_source_satisfies_issue_231_floor(_SYNC_PR_226_STALE_WORKFLOWS_SOURCE)
    if result is None:
        pytest.skip("Workflows remote unreachable from this runner")
    assert result is False


def test_issue_231_workflows_source_floor_satisfies_floor_requirement() -> None:
    """Promote target SHA 844b30b1 must count as meeting the issue #231 source floor."""
    result = _workflows_source_satisfies_issue_231_floor(_ISSUE_231_WORKFLOWS_SOURCE_FLOOR)
    if result is None:
        pytest.skip("Workflows remote unreachable from this runner")
    assert result is True


def test_workflows_issue_231_floor_automation_scripts_pass_ruff_pep8_naming(
    tmp_path: Path,
) -> None:
    """Maint-68 promote from #231 floor regenerates automation scripts that clear Gate N816."""
    if not _ensure_workflows_issue_231_source_refs():
        pytest.skip("Workflows remote unreachable from this runner")
    materialized = _materialize_workflows_automation_files(
        tmp_path,
        _WORKFLOWS_FLOOR_ANCESTRY_REF,
    )
    assert materialized == AUTOMATION_FILES
    targets = tuple(str(tmp_path / rel_path) for rel_path in materialized)
    result = _run_ruff_pep8_naming(targets)
    assert result.returncode == 0, result.stdout + result.stderr


def test_workflows_floor_automation_scripts_exclude_pr_226_mixedcase_aliases(
    tmp_path: Path,
) -> None:
    """Floor Workflows snapshot must drop every mixedCase except alias that blocks PR #226 summary."""
    if not _ensure_workflows_issue_231_source_refs():
        pytest.skip("Workflows remote unreachable from this runner")
    materialized = _materialize_workflows_automation_files(
        tmp_path,
        _WORKFLOWS_FLOOR_ANCESTRY_REF,
    )
    assert materialized == AUTOMATION_FILES
    for rel_path, bad_alias in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES:
        text = (tmp_path / rel_path).read_text(encoding="utf-8")
        assert (
            bad_alias not in text
        ), f"Workflows #231 floor still ships mixedCase alias {bad_alias!r} in {rel_path}"


def test_workflows_stale_snapshot_automation_scripts_carry_pr_226_mixedcase() -> None:
    """PR #226 still snapshots Workflows a6ba221, which ships the mixedCase aliases Gate rejects."""
    if not _ensure_workflows_issue_231_source_refs():
        pytest.skip("Workflows remote unreachable from this runner")
    for rel_path, bad_alias in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES:
        text = _workflows_git_show_text(_WORKFLOWS_STALE_SOURCE_REF, rel_path)
        assert text is not None, f"stale Workflows source must include {rel_path}"
        assert bad_alias in text, (
            f"stale Workflows source lost mixedCase alias {bad_alias!r} in {rel_path}; "
            "update regression tuple if maint-68 already promoted"
        )


def test_issue_231_stale_pr_226_head_blocks_green_summary_acceptance(
    tmp_path: Path,
) -> None:
    """Issue #231 Gate summary stays red on bfa23e44 until sync-core promote advances the source."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip("stale-head acceptance guard applies only before maint-68 floor promote")
    if not _ensure_workflows_issue_231_source_refs():
        pytest.skip("Workflows remote unreachable from this runner")

    floor_paths = _materialize_workflows_automation_files(
        tmp_path / "workflows-floor",
        _WORKFLOWS_FLOOR_ANCESTRY_REF,
    )
    assert floor_paths == AUTOMATION_FILES
    floor_targets = tuple(str(tmp_path / "workflows-floor" / rel_path) for rel_path in floor_paths)
    floor_ruff = _run_ruff_pep8_naming(floor_targets)
    assert floor_ruff.returncode == 0, floor_ruff.stdout + floor_ruff.stderr

    delivery_root = tmp_path / "sync-delivery"
    _extract_git_ref_into(delivery_root, _SYNC_WORKFLOWS_DELIVERY_REF)
    delivery_ruff = _run_gate_lint_ruff(delivery_root)
    combined = delivery_ruff.stdout + delivery_ruff.stderr
    assert (
        delivery_ruff.returncode != 0
    ), "live sync delivery must still fail Gate lint-ruff pre-promote"
    assert "N816" in combined

    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())
    assert evidence is not None
    assert not _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence)
    assert _sync_delivery_head_sha() == _SYNC_PR_226_STALE_DELIVERY_HEAD_SHA


def test_maint_68_subset_promote_workflow_inputs_require_canary_evidence_json() -> None:
    """Promote binds source_commit from canary_evidence_json, not scope_head_sha alone (#231)."""
    assert "canary_evidence_json" in _MAINT_68_MANAGER_MOSAIC_SUBSET_PROMOTE_INPUT_KEYS
    assert "scope_head_sha" not in _MAINT_68_MANAGER_MOSAIC_SUBSET_PROMOTE_INPUT_KEYS
    assert (
        frozenset(
            {
                "canary_evidence_json",
                "delivery_scope",
                "dry_run",
                "phase",
                "repos",
            }
        )
        == _MAINT_68_MANAGER_MOSAIC_SUBSET_PROMOTE_INPUT_KEYS
    )


@pytest.mark.parametrize(
    ("evidence", "ready"),
    (
        (
            {
                "results": [
                    {
                        "repo": "stranske/Travel-Plan-Permission",
                        "source_commit": _SYNC_PR_226_STALE_WORKFLOWS_SOURCE,
                    },
                ],
            },
            False,
        ),
        (
            {
                "results": [
                    {
                        "repo": _MANAGER_MOSAIC_CONSUMER_REPO,
                        "source_commit": _SYNC_PR_226_STALE_WORKFLOWS_SOURCE,
                    },
                ],
            },
            False,
        ),
        (
            {
                "results": [
                    {
                        "repo": "stranske/Travel-Plan-Permission",
                        "source_commit": _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
                    },
                ],
            },
            False,
        ),
        (
            {
                "results": [
                    {
                        "repo": _MANAGER_MOSAIC_CONSUMER_REPO,
                        "source_commit": _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
                    },
                    {
                        "repo": "stranske/Travel-Plan-Permission",
                        "source_commit": _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
                    },
                ],
            },
            True,
        ),
    ),
    ids=[
        "stale-fleet-no-mosaic",
        "mosaic-row-still-stale-source",
        "floor-source-without-mosaic-row",
        "floor-fleet-includes-mosaic",
    ],
)
def test_maint_68_canary_evidence_promote_readiness(evidence: dict, ready: bool) -> None:
    assert _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence) is ready


def test_sync_delivery_embedded_canary_not_ready_for_maint_68_promote_at_floor() -> None:
    """Live PR #226 promote plan still blocks regen until sync-core supplies fresh Maint 71 JSON."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip("embedded canary readiness check applies only on stale sync delivery head")
    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())
    assert evidence is not None
    assert not _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence)


_FLOOR_FLEET_PROMOTE_EVIDENCE: dict = {
    "results": [
        {
            "repo": _MANAGER_MOSAIC_CONSUMER_REPO,
            "source_commit": _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
        },
        {
            "repo": "stranske/Travel-Plan-Permission",
            "source_commit": _ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
        },
    ],
}


def test_maint_68_promote_readiness_requires_floor_ancestry_beyond_structure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Structural fleet agreement is insufficient when source_commit lacks #231 floor ancestry."""
    assert _maint_68_canary_evidence_structural_promote_ready(_FLOOR_FLEET_PROMOTE_EVIDENCE)
    monkeypatch.setattr(
        "tests.test_sync_exception_tuple_naming._workflows_source_satisfies_issue_231_floor",
        lambda _source: False,
    )
    assert not _maint_68_canary_evidence_promote_ready_for_manager_mosaic(
        _FLOOR_FLEET_PROMOTE_EVIDENCE
    )


def test_issue_231_sync_delivery_maint_68_promote_readiness_matches_head() -> None:
    """sync/workflows-delivery head must not qualify for promote until #231 floor evidence lands."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    source = _sync_delivery_workflows_source_commit()
    assert source is not None, "sync delivery head must include 'Source commit:' in commit body"
    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())

    if _sync_delivery_uses_stale_workflows_source():
        bound_source = _sync_delivery_promote_bound_workflows_source() or source
        assert bound_source == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE
        floor_ok = _workflows_source_satisfies_issue_231_floor(source)
        if floor_ok is not None:
            assert floor_ok is False
        if evidence is not None:
            assert not _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence)
            assert _MANAGER_MOSAIC_CONSUMER_REPO not in _canary_evidence_repos(evidence)
        return

    assert source != _SYNC_PR_226_STALE_WORKFLOWS_SOURCE
    floor_ok = _workflows_source_satisfies_issue_231_floor(source)
    if floor_ok is None:
        pytest.skip("Workflows remote unreachable from this runner")
    assert floor_ok
    assert evidence is not None
    assert _maint_68_canary_evidence_promote_ready_for_manager_mosaic(evidence)
    assert _sync_delivery_promote_bound_workflows_source() == source


def test_sync_delivery_head_fails_gate_lint_ruff_before_main_merge(tmp_path: Path) -> None:
    """sync/workflows-delivery still carries the N816 sites this PR fixes on main."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip(
            "sync delivery no longer snapshots stale Workflows source; "
            "see test_sync_delivery_from_fixed_workflows_source_passes_gate_lint_ruff"
        )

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


def test_sync_delivery_from_fixed_workflows_source_passes_gate_lint_ruff(
    tmp_path: Path,
) -> None:
    """After maint-68 regen from Workflows >= #231 floor, sync PR #226 summary must pass without main overlay."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if _sync_delivery_uses_stale_workflows_source():
        pytest.skip(
            f"sync delivery still on stale Workflows source {_SYNC_PR_226_STALE_WORKFLOWS_SOURCE}; "
            f"issue #231 requires maint-68 promote from >= {_ISSUE_231_WORKFLOWS_SOURCE_FLOOR}"
        )

    source = _sync_delivery_workflows_source_commit()
    assert source is not None
    assert source != _SYNC_PR_226_STALE_WORKFLOWS_SOURCE
    floor_ok = _workflows_source_satisfies_issue_231_floor(source)
    if floor_ok is None:
        pytest.skip("Workflows remote unreachable from this runner")
    assert floor_ok, (
        "regenerated sync delivery must use Workflows source on or after issue #231 floor "
        f"{_ISSUE_231_WORKFLOWS_SOURCE_FLOOR}, got {source}"
    )
    bound_source = _sync_delivery_promote_bound_workflows_source()
    assert bound_source == source
    assert bound_source != _SYNC_PR_226_STALE_WORKFLOWS_SOURCE
    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())
    assert evidence is not None
    canary_repos = _canary_evidence_repos(evidence)
    assert _MANAGER_MOSAIC_CONSUMER_REPO in canary_repos
    mosaic_source = _mosaic_source_commit_from_canary_evidence(evidence)
    assert mosaic_source == source
    assert mosaic_source != _SYNC_PR_226_STALE_WORKFLOWS_SOURCE

    _extract_git_ref_into(tmp_path, _SYNC_WORKFLOWS_DELIVERY_REF)
    for rel_path, bad_alias in _SYNC_PR_226_MIXEDCASE_EXCEPT_ALIASES:
        text = (tmp_path / rel_path).read_text(encoding="utf-8")
        assert (
            bad_alias not in text
        ), f"regenerated sync delivery must not ship mixedCase except alias {bad_alias!r} in {rel_path}"

    result = _run_gate_lint_ruff(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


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


def test_simulated_maint_68_floor_regen_on_stale_sync_delivery_passes_gate_lint_ruff(
    tmp_path: Path,
) -> None:
    """Post-promote PR #226 head: sync delivery tree + Workflows #231 floor scripts clears summary lint."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip("floor regen simulation applies only while live sync delivery is stale")
    if not _ensure_workflows_issue_231_source_refs():
        pytest.skip("Workflows remote unreachable from this runner")

    delivery_root = tmp_path / "delivery"
    _extract_git_ref_into(delivery_root, _SYNC_WORKFLOWS_DELIVERY_REF)
    materialized = _materialize_workflows_automation_files(
        delivery_root,
        _WORKFLOWS_FLOOR_ANCESTRY_REF,
    )
    assert materialized == AUTOMATION_FILES

    result = _run_gate_lint_ruff(delivery_root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_issue_231_stale_sync_delivery_fails_green_summary_preconditions(tmp_path: Path) -> None:
    """Live PR #226 head cannot satisfy acceptance until sync-core maint-68 floor promote lands."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip("stale precondition guard applies only before maint-68 floor promote")

    source = _sync_delivery_workflows_source_commit()
    assert source == _SYNC_PR_226_STALE_WORKFLOWS_SOURCE
    evidence = _parse_sync_delivery_canary_evidence(_sync_delivery_commit_message())

    delivery_root = tmp_path / "sync-delivery"
    _extract_git_ref_into(delivery_root, _SYNC_WORKFLOWS_DELIVERY_REF)
    delivery_ruff = _run_gate_lint_ruff(delivery_root)

    assert not _issue_231_green_summary_preconditions_met(
        workflows_source=source,
        evidence=evidence,
        gate_lint_ruff_returncode=delivery_ruff.returncode,
    )


def test_issue_231_simulated_floor_regen_meets_green_summary_preconditions(
    tmp_path: Path,
) -> None:
    """Post-promote PR #226 head: floor scripts + fleet canary evidence model green Gate summary."""
    if not _sync_workflows_delivery_ref_available():
        pytest.skip(f"{_SYNC_WORKFLOWS_DELIVERY_REF} not available in this checkout")
    if not _sync_delivery_uses_stale_workflows_source():
        pytest.skip("floor regen precondition model applies only while live sync delivery is stale")
    if not _ensure_workflows_issue_231_source_refs():
        pytest.skip("Workflows remote unreachable from this runner")

    delivery_root = tmp_path / "delivery"
    _extract_git_ref_into(delivery_root, _SYNC_WORKFLOWS_DELIVERY_REF)
    materialized = _materialize_workflows_automation_files(
        delivery_root,
        _WORKFLOWS_FLOOR_ANCESTRY_REF,
    )
    assert materialized == AUTOMATION_FILES

    delivery_ruff = _run_gate_lint_ruff(delivery_root)
    assert delivery_ruff.returncode == 0, delivery_ruff.stdout + delivery_ruff.stderr
    assert _issue_231_green_summary_preconditions_met(
        workflows_source=_ISSUE_231_WORKFLOWS_SOURCE_FLOOR,
        evidence=_FLOOR_FLEET_PROMOTE_EVIDENCE,
        gate_lint_ruff_returncode=delivery_ruff.returncode,
    )


def test_parse_sync_delivery_canary_evidence_rejects_non_dict_json() -> None:
    """Malformed canary payloads must not pass as structural evidence dicts."""
    for payload_obj in (["list"], "string", 1):
        encoded = base64.b64encode(json.dumps(payload_obj).encode()).decode()
        message = f"{_CANARY_EVIDENCE_B64_PREFIX} {encoded}\n"
        assert _parse_sync_delivery_canary_evidence(message) is None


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
