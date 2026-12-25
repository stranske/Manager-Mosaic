#!/usr/bin/env python3
"""Refresh committed upstream reference run folders from pinned commits."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_DIR = REPO_ROOT / "tests" / "fixtures" / "upstream"
PINS_PATH = UPSTREAM_DIR / "PINS.json"
REQUIRED_FILES: tuple[str, ...] = ("facts.json", "run.json", "manifest.json")
GIT_REPO_ENV_VARS: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
)


class StepError(RuntimeError):
    """Raised when a refresh step fails."""

    def __init__(self, command: Sequence[str], output: str) -> None:
        super().__init__(output)
        self.command = list(command)
        self.output = output


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run_step(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> None:
    try:
        completed = subprocess.run(
            list(command),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise StepError(command, str(exc)) from exc

    if completed.returncode != 0:
        parts = [part for part in (completed.stdout.strip(), completed.stderr.strip()) if part]
        combined = "\n".join(parts) if parts else f"exited with status {completed.returncode}"
        raise StepError(command, combined)


def _run_step_capture(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> str:
    try:
        completed = subprocess.run(
            list(command),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
    except OSError as exc:
        raise StepError(command, str(exc)) from exc
    except subprocess.CalledProcessError as exc:
        parts = [part for part in (exc.stdout.strip(), exc.stderr.strip()) if part]
        combined = "\n".join(parts) if parts else f"exited with status {exc.returncode}"
        raise StepError(command, combined) from exc
    return completed.stdout.strip()


def _venv_bin_dir(venv_dir: Path) -> Path:
    bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
    if bin_dir.is_dir():
        return bin_dir
    fallback = venv_dir / "bin"
    return fallback


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    for var in GIT_REPO_ENV_VARS:
        env.pop(var, None)
    return env


def _venv_env(venv_dir: Path, venv_bin: Path) -> dict[str, str]:
    env = _git_env()
    existing_path = env.get("PATH", "")
    env["PATH"] = f"{venv_bin}{os.pathsep}{existing_path}" if existing_path else str(venv_bin)
    env["VIRTUAL_ENV"] = str(venv_dir)
    env.pop("PYTHONHOME", None)
    return env


def _write_pins(pins_path: Path, data: dict[str, Any]) -> None:
    serialized = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".PINS.tmp-", dir=pins_path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
        os.replace(tmp_path, pins_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _replace_fixture_dir(out_dir: Path, target_dir: Path) -> Path | None:
    """Swap committed fixture contents. Returns backup dir until pins are written successfully."""
    staging_dir = Path(tempfile.mkdtemp(prefix=f".{target_dir.name}.tmp-", dir=target_dir.parent))
    backup_dir: Path | None = None
    try:
        for filename in REQUIRED_FILES:
            shutil.copy2(out_dir / filename, staging_dir / filename)
        shutil.copytree(out_dir / "source", staging_dir / "source")

        if target_dir.exists():
            backup_dir = Path(
                tempfile.mkdtemp(prefix=f".{target_dir.name}.bak-", dir=target_dir.parent)
            )
            backup_dir.rmdir()
            target_dir.rename(backup_dir)

        staging_dir.rename(target_dir)
    except BaseException:
        if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
            backup_dir.rename(target_dir)
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return backup_dir


def _restore_fixture_dir(target_dir: Path, backup_dir: Path | None) -> None:
    if backup_dir is not None and backup_dir.exists():
        if target_dir.exists():
            shutil.rmtree(target_dir)
        backup_dir.rename(target_dir)
    elif target_dir.exists():
        shutil.rmtree(target_dir)


def _discard_fixture_backup(backup_dir: Path | None) -> None:
    if backup_dir is not None and backup_dir.exists():
        shutil.rmtree(backup_dir)


def _refresh_pin(
    pin: dict[str, Any],
    *,
    pins_data: dict[str, Any],
    pins_path: Path,
    upstream_dir: Path,
    commit_override: str | None = None,
) -> str:
    name = str(pin["name"])
    repo = str(pin["repo"])
    target_commit = commit_override if commit_override is not None else str(pin["commit"])
    extras = [str(item) for item in pin.get("extras", [])]
    command_template = [str(part) for part in pin["command"]]
    old_hash = str(pin["facts_sha256"])

    with tempfile.TemporaryDirectory(prefix=f"mosaic-refresh-{name}-") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        clone_dir = tmp_root / "repo"
        venv_dir = tmp_root / "venv"
        out_dir = tmp_root / "output"
        out_dir.mkdir()

        repo_url = f"https://github.com/{repo}.git"
        git_env = _git_env()
        _run_step(["git", "clone", repo_url, str(clone_dir)], env=git_env)
        _run_step(["git", "checkout", target_commit], cwd=clone_dir, env=git_env)
        resolved_commit = _run_step_capture(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=clone_dir,
            env=git_env,
        )
        if not re.match(r"^[0-9a-f]{40}$", resolved_commit):
            raise StepError(
                ["git", "rev-parse", "--verify", "HEAD"],
                f"resolved commit {resolved_commit!r} is not a valid 40-character SHA",
            )
        _run_step([sys.executable, "-m", "venv", str(venv_dir)])

        venv_bin = _venv_bin_dir(venv_dir)
        venv_python = venv_bin / ("python.exe" if os.name == "nt" else "python")
        env = _venv_env(venv_dir, venv_bin)

        install_spec = f".[{','.join(extras)}]" if extras else "."
        _run_step(
            [str(venv_python), "-m", "pip", "install", "-e", install_spec],
            cwd=clone_dir,
            env=env,
        )

        emit_command = [part.replace("{output}", str(out_dir)) for part in command_template]
        _run_step(emit_command, cwd=clone_dir, env=env)

        missing: list[str] = [
            filename for filename in REQUIRED_FILES if not (out_dir / filename).is_file()
        ]
        if not (out_dir / "source").is_dir():
            missing.append("source/")
        if missing:
            raise StepError(
                emit_command,
                f"expected output missing from {out_dir}: {', '.join(missing)}",
            )

        new_hash = _sha256_file(out_dir / "facts.json")
        target_dir = upstream_dir / name
        committed_facts = target_dir / "facts.json"
        committed_matches = committed_facts.is_file() and _sha256_file(committed_facts) == new_hash

        if new_hash == old_hash and committed_matches:
            if commit_override is not None and pin["commit"] != resolved_commit:
                old_commit = str(pin["commit"])
                pin["commit"] = resolved_commit
                try:
                    _write_pins(pins_path, pins_data)
                except BaseException:
                    pin["commit"] = old_commit
                    raise
            return f"unchanged {name}"

        backup_dir = _replace_fixture_dir(out_dir, target_dir)
        old_commit = str(pin["commit"])
        pin["commit"] = resolved_commit
        pin["facts_sha256"] = new_hash
        try:
            _write_pins(pins_path, pins_data)
        except BaseException:
            pin["commit"] = old_commit
            pin["facts_sha256"] = old_hash
            _restore_fixture_dir(target_dir, backup_dir)
            raise
        _discard_fixture_backup(backup_dir)
        return f"updated {name} {old_hash} -> {new_hash}"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Regenerate committed upstream reference run folders from PINS.json."
    )
    parser.add_argument(
        "--name",
        help="Refresh only the pin with this name.",
    )
    parser.add_argument(
        "--commit",
        help="Move the selected pin (requires --name) to this commit SHA.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.commit is not None and args.name is None:
        print("error: --commit requires --name", file=sys.stderr)
        return 1

    try:
        pins_data: dict[str, Any] = json.loads(PINS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"error: unable to read {PINS_PATH}: {exc}", file=sys.stderr)
        return 1

    pins: list[dict[str, Any]] = pins_data.get("pins", [])
    if args.name is not None:
        selected = [pin for pin in pins if pin.get("name") == args.name]
        if not selected:
            known = ", ".join(str(pin.get("name")) for pin in pins)
            print(f"error: unknown pin {args.name!r} (known: {known})", file=sys.stderr)
            return 1
    else:
        selected = pins

    for pin in selected:
        try:
            message = _refresh_pin(
                pin,
                pins_data=pins_data,
                pins_path=PINS_PATH,
                upstream_dir=UPSTREAM_DIR,
                commit_override=args.commit,
            )
        except StepError as exc:
            print(f"failed command: {shlex.join(exc.command)}", file=sys.stderr)
            if exc.output:
                print(exc.output, file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"error: failed to write upstream fixtures: {exc}", file=sys.stderr)
            return 1
        print(message)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
