"""Offline unit tests for scripts/refresh_upstream_fixtures.py."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
import scripts.refresh_upstream_fixtures as refresh_script

OLD_COMMIT = "1111111111111111111111111111111111111111"
NEW_COMMIT = "2222222222222222222222222222222222222222"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot_dir(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): (None if path.is_dir() else path.read_bytes())
        for path in sorted(root.rglob("*"))
    }


def _write_run_tree(
    target_dir: Path,
    *,
    facts_text: str,
    run_text: str = '{"run": "v1"}\n',
    manifest_text: str = '{"manifest": "v1"}\n',
    source_files: dict[str, bytes] | None = None,
    omit: str | None = None,
) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "facts.json": facts_text,
        "run.json": run_text,
        "manifest.json": manifest_text,
    }
    for name, content in files.items():
        if name != omit:
            (target_dir / name).write_text(content, encoding="utf-8")
    if omit != "source/":
        source_dir = target_dir / "source"
        source_dir.mkdir(exist_ok=True)
        for filename, raw in (source_files or {"doc.pdf": b"%PDF-1.4\n"}).items():
            (source_dir / filename).write_bytes(raw)


def _setup_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    facts_text: str = '{"facts": [1]}\n',
) -> tuple[Path, Path, str]:
    upstream_dir = tmp_path / "upstream"
    fixture_dir = upstream_dir / "demo"
    _write_run_tree(
        fixture_dir,
        facts_text=facts_text,
        run_text='{"run": "original"}\n',
        manifest_text='{"manifest": "original"}\n',
        source_files={"old.pdf": b"old-pdf"},
    )
    facts_hash = _sha256_bytes(facts_text.encode("utf-8"))
    pins_data = {
        "pins": [
            {
                "command": ["bash", "scripts/emit_reference_run.sh", "{output}"],
                "commit": OLD_COMMIT,
                "extras": [],
                "facts_sha256": facts_hash,
                "name": "demo",
                "repo": "example/Demo",
            }
        ]
    }
    pins_path = upstream_dir / "PINS.json"
    pins_path.write_text(json.dumps(pins_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    monkeypatch.setattr(refresh_script, "UPSTREAM_DIR", upstream_dir)
    monkeypatch.setattr(refresh_script, "PINS_PATH", pins_path)
    return upstream_dir, pins_path, facts_hash


def _stub_run_step(
    on_emit: Callable[[Path], None],
    recorded: list[tuple[list[str], Path | None, dict[str, str] | None]] | None = None,
) -> Callable[..., None]:
    def _fake(
        command: Sequence[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        cmd = list(command)
        if recorded is not None:
            recorded.append((cmd, cwd, env))
        if cmd[:2] == ["git", "clone"]:
            Path(cmd[3]).mkdir(parents=True, exist_ok=True)
        elif len(cmd) >= 4 and cmd[1:3] == ["-m", "venv"]:
            (Path(cmd[3]) / "bin").mkdir(parents=True, exist_ok=True)
        elif cmd[:2] == ["bash", "scripts/emit_reference_run.sh"]:
            on_emit(Path(cmd[2]))

    return _fake


def test_matching_facts_leaves_fixture_and_pins_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    facts_text = '{"facts": [1]}\n'
    upstream_dir, pins_path, _ = _setup_workspace(tmp_path, monkeypatch, facts_text=facts_text)
    fixture_dir = upstream_dir / "demo"
    fixture_before = _snapshot_dir(fixture_dir)
    upstream_before = _snapshot_dir(upstream_dir)
    pins_before = pins_path.read_bytes()

    monkeypatch.setattr(
        refresh_script,
        "_run_step",
        _stub_run_step(
            lambda out_dir: _write_run_tree(
                out_dir,
                facts_text=facts_text,
                run_text='{"run": "different-timestamp"}\n',
                manifest_text='{"manifest": "different-timestamp"}\n',
                source_files={"new.pdf": b"new-pdf"},
            )
        ),
    )

    rc = refresh_script.main([])
    captured = capsys.readouterr()

    assert rc == 0
    assert captured.out.strip() == "unchanged demo"
    assert captured.err == ""
    assert _snapshot_dir(fixture_dir) == fixture_before
    assert _snapshot_dir(upstream_dir) == upstream_before
    assert pins_path.read_bytes() == pins_before


def test_changed_facts_replaces_fixture_and_updates_commit_and_hash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    upstream_dir, pins_path, old_hash = _setup_workspace(tmp_path, monkeypatch)
    new_facts = '{"facts": [2]}\n'
    new_hash = _sha256_bytes(new_facts.encode("utf-8"))

    monkeypatch.setattr(
        refresh_script,
        "_run_step",
        _stub_run_step(
            lambda out_dir: _write_run_tree(
                out_dir,
                facts_text=new_facts,
                run_text='{"run": "updated"}\n',
                manifest_text='{"manifest": "updated"}\n',
                source_files={"updated.pdf": b"updated-pdf"},
            )
        ),
    )

    rc = refresh_script.main(["--name", "demo", "--commit", NEW_COMMIT])
    captured = capsys.readouterr()

    assert rc == 0
    assert captured.out.strip() == f"updated demo {old_hash} -> {new_hash}"
    assert captured.err == ""

    fixture_dir = upstream_dir / "demo"
    assert _snapshot_dir(fixture_dir) == {
        "facts.json": new_facts.encode("utf-8"),
        "manifest.json": b'{"manifest": "updated"}\n',
        "run.json": b'{"run": "updated"}\n',
        "source": None,
        "source/updated.pdf": b"updated-pdf",
    }
    assert sorted(path.name for path in upstream_dir.iterdir()) == ["PINS.json", "demo"]

    pins_after: dict[str, Any] = json.loads(pins_path.read_text(encoding="utf-8"))
    assert pins_after["pins"][0]["commit"] == NEW_COMMIT
    assert pins_after["pins"][0]["facts_sha256"] == new_hash


def test_failed_producer_leaves_fixture_and_pins_unchanged_and_returns_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    upstream_dir, pins_path, _ = _setup_workspace(tmp_path, monkeypatch)
    fixture_dir = upstream_dir / "demo"
    fixture_before = _snapshot_dir(fixture_dir)
    upstream_before = _snapshot_dir(upstream_dir)
    pins_before = pins_path.read_bytes()

    def _fail_emit(out_dir: Path) -> None:
        raise refresh_script.StepError(
            ["bash", "scripts/emit_reference_run.sh", str(out_dir)],
            "producer boom",
        )

    monkeypatch.setattr(refresh_script, "_run_step", _stub_run_step(_fail_emit))

    rc = refresh_script.main([])
    captured = capsys.readouterr()

    assert rc == 1
    assert captured.out == ""
    assert "failed command:" in captured.err
    assert "producer boom" in captured.err
    assert _snapshot_dir(fixture_dir) == fixture_before
    assert _snapshot_dir(upstream_dir) == upstream_before
    assert pins_path.read_bytes() == pins_before


@pytest.mark.parametrize("missing_item", ["facts.json", "run.json", "manifest.json", "source/"])
def test_missing_required_output_file_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing_item: str,
) -> None:
    upstream_dir, pins_path, _ = _setup_workspace(tmp_path, monkeypatch)
    fixture_dir = upstream_dir / "demo"
    fixture_before = _snapshot_dir(fixture_dir)
    upstream_before = _snapshot_dir(upstream_dir)
    pins_before = pins_path.read_bytes()

    monkeypatch.setattr(
        refresh_script,
        "_run_step",
        _stub_run_step(
            lambda out_dir: _write_run_tree(
                out_dir,
                facts_text='{"facts": [99]}\n',
                omit=missing_item,
            )
        ),
    )

    rc = refresh_script.main([])
    captured = capsys.readouterr()

    assert rc == 1
    assert captured.out == ""
    assert "expected output missing" in captured.err
    assert missing_item in captured.err
    assert _snapshot_dir(fixture_dir) == fixture_before
    assert _snapshot_dir(upstream_dir) == upstream_before
    assert pins_path.read_bytes() == pins_before


def test_git_commands_strip_inherited_git_repo_env_vars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    facts_text = '{"facts": [1]}\n'
    _setup_workspace(tmp_path, monkeypatch, facts_text=facts_text)

    for var in refresh_script.GIT_REPO_ENV_VARS:
        monkeypatch.setenv(var, f"/caller/repo/{var.lower()}")
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i /tmp/key")

    recorded: list[tuple[list[str], Path | None, dict[str, str] | None]] = []
    monkeypatch.setattr(
        refresh_script,
        "_run_step",
        _stub_run_step(
            lambda out_dir: _write_run_tree(out_dir, facts_text=facts_text),
            recorded=recorded,
        ),
    )

    rc = refresh_script.main([])
    assert rc == 0

    git_calls = [(cmd, env) for cmd, _, env in recorded if cmd and cmd[0] == "git"]
    assert [cmd[:2] for cmd, _ in git_calls] == [["git", "clone"], ["git", "checkout"]]
    for _, env in git_calls:
        assert env is not None
        for var in refresh_script.GIT_REPO_ENV_VARS:
            assert var not in env
        assert env.get("GIT_SSH_COMMAND") == "ssh -i /tmp/key"
        assert "PATH" in env

    emit_calls = [
        env for cmd, _, env in recorded if cmd[:2] == ["bash", "scripts/emit_reference_run.sh"]
    ]
    assert len(emit_calls) == 1
    assert emit_calls[0] is not None
    for var in refresh_script.GIT_REPO_ENV_VARS:
        assert var not in emit_calls[0]
