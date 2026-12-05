"""Shared pytest fixtures for Manager-Mosaic."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

REPO_ROOT = Path(__file__).resolve().parents[1]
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


def _ensure_producers_installed() -> None:
    if _producers_ready():
        return
    if os.environ.get("CI") == "true":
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
        return
    for module in _PRODUCER_MODULES:
        pytest.importorskip(module)


@pytest.fixture(scope="session")
def producers_installed() -> None:
    """Install Doc-Lineage (via Inv-Man-Intake extra) and Deliverable-Render when needed."""
    _ensure_producers_installed()


def test_producers_installed_fixture(producers_installed: None) -> None:
    del producers_installed


def test_producers_ready_false_when_one_submodule_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = ModuleType("producer_stub")

    def import_module(name: str, package: str | None = None) -> ModuleType:
        del package
        if name == "doc_lineage.emit.reference_run":
            raise ImportError("simulated missing submodule")
        if name in _PRODUCER_MODULES:
            return stub
        return importlib.__import__(name)

    monkeypatch.setattr(importlib, "import_module", import_module)
    assert not _producers_ready()


def test_producers_ready_true_when_all_submodules_importable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = ModuleType("producer_stub")
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name, package=None: (
            stub if name in _PRODUCER_MODULES else importlib.__import__(name)
        ),
    )
    assert _producers_ready()


def test_ensure_producers_importorskip_when_missing_outside_ci(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(sys.modules[__name__], "_producers_ready", lambda: False)

    def fail_importorskip(module: str, **kwargs: object) -> None:
        del kwargs
        raise pytest.skip.Exception(f"missing {module}")

    monkeypatch.setattr(pytest, "importorskip", fail_importorskip)
    with pytest.raises(pytest.skip.Exception):
        _ensure_producers_installed()
