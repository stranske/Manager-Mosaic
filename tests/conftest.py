"""Shared pytest fixtures for Manager-Mosaic."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = REPO_ROOT / "src"
if _SRC.is_dir():
    _src_str = str(_SRC)
    if _src_str not in sys.path:
        sys.path.insert(0, _src_str)
    _pythonpath = os.environ.get("PYTHONPATH", "")
    if _src_str not in _pythonpath.split(os.pathsep):
        os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [_pythonpath, _src_str]))

_PRODUCERS_INSTALL_LOCK = REPO_ROOT / ".pytest-producers-install.lock"

_PRODUCER_MODULES = (
    "deliverable_render.cli.render_html",
    "doc_lineage.emit.reference_run",
    "inv_man_intake.cli.ingest",
)


def _load_producer_modules() -> None:
    for module in _PRODUCER_MODULES:
        importlib.import_module(module)


def _producers_ready() -> bool:
    try:
        _load_producer_modules()
    except ImportError:
        return False
    return True


def _pip_install_runner_requirements() -> None:
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "-r", "runner-requirements.txt"],
        cwd=REPO_ROOT,
    )


def _runtime_ac_provisioned_env() -> bool:
    """True when orchestrator runtime AC runs pytest in a disposable checkout venv."""
    if "runtime-ac-state-free-" in os.environ.get("ORCH_STATE_DIR", ""):
        return True
    virtual_env = os.environ.get("VIRTUAL_ENV", "")
    if "runtime-ac-" in virtual_env:
        return True
    pythonpath = os.environ.get("PYTHONPATH", "")
    return bool(pythonpath in {"src:.", "src", ".:src"} and virtual_env.endswith((".venv", "venv")))


def _should_pip_install_producers() -> bool:
    if os.environ.get("CI") == "true":
        return True
    # Runtime acceptance (orchestrator runtime_ac_gate._state_free_environment) sets
    # ORCH_LOCAL_RUNTIME while running named pytest proofs; its provisioned venv installs
    # the project but not runner-requirements.txt, so producer integration tests would
    # otherwise skip. Some check subprocesses inherit VIRTUAL_ENV/PYTHONPATH without
    # ORCH_LOCAL_RUNTIME, so treat those provisioned-env markers the same way.
    if os.environ.get("ORCH_LOCAL_RUNTIME"):
        return True
    return _runtime_ac_provisioned_env()


def _pip_install_producers_locked() -> None:
    if fcntl is None:
        _pip_install_runner_requirements()
        _load_producer_modules()
        return
    _PRODUCERS_INSTALL_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with _PRODUCERS_INSTALL_LOCK.open("w") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            if _producers_ready():
                return
            _pip_install_runner_requirements()
            _load_producer_modules()
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _ensure_producers_installed() -> None:
    if _producers_ready():
        return
    if _should_pip_install_producers():
        _pip_install_producers_locked()
        return
    for module in _PRODUCER_MODULES:
        pytest.importorskip(module, exc_type=ImportError)


@pytest.fixture(scope="session")
def producers_installed() -> None:
    """Install Doc-Lineage (via Inv-Man-Intake extra) and Deliverable-Render when needed."""
    _ensure_producers_installed()
